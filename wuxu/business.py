from decimal import Decimal, InvalidOperation, ROUND_FLOOR

from .store import Problem, require, uid

ZERO = Decimal(0)


def dec(value):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or abs(n) > 10**14 or n.as_tuple().exponent < -6:
            raise ValueError
        return n
    except (InvalidOperation, ValueError):
        raise Problem("invalid", "数量必须是有限小数，最多六位小数")


def qty(value):
    n = dec(value)
    return format(n.normalize(), "f")


def positive(value):
    n = dec(value)
    require(n > 0, "invalid", "数量必须大于零")
    return n


def money(body):
    if any(
        body.get(k) is not None
        for k in (
            "amount",
            "price",
            "budget",
            "expected",
            "received",
            "total",
            "shipping",
            "discount",
            "allocated_amount",
        )
    ):
        require(body.get("currency"), "invalid", "请提供金额的币种")


def public(row):
    return {
        k: v
        for k, v in row.items()
        if k not in ("owner", "attachment", "crop", "raw", "payload")
    }


def receipt(items, **extra):
    counts = {}
    for item in items:
        state = item.get("outcome", "saved")
        counts[state] = counts.get(state, 0) + 1
    return {
        "status": "completed",
        "summary": f"共 {len(items)} 项，已记 {counts.get('saved', 0)} 项，待核对 {counts.get('needs_review', 0)} 项，已有 {counts.get('already_exists', 0)} 项，略过 {counts.get('ignored', 0)} 项。",
        "counts": counts,
        "items": items,
        **extra,
    }


def result(row, outcome="saved", **extra):
    return dict(public(row), outcome=outcome, **extra)


def review(tx, question, missing, action, payload, candidates=()):
    record = tx.put(
        "review",
        dict(
            owner=tx.owner,
            name=question,
            question=question,
            missing_field=missing,
            answer_type="choice" if candidates else "text",
            action=action,
            payload=payload,
            source_id=payload.get("source_id"),
            candidates=list(candidates),
            status="open",
        ),
    )
    return result(
        record,
        "needs_review",
        next={
            "tool": "wuxu_resolve_review",
            "id": record["id"],
            "expected_revision": record["revision"],
            "missing": missing,
        },
    )


def product_match(tx, name):
    name = name.casefold().strip()
    return [
        r
        for r in tx.all("product")
        if name
        in {
            str(x).casefold()
            for x in [r.get("name"), r.get("model"), *r.get("aliases", [])]
        }
    ]


def product(tx, data):
    if data.get("product_id"):
        return tx.row(data["product_id"], "product")
    matches = product_match(tx, data["name"])
    if len(matches) == 1:
        return matches[0]
    return None


def need_view(tx, n):
    purchases = [p for p in tx.all("purchase") if p.get("need_id") == n["id"]]
    orders = [
        o
        for o in tx.all("order_line")
        if o.get("need_id") == n["id"] and o.get("status") != "cancelled"
    ]
    total = ZERO
    bought_by_line = {}
    unresolved = []
    unit = n.get("unit")
    sizes = n.get("fulfillment_unit_sizes", {})

    def in_target_units(row):
        source = row.get("fulfilled_unit") or row.get("unit")
        amount = dec(row.get("fulfilled") or 0)
        if not amount or not unit or source == unit:
            return amount
        if row.get("unit") == unit:
            return dec(row["quantity"])
        if source in sizes and unit in sizes:
            converted_amount = amount * dec(sizes[source]) / dec(sizes[unit])
            if (
                converted_amount <= 10** 14
                and converted_amount == converted_amount.quantize(Decimal(".000001"))
            ):
                return converted_amount
        unresolved.append(row["id"])
        return ZERO

    for p in purchases:
        bought = in_target_units(p)
        total += bought
        line_id = p.get("order_line_id")
        bought_by_line[line_id] = bought_by_line.get(line_id, ZERO) + bought
    for o in orders:
        # Only the part of an active order not yet recorded as a purchase is reserved.
        total += max(ZERO, in_target_units(o) - bought_by_line.get(o["id"], ZERO))
    target = n.get("quantity")
    remaining = qty(max(ZERO, dec(target) - total)) if target is not None else None
    done = remaining == "0" or (target is None and bool(purchases or orders))
    return {
        **n,
        "bought_total": None if unresolved else qty(total),
        "remaining": None if unresolved else remaining,
        "fulfilled_status": "done" if done and not unresolved else "open",
        **({"unit_review_ids": unresolved} if unresolved else {}),
    }


