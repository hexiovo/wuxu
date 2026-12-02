import csv
import io
import json
from collections import Counter
from datetime import date

from .business import (
    compare,
    dec,
    need_view,
    payment_totals,
    product,
    public,
    purchase,
    qty,
    receipt,
    reconcile,
    result,
    save_need,
)
from .contracts import FILTER, LINE, NEED, obj
from .store import Problem, digest, dump, now, require, shift_revisions, uid
from jsonschema import Draft202012Validator, FormatChecker

REL = (
    "source_id",
    "product_id",
    "need_id",
    "order_id",
    "line_id",
    "order_line_id",
    "rule_id",
    "left",
    "right",
    "resolved_id",
    "evidence",
)
HEADERS = {
    "name": "商品名",
    "quantity": "数量",
    "unit": "单位",
    "amount": "行金额（最小货币单位）",
    "currency": "币种",
    "project": "项目",
    "store": "门店",
    "category": "品类",
    "date": "日期",
    "external_line": "来源行号",
    "recipient": "收件人",
    "purpose": "用途",
    "requirements": "购买要求",
}


def page(tx, items, a, scope, metadata=None):
    signature = digest(
        [scope, {k: v for k, v in a.items() if k not in ("cursor", "limit")}]
    )
    total = len(items)
    if a.get("cursor"):
        ref = tx.resolve(a["cursor"], "page")
        require(
            ref["signature"] == signature, "stale_reference", "分页条件已变，请重新查询"
        )
        items = ref["items"]
        total = ref["total"]
        metadata = ref.get("metadata")
    metadata = metadata or {}
    limit = min(len(items), a.get("limit", 20))
    while limit > 1 and len(dump(items[:limit])) > 4500:
        limit -= 1
    cursor = (
        tx.ref(
            "page",
            {
                "signature": signature,
                "items": items[limit:],
                "total": total,
                "metadata": metadata,
            },
        )
        if len(items) > limit
        else None
    )
    return {
        "items": items[:limit],
        "truncated": bool(cursor),
        "cursor": cursor,
        "total": total,
        "as_of": now(),
        "scope": scope,
        **metadata,
    }


def matches(r, a):
    for k in (
        "project",
        "store",
        "purpose",
        "recipient",
        "category",
        "priority",
        "status",
        "station",
        "platform",
        "carrier",
        "pickup_type",
        "kind",
        "product_id",
        "order_id",
        "source_id",
        "missing_field",
    ):
        value = r["id"] if k == "order_id" and r["kind"] == "order" else r.get(k)
        if k in a and value != a[k]:
            return False
    if a.get("locations") and not {
        r.get("station"),
        r.get("store"),
        r.get("pickup_address"),
    }.intersection(a["locations"]):
        return False
    dt = r.get("date") or r["created"][:10]
    dates = [d["date"] for d in r.get("deadlines", [])]
    if r.get("due"):
        dates.append(r["due"])
    return (
        (not a.get("from_date") or dt >= a["from_date"])
        and (not a.get("to_date") or dt <= a["to_date"])
        and (
            not (a.get("due_from") or a.get("due_to"))
            or any(a.get("due_from", "") <= d <= a.get("due_to", "9999") for d in dates)
        )
    )


def joined(tx, r):
    parents = []
    if r.get("order_id"):
        parents.append(tx.row(r["order_id"], "order"))
    if r.get("line_id"):
        parents.append(tx.row(r["line_id"]))
    if r.get("need_id"):
        parents.append(tx.row(r["need_id"], "need"))
    row = {
        k: p[k]
        for p in parents
        for k in (
            "store",
            "platform",
            "project",
            "category",
            "purpose",
            "recipient",
            "priority",
            "product_id",
        )
        if k in p
    }
    return {**row, **r}


def latest_effects(tx, request, effect=None):
    rows = list(
        tx.db.execute(
            "SELECT * FROM events WHERE request=? AND owner=? ORDER BY seq",
            (request, tx.owner),
        )
    )
    if effect:
        rows = [r for r in rows if r["effect"] == effect]
    return rows


