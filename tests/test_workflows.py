import base64
import io
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from wuxu.engine import Engine
from wuxu.local import maintenance
from wuxu.store import Tx, now


class Workflows(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.engine = Engine(self.root)
        self.i = 0

    def tearDown(self):
        self.engine.pool.shutdown()
        self.temp.cleanup()

    def call(self, tool, **args):
        return self.engine.call("personal", tool, args)

    def write(self, tool, **args):
        self.i += 1
        return self.call(tool, request_id=f"r{self.i}", **args)

    def finish(self, op):
        self.assertEqual("processing", op["status"], op)
        self.engine.pool.submit(lambda: None).result(80)
        return self.call("get_operation", request_id=op["request_id"])

    def test_shopping_revision_undo_and_packaging(self):
        product = self.write(
            "set_product_packaging",
            name="劲量七号电池",
            aliases=["七号电池"],
            base_unit="节",
            packages=[{"unit": "板", "size": "4"}],
        )["items"][0]
        n = self.write("capture", intent="shopping", text="别买纸巾，只买七号电池八节")[
            "items"
        ][0]
        self.assertEqual(n["product_id"], product["id"])
        line = {
            "name": "七号电池",
            "quantity": "2",
            "unit": "板",
            "need_id": n["id"],
            "expected_revision": n["revision"],
        }
        op = self.call("record_purchase", request_id="buy", lines=[line])
        row = op["items"][0]
        self.assertEqual(
            ("8", "0", "4"), (row["fulfilled"], row["remaining"], row["pack_size"])
        )
        self.assertEqual(
            op, self.call("record_purchase", request_id="buy", lines=[line])
        )
        self.assertEqual(
            "request_conflict",
            self.call(
                "record_purchase", request_id="buy", lines=[{**line, "quantity": "1"}]
            )["status"],
        )
        self.assertEqual(
            "version_conflict", self.write("record_purchase", lines=[line])["status"]
        )
        self.write(
            "set_product_packaging",
            id=product["id"],
            expected_revision=product["revision"],
            base_unit="节",
            packages=[{"unit": "板", "size": "6"}],
        )
        fixed = self.write(
            "correct_purchase",
            purchase_line_id=row["id"],
            expected_revision=1,
            changes={"amount": 1990, "currency": "CNY"},
        )["items"][0]
        self.assertEqual(
            ("4", "8", 1990), (fixed["pack_size"], fixed["fulfilled"], fixed["amount"])
        )
        self.assertEqual(
            "version_conflict",
            self.write("undo_operation", operation_id="buy")["status"],
        )
        history = self.call("get_timeline", id=product["id"])["items"]
        self.assertTrue(any(v["operation_id"] == "buy" for v in history))
        fixed = self.write("undo_operation", operation_id="r5")
        self.assertEqual("completed", fixed["status"], fixed)

    def test_change_need_unit_with_historical_purchase(self):
        n = self.write("capture", intent="shopping", text="电池八节")["items"][0]
        p = self.write(
            "record_purchase",
            lines=[
                dict(
                    name="电池",
                    need_id=n["id"],
                    expected_revision=1,
                    quantity="4",
                    unit="节",
                )
            ],
        )["items"][0]
        args = dict(
            id=n["id"],
            expected_revision=p["need_revision"],
            changes={"quantity": "2", "unit": "盒"},
        )
        self.assertEqual(
            "needs_review", self.write("update_shopping", **args)["status"]
        )
        self.assertEqual("节", self.call("get_detail", id=n["id"])["record"]["unit"])
        packaging = dict(id=p["product_id"], base_unit="节")
        self.write(
            "set_product_packaging",
            **packaging,
            expected_revision=1,
            packages=[{"unit": "盒", "size": "4"}],
        )
        changed = self.write("update_shopping", **args)["items"][0]
        self.assertEqual(
            ("1", "1", "open"),
            (
                changed["bought_total"],
                changed["remaining"],
                changed["fulfilled_status"],
            ),
        )
        self.write(
            "set_product_packaging",
            **packaging,
            expected_revision=2,
            packages=[{"unit": "盒", "size": "8"}],
        )
        self.assertEqual(
            "1", self.call("get_detail", id=n["id"])["record"]["remaining"]
        )

    def test_order_summary_includes_only_selected_order(self):
        order = self.write(
            "update_order", changes=dict(name="电器", total=59900, currency="CNY")
        )["items"][0]
        self.write(
            "record_payment",
            order_id=order["id"],
            expected_revision=1,
            kind="deposit",
            amount=10000,
            paid=True,
        )
        self.write(
            "update_order", changes=dict(name="其他", total=12000, currency="CNY")
        )
        summary = self.call("get_purchase_summary", order_id=order["id"])
        self.assertEqual({"order": 1, "payment": 1}, summary["record_counts"])
        g = summary["currencies"]["CNY"]
        self.assertEqual(
            (59900, 10000, 49900), (g["turnover"], g["paid"], g["outstanding"])
        )

    def test_csv_distinguishes_recipient_purpose_and_requirements(self):
        csv = "商品名,数量,单位,收件人,用途,购买要求\n牛奶,2,瓶,甲,自用,无糖\n牛奶,2,瓶,乙,自用,无糖\n牛奶,2,瓶,乙,送礼,无糖\n牛奶,2,瓶,乙,送礼,全脂\n牛奶,2,瓶,甲,自用,无糖"
        pre = self.call("preview_import", csv=csv)
        self.assertEqual({"new": 4, "duplicate": 1}, pre["counts"])
        result = self.finish(
            self.write("commit_import", preview_id=pre["preview_id"], rows=[2, 3, 4, 5])
        )
        self.assertEqual(4, result["counts"]["saved"])
        self.assertEqual(
            {"duplicate": 5}, self.call("preview_import", csv=csv)["counts"]
        )

    def test_restored_versions_and_pending_review(self):
        n = self.write("capture", intent="shopping", text="电池八节")["items"][0]
        review = self.write(
            "record_purchase",
            lines=[
                dict(
                    name="电池",
                    need_id=n["id"],
                    expected_revision=1,
                    quantity="1",
                    unit="盒",
                )
            ],
        )["items"][0]
        store = self.engine.store
        backup = store.backup()["name"]
        stale = self.write(
            "update_shopping",
            id=n["id"],
            expected_revision=1,
            changes={"quantity": "10"},
        )["items"][0]["revision"]
        for _ in range(2):
            store.restore(backup, store.restore(backup)["fingerprint"])
            restored = self.call("get_detail", id=review["id"])["record"]
            result = self.write(
                "resolve_review",
                id=review["id"],
                expected_revision=restored["revision"],
                action="confirm",
                answer="每盒四节",
            )
            self.assertEqual("4", result["items"][0]["remaining"])
            self.assertEqual(
                "version_conflict",
                self.write(
                    "update_shopping",
                    id=n["id"],
                    expected_revision=stale,
                    changes={"quantity": "11"},
                )["status"],
            )
            stale = result["items"][0]["need_revision"]

    def test_backup_restores_undone_evidence_to_empty_store(self):
        buf = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buf, format="PNG")
        data = base64.b64encode(buf.getvalue()).decode()
        ref = self.call("stage_image", data=data)["image_ref"]
        with patch(
            "wuxu.intake.ocr",
            return_value=[dict(text="电池两盒", score=1.0, box=[0, 0, 8, 8])],
        ):
            op = self.finish(
                self.write(
                    "capture", intent="shopping", keep_evidence=True, image_refs=[ref]
                )
            )
        undone = self.write("undo_operation", operation_id=op["request_id"])
        backup = self.engine.store.backup()["name"]
        fresh = Engine(self.root / "fresh")
        self.addCleanup(fresh.pool.shutdown)
        shutil.copyfile(self.engine.store.archive(backup), fresh.store.archive(backup))
        fresh.store.restore(backup, fresh.store.restore(backup)["fingerprint"])
        redo = fresh.call(
            "personal",
            "undo_operation",
            dict(request_id="redo", operation_id=undone["request_id"]),
        )
        self.assertEqual("completed", redo["status"])
        src = {"id": op["source_ids"][0]}
        self.assertEqual(data, maintenance(fresh, "personal", "evidence", src)["data"])
        self.assertEqual(2, len(fresh.store.backup()["files"]))

    def test_targeted_review_and_atomic_parallel_writes(self):
        n = self.write("capture", intent="shopping", text="电池八节")["items"][0]

        def buy(req):
            return self.call(
                "record_purchase",
                request_id=req,
                lines=[
                    {
                        "name": "电池",
                        "need_id": n["id"],
                        "expected_revision": 1,
                        "quantity": "1",
                        "unit": "板",
                    }
                ],
            )

        review = buy("package")["items"][0]
        self.assertEqual("needs_review", review["outcome"])
        self.write("capture", intent="shopping", text="纸巾一包")
        resolved = self.write(
            "resolve_review",
            id=review["id"],
            expected_revision=review["revision"],
            action="confirm",
            answer="每板四节",
        )
        self.assertEqual("4", resolved["items"][0]["remaining"])
        new = self.call("get_detail", id=n["id"])["record"]

        def race(req):
            return self.call(
                "record_purchase",
                request_id=req,
                lines=[
                    {
                        "name": "电池",
                        "need_id": n["id"],
                        "expected_revision": new["revision"],
                        "quantity": "1",
                        "unit": "节",
                    }
                ],
            )

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(race, ["one", "two"]))
        self.assertEqual(
            ["completed", "version_conflict"], sorted(r["status"] for r in results)
        )
        undo = self.write(
            "undo_operation",
            operation_id=next(
                r["request_id"] for r in results if r["status"] == "completed"
            ),
        )
        self.assertEqual(
            "4", next(r["remaining"] for r in undo["items"] if r["kind"] == "need")
        )
        bad = self.write(
            "record_purchase",
            lines=[
                {"name": "先写的行"},
                {"name": "冲突", "need_id": n["id"], "expected_revision": 1},
            ],
        )
        self.assertEqual("version_conflict", bad["status"])
        self.assertEqual([], self.call("search", query="先写的行")["items"])

    def test_snapshot_delta_pickup_scope(self):
        with patch("wuxu.store.now", return_value=now()):
            for n in ("001-01A", "002-01A", "003-01A", "004-01A"):
                self.write(
                    "capture",
                    intent="pickup",
                    text=f"东门驿站，手机尾号 0010，取件码 {n}，运单号 SF123456{n[:3]}",
                )
        first = self.call("list_pickups")["items"][0]
        self.write(
            "update_pickup",
            id=first["id"],
            expected_revision=first["revision"],
            changes={"pickup_address": "东门一楼"},
        )
        self.assertEqual(first["id"], self.call("list_pickups")["items"][0]["id"])
        self.write("capture", intent="pickup", text="登录验证码 007001，有效期五分钟")
        east = self.call("get_brief", station="东门驿站")
        self.assertEqual(4, east["current_count"])
        self.call("list_pickups", station="西门驿站")
        picked = self.write(
            "update_pickup",
            snapshot_id=east["snapshot_id"],
            position=2,
            changes={"status": "picked"},
        )
        self.assertEqual("002-01A", picked["items"][0]["code"])
        self.write(
            "update_pickup",
            snapshot_id=east["snapshot_id"],
            position=1,
            changes={"status": "picked"},
        )
        self.write("capture", intent="pickup", text="东门驿站，取件码 005-01A")
        delta = self.call(
            "get_brief", station="东门驿站", change_cursor=east["change_cursor"]
        )
        self.assertEqual(
            (3, {"added": 1, "removed": 2}), (delta["current_count"], delta["changes"])
        )
        self.assertTrue(
            self.call(
                "get_brief", station="西门驿站", change_cursor=east["change_cursor"]
            )["refresh_required"]
        )
        foreign = self.engine.call(
            "other", "get_brief", {"snapshot_id": east["snapshot_id"]}
        )
        self.assertEqual("stale_reference", foreign["status"])

    def test_order_payment_refund_and_summary(self):
        op = self.write(
            "update_order",
            changes={"name": "分批到货", "currency": "CNY", "total": 59900},
            lines=[
                {
                    "name": "线 A",
                    "quantity": 2,
                    "unit": "根",
                    "arrived": 1,
                    "amount": 39900,
                },
                {"name": "线 B", "quantity": 1, "unit": "根", "amount": 20000},
            ],
        )
        order, line, other = op["items"]
        self.assertEqual(
            "1", self.call("get_detail", id=line["id"])["record"]["remaining_delivery"]
        )
        paid = self.write(
            "record_payment",
            order_id=order["id"],
            expected_revision=1,
            kind="deposit",
            amount=10000,
            paid=True,
        )
        self.assertEqual(49900, paid["outstanding"])
        args = dict(
            order_id=order["id"],
            expected_revision=2,
            kind="balance",
            amount=49900,
            paid=True,
        )
        self.assertEqual(
            self.call("record_payment", request_id="pay", **args),
            self.call("record_payment", request_id="pay", **args),
        )
        returned = self.write(
            "update_aftersale",
            changes={
                "line_id": line["id"],
                "line_revision": 1,
                "type": "refund",
                "quantity": 1,
                "expected": 19900,
                "received": 18900,
            },
        )
        self.assertEqual(1000, returned["items"][0]["difference"])
        self.assertEqual(
            1, self.call("get_detail", id=other["id"])["record"]["revision"]
        )
        g = self.call("get_purchase_summary")["currencies"]["CNY"]
        self.assertEqual(
            (59900, 59900, 0, 18900, 1000),
            tuple(
                g[k]
                for k in (
                    "turnover",
                    "paid",
                    "outstanding",
                    "refunded",
                    "refund_pending",
                )
            ),
        )
        r = self.call(
            "reconcile_order",
            total=9500,
            currency="CNY",
            shipping=500,
            discount=1000,
            allocation="proportional",
            lines=[{"amount": 3333}, {"amount": 6667}],
        )
        self.assertEqual((0, 9500), (r["difference"], sum(r["shares"])))
        c = self.call(
            "compare_offers",
            offers=[
                {
                    "name": "A",
                    "quantity": "1",
                    "unit": "升",
                    "currency": "CNY",
                    "price": 1100,
                },
                {
                    "name": "B",
                    "quantity": "500",
                    "unit": "毫升",
                    "currency": "CNY",
                    "price": 600,
                    "extra": 400,
                    "threshold": 1000,
                    "discount": 150,
                },
            ],
        )
        self.assertTrue(c["comparable"])
        self.assertEqual(250, c["items"][1]["increment"])

    def test_partial_purchase_and_order_currency(self):
        n = self.write("capture", intent="shopping", text="滤芯五支")["items"][0]
        order, line = self.write(
            "update_order",
            changes={"name": "两支滤芯", "currency": "CNY", "total": 2000},
            lines=[
                {
                    "name": "滤芯",
                    "quantity": "2",
                    "unit": "支",
                    "need_id": n["id"],
                    "expected_revision": 1,
                    "amount": 2000,
                }
            ],
        )["items"]
        args = {
            "name": "滤芯",
            "unit": "支",
            "need_id": n["id"],
            "order_line_id": line["id"],
            "order_id": order["id"],
        }
        first = self.write(
            "record_purchase",
            lines=[
                {
                    **args,
                    "quantity": "1",
                    "amount": 900,
                    "expected_revision": 2,
                    "order_revision": 1,
                }
            ],
        )["items"][0]
        self.assertEqual(("CNY", "3"), (first["currency"], first["remaining"]))
        report = self.call("reconcile_order", order_id=order["id"])
        self.assertEqual(
            (2000, 0, [line["id"]]),
            (report["subtotal"], report["difference"], report["partial_line_ids"]),
        )
        bad = self.write(
            "correct_purchase",
            purchase_line_id=first["id"],
            expected_revision=1,
            changes={"currency": "USD"},
        )
        self.assertEqual("invalid", bad["status"])
        second = {
            **args,
            "quantity": "2",
            "amount": 2100,
            "expected_revision": 3,
            "order_revision": 2,
        }
        self.assertEqual(
            "invalid",
            self.write("record_purchase", lines=[{**second, "currency": "USD"}])[
                "status"
            ],
        )
        extra = self.write("record_purchase", lines=[second])["items"][0]
        self.assertEqual(("3", "2"), (extra["bought_total"], extra["remaining"]))
        self.assertEqual(
            3000, self.call("reconcile_order", order_id=order["id"])["subtotal"]
        )
        self.write(
            "update_order",
            id=order["id"],
            expected_revision=3,
            changes={"status": "cancelled"},
        )
        self.assertEqual(
            "3", self.call("get_detail", id=n["id"])["record"]["bought_total"]
        )

    def test_legacy_mixed_currency_requires_review(self):
        order = self.write(
            "update_order", changes={"name": "旧订单", "currency": "CNY", "total": 1500}
        )["items"][0]
        # 0.1.0 allowed this combination. Keep the evidence and withhold mixed sums.
        with self.engine.store.conn() as db:
            row = Tx(db, "personal", "old").put(
                "purchase",
                {
                    "name": "旧商品",
                    "order_id": order["id"],
                    "amount": 1500,
                    "currency": "USD",
                },
            )
        report = self.call("reconcile_order", order_id=order["id"])
        self.assertEqual([row["id"]], report["currency_conflict_ids"])
        self.assertIsNone(report["difference"])
        self.assertIsNone(report["subtotal"])
        self.assertEqual(
            "USD", self.call("get_detail", id=row["id"])["record"]["currency"]
        )

    def test_brief_paging_keeps_changes_until_next_query(self):
        for i in range(2):
            self.write("capture", intent="pickup", text=f"东门驿站 取件码 001-00{i}")
        args = {"station": "东门驿站", "limit": 1}
        first = self.call("get_brief", **args)
        third = self.write("capture", intent="pickup", text="东门驿站 取件码 001-002")[
            "items"
        ][0]
        page2 = self.call("get_brief", cursor=first["cursor"], **args)
        self.assertEqual(
            (2, first["as_of"], first["change_cursor"]),
            (page2["current_count"], page2["as_of"], page2["change_cursor"]),
        )
        self.assertNotEqual(first["items"][0]["id"], page2["items"][0]["id"])
        delta = self.call("get_brief", change_cursor=page2["change_cursor"], **args)
        self.assertEqual(third["id"], delta["items"][0]["id"])
        self.assertEqual({"added": 1}, delta["changes"])
        picked = self.write(
            "update_pickup",
            snapshot_id=page2["snapshot_id"],
            position=1,
            changes={"status": "picked"},
        )
        self.assertEqual(page2["items"][0]["id"], picked["items"][0]["id"])
        delta = self.call("get_brief", change_cursor=first["change_cursor"], **args)
        self.write("capture", intent="pickup", text="东门驿站 取件码 001-003")
        next_page = self.call(
            "get_brief",
            cursor=delta["cursor"],
            change_cursor=first["change_cursor"],
            **args,
        )
        self.assertEqual(delta["changes"], next_page["changes"])
        self.assertEqual(delta["change_cursor"], next_page["change_cursor"])
        self.assertEqual(
            {"added": 1},
            self.call("get_brief", change_cursor=next_page["change_cursor"], **args)[
                "changes"
            ],
        )

    def test_shopping_fulfillment_filter_precedes_paging(self):
        n, open_item = self.write(
            "capture", intent="shopping", text="滤芯一支、胶带两卷"
        )["items"]
        self.write(
            "record_purchase",
            lines=[
                {
                    "name": "滤芯",
                    "need_id": n["id"],
                    "quantity": "1",
                    "unit": "支",
                    "expected_revision": n["revision"],
                }
            ],
        )
        args = {"status": "planned", "limit": 1}
        open_page = self.call("list_shopping", fulfilled_status="open", **args)
        self.assertEqual(
            (1, open_item["id"], None),
            (open_page["total"], open_page["items"][0]["id"], open_page["cursor"]),
        )
        self.assertEqual(
            n["id"],
            self.call("list_shopping", fulfilled_status="done", **args)["items"][0][
                "id"
            ],
        )
        self.assertEqual(2, self.call("list_shopping", **args)["total"])

    def test_csv_preview_restore_and_receipts(self):
        a = {
            "csv": "商品名,数量,单位,行金额（最小货币单位）,币种\n电池,2,盒,3000,CNY\n电池,2,盒,3000,CNY\n,,盒,,",
            "kind": "purchase",
        }
        pre = self.call("preview_import", **a)
        self.assertEqual({"new": 1, "duplicate": 1, "needs_review": 1}, pre["counts"])
        op = self.finish(
            self.write("commit_import", preview_id=pre["preview_id"], rows=[2])
        )
        self.assertEqual("completed", op["status"], op)
        export = self.call("export_records", kind="purchase")
        self.assertEqual(1, export["row_count"])
        b = self.engine.store.backup()
        cursor = self.call("get_brief")["change_cursor"]
        old = self.write("capture", intent="shopping", text="临时牛奶")
        p = self.call("preview_import", **a)
        manifest = self.engine.store.restore(b["name"])
        self.engine.store.restore(b["name"], manifest["fingerprint"])
        self.assertEqual(
            "completed",
            self.call("get_operation", request_id=op["request_id"])["status"],
        )
        self.assertEqual(
            "needs_reconciliation",
            self.call(
                "capture",
                request_id=old["request_id"],
                intent="shopping",
                text="临时牛奶",
            )["status"],
        )
        self.assertTrue(
            self.call("get_brief", change_cursor=cursor)["refresh_required"]
        )
        stale = self.finish(
            self.write("commit_import", preview_id=p["preview_id"], rows=[2])
        )
        self.assertEqual("stale_reference", stale["status"])

    def test_offline_ocr_evidence_and_image_replay(self):
        im = Image.new("RGB", (740, 240), "white")
        d = ImageDraw.Draw(im)
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 38)
        d.text((32, 25), "东门驿站", font=font, fill="black")
        d.text((32, 110), "取件码 001-730", font=font, fill="black")
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        data = base64.b64encode(buf.getvalue()).decode()
        ref = self.call("stage_image", data=data)["image_ref"]
        denied = self.engine.call("another", "inspect_input", {"image_refs": [ref]})
        self.assertEqual("stale_reference", denied["status"])
        args = dict(intent="pickup", image_refs=[ref], keep_evidence=True)
        op = self.finish(self.call("capture", request_id="ocr", **args))
        self.assertEqual("completed", op["status"], op)
        self.assertEqual("001-730", op["items"][0]["code"], op)
        self.assertEqual("东门驿站", op["items"][0]["station"])
        with self.engine.store.conn() as db:
            src = Tx(db, "personal").row(op["source_ids"][0], "source")
            db.execute("DELETE FROM refs WHERE kind='image'")
        with Image.open(self.root / src["attachment"]) as image:
            self.assertEqual(im.size, image.size)
        self.assertEqual(op, self.call("capture", request_id="ocr", **args))
        backup = self.engine.store.backup()
        self.assertIn(src["attachment"], backup["files"])