def save_need(tx, data, force=False):
    require((data.get("name") or "").strip(), "invalid", "请填写商品名")
    data = {"status": "planned", **data}
    if "quantity" in data:
        data["quantity"] = qty(positive(data["quantity"]))
    money(data)
    p = product(tx, data)
    if p:
        data["product_id"] = p["id"]
    if not force:
        keys = (
            "name",
            "status",
            "unit",
            "project",
            "store",
            "purpose",
            "recipient",
            "requirements",
            "product_id",
        )
        for n in tx.all("need"):
            if (
                all(n.get(k) == data.get(k) for k in keys)
                and need_view(tx, n)["fulfilled_status"] == "open"
            ):
                return result(need_view(tx, n), "already_exists")
    related = []
    for kind in ("need", "order_line", "purchase"):
        for r in reversed(tx.all(kind)):
            same_model = p and p["id"] == r.get("product_id")
            if r.get("name") != data["name"] and not same_model:
                continue
            if kind == "order_line" and r.get("status") in ("cancelled", "inspected"):
                continue
            related.append(
                {
                    "id": r["id"],
                    "kind": kind,
                    "name": r["name"],
                    "quantity": r.get("quantity"),
                    "unit": r.get("unit"),
                    "date": r.get("date", r["created"][:10]),
                    "reason": "型号相同" if same_model else "商品名称相同",
                }
            )
            if len(related) >= 6:
                break
        if len(related) >= 6:
            break
    return result(need_view(tx, tx.put("need", data)), related=related)


def converted(tx, data, need, p):
    amount = data.get("quantity")
    if amount is None:
        require(
            need is None or not need.get("quantity"),
            "invalid",
            "定量需求请填写本次买到的数量",
        )
        return {}
    n = positive(amount)
    unit = data.get("unit")
    if need and need.get("unit") and unit != need["unit"]:
        size = data.get("pack_size")
        if size is None and p and p.get("base_unit") == need["unit"]:
            size = next(
                (
                    pack["size"]
                    for pack in p.get("packages", [])
                    if pack["unit"] == unit
                ),
                None,
            )
        if size is None:
            return None
        return {
            "quantity": qty(n),
            "pack_size": qty(positive(size)),
            "fulfilled": qty(n * positive(size)),
            "fulfilled_unit": need["unit"],
            "packaging_revision": p["revision"] if p else None,
        }
    return {"quantity": qty(n), "fulfilled": qty(n), "fulfilled_unit": unit}


def linked_currency(tx, order, currency):
    if order.get("currency"):
        require(
            not currency or currency == order["currency"],
            "invalid",
            "实购币种与订单不一致",
        )
        return order["currency"]
    existing = {
        r["currency"]
        for k in ("order_line", "purchase", "payment")
        for r in tx.all(k)
        if r.get("order_id") == order["id"] and r.get("currency")
    }
    if currency:
        existing.add(currency)
    require(len(existing) <= 1, "invalid", "订单关联记录有不同币种，请核对后再登记")
    return next(iter(existing), None)