def reversible(tx, events):
    latest = {r["id"]: r["rev"] for r in events}
    original = {}
    for event in events:
        original.setdefault(event["id"], event["prior"])
    removed = {key for key, prior in original.items() if prior is None}
    if removed:
        for row in tx.db.execute("SELECT id,body FROM records WHERE body IS NOT NULL"):
            raw = original.get(row["id"], row["body"])
            if raw and any(
                value in removed
                for key, value in json.loads(raw).items()
                if key in REL and isinstance(value, str)
            ):
                return False
    return bool(latest) and all(
        tx.db.execute("SELECT rev FROM records WHERE id=?", (k,)).fetchone()[0] == v
        for k, v in latest.items()
    )


def undo(tx, a):
    req = a["operation_id"]
    events = latest_effects(tx, req, a.get("effect_id"))
    require(events, "not_found", "找不到可撤销的效果")
    require(
        reversible(tx, events),
        "version_conflict",
        "后续已修改相关记录，请查看经过并定向更正",
    )
    changed = {}
    for r in reversed(events):
        kind = tx.db.execute(
            "SELECT kind FROM records WHERE id=?", (r["id"],)
        ).fetchone()[0]
        prior = json.loads(r["prior"]) if r["prior"] is not None else None
        row = tx.put(kind, shift_revisions(prior, tx.base), r["id"])
        changed[row["id"]] = result(
            need_view(tx, row) if kind == "need" and prior else row,
            removed=prior is None,
        )
    for key, v in list(changed.items()):
        if v["kind"] == "need" and not v["removed"]:
            changed[key].update(need_view(tx, tx.row(key)))
    return receipt(list(changed.values()))


def timeline(tx, a):
    key = a["id"]
    entity = tx.db.execute("SELECT kind FROM records WHERE id=?", (key,)).fetchone()
    require(entity, "not_found", "记录不存在")
    if entity[0] == "source":
        tx.row(key, "source")
    history = list(tx.db.execute("SELECT * FROM events ORDER BY seq DESC"))
    ids = {key}
    # Include archived lines so undo never erases their provenance.
    for e in history:
        for raw in (e["after"], e["prior"]):
            d = json.loads(raw) if raw else {}
            if any(d.get(k) == key for k in REL):
                ids.add(e["id"])
    res = []
    for e in history:
        if e["id"] not in ids:
            continue
        before = json.loads(e["prior"]) if e["prior"] else None
        after = json.loads(e["after"]) if e["after"] else None
        own = e["owner"] == tx.owner
        if (after or before or {}).get("owner") and not own:
            continue
        res.append(
            {
                "id": e["id"],
                "revision": tx.base + e["rev"],
                "at": e["at"],
                "before": public(shift_revisions(before, tx.base)) if before else None,
                "after": public(shift_revisions(after, tx.base)) if after else None,
                "operation_id": e["request"] if own else None,
                "effect_id": e["effect"] if own else None,
                "reversible": own
                and reversible(tx, latest_effects(tx, e["request"], e["effect"])),
            }
        )
    return page(tx, res, a, "timeline")


def summary(tx, a):
    groups = {}
    counts = Counter()
    for record in tx.all():
        kind = record["kind"]
        if kind not in ("purchase", "order", "payment", "aftersale", "need"):
            continue
        r = joined(tx, record)
        if not matches(r, a):
            continue
        counts[kind] += 1
        if kind == "need":
            continue
        g = groups.setdefault(
            r.get("currency") or "unknown",
            dict(
                turnover=0,
                paid=0,
                outstanding=0,
                refunded=0,
                refund_pending=0,
                unknown_count=0,
                unpriced_line_count=0,
                count=0,
            ),
        )
        g["count"] += 1
        if kind == "purchase" and r.get("amount") is None:
            g["unpriced_line_count"] += 1
        if kind == "order" and r.get("status") != "cancelled":
            if r.get("total") is None:
                g["unknown_count"] += 1
            else:
                g["turnover"] += r["total"]
                g["outstanding"] += payment_totals(tx, r)["outstanding"]
        if kind == "purchase" and not r.get("order_id"):
            if r.get("amount") is None:
                g["unknown_count"] += 1
            else:
                g["turnover"] += r["amount"]
                g["paid"] += r["amount"]
        if kind == "payment" and r["paid"]:
            g["paid"] += r["amount"]
        if kind == "aftersale":
            g["refunded"] += r.get("received", 0)
            g["refund_pending"] += max(0, r.get("difference") or 0)
    return {
        "currencies": groups,
        "record_counts": dict(counts),
        "scope": a,
        "as_of": now(),
        "detail_filter": a,
        "basis": "订单成交加无订单实购；收付按已付节点、无订单实购及确认到账退款分别累计",
    }


