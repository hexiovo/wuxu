import base64
import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from wuxu.engine import Engine
from wuxu.store import dump


class Intake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.e = Engine(Path(self.tmp.name))

    def tearDown(self):
        self.e.pool.shutdown()
        self.tmp.cleanup()

    def call(self, tool, **a):
        return self.e.call("owner", tool, a)

    def picture(self, lines, fmt="PNG", height=None, spacing=67):
        w = 870
        im = Image.new("RGB", (w, height or (len(lines) * spacing + 32)), "white")
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 36)
        pen = ImageDraw.Draw(im)
        for n, line in enumerate(lines):
            pen.text((22, 16 + n * spacing), line, fill="black", font=font)
        out = io.BytesIO()
        im.save(out, format=fmt, quality=83)
        return self.call("stage_image", data=base64.b64encode(out.getvalue()).decode())[
            "image_ref"
        ]

    def capture(self, request_id="intake", **args):
        op = self.call("capture", request_id=request_id, **args)
        if op["status"] == "processing":
            self.e.pool.submit(lambda: None).result(80)
            return self.call("get_operation", request_id=request_id)
        return op

    def test_receipt_review_keeps_whole_payment(self):
        op = self.capture(intent="receipt", text="胶带十几卷 20元\n已支付 20元")
        o = next(i for i in op["items"] if i["kind"] == "order")
        r = next(i for i in op["items"] if i["kind"] == "review")
        args = dict(
            request_id="resolve",
            id=r["id"],
            expected_revision=r["revision"],
            action="confirm",
            answer="十二卷",
        )
        fixed = self.call("resolve_review", **args)
        self.assertEqual(o["id"], fixed["items"][0]["order_id"])
        self.assertEqual(fixed, self.call("resolve_review", **args))
        g = self.call("get_purchase_summary")["currencies"]["CNY"]
        self.assertEqual((2000, 2000), (g["turnover"], g["paid"]))

    def test_pending_order_lines_share_order_after_confirmation(self):
        op = self.capture(intent="order", text="胶带十几卷\n纸巾十几包")
        self.assertEqual({"needs_review": 2}, op["counts"])
        orders = []
        for i, r in enumerate(op["items"]):
            fixed = self.call(
                "resolve_review",
                request_id=str(i),
                id=r["id"],
                expected_revision=r["revision"],
                action="confirm",
                answer="12",
            )
            orders.append(fixed["items"][0]["order_id"])
        self.assertEqual(orders[0], orders[1])
        lines = self.call("get_detail", id=orders[0])["items"]
        self.assertEqual(
            {"胶带", "纸巾"}, {r["name"] for r in lines if r["kind"] == "order_line"}
        )

    def test_review_links_selected_need(self):
        ids = []
        for project in ("甲", "乙"):
            saved = self.capture(
                project,
                intent="shopping",
                items=[dict(name="牛奶", quantity="2", unit="瓶", project=project)],
            )
            ids.append(saved["items"][0]["id"])
        review = self.capture(intent="receipt", text="牛奶一瓶 10元")["items"][0]
        args = dict(id=review["id"], expected_revision=review["revision"])
        self.assertEqual(
            "invalid",
            self.call(
                "resolve_review",
                request_id="text",
                action="confirm",
                answer="乙",
                **args,
            )["status"],
        )
        selected = self.call("get_detail", id=ids[1])["record"]
        fixed = self.call(
            "resolve_review",
            request_id="link",
            action="link",
            candidate_id=selected["id"],
            candidate_revision=selected["revision"],
            **args,
        )
        self.assertEqual(ids[1], fixed["items"][0]["need_id"])
        self.assertEqual(
            ["2", "1"],
            [self.call("get_detail", id=k)["record"]["remaining"] for k in ids],
        )

    def test_pickup_requires_matching_intent(self):
        text = "东门驿站\n取件码 001-730"
        for intent in ("shopping", "wish", "receipt"):
            op = self.capture(intent, intent=intent, text=text)
            self.assertEqual({"ignored": 1}, op["counts"])
        op = self.capture("mixed", intent="shopping", text=text + "\n牛奶一瓶")
        self.assertEqual(["need"], [x["kind"] for x in op["items"]])
        self.assertEqual(0, self.call("list_pickups")["total"])
        self.capture("auto", intent="auto", auto_pickup=True, text=text)
        self.assertEqual(1, self.call("list_pickups")["total"])

    def test_three_marketplace_order_screens(self):
        cases = [
            (
                "拼多多",
                [
                    "拼多多",
                    "订单编号 88001234",
                    "商品名称：马克杯",
                    "￥12.50 ×2",
                    "实付金额 25.00元",
                ],
            ),
            (
                "淘宝",
                [
                    "手机淘宝",
                    "宝贝名称：马克杯",
                    "￥12.50 ×2",
                    "订单号",
                    "88001234",
                    "实付款",
                    "25.00元",
                ],
            ),
            (
                "京东",
                [
                    "京东订单详情",
                    "马克杯",
                    "￥12.50 ×2",
                    "实际付款 25.00元",
                    "订单编号 88001234",
                ],
            ),
        ]
        for platform, lines in cases:
            with self.subTest(platform=platform):
                out = self.capture(
                    request_id=platform,
                    intent="order",
                    image_refs=[self.picture(lines)],
                )
                self.assertEqual("completed", out["status"], out)
                order = next(i for i in out["items"] if i["kind"] == "order")
                for pending in (i for i in out["items"] if i["kind"] == "review"):
                    self.assertEqual(
                        ("order_line", "confirmation"),
                        (pending["action"], pending["missing_field"]),
                        out,
                    )
                    done = self.call(
                        "resolve_review",
                        request_id=platform + "核对",
                        id=pending["id"],
                        expected_revision=pending["revision"],
                        action="confirm",
                    )
                    self.assertEqual("completed", done["status"], done)
                detail = self.call("get_detail", id=order["id"])
                self.assertEqual(
                    (platform, "88001234", 2500),
                    tuple(
                        detail["record"].get(k) for k in ("platform", "number", "paid")
                    ),
                    out,
                )
                self.assertEqual(
                    [("马克杯", "2", 2500)],
                    [
                        (i["name"], i.get("quantity"), i.get("amount"))
                        for i in detail["items"]
                        if i["kind"] == "order_line"
                    ],
                    out,
                )

    def test_locker_postal_and_station_screens(self):
        images = [
            self.picture(
                [
                    "丰巢",
                    "开柜码",
                    "008621",
                    "取件地址：春风路东门丰巢快递柜",
                    "物流公司：中国邮政",
                    "运单号 990000001234",
                    "手机尾号 1234",
                    "柜号 501",
                ]
            ),
            self.picture(
                [
                    "邮政取件通知",
                    "幸福路邮政营业所",
                    "取件码 02-006",
                    "网点地址：幸福路六号",
                ]
            ),
            self.picture(["东门驿站", "取件地址：学府路东门", "请凭身份证领取"]),
        ]
        out = self.capture(intent="pickup", image_refs=images)
        self.assertEqual({"saved": 3}, out["counts"], out)
        by_type = {i["pickup_type"]: i for i in self.call("list_pickups")["items"]}
        locker = by_type["快递柜"]
        self.assertEqual(
            ("008621", "春风路东门丰巢快递柜", "中国邮政", "990000001234"),
            tuple(
                locker.get(k) for k in ("code", "pickup_address", "carrier", "tracking")
            ),
        )
        self.assertEqual(
            locker["id"],
            self.call("list_pickups", carrier="中国邮政", pickup_type="快递柜")[
                "items"
            ][0]["id"],
        )
        postal = by_type["邮政网点"]
        self.assertEqual(
            ("02-006", "幸福路邮政营业所", "幸福路六号"),
            tuple(postal[k] for k in ("code", "station", "pickup_address")),
        )
        self.assertEqual("凭身份证领取", by_type["驿站"]["pickup_method"])
        self.assertNotIn("code", by_type["驿站"])

    def test_unrelated_platform_parcel_and_identifier_noise(self):
        order = self.picture(["淘宝", "订单编号 56780001", "保温杯一件 25元"])
        other = self.picture(
            ["拼多多", "订单编号 56780001", "东门驿站", "取件码 010-123"]
        )
        out = self.capture(intent="order", image_refs=[order, other])
        saved_order = next(i for i in out["items"] if i["kind"] == "order")
        self.assertEqual("淘宝", saved_order["platform"])
        self.assertEqual(1, out["counts"]["needs_review"])
        self.assertNotIn(
            "pickup",
            {i["kind"] for i in self.call("get_detail", id=saved_order["id"])["items"]},
        )
        text = "京东物流\n收货地址：家庭路一号\n蜂巢快递柜\n取件码\n柜号 1002\n手机尾号 5621\n运单编号 12345678901\n登录验证码 812345"
        out = self.capture(request_id="incomplete", intent="pickup", text=text)
        self.assertEqual({"needs_review": 1}, out["counts"])
        self.assertEqual(1, self.call("list_pickups")["total"])
        review = out["items"][0]
        fixed = self.call(
            "resolve_review",
            request_id="fill",
            id=review["id"],
            expected_revision=review["revision"],
            action="confirm",
            answer="008619",
        )["items"][0]
        self.assertEqual(
            ("丰巢快递柜", "京东物流", "008619"),
            tuple(fixed.get(k) for k in ("station", "carrier", "code")),
        )
        self.assertNotIn("platform", fixed)
        self.assertNotIn("pickup_address", fixed)

    def test_cropped_order_card_and_stacked_locker_notices(self):
        out = self.capture(
            intent="order", text="保温杯\n颜色分类：白色\n￥19.90\n×2\n待付款"
        )
        line = next(i for i in out["items"] if i["kind"] == "order_line")
        self.assertEqual(
            ("保温杯", "2", 3980), (line["name"], line["quantity"], line["amount"])
        )
        self.assertNotIn(
            "platform", next(i for i in out["items"] if i["kind"] == "order")
        )
        self.assertNotIn("payment", {i["kind"] for i in out["items"]})
        out = self.capture(
            request_id="cards",
            intent="pickup",
            text="取件码 001-010\n南门驿站\n取件码 002-020\n北门驿站",
        )
        self.assertEqual(
            [("001-010", "南门驿站"), ("002-020", "北门驿站")],
            [(i["code"], i["station"]) for i in out["items"]],
        )

    def test_order_three_images_and_unrelated_receipt(self):
        pics = [
            self.picture(["订单号 AB20261001", "滤芯两支 60元", "订单总价 60元"]),
            self.picture(["订单号 AB20261001", "已支付 60元"], "JPEG"),
            self.picture(["东门驿站", "取件码 003-008"]),
            self.picture(["无关纸巾一包 15元"]),
        ]
        r = self.capture(
            intent="order", image_refs=pics, note="前三张同一单，最后一张另外核对"
        )
        self.assertEqual("completed", r["status"], r)
        rows = r["items"]
        order = next(i for i in rows if i["kind"] == "order")
        detail = self.call("get_detail", id=order["id"])
        lines = [i for i in detail["items"] if i["kind"] == "order_line"]
        self.assertEqual(
            [(1, "滤芯")], [(i["source_index"], i["name"]) for i in lines], r
        )
        self.assertEqual(
            r["source_ids"][1],
            next(i for i in rows if i["kind"] == "payment")["evidence"],
        )
        self.assertEqual(
            3, next(i for i in rows if i["kind"] == "pickup")["source_index"]
        )
        self.assertEqual(1, r["counts"]["needs_review"])
        self.assertEqual(6000, detail["record"]["paid"])

    def test_chinese_quantities_and_uncertain_wish(self):
        r = self.capture(
            intent="wish",
            text="七号电池十二节、纸巾二十四包、标签一百零五张、牛奶半瓶、胶带十几卷",
        )
        self.assertEqual({"saved": 4, "needs_review": 1}, r["counts"])
        self.assertEqual(
            {"七号电池": "12", "纸巾": "24", "标签": "105", "牛奶": "0.5"},
            {i["name"]: i["quantity"] for i in r["items"] if i["kind"] == "need"},
        )
        pending = next(i for i in r["items"] if i["kind"] == "review")
        a = dict(
            id=pending["id"], expected_revision=pending["revision"], action="confirm"
        )
        self.assertEqual(
            "invalid",
            self.call("resolve_review", request_id="range", answer="12至15", **a)[
                "status"
            ],
        )
        fixed = self.call("resolve_review", request_id="exact", answer="十三卷", **a)[
            "items"
        ][0]
        self.assertEqual(
            ("胶带", "13", "卷", "wish"),
            tuple(fixed[k] for k in ("name", "quantity", "unit", "status")),
        )

    def test_long_receipt_partial_review_and_paged_details(self):
        lines = [f"商品{i}一盒 10元" for i in range(98)] + ["看不清这行", "另一行模糊"]
        r = self.capture(intent="receipt", text="\n".join(lines))
        self.assertEqual({"saved": 98, "needs_review": 2}, r["counts"])
        self.assertLess(len(dump(r)), 5500)
        self.assertEqual(
            2, len([i for i in r["items"] if i.get("outcome") == "needs_review"])
        )
        a = {"id": "intake", "limit": 50}
        seen = []
        while True:
            v = self.call("get_detail", **a)
            seen.extend(x["id"] for x in v["items"])
            if not v["cursor"]:
                break
            a["cursor"] = v["cursor"]
        self.assertEqual(100, len(set(seen)))

    def test_long_pickup_notification_ambiguous_code(self):
        pic = self.picture(
            [
                "东门驿站",
                "取件码 001-730",
                "西门驿站",
                "取件码 002-850",
                "北门驿站",
                "取件码 待补",
            ],
            "JPEG",
            height=2200,
            spacing=350,
        )
        r = self.capture(intent="pickup", image_refs=[pic])
        rows = self.call("list_pickups")["items"]
        self.assertEqual(
            {("东门驿站", "001-730"), ("西门驿站", "002-850")},
            {(p["station"], p["code"]) for p in rows},
            r,
        )
        rev = self.call("list_reviews")["items"]
        self.assertEqual(1, len(rev), r)
        done = self.call(
            "resolve_review",
            request_id="resolve",
            id=rev[0]["id"],
            expected_revision=rev[0]["revision"],
            action="confirm",
            answer="003-901",
        )
        self.assertEqual("completed", done["status"], done)
        self.assertEqual(3, self.call("list_pickups")["total"])

    def test_receipt_whole_payment_and_unpriced_lines(self):
        r = self.capture(
            intent="receipt",
            text="电池一盒\n纸巾一包 划线价 20元 成交价 15元\n实付 30元",
        )
        self.assertEqual("completed", r["status"], r)
        purchases = [i for i in r["items"] if i.get("kind") == "purchase"]
        self.assertEqual([None, 1500], [p.get("amount") for p in purchases])
        summary = self.call("get_purchase_summary")["currencies"]["CNY"]
        self.assertEqual((3000, 3000), (summary["turnover"], summary["paid"]))