def purchase(tx, line, source=None):
    if line.get("outcome") == "unavailable":
        return dict(outcome="ignored", name=line["name"], reason="缺货")
    need = None
    order_line = None
    if line.get("order_line_id"):
        order_line = tx.row(line["order_line_id"], "order_line")
        require(
            line.get("order_id") == order_line["order_id"],
            "invalid",
            "订单行必须属于指定订单",
        )
    if line.get("order_id"):
        require(line.get("order_revision"), "invalid", "关联订单需要当前版本")
        order = tx.row(line["order_id"], "order", line["order_revision"])
        currency = linked_currency(tx, order, line.get("currency"))
        if currency:
            line = {**line, "currency": currency}
    if order_line and order_line.get("need_id"):
        require(
            line.get("need_id") == order_line["need_id"],
            "invalid",
            "请提供订单行关联的需求和版本",
        )
    if line.get("need_id"):
        require(line.get("expected_revision"), "invalid", "关联需求需要当前版本")
        need = tx.row(line["need_id"], "need", line["expected_revision"])
    p = product(tx, line)
    if not p and need and need.get("product_id") and need["name"] == line["name"]:
        p = tx.row(need["product_id"], "product")
    pack = converted(tx, line, need, p)
    if pack is None:
        return review(
            tx,
            f"{line['name']}每{line.get('unit', '份')}有多少{need['unit']}？",
            "pack_size",
            "purchase",
            {**line, "source_id": source or line.get("source_id")},
        )
    money(line)
    if line.get("source_id"):
        tx.row(line["source_id"], "source")
    data = {
        k: v
        for k, v in line.items()
        if k not in ("expected_revision", "order_revision", "outcome")
    }
    if source:
        data["source_id"] = source
    if p:
        data["product_id"] = p["id"]
    else:
        data["product_id"] = tx.put("product", {"name": line["name"]})["id"]
    row = tx.put("purchase", {**data, **pack})
    extra = {}
    if need:
        n = need_view(tx, tx.edit(need["id"], {}))
        extra = {k: n[k] for k in ("bought_total", "remaining")}
        extra["need_revision"] = n["revision"]
    if line.get("order_id"):
        tx.edit(line["order_id"], {"currency": currency} if currency else {})
    return result(row, purchase_line_id=row["id"], effect_id=tx.effect, **extra)


def correct(tx, a):
    old = tx.row(a["purchase_line_id"], "purchase", a["expected_revision"])
    changes = dict(a.get("changes", {}))
    for k in a.get("clear", []):
        changes[k] = None
    require(changes, "invalid", "请指定要更正的字段")
    updated = {**old, **changes}
    if old.get("order_id") and ("amount" in changes or "currency" in changes):
        currency = linked_currency(
            tx, tx.row(old["order_id"], "order"), updated.get("currency")
        )
        if currency:
            updated["currency"] = currency
    money(updated)
    if {"quantity", "unit", "pack_size"} & changes.keys():
        if (
            changes.get("unit", old.get("unit")) != old.get("unit")
            and "pack_size" not in changes
        ):
            updated.pop("pack_size", None)
        n = tx.row(old["need_id"], "need") if old.get("need_id") else None
        conv = converted(tx, updated, n, product(tx, updated))
        require(conv is not None, "needs_review", "请同时给出新包装的装量")
        updated.update(conv)
        if (
            "unit" not in changes
            and "pack_size" not in changes
            and "packaging_revision" in old
        ):
            updated["packaging_revision"] = old["packaging_revision"]
    row = tx.put("purchase", updated, old["id"])
    item = result(row, before={k: old.get(k) for k in changes}, after=changes)
    if old.get("need_id"):
        n = need_view(tx, tx.edit(old["need_id"], {}))
        item.update(remaining=n["remaining"], need_revision=n["revision"])
    if old.get("order_id"):
        order = tx.edit(old["order_id"], {})
        item["reconciliation"] = reconcile(tx, {"order_id": order["id"]})
    return receipt([item])