def visible(tx, r):
    r = dict(r)
    if r["kind"] == "need":
        r = need_view(tx, r)
    if r["kind"] == "order":
        r.update(payment_totals(tx, r))
    if r["kind"] == "order_line" and r.get("quantity") is not None:
        r["remaining_delivery"] = qty(
            max(0, dec(r["quantity"]) - dec(r.get("arrived", 0)))
        )
    if r["kind"] == "review":
        r["next"] = {
            "tool": "wuxu_resolve_review",
            "id": r["id"],
            "expected_revision": r["revision"],
            "missing": r["missing_field"],
        }
    return public(r)


def brief_page(tx, items, a, filters, metadata=None):
    shown = page(tx, items, a, "brief", metadata)
    require("change_cursor" in shown, "stale_reference", "该分页已失效，请重新查询清单")
    shown["snapshot_id"] = tx.ref(
        "snapshot",
        {"items": shown["items"], "scope": filters, "at": shown["as_of"]},
        24 * 30,
    )
    if shown["mode"] == "delta":
        shown["scope"] = "brief_delta"
    return shown


def brief(tx, a):
    scope = {k: v for k, v in a.items() if k in FILTER}
    if a.get("snapshot_id"):
        snap = tx.resolve(a["snapshot_id"], "snapshot")
        shown = page(tx, snap["items"], a, "brief_snapshot")
        ref = (
            a["snapshot_id"]
            if shown["items"] == snap["items"]
            else tx.ref("snapshot", {**snap, "items": shown["items"]}, 24 * 30)
        )
        return {
            **shown,
            "snapshot_id": ref,
            "generated": snap["at"],
            "as_of": snap["at"],
        }
    if a.get("cursor"):
        return brief_page(tx, [], a, scope)
    rows = []
    for r in tx.all():
        if r["kind"] not in (
            "need",
            "pickup",
            "order_line",
            "aftersale",
            "restock",
            "rule",
        ) and not ((a.get("due_from") or a.get("due_to")) and r.get("deadlines")):
            continue
        v = visible(tx, joined(tx, r))
        if not matches(v, scope):
            continue
        if v["kind"] == "need" and (
            v["status"] != "planned" or v["fulfilled_status"] == "done"
        ):
            continue
        if v["kind"] == "pickup" and v["status"] != "waiting":
            continue
        if v["kind"] == "order_line" and (
            v.get("status") in ("cancelled", "inspected")
            or v.get("remaining_delivery") == "0"
        ):
            continue
        if (
            v["kind"] == "aftersale"
            and v["status"] == "closed"
            and not v.get("difference")
        ):
            continue
        if v["kind"] == "rule" and not (
            v["status"] == "active"
            and v.get("next_date", "9999") <= date.today().isoformat()
        ):
            continue
        rows.append(v)
    rows.sort(
        key=lambda r: (
            r.get("station") or r.get("store") or "",
            r.get("due") or "9999",
            r["created"],
        )
    )
    snap = {"items": rows, "scope": scope, "at": now()}
    ref = tx.ref("changes", snap, 24 * 30)
    extra = {"change_cursor": ref, "current_count": len(rows), "as_of": snap["at"]}
    if a.get("change_cursor"):
        try:
            old = tx.resolve(a["change_cursor"], "changes")
        except Problem:
            old = None
        if old and old["scope"] == scope:
            prev = {r["id"]: r for r in old["items"]}
            curr = {r["id"]: r for r in rows}
            delta = [
                {"change": "added" if k not in prev else "changed", **v}
                for k, v in curr.items()
                if v != prev.get(k)
            ]
            for k, v in prev.items():
                if k not in curr:
                    try:
                        v = visible(tx, tx.row(k))
                    except Problem:
                        pass
                    delta.append({"change": "removed", **v})
            changes = Counter(v["change"] for v in delta)
            if scope.get("station") or scope.get("kind") == "pickup":
                picked = sum(
                    v["change"] == "removed" and v.get("status") == "picked"
                    for v in delta
                )
                message = f"新到 {changes['added']} 件，已取 {picked} 件，现有 {len(rows)} 件。"
            else:
                message = f"新增 {changes['added']} 项，变化 {changes['changed']} 项，移出 {changes['removed']} 项，现有 {len(rows)} 项。"
            return brief_page(
                tx,
                delta,
                a,
                scope,
                {
                    **extra,
                    "changes": dict(changes),
                    "summary": message,
                    "mode": "delta",
                },
            )
        extra["refresh_required"] = True
    return brief_page(tx, rows, a, scope, {**extra, "mode": "full"})


