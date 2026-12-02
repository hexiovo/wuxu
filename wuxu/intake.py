"""Offline image intake and conservative Chinese shopping / pickup extraction."""

import base64
import hashlib
import io
import re
import threading
from datetime import date, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageOps, UnidentifiedImageError

from .business import (
    need_view,
    money,
    purchase,
    receipt,
    result,
    review,
    sale,
    save_need,
    update_order,
    mutate,
)
from .store import Problem, require, uid
from .screenshots import (
    METHOD,
    ORDER_NO,
    ORDER_UI,
    PRODUCT_LABEL,
    item_card,
    pickup_rows,
    platform_name,
    screen_lines,
)

MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 30_000_000
OCR_LOCK = threading.Lock()
_engine = None
CN = {
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
NUM = r"(?:\d+(?:\.\d+)?|[一二两三四五六七八九十百千万亿零〇半几多来]+)"
UNITS = r"(?:千克|公斤|毫升|卷|箱|盒|节|件|支|个|袋|包|瓶|板|根|提|片|套|本|升|克|斤|台|张|双|把)"
EXCLUDE = re.compile(r"验证码|登录|校验码|广告|示例|例如|优惠码")
AMT = re.compile(r"(?:[¥￥]\s*(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*元)")
SHOP = re.compile(rf"^(.+?)\s*({NUM})\s*({UNITS})$")
_image_ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


def number(s):
    if s[0].isdigit():
        return s
    if len(s) > 8:
        return None
    if s == "半":
        return "0.5"
    if s in CN:
        return str(CN[s])
    for mark, scale in (("千", 1000), ("百", 100), ("十", 10)):
        if mark not in s:
            continue
        head, tail = s.split(mark, 1)
        factor = 1 if not head and mark == "十" else CN.get(head)
        if factor is None:
            return None
        if not tail:
            return str(factor * scale)
        gap = tail.startswith(("零", "〇"))
        remainder = tail[1:] if gap else tail
        rest = number(remainder) if remainder else None
        if rest is None or not rest.isdigit():
            return None
        units = int(rest)
        if units >= scale or gap != (units < scale // 10):
            return None
        return str(factor * scale + units)
    return None


def amount(m):
    return int(Decimal(next(x for x in m.groups() if x is not None)) * 100)


def validate_image(data):
    require(len(data) <= MAX_BYTES, "too_large", "图片超过 12 MiB")
    try:
        with Image.open(io.BytesIO(data)) as im:
            require(
                im.format in _image_ext and im.width * im.height <= MAX_PIXELS,
                "invalid",
                "仅接收 3000 万像素以内的 PNG、JPEG、WebP",
            )
            ext = _image_ext[im.format]
            im.verify()
            return ext
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise Problem("invalid", "无法解码图片，请重发图片或文字") from e


def stage(tx, root, a):
    try:
        data = base64.b64decode(a["data"], validate=True)
    except ValueError as e:
        raise Problem("invalid", "图片编码无效") from e
    ext = validate_image(data)
    h = hashlib.sha256(data).hexdigest()
    path = root / "staging" / (h + ext)
    if not path.exists():
        tmp = path.with_name(uid("upload"))
        tmp.write_bytes(data)
        tmp.replace(path)
    ref = tx.ref(
        "image", {"file": path.name, "sha256": h, "source": a.get("source")}, hours=2
    )
    return {"image_ref": ref, "sha256": h, "expires_in_seconds": 7200}


def ocr(path):
    global _engine
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR

    with OCR_LOCK:
        if _engine is None:
            _engine = RapidOCR(
                intra_op_num_threads=2, inter_op_num_threads=1, print_verbose=False
            )
        with Image.open(path) as src:
            im = ImageOps.exif_transpose(src).convert("RGB")
        rows = []
        top = 0
        while top < im.height:
            bottom = min(top + 1450, im.height)
            band = im.crop((0, top, im.width, bottom))
            words, _ = _engine(np.asarray(band)[:, :, ::-1].copy())
            for box, txt, score in words or []:
                bounds = [
                    round(min(x[0] for x in box)),
                    round(min(x[1] for x in box)) + top,
                    round(max(x[0] for x in box)),
                    round(max(x[1] for x in box)) + top,
                ]
                if any(
                    r["text"] == txt
                    and abs(r["box"][1] - bounds[1]) < 18
                    and abs(r["box"][0] - bounds[0]) < 30
                    for r in rows[-25:]
                ):
                    continue
                rows.append({"text": txt.strip(), "score": float(score), "box": bounds})
            if bottom == im.height:
                break
            top = bottom - 120
    # Combine adjacent fields on the same printed baseline.
    lines = []
    for word in sorted(rows, key=lambda r: (r["box"][1], r["box"][0])):
        x, y, x2, y2 = word["box"]
        if lines and abs(lines[-1]["box"][1] - y) < max(5, (y2 - y) * 0.4):
            last = lines[-1]
            last["text"] = (
                (last["text"] + " " + word["text"])
                if x >= last["box"][0]
                else (word["text"] + " " + last["text"])
            )
            last["box"] = [
                min(x, last["box"][0]),
                min(y, last["box"][1]),
                max(x2, last["box"][2]),
                max(y2, last["box"][3]),
            ]
            last["score"] = min(last["score"], word["score"])
        else:
            lines.append(dict(word))
    return lines


def inspect(root, a, images):
    parts = []
    if a.get("text", "").strip():
        parts.append(
            {
                "index": 0,
                "lines": [
                    {"text": s.strip(), "score": 1.0}
                    for s in a["text"].splitlines()
                    if s.strip()
                ],
            }
        )
    for i, img in enumerate(images, 1):
        path = root / "staging" / img["file"]
        require(path.is_file(), "stale_reference", "原图已清理，请重发图片或改发文字")
        parts.append({"index": i, "image": img, "lines": ocr(path)})
    return parts


def parse(parts, a):
    intent = a.get("intent", "inspect")
    out = []
    for part in parts:
        lines = list(screen_lines(part["lines"]))
        pickups, handled = pickup_rows(lines)
        if not pickups and intent in ("order", "shopping", "wish", "receipt"):
            handled = {
                i
                for i in handled
                if not (
                    AMT.search(lines[i]["text"]) or SHOP.fullmatch(lines[i]["text"])
                )
            }
        platforms = {
            p for l in lines if l["score"] >= 0.91 and (p := platform_name(l["text"]))
        }
        platform = next(iter(platforms)) if len(platforms) == 1 else None

        def add(action, data, line):
            entry = {
                "action": action,
                "data": data,
                "index": part["index"],
                "text": line["text"],
                "box": line.get("box"),
                "score": line["score"],
            }
            if line["score"] < 0.91 and action not in ("ignore", "question"):
                entry.update(
                    action="question",
                    target=action,
                    missing="confirmation",
                    question="这项识别置信度较低，请核对原文",
                )
            out.append(entry)
            return entry

        if not part["lines"]:
            add("question", {}, {"text": "", "score": 0, "box": None}).update(
                missing="text", question="图片未读到文字，请补充原文或取件码"
            )
        for pos, line in enumerate(lines):
            s = line["text"]
            if pos in pickups:
                data, evidence, ambiguous = pickups[pos]
                if platform:
                    data["platform"] = platform
                if "code" not in data and "pickup_method" not in data:
                    add("question", data, evidence).update(
                        missing="code",
                        question="请核对完整取件码，或补充通知上写明的取件方式",
                        target="pickup",
                    )
                elif ambiguous:
                    add("question", data, evidence).update(
                        missing="confirmation",
                        target="pickup",
                        question="同一材料出现不同的取件信息，请核对站点和运单",
                    )
                else:
                    when = re.search(
                        r"(?:截止|有效期至|请于)\s*[:：]?\s*(\d{4}-\d{2}-\d{2}|今天|明天|后天)",
                        s,
                    )
                    if when:
                        raw = when.group(1)
                        data.update(due_text=raw, due_source=s)
                        if raw[:1].isdigit():
                            data["due"] = raw
                        elif a.get("notice_date") and a.get("timezone"):
                            try:
                                ZoneInfo(a["timezone"])
                                data["due"] = (
                                    date.fromisoformat(a["notice_date"])
                                    + timedelta(
                                        days=["今天", "明天", "后天"].index(raw)
                                    )
                                ).isoformat()
                            except ZoneInfoNotFoundError:
                                pass
                    add("pickup", data, evidence)
                if not ORDER_NO.search(s):
                    continue
            if EXCLUDE.search(s):
                continue
            if brand := platform_name(s):
                add("platform", {"platform": brand}, line)
                continue
            if ORDER_NO.search(s):
                add("order_number", {"number": ORDER_NO.search(s).group(1)}, line)
                continue
            if pos in handled or (
                intent in ("inspect", "order", "pickup", "auto")
                and ORDER_UI.fullmatch(s)
            ):
                continue
            if intent in ("order", "inspect"):
                if card := item_card(lines, pos):
                    title, price, end, evidence = card
                    add(
                        "order_line",
                        {
                            "name": title,
                            "quantity": price[2],
                            "amount": int(Decimal(price[1]) * 100) * int(price[2]),
                            "currency": "CNY",
                        },
                        evidence,
                    )
                    handled.update(range(pos + 1, end + 1))
                    continue
                s = PRODUCT_LABEL.sub("", s)
            m = AMT.search(s)
            if m and re.match(r"^(?:运费|整单优惠|优惠券|满减)", s):
                add(
                    "shipping" if s.startswith("运费") else "discount",
                    {"amount": amount(m), "currency": "CNY"},
                    line,
                )
                continue
            summary = re.match(
                r"^(实付款金额|实付金额|实付款?|实际付款|已支付|支付成功|订单总价|应付金额|应付|合计)\s*[:：]?\s*(?:人民币\s*)?(?:[¥￥]\s*)?(\d+(?:\.\d{1,2})?)\s*元?(?:\s|$|[（(])",
                s,
            )
            if summary:
                action = (
                    "total"
                    if summary[1].startswith(("订单", "应付", "合计"))
                    else "paid"
                )
                add(
                    action,
                    {"amount": int(Decimal(summary[2]) * 100), "currency": "CNY"},
                    line,
                )
                continue
            if intent in ("pickup", "auto", "inspect") and not SHOP.fullmatch(s):
                continue
            if intent not in (
                "shopping",
                "wish",
                "receipt",
                "order",
                "inspect",
                "auto",
            ):
                continue
            for piece in re.split(r"[、，,；;。]", s):
                piece = piece.strip()
                if re.search(r"没(?:有)?(?:买到|货)|缺货|没买|不买", piece):
                    continue
                if not piece or re.match(
                    r"别买|不买|不用买|不要|不需要|没货|缺货|购物清单$|商品名称$|小票$",
                    piece,
                ):
                    continue
                clean = re.sub(
                    r"^(?:只买|再买|买一下|想买|待买|购物清单[：:]|买)\s*", "", piece
                )
                if intent == "receipt":
                    clean = re.sub(r"^(?:临时买了|顺手买了|买了)", "", clean).replace(
                        "买了", ""
                    )
                m = AMT.search(clean)
                if re.search(r"划线价|原价", clean):
                    actual = re.search(
                        r"(?:成交价|实际售价|现价|优惠价)[：:\s]*([¥￥]?\s*\d+(?:\.\d{1,2})?\s*元?)",
                        clean,
                    )
                    m = AMT.search(actual.group(1)) if actual else None
                    price = amount(m) if m else None
                    clean = re.split(r"划线价|原价|成交价|实际售价|现价|优惠价", clean)[
                        0
                    ].strip()
                else:
                    price = amount(m) if m else None
                    if m:
                        clean = (clean[: m.start()] + clean[m.end() :]).strip()
                match = SHOP.fullmatch(clean)
                if match:
                    name, n, u = match.groups()
                    data = {"name": name.strip(), "unit": u}
                    count = number(n)
                    if count is None:
                        if price is not None and intent in ("receipt", "order"):
                            data.update(amount=price, currency="CNY")
                        if intent == "wish":
                            data["status"] = "wish"
                        target = {"receipt": "purchase", "order": "order_line"}.get(
                            intent, "need"
                        )
                        add("question", data, line).update(
                            missing="quantity",
                            target=target,
                            question=f"{data['name']}的数量写作“{n}”，请确认有多少{u}。",
                        )
                        continue
                    data["quantity"] = count
                elif (
                    intent in ("shopping", "wish")
                    and re.fullmatch(r"[\w\u4e00-\u9fff -]{1,36}", clean)
                    and not re.search("不要|别买|那个|这个|吗|优惠|合计|广告", clean)
                ):
                    data = {"name": clean}
                elif m and intent in ("order", "receipt") and clean:
                    data = {"name": clean}
                else:
                    add("question", {"name": clean}, line).update(
                        missing="name",
                        question="请确认这一行的商品或忽略",
                        target="purchase"
                        if intent == "receipt"
                        else "order_line"
                        if intent == "order"
                        else "need",
                    )
                    continue
                if price is not None and intent in ("receipt", "order"):
                    data.update(amount=price, currency="CNY")
                add(
                    "purchase"
                    if intent == "receipt"
                    else "order_line"
                    if intent == "order"
                    else "need",
                    data,
                    line,
                )
    return out


def save_pickup(tx, data, force=False):
    if data.get("tracking"):
        match = [p for p in tx.all("pickup") if p.get("tracking") == data["tracking"]]
        if len(match) == 1:
            return result(match[0], "already_exists")
    similar = [
        p
        for p in tx.all("pickup")
        if data.get("code")
        and p.get("station") == data.get("station")
        and p.get("code") == data.get("code")
        and not (
            p.get("tracking")
            and data.get("tracking")
            and p["tracking"] != data["tracking"]
        )
    ]
    if similar and not force:
        return review(
            tx,
            "码和站点与旧件相同，是新包裹吗？",
            "identity",
            "pickup",
            data,
            [{"id": p["id"], "revision": p["revision"]} for p in similar],
        )
    return result(tx.put("pickup", {"status": "waiting", **data}))


def store_source(tx, root, part, a):
    d = {
        "index": part["index"],
        "owner": tx.owner,
        "name": f"材料 {part['index']}" if part["index"] else "文字材料",
        "note": a.get("note"),
        "event": a.get("source_event"),
    }
    img = part.get("image")
    if img:
        d["sha256"] = img["sha256"]
        if a.get("keep_evidence"):
            path = root / "staging" / img["file"]
            dest = root / "attachments" / path.name
            if not dest.exists():
                dest.write_bytes(path.read_bytes())
            d["attachment"] = "attachments/" + dest.name
    else:
        d["raw"] = "\n".join(x["text"] for x in part["lines"])
    return tx.put("source", d)


def capture(tx, root, a, parts):
    intent = a["intent"]
    if intent == "inspect" or (intent == "auto" and not a.get("auto_pickup")):
        return {
            "status": "inspected",
            "summary": "材料已识别，可指定要保存的用途",
            "items": parse(parts, a),
        }
    if intent == "restock":
        rule = tx.row(a.get("restock_rule_id"), "rule")
        require(
            rule["status"] == "active" and a.get("trigger"),
            "invalid",
            "需启用规则并提供稳定触发编号",
        )
        existing = next(
            (
                r
                for r in tx.all("restock")
                if r["rule_id"] == rule["id"] and r["trigger"] == a["trigger"]
            ),
            None,
        )
        if existing:
            return receipt([result(existing, "already_exists")])
        p = tx.row(rule["product_id"], "product")
        if rule.get("interval_days") and rule.get("next_date") == a["trigger"]:
            following = date.fromisoformat(rule["next_date"]) + timedelta(
                days=rule["interval_days"]
            )
            tx.edit(rule["id"], {"next_date": following.isoformat()})
        return receipt(
            [
                result(
                    tx.put(
                        "restock",
                        {
                            "rule_id": rule["id"],
                            "trigger": a["trigger"],
                            "product_id": p["id"],
                            "name": p["name"],
                            "status": "suggested",
                        },
                    )
                )
            ]
        )
    if not parts and not any(
        a.get(k) for k in ("items", "offer", "order", "receipt_lines", "aftersale")
    ):
        raise Problem("invalid", "请提供文字、图片或结构化条目")
    for field, allowed in {
        "items": ("shopping", "wish"),
        "receipt_lines": ("receipt",),
        "order": ("order",),
        "order_lines": ("order",),
        "offer": ("offer",),
        "aftersale": ("aftersale",),
    }.items():
        require(
            not a.get(field) or intent in allowed,
            "invalid",
            "材料类型与本次录入意图不一致",
        )
    entries = parse(parts, a)
    if intent in ("auto", "pickup") and not any(
        e["action"] in ("pickup", "question") for e in entries
    ):
        return receipt([{"outcome": "ignored", "reason": "没有可确认的取件通知"}])
    if intent not in ("pickup", "auto", "order"):
        filtered = [e for e in entries if e.get("target", e["action"]) != "pickup"]
        if (
            entries
            and not filtered
            and not any(
                a.get(k) for k in ("items", "receipt_lines", "offer", "aftersale")
            )
        ):
            return receipt(
                [{"outcome": "ignored", "reason": "当前录入用途不保存取件通知"}]
            )
        entries = filtered
    sources = {p["index"]: store_source(tx, root, p, a) for p in parts}
    primary = next(iter(sources.values()), {}).get("id")
    items = []
    if a.get("items"):
        for data in a["items"]:
            items.append(
                save_need(
                    tx,
                    {
                        **data,
                        "status": "wish"
                        if intent == "wish"
                        else data.get("status", "planned"),
                        "source_id": primary,
                    },
                    a.get("new_item", False),
                )
            )
    if intent == "offer" and a.get("offer"):
        o = a["offer"]
        money(o)
        if o.get("need_id"):
            tx.row(o["need_id"], "need")
        items.append(result(tx.put("offer", {**o, "source_id": primary})))
    if intent == "aftersale" and a.get("aftersale"):
        items += sale(tx, {"changes": {**a["aftersale"], "source_id": primary}})[
            "items"
        ]
    for line in a.get("receipt_lines", []):
        items.append(purchase(tx, line, primary))
    order_data = dict(a.get("order", {}))
    lines = list(a.get("order_lines", []))
    payments = []
    parcels = []
    seen = {}
    order_number = order_data.get("number")
    order_sources = {}
    identities = {}
    foreign = set()
    main_index = None
    if intent == "order":
        for part in parts:
            lines_in_part = list(screen_lines(part["lines"]))
            numbers = {
                m[1] for l in lines_in_part for m in ORDER_NO.finditer(l["text"])
            }
            brands = {v for l in lines_in_part if (v := platform_name(l["text"]))}
            identities[part["index"]] = (numbers, brands)
        order_platform = order_data.get("platform")
        business_indices = {
            e["index"]
            for e in entries
            if e.get("target", e["action"])
            in ("order_number", "order_line", "paid", "total", "shipping", "discount")
        }
        for idx, (numbers, brands) in identities.items():
            if (
                idx in business_indices
                and len(numbers) <= 1
                and len(brands) <= 1
                and (not numbers or not order_number or order_number in numbers)
                and (not brands or not order_platform or order_platform in brands)
            ):
                main_index = idx
                order_number = order_number or next(iter(numbers), None)
                order_platform = order_platform or next(iter(brands), None)
                break
        for idx, (numbers, brands) in identities.items():
            if (
                len(numbers) > 1
                or len(brands) > 1
                or (numbers and order_number and order_number not in numbers)
                or (brands and order_platform and order_platform not in brands)
                or (
                    idx != main_index
                    and idx in business_indices
                    and numbers
                    and not order_number
                )
            ):
                foreign.add(idx)
    foreign_reviewed = set()
    order_material_indices = set()
    receipt_order = None
    if intent == "receipt":
        # A single receipt can establish a whole-order payment without line-level prices.
        totals = [
            e
            for e in entries
            if e["action"] in ("paid", "total", "shipping", "discount")
        ]
        business_sources = {
            e["index"]
            for e in entries
            if e.get("target", e["action"]) in ("purchase", "paid", "total")
        }
        if totals and len(business_sources) == 1 and not a.get("receipt_lines"):
            fields = {
                "name": "小票购物",
                "currency": "CNY",
                "source_id": sources[totals[0]["index"]]["id"],
            }
            payments_on_receipt = [e for e in totals if e["action"] == "paid"]
            for e in totals:
                if e["action"] != "paid":
                    fields[e["action"]] = e["data"]["amount"]
            if len(payments_on_receipt) == 1:
                fields.setdefault("total", payments_on_receipt[0]["data"]["amount"])
            receipt_order = update_order(tx, {"changes": fields})["items"][0]
            items.append(receipt_order)
            if len(payments_on_receipt) == 1:
                items += mutate(
                    tx,
                    "record_payment",
                    {
                        "order_id": receipt_order["id"],
                        "expected_revision": receipt_order["revision"],
                        "kind": "payment",
                        "paid": True,
                        "amount": payments_on_receipt[0]["data"]["amount"],
                        "evidence": fields["source_id"],
                    },
                )["items"]
    for e in entries:
        action = e["action"]
        d = dict(e["data"])
        src = sources[e["index"]]
        d.update(source_id=src["id"], source_index=e["index"])
        if receipt_order and e.get("target", action) == "purchase":
            d["order_id"] = receipt_order["id"]
        tx.effect = uid("effect")
        if (
            intent == "auto"
            and action != "pickup"
            and not (action == "question" and e.get("target") == "pickup")
        ):
            continue
        is_pickup = action == "pickup" or (
            action == "question" and e.get("target") == "pickup"
        )
        if (
            intent == "pickup"
            and not is_pickup
            and not (action == "question" and e["missing"] == "text")
        ):
            continue
        if intent == "order" and e["index"] in foreign and not is_pickup:
            if e["index"] not in foreign_reviewed:
                numbers, brands = identities[e["index"]]
                items.append(
                    review(
                        tx,
                        "这份材料的订单号或购物平台不同，请单独核对",
                        "order_id",
                        "order_material",
                        {**d, "numbers": sorted(numbers), "platforms": sorted(brands)},
                    )
                )
                foreign_reviewed.add(e["index"])
            continue
        if action == "question":
            target = e.get(
                "target", "pickup" if intent in ("auto", "pickup") else "need"
            )
            row = review(tx, e["question"], e["missing"], target, d)
            if part_img := next(
                (p.get("image") for p in parts if p["index"] == e["index"]), None
            ):
                if e["box"]:
                    path = root / "staging" / (row["id"] + ".png")
                    with Image.open(root / "staging" / part_img["file"]) as im:
                        ImageOps.exif_transpose(im).crop(tuple(e["box"])).save(path)
                    tx.edit(row["id"], {"crop": path.name})
                    row["revision"] += 1
                    row["next"]["expected_revision"] = row["revision"]
            items.append(row)
        elif action == "pickup":
            row = save_pickup(tx, d, a.get("new_item", False))
            items.append(row)
            if row["kind"] == "pickup":
                parcels.append((e["index"], row))
        elif action == "need" and not a.get("items") and intent in ("shopping", "wish"):
            items.append(
                save_need(
                    tx,
                    {**d, "status": "wish" if intent == "wish" else "planned"},
                    a.get("new_item", False),
                )
            )
        elif action == "purchase" and not a.get("receipt_lines"):
            if receipt_order:
                d.update(
                    order_id=receipt_order["id"],
                    order_revision=tx.row(receipt_order["id"])["revision"],
                )
            key = (d["name"], d.get("quantity"), d.get("amount"))
            if key in seen and seen[key] != e["index"]:
                items.append(
                    review(
                        tx,
                        "另一张图有同一商品行，是否为新购买？",
                        "identity",
                        "purchase",
                        d,
                    )
                )
                continue
            seen[key] = e["index"]
            candidates = [
                n
                for n in tx.all("need")
                if n["status"] == "planned"
                and need_view(tx, n)["fulfilled_status"] == "open"
                and (n["name"] == d["name"] or d["name"] in n["name"])
            ]
            exact = [n for n in candidates if n["name"] == d["name"]]
            if len(exact) == 1:
                d.update(need_id=exact[0]["id"], expected_revision=exact[0]["revision"])
            elif candidates:
                items.append(
                    review(
                        tx,
                        "这次购买满足哪一条清单需求？",
                        "need_id",
                        "purchase",
                        d,
                        [
                            {
                                "id": n["id"],
                                "revision": n["revision"],
                                "name": n["name"],
                            }
                            for n in candidates
                        ],
                    )
                )
                continue
            items.append(purchase(tx, d))
        elif intent == "order":
            numbers, brands = identities[e["index"]]
            if (
                e["index"] != main_index
                and not numbers
                and action in ("order_line", "paid", "total", "shipping", "discount")
                and not (action in ("paid", "total") and "同一单" in a.get("note", ""))
            ):
                items.append(
                    review(
                        tx, "请确认这份材料属于哪一单", "order_id", "order_material", d
                    )
                )
                continue
            if action in (
                "order_number",
                "order_line",
                "paid",
                "total",
                "shipping",
                "discount",
            ):
                order_material_indices.add(e["index"])
            if action == "platform":
                if e["index"] == main_index or numbers:
                    order_data["platform"] = d["platform"]
                    order_sources["platform"] = src["id"]
            elif action == "order_number":
                order_number = d["number"]
                order_data["number"] = order_number
                order_sources["number"] = src["id"]
            elif action == "total":
                order_data.update(currency=d["currency"], total=d["amount"])
                order_sources["total"] = src["id"]
            elif action in ("shipping", "discount"):
                order_data.update(currency=d["currency"])
                order_data[action] = d["amount"]
                order_sources[action] = src["id"]
            elif action == "paid":
                payments.append(d)
            elif action == "order_line" and not a.get("order_lines"):
                key = (d["name"], d.get("quantity"), d.get("amount"))
                if key in seen and seen[key] != e["index"]:
                    items.append(
                        review(
                            tx,
                            "多图商品行重叠，请确认是否新增",
                            "identity",
                            "order_line",
                            d,
                        )
                    )
                    continue
                seen[key] = e["index"]
                lines.append(d)
    if intent == "order" and (order_data.keys() - {"platform"} or lines or payments):
        if payments:
            order_data.setdefault("currency", payments[0]["currency"])
        order_data.setdefault("name", order_number or "购物订单")
        rows = update_order(
            tx,
            {
                "changes": {
                    **order_data,
                    "source_id": sources[main_index]["id"]
                    if main_index is not None
                    else primary,
                    "field_sources": order_sources,
                },
                "lines": lines,
            },
        )["items"]
        items += rows
        order = rows[0]
        for d in payments[:1]:
            items += mutate(
                tx,
                "record_payment",
                {
                    "order_id": order["id"],
                    "expected_revision": tx.row(order["id"])["revision"],
                    "kind": "payment",
                    "paid": True,
                    "amount": d["amount"],
                    "evidence": d["source_id"],
                },
            )["items"]
        for d in payments[1:]:
            items.append(
                review(
                    tx,
                    "还有一张支付记录，请核对是否重复",
                    "payment",
                    "order_material",
                    {**d, "order_id": order["id"]},
                )
            )
        for idx, p in parcels:
            if idx not in foreign and (
                idx in order_material_indices or "同一单" in a.get("note", "")
            ):
                tx.put("link", {"left": order["id"], "right": p["id"]})
        for row in items:
            if (
                row.get("kind") == "review"
                and tx.row(row["id"])["action"] == "order_line"
            ):
                current = tx.row(row["id"])
                current = tx.edit(
                    row["id"],
                    {
                        "payload": {
                            **current["payload"],
                            "order_id": order["id"],
                        }
                    },
                )
                row["revision"] = current["revision"]
                row["next"]["expected_revision"] = current["revision"]
    if not items and intent != "auto":
        items.append(
            review(
                tx,
                "请补充要保存的商品或通知字段",
                "text",
                intent,
                {"source_id": primary},
            )
        )
    return receipt(items, source_ids=[v["id"] for v in sources.values()])


def resolve_review(tx, a):
    row = tx.row(a["id"], "review", a["expected_revision"])
    require(row["status"] == "open", "version_conflict", "此项已经处理")
    action = a["action"]
    d = dict(row["payload"])
    fields = dict(a.get("fields", {}))
    if row["missing_field"] == "need_id" and row["candidates"]:
        require(
            action in ("link", "new", "ignore"),
            "invalid",
            "请选择要满足的需求，或明确记作清单外购买",
        )
    # Old receipt reviews can lack the order ID. The source ID identifies this
    # exact receipt, including when several of its lines are confirmed later.
    if row["action"] == "purchase" and row.get("source_id") and action != "ignore":
        order = (
            tx.row(d["order_id"], "order")
            if d.get("order_id")
            else next(
                (o for o in tx.all("order") if o.get("source_id") == row["source_id"]),
                None,
            )
        )
        if order and order.get("source_id") == row["source_id"]:
            require(
                order["status"] != "cancelled",
                "version_conflict",
                "小票订单已取消，请核对后再登记",
            )
            d.update(order_id=order["id"], order_revision=order["revision"])
    if action == "ignore":
        item = {"outcome": "ignored", "id": row["id"]}
    elif action == "link":
        target = tx.row(a.get("candidate_id"), rev=a.get("candidate_revision"))
        require(a.get("candidate_revision"), "invalid", "关联需提供候选版本")
        require(
            not row["candidates"]
            or any(x["id"] == target["id"] for x in row["candidates"]),
            "invalid",
            "请选择原候选",
        )
        if row["action"] == "purchase" and target["kind"] == "need":
            item = purchase(
                tx,
                {**d, "need_id": target["id"], "expected_revision": target["revision"]},
                row.get("source_id"),
            )
        elif row.get("source_id"):
            tx.put("link", {"left": target["id"], "right": row["source_id"]})
            tx.edit(target["id"], {})
            item = result(tx.row(target["id"]), "already_exists")
        else:
            item = result(target, "already_exists")
    else:
        field = row["missing_field"]
        answer = a.get("answer", "").strip()
        if answer and field not in fields:
            if field in ("quantity", "pack_size"):
                if field == "pack_size" and d.get("unit"):
                    answer = re.sub(r"^(?:每|一|1)" + re.escape(d["unit"]), "", answer)
                tokens = re.findall(NUM, answer)
                count = number(tokens[0]) if len(tokens) == 1 else None
                require(
                    count and not re.search(r"[负\-~～至到几多约左右]", answer),
                    "invalid",
                    "请填写一个确定的正数量",
                )
                fields[field] = count
            elif field == "code" and METHOD.fullmatch(answer):
                fields["pickup_method"] = answer
            elif field in ("code", "name", "text"):
                fields[field] = answer
        d.update(fields)
        if field == "quantity":
            require(d.get("quantity") is not None, "invalid", "确定数量后再保存")
        target = row["action"]
        if target == "pickup":
            if field == "text" and not d.get("code"):
                d["code"] = answer
            require(
                (d.get("code") and re.fullmatch(r"[a-zA-Z0-9－–-]{2,40}", d["code"]))
                or (not d.get("code") and d.get("pickup_method")),
                "invalid",
                "请填写完整取件码",
            )
            item = save_pickup(tx, d, True)
        elif target == "purchase":
            item = purchase(tx, d, d.get("source_id"))
        elif target == "order_line":
            if d.get("order_id"):
                order = tx.row(d["order_id"], "order", d.get("order_revision"))
            else:
                source = d["source_id"]
                order = next(
                    (o for o in tx.all("order") if o.get("source_id") == source), None
                )
                if not order:
                    order = update_order(
                        tx, {"changes": {"name": "购物订单", "source_id": source}}
                    )["items"][0]
            require(
                order["status"] != "cancelled",
                "version_conflict",
                "订单已取消，请核对后再追加商品",
            )
            item = update_order(
                tx,
                {
                    "id": order["id"],
                    "expected_revision": order["revision"],
                    "changes": {},
                    "lines": [d],
                },
            )["items"][-1]
        elif target in ("need", "shopping", "wish"):
            if not d.get("name"):
                d["name"] = d.get("text")
            item = save_need(tx, d, action == "new")
        elif target == "offer":
            require(d.get("name"), "invalid", "请填写报价商品名")
            money(d)
            item = result(tx.put("offer", d))
        else:
            raise Problem(
                "needs_review",
                "请将材料关联到已确认的业务记录，或忽略",
                next={"tool": "wuxu_resolve_review", "action": "link", "id": row["id"]},
            )
        require(item.get("outcome") != "needs_review", "needs_review", "请补齐所缺字段")
    done = tx.edit(
        row["id"],
        {
            "status": "ignored" if action == "ignore" else "resolved",
            "resolved_id": item.get("id"),
        },
    )
    return receipt([item], review_id=done["id"], review_revision=done["revision"])