def update_order(tx, a):
    old = tx.row(a["id"], "order", required_revision(a)) if a.get("id") else {}
    data = {**old, **a["changes"]}
    require(data.get("name") or data.get("number"), "invalid", "请填写订单名称或订单号")
    if data.get("number"):
        matches = [
            o
            for o in tx.all("order")
            if o.get("number") == data["number"]
            and o["id"] != old.get("id")
            and not (
                data.get("platform")
                and o.get("platform")
                and data["platform"] != o["platform"]
            )
        ]
        require(
            not matches,
            "version_conflict",
            "订单号已存在，请用原订单 ID 和版本追加或更正",
            candidates=[{"id": o["id"], "revision": o["revision"]} for o in matches],
        )
    money(data)
    existing = [l for l in tx.all("order_line") if l["order_id"] == old.get("id")]
    if old and not old.get("currency") and data.get("currency"):
        linked_currency(tx, old, data["currency"])
    if old.get("currency") and data.get("currency") != old["currency"]:
        require(
            not existing
            and not any(p.get("order_id") == old["id"] for p in tx.all("purchase"))
            and not any(p["order_id"] == old["id"] for p in tx.all("payment")),
            "invalid",
            "已有金额记录的订单不能换币种",
        )
    if not data.get("currency") and a.get("lines"):
        currencies = {line["currency"] for line in a["lines"] if line.get("currency")}
        require(len(currencies) <= 1, "invalid", "同一个订单中的商品行需要使用同一币种")
        currency = next(iter(currencies), None)
        if old:
            currency = linked_currency(tx, old, currency)
        if currency:
            data["currency"] = currency
    order = tx.put("order", {"status": "ordered", **data}, old.get("id"))
    items = [result(order)]
    edited = set()
    for new in a.get("lines", []):
        prev = (
            tx.row(new["id"], "order_line", required_revision(new, "revision"))
            if new.get("id")
            else {}
        )
        require(
            not prev or prev["order_id"] == order["id"], "invalid", "订单行属于另一订单"
        )
        line = {**prev, **new, "order_id": order["id"]}
        require(line.get("name"), "invalid", "订单行缺商品名")
        line.setdefault("status", "ordered")
        if line.get("quantity") is not None:
            line["quantity"] = qty(positive(line["quantity"]))
        p = product(tx, line)
        if p:
            line["product_id"] = p["id"]
        if order.get("currency"):
            require(
                not line.get("currency") or line["currency"] == order["currency"],
                "invalid",
                "订单行币种不一致",
            )
            line["currency"] = order["currency"]
        money(line)
        if prev.get("need_id"):
            require(
                line.get("need_id") == prev["need_id"], "invalid", "请保留原需求关联"
            )
        if line.get("need_id"):
            n = tx.row(line["need_id"], "need", required_revision(new))
            pack = converted(tx, line, n, product(tx, line))
            require(pack is not None, "needs_review", "订单行需要包装装量")
            line.update(pack)
            tx.edit(n["id"], {})
        if "arrived" in line:
            require(
                line.get("quantity") is not None, "invalid", "登记到货需要先确认订购量"
            )
            require(
                ZERO <= dec(line["arrived"]) <= dec(line["quantity"]),
                "invalid",
                "到货数量超出订单行",
            )
        if order["status"] == "cancelled":
            line["status"] = "cancelled"
        line.pop("expected_revision", None)
        row = tx.put("order_line", line, prev.get("id"))
        items.append(result(row))
        edited.add(row["id"])
    if order["status"] == "cancelled":
        for line in existing:
            if line["id"] not in edited and line.get("status") != "cancelled":
                tx.edit(line["id"], {"status": "cancelled"})
                if line.get("need_id"):
                    tx.edit(line["need_id"], {})
    return receipt(items)


def required_revision(a, key="expected_revision"):
    require(a.get(key), "invalid", "编辑或关联请提供当前版本")
    return a[key]