def query(tx, name, a):
    if name == "get_timeline":
        return timeline(tx, a)
    if name == "get_brief":
        return brief(tx, a)
    if name == "get_purchase_summary":
        return summary(tx, a)
    if name == "reconcile_order":
        return reconcile(tx, a)
    if name == "compare_offers":
        return compare(tx, a)
    if name == "get_detail":
        try:
            r = tx.row(a["id"])
        except Problem as e:
            if e.result["status"] != "not_found":
                raise
            op = tx.db.execute(
                "SELECT result FROM operations WHERE owner=? AND request=?",
                (tx.owner, a["id"]),
            ).fetchone()
            if not op:
                raise
            return page(tx, json.loads(op["result"]).get("items", []), a, "receipt")
        key = r["id"]
        all_rows = tx.all()
        ids = {r.get(k) for k in REL}
        for link in all_rows:
            if link["kind"] == "link" and key in (link["left"], link["right"]):
                ids.update((link["left"], link["right"]))
        refs = [
            visible(tx, x)
            for x in all_rows
            if x["id"] != key and (x["id"] in ids or any(x.get(k) == key for k in REL))
        ]
        meta = visible(tx, r)
        if r["kind"] == "source":
            meta.update(has_attachment=bool(r.get("attachment")), text=r.get("raw"))
        return {**page(tx, refs, a, "detail"), "record": meta}
    if name == "get_product_history":
        p = tx.row(a["product_id"], "product")
        rows = [public(r) for r in tx.all("purchase") if r.get("product_id") == p["id"]]
        return {**page(tx, list(reversed(rows)), a, name), "product": public(p)}
    kind = {
        "list_pickups": "pickup",
        "list_shopping": "need",
        "list_reviews": "review",
    }.get(name)
    f = dict(a)
    if name == "list_pickups":
        f.setdefault("status", "waiting")
    if name == "list_reviews":
        f.setdefault("status", "open")
    rows = []
    for raw in tx.all(kind):
        r = visible(tx, raw)
        if not matches(r, f):
            continue
        if a.get("fulfilled_status") and a["fulfilled_status"] != r.get(
            "fulfilled_status"
        ):
            continue
        if a.get("code") and r.get("code") != a["code"]:
            continue
        if a.get("suffix") and not r.get("code", "").endswith(a["suffix"]):
            continue
        if name == "search":
            hit = [
                k
                for k, v in r.items()
                if k not in ("id", "revision", "created")
                and a["query"].casefold() in str(v).casefold()
            ]
            if not hit:
                continue
            r.update(match_fields=hit, source_date=r.get("date", r["created"][:10]))
        rows.append(r)
    rows.sort(
        key=lambda r: (
            r.get("station", ""),
            r.get("due") or "9999",
            r["created"],
        )
    )
    res = page(tx, rows, a, name)
    if name == "list_pickups":
        res["snapshot_id"] = tx.ref(
            "snapshot", {"items": res["items"], "scope": f, "at": now()}, 24 * 30
        )
    return res


def signature(d, kind):
    if kind == "shopping":
        return digest(
            {k: str(d.get(k, "planned" if k == "status" else "")) for k in NEED}
        )
    return digest(
        {
            k: str(d.get(k, ""))
            for k in (
                "name",
                "quantity",
                "unit",
                "date",
                "amount",
                "currency",
                "project",
                "store",
                "external_line",
            )
        }
    )


def preview(tx, a):
    kind = a.get("kind", "shopping")
    entity = "need" if kind == "shopping" else "purchase"
    mapping = {v: k for k, v in HEADERS.items()}
    mapping.update(a.get("mapping", {}))
    allowed = NEED if kind == "shopping" else LINE
    validator = Draft202012Validator(
        obj(allowed, ["name"]), format_checker=FormatChecker()
    )
    reader = csv.DictReader(io.StringIO(a["csv"].lstrip("\ufeff")))
    require(
        reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames),
        "invalid",
        "CSV 缺少列名或存在重复列名",
    )
    cols = [mapping.get(k, k) for k in reader.fieldnames]
    require(
        "name" in cols and len(cols) == len(set(cols)),
        "invalid",
        "需映射唯一的商品名列",
    )
    known = tx.all(entity)
    hashes = {signature(r, kind) for r in known}
    external = {
        r["external_line"]: signature(r, kind) for r in known if r.get("external_line")
    }
    rows = []
    counts = Counter()
    for n, line in enumerate(reader, 2):
        require(n <= 2001, "too_large", "一次最多导入 2000 行")
        state = "new"
        msg = ""
        d = {
            mapping.get(k, k): v.strip()
            for k, v in line.items()
            if isinstance(k, str)
            and isinstance(v, str)
            and v.strip()
            and mapping.get(k, k) in allowed
        }
        try:
            if None in line:
                raise ValueError("列数超过表头")
            if "amount" in d:
                d["amount"] = int(d["amount"])
            if "quantity" in d:
                d["quantity"] = qty(dec(d["quantity"]))
            error = next(validator.iter_errors(d), None)
            if (
                error
                or ("amount" in d and not d.get("currency"))
                or ("quantity" in d and dec(d["quantity"]) <= 0)
            ):
                raise ValueError("请核对商品名、数量、币种或金额")
            if kind == "shopping" and not d.get("product_id"):
                matched = product(tx, d)
                if matched:
                    d["product_id"] = matched["id"]
            sig = signature(d, kind)
            if sig in hashes:
                state = "duplicate"
            elif d.get("external_line") in external:
                state = "conflict"
            hashes.add(sig)
            if d.get("external_line"):
                external[d["external_line"]] = sig
        except (ValueError, Problem) as e:
            state = "needs_review"
            msg = str(e)
        counts[state] += 1
        rows.append({"row": n, "classification": state, "reason": msg, "data": d})
    version = digest([(r["id"], r["revision"]) for r in known])
    ref = tx.ref("preview", {"rows": rows, "kind": kind, "version": version}, 2)
    return {
        "preview_id": ref,
        "counts": dict(counts),
        "items": rows[:20],
        "row_count": len(rows),
        "truncated": len(rows) > 20,
        "all_rows_ref": ref,
    }


def commit_import(tx, a):
    p = tx.resolve(a["preview_id"], "preview")
    entity = "need" if p["kind"] == "shopping" else "purchase"
    version = digest([(r["id"], r["revision"]) for r in tx.all(entity)])
    require(version == p["version"], "stale_preview", "相关记录已变，请重新预览")
    selected = set(a["rows"])
    by = {r["row"]: r for r in p["rows"]}
    require(
        selected
        and all(i in by and by[i]["classification"] == "new" for i in selected),
        "invalid",
        "只能提交预览中标为新增的行",
    )
    items = []
    for i in sorted(selected):
        tx.effect = uid("effect")
        d = by[i]["data"]
        item = save_need(tx, d, True) if entity == "need" else purchase(tx, d)
        items.append({**item, "row": i})
    return receipt(items)


def export(tx, root, a):
    rows = [
        r
        for r in tx.all()
        if r["kind"] not in ("source", "link") and matches(joined(tx, r), a)
    ]
    fields = a.get("fields") or [
        "id",
        "kind",
        "name",
        "quantity",
        "unit",
        "amount",
        "currency",
        "date",
        "store",
        "platform",
        "number",
        "station",
        "pickup_type",
        "pickup_method",
        "pickup_address",
        "code",
        "carrier",
        "tracking",
        "project",
        "source_id",
        "attachment",
    ]
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(
        [("'" + k) if k.startswith(("=", "+", "-", "@")) else k for k in fields]
    )
    source_rows = {x["id"]: x for x in tx.all("source")}
    links = tx.all("link")
    for r in rows:
        row = visible(tx, r)
        ids = {r.get("source_id"), r.get("evidence")}
        for link in links:
            if r["id"] in (link["left"], link["right"]):
                ids.update((link["left"], link["right"]))
        sources = [source_rows[k] for k in sorted(ids.intersection(source_rows))]
        row["attachment"] = " | ".join(x.get("attachment", "") for x in sources)
        vals = [str(row.get(k, "")) if row.get(k) is not None else "" for k in fields]
        writer.writerow(
            [
                "'" + v if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v
                for v in vals
            ]
        )
    file = uid("export") + ".csv"
    (root / "staging" / file).write_bytes(out.getvalue().encode("utf-8-sig"))
    return {
        "download_ref": tx.ref("download", {"file": file}),
        "row_count": len(rows),
        "as_of": now(),
        "format": "csv",
        "fields": fields,
    }