def reconcile(tx, a):
    data = dict(a)
    lines = a.get("lines", [])
    currency_conflicts = []
    partial_lines = []
    if a.get("order_id"):
        data = tx.row(a["order_id"], "order")
        lines = [
            l
            for l in tx.all("order_line")
            if l["order_id"] == data["id"] and l.get("status") != "cancelled"
        ]
        purchases = [p for p in tx.all("purchase") if p.get("order_id") == data["id"]]
        currencies = {
            r["currency"]
            for r in [*lines, *purchases]
            if r.get("currency") and r.get("amount") is not None
        }
        if not data.get("currency") and len(currencies) == 1:
            data["currency"] = next(iter(currencies))
        currency_conflicts = [
            r["id"]
            for r in [*lines, *purchases]
            if r.get("amount") is not None and r.get("currency") != data.get("currency")
        ]
        # Prefer recorded purchase amounts for the same order line, never sum both representations.
        for i, l in enumerate(lines):
            matches = [p for p in purchases if p.get("order_line_id") == l["id"]]
            if matches:
                unit = l.get("fulfilled_unit") or l.get("unit")
                target = l.get("fulfilled") or l.get("quantity")
                known = all(
                    p.get("quantity") is not None
                    and (p.get("fulfilled_unit") or p.get("unit")) == unit
                    for p in matches
                )
                if (
                    target is None
                    or not known
                    or sum(dec(p.get("fulfilled") or p["quantity"]) for p in matches)
                    < dec(target)
                ):
                    partial_lines.append(l["id"])
                    continue
                if all(p.get("amount") is not None for p in matches):
                    lines[i] = {**l, "amount": sum(p["amount"] for p in matches)}
        lines += [p for p in purchases if not p.get("order_line_id")]
    subtotal = (
        sum(l["amount"] for l in lines)
        if not currency_conflicts
        and lines
        and all(l.get("amount") is not None for l in lines)
        else None
    )
    net = (
        None
        if subtotal is None
        else subtotal
        + data.get("shipping", 0)
        - (0 if data.get("discount_included") else data.get("discount", 0))
    )
    actual = data.get("total")
    shares = None
    mode = data.get("allocation", "none")
    if mode == "proportional" and subtotal and net is not None:
        base = net if actual is None else actual
        raw = [Decimal(base) * l["amount"] / subtotal for l in lines]
        shares = [int(x.to_integral_value(rounding=ROUND_FLOOR)) for x in raw]
        for i in sorted(
            range(len(raw)), key=lambda i: raw[i] - shares[i], reverse=True
        )[: base - sum(shares)]:
            shares[i] += 1
    elif mode == "merchant" and not currency_conflicts:
        shares = [l.get("allocated_amount") for l in lines]
    return {
        "currency": data.get("currency"),
        "subtotal": subtotal,
        "discount": data.get("discount"),
        "shipping": data.get("shipping"),
        "calculated": net,
        "total": actual,
        "difference": actual - net if actual is not None and net is not None else None,
        "allocation": mode,
        "shares": shares,
        "partial_line_ids": partial_lines,
        "currency_conflict_ids": currency_conflicts,
        "allocation_difference": actual - sum(shares)
        if actual is not None and shares and all(v is not None for v in shares)
        else None,
    }


def payment_totals(tx, order):
    paid = sum(
        p["amount"]
        for p in tx.all("payment")
        if p["order_id"] == order["id"] and p["paid"]
    )
    total = order.get("total")
    return {"paid": paid, "outstanding": None if total is None else total - paid}


def sale(tx, a):
    old = tx.row(a["id"], "aftersale", required_revision(a)) if a.get("id") else {}
    data = {**old, **a["changes"]}
    require(
        data.get("line_id") and data.get("type"), "invalid", "售后需要原商品行及类型"
    )
    require(
        not old or old["line_id"] == data["line_id"], "invalid", "售后记录已关联商品"
    )
    changed_link = not old
    line = tx.row(
        data["line_id"],
        rev=required_revision(data, "line_revision") if changed_link else None,
    )
    require(
        line["kind"] in ("purchase", "order_line"),
        "invalid",
        "售后只关联订单行或实购行",
    )
    if data.get("quantity") and line.get("quantity"):
        require(
            positive(data["quantity"]) <= dec(line["quantity"]),
            "invalid",
            "售后数量超过购入量",
        )
    if line.get("currency"):
        require(
            data.get("currency", line["currency"]) == line["currency"],
            "invalid",
            "退款币种不一致",
        )
        data["currency"] = line["currency"]
    money(data)
    if changed_link:
        tx.edit(line["id"], {})
    data.pop("line_revision", None)
    data.update(
        name=data.get("name", line["name"]),
        order_id=line.get("order_id"),
        product_id=line.get("product_id"),
        status=data.get("status", "requested"),
    )
    data["difference"] = (
        data["expected"] - data.get("received", 0) if "expected" in data else None
    )
    return receipt([result(tx.put("aftersale", data, old.get("id")))])


def compare(tx, a):
    offers = a.get("offers", []) + [tx.row(i, "offer") for i in a.get("offer_ids", [])]
    rows = []
    scales = {
        "kg": ("g", 1000),
        "千克": ("g", 1000),
        "公斤": ("g", 1000),
        "克": ("g", 1),
        "g": ("g", 1),
        "升": ("ml", 1000),
        "L": ("ml", 1000),
        "毫升": ("ml", 1),
        "ml": ("ml", 1),
    }
    for offer in offers:
        o = dict(offer)
        missing = [
            k for k in ("price", "currency", "quantity", "unit") if o.get(k) is None
        ]
        if not missing:
            price = o["price"]

            def total(extra):
                return (
                    price
                    + extra
                    + o.get("shipping", 0)
                    - (
                        o.get("discount", 0)
                        if price + extra >= o.get("threshold", 0)
                        else 0
                    )
                )

            direct = total(0)
            after = total(o.get("extra", 0))
            base, scale = scales.get(o["unit"], (o["unit"], 1))
            o.update(
                base_unit=base,
                total=direct,
                with_extra=after,
                increment=after - direct,
                unit_price=format(
                    (Decimal(direct) / (positive(o["quantity"]) * scale)).quantize(
                        Decimal(".000001")
                    ),
                    "f",
                ),
            )
        rows.append({**o, "missing": missing})
    comparable = (
        len(rows) > 1
        and all(not r["missing"] for r in rows)
        and len({(r["currency"], r["base_unit"]) for r in rows}) == 1
    )
    return {
        "items": rows,
        "comparable": comparable,
        "reason": None if comparable else "需至少两个同币种且单位可换算的完整报价",
    }


def mutate(tx, name, a):
    if name == "record_purchase":
        require(a["lines"], "invalid", "需要至少一行")
        items = []
        for line in a["lines"]:
            tx.effect = uid("effect")
            items.append(purchase(tx, line))
        return receipt(items)
    if name == "correct_purchase":
        return correct(tx, a)
    if name == "update_order":
        return update_order(tx, a)
    if name == "update_aftersale":
        return sale(tx, a)
    if name == "update_shopping":
        if "repeat_product_id" in a:
            p = tx.row(a["repeat_product_id"], "product")
            return receipt(
                [
                    save_need(
                        tx,
                        {
                            **a.get("changes", {}),
                            "product_id": p["id"],
                            "name": p["name"],
                        },
                        True,
                    )
                ]
            )
        old = tx.row(a.get("id"), "need", required_revision(a))
        changes = dict(a.get("changes", {}))
        if "add_quantity" in a:
            require(
                "quantity" not in changes and old.get("quantity"),
                "invalid",
                "追加数量需已有目标且不能同时修正目标",
            )
            changes["quantity"] = qty(
                dec(old["quantity"]) + positive(a["add_quantity"])
            )
        if "quantity" in changes:
            changes["quantity"] = qty(positive(changes["quantity"]))
        if "unit" in changes:
            candidate = {**old, **changes}
            if need_view(tx, candidate).get("unit_review_ids"):
                p = product(tx, candidate) or {}
                sizes = {pack["unit"]: pack["size"] for pack in p.get("packages", [])}
                if p.get("base_unit"):
                    sizes[p["base_unit"]] = "1"
                changes["fulfillment_unit_sizes"] = sizes
                pending = need_view(tx, {**candidate, **changes}).get("unit_review_ids")
                require(
                    not pending,
                    "needs_review",
                    "请先核对历史数量并登记新旧单位的包装装量",
                    unit_review_ids=pending,
                )
        money({**old, **changes})
        return receipt([result(need_view(tx, tx.edit(old["id"], changes)))])
    if name == "update_pickup":
        if "snapshot_id" in a:
            snap = tx.resolve(a["snapshot_id"], "snapshot")["items"]
            pos = a.get("position", 0)
            require(0 < pos <= len(snap), "invalid", "序号不在这份清单中")
            key, rev = snap[pos - 1]["id"], snap[pos - 1]["revision"]
        else:
            key, rev = a.get("id"), required_revision(a)
        return receipt([result(tx.edit(key, a["changes"], rev, "pickup"))])
    if name.startswith("set_product_"):
        data = {
            k: v
            for k, v in a.items()
            if k not in ("request_id", "id", "expected_revision")
        }
        if "packages" in data:
            require(
                len({p["unit"] for p in data["packages"]}) == len(data["packages"]),
                "invalid",
                "包装单位重复",
            )
            for p in data["packages"]:
                p["size"] = qty(positive(p["size"]))
        if a.get("id"):
            row = tx.edit(a["id"], data, required_revision(a), "product")
        else:
            require(data.get("name"), "invalid", "新商品需要名称")
            row = tx.put("product", data)
        return receipt([result(row)])
    if name == "record_payment":
        order = tx.row(a["order_id"], "order", a["expected_revision"])
        require(order.get("currency"), "invalid", "订单需明确币种")
        data = {
            k: a[k]
            for k in ("order_id", "amount", "paid", "date", "evidence")
            if k in a
        }
        data.update(payment_kind=a["kind"], currency=order["currency"])
        if a.get("payment_id"):
            p = tx.row(
                a["payment_id"], "payment", required_revision(a, "payment_revision")
            )
            require(p["order_id"] == order["id"], "invalid", "支付节点不属于此订单")
            row = tx.edit(p["id"], data)
        else:
            row = tx.put("payment", data)
        order = tx.edit(order["id"], {})
        return receipt(
            [result(row)], order_revision=order["revision"], **payment_totals(tx, order)
        )
    if name == "link_records":
        l = tx.row(a["left"], rev=a["left_revision"])
        r = tx.row(a["right"], rev=a["right_revision"])
        require(l["id"] != r["id"], "invalid", "不能关联自身")
        existing = next(
            (
                x
                for x in tx.all("link")
                if {x["left"], x["right"]} == {l["id"], r["id"]}
            ),
            None,
        )
        if a.get("unlink"):
            require(existing, "not_found", "关联不存在")
            row = tx.put("link", None, existing["id"])
        elif existing:
            return receipt([result(existing, "already_exists")])
        else:
            fields = {k: a[k] for k in ("left", "right", "quantity") if k in a}
            if "quantity" in fields:
                amount = positive(fields["quantity"])
                for target in (l, r):
                    if target["kind"] == "order_line" and target.get("quantity"):
                        assigned = sum(
                            (
                                dec(v["quantity"])
                                for v in tx.all("link")
                                if target["id"] in (v["left"], v["right"])
                                and v.get("quantity")
                            ),
                            ZERO,
                        )
                        require(
                            assigned + amount <= dec(target["quantity"]),
                            "invalid",
                            "分配数量超过订单行",
                        )
            row = tx.put("link", fields)
        tx.edit(l["id"], {})
        tx.edit(r["id"], {})
        return receipt([result(row)])
    if name == "set_restock_rule":
        d = {
            k: v
            for k, v in a.items()
            if k not in ("request_id", "id", "expected_revision")
        }
        if d.get("product_id"):
            tx.row(d["product_id"], "product")
        if a.get("id"):
            row = tx.edit(a["id"], d, required_revision(a), "rule")
        else:
            require(
                d.get("product_id")
                and (
                    d.get("condition")
                    or (d.get("interval_days") and d.get("next_date"))
                ),
                "invalid",
                "请给出商品与触发条件或周期",
            )
            row = tx.put("rule", {"status": "active", **d})
        return receipt([result(row)])
    raise Problem("invalid", "未知业务动作")
