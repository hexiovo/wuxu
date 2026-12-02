import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from jsonschema import Draft202012Validator, FormatChecker

from . import VERSION
from .business import mutate
from .contracts import SPEC
from .intake import MAX_BYTES, capture, inspect, parse, resolve_review, stage
from .store import Problem, Store, Tx, digest, dump, now, require
from .views import commit_import, export, preview, query, undo

VALIDATORS = {
    k: Draft202012Validator(spec[1], format_checker=FormatChecker())
    for k, spec in SPEC.items()
}


def compact(r):
    if len(dump(r)) <= 5500 and len(r.get("items", [])) <= 15:
        return r
    rows = r.get("items", [])
    if not rows:
        return r
    questions = [x for x in rows if x.get("outcome") == "needs_review"][:4]
    head = []
    for x in questions + rows:
        if x not in head:
            head.append(x)
            if len(head) >= 5:
                break
    view = [
        {
            k: v
            for k, v in x.items()
            if k
            in (
                "id",
                "name",
                "revision",
                "outcome",
                "kind",
                "effect_id",
                "remaining",
                "question",
                "next",
            )
        }
        for x in head
    ]
    return {
        **r,
        "items": view,
        "item_count": len(rows),
        "truncated": True,
        "next": {"tool": "wuxu_get_detail", "id": r.get("request_id")},
    }


class Engine:
    def __init__(self, root):
        self.store = Store(root)
        self.root = self.store.root
        self.gate = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wuxu-jobs")
        self.last_gc = 0
        with self.store.conn() as db:
            jobs = list(
                db.execute(
                    "SELECT owner,request FROM operations WHERE state='processing' ORDER BY created"
                )
            )
        for owner, req in jobs:
            self.pool.submit(self.work, owner, req)

    def clean(self, db):
        if time.monotonic() - self.last_gc < 300:
            return
        self.last_gc = time.monotonic()
        db.execute("DELETE FROM refs WHERE expires<=?", (now(),))
        keep = {
            json.loads(r[0]).get("file")
            for r in db.execute(
                "SELECT body FROM refs WHERE kind IN ('image','download')"
            )
        }
        for row in db.execute(
            "SELECT job FROM operations WHERE state='processing' AND job IS NOT NULL"
        ):
            keep.update(i["file"] for i in json.loads(row[0]).get("images", []))
        cutoff = time.time() - 7 * 86400
        active = {
            json.loads(r[0]).get("crop")
            for r in db.execute(
                "SELECT body FROM records WHERE kind='review' AND body IS NOT NULL"
            )
            if json.loads(r[0]).get("status") == "open"
        }
        for f in (self.root / "staging").iterdir():
            if (
                f.is_file()
                and f.name not in keep
                and not (f.name in active and f.stat().st_mtime > cutoff)
            ):
                f.unlink(missing_ok=True)

    def capabilities(self, tx, a):
        from importlib.util import find_spec

        recent = sorted((self.root / "backups").glob("*.zip"), reverse=True)
        info = {
            "version": VERSION,
            "contract_version": "1",
            "database": str(self.store.path),
            "ready": True,
            "ocr": "RapidOCR / PP-OCRv4 (CPU)"
            if find_spec("rapidocr_onnxruntime")
            else "unavailable",
            "image_limit_bytes": MAX_BYTES,
            "modules": [
                "shopping",
                "pickup",
                "purchase",
                "order",
                "aftersale",
                "product",
                "restock",
                "import",
                "export",
            ],
            "permissions": ["local_personal_records", "caller_scoped_materials"],
            "last_backup": recent[0].name if recent else None,
        }
        intent = a.get("intent", "")
        if intent:
            terms = {
                "比价": "compare_offers",
                "实购": "record_purchase",
                "纠错": "correct_purchase",
                "取件": "list_pickups",
                "导入": "preview_import",
                "改价": "correct_purchase",
                "核对": "list_reviews",
            }
            key = terms.get(intent, intent.removeprefix("wuxu_"))
            info["tools"] = [
                {
                    "name": "wuxu_" + k,
                    "required": spec[1]["required"],
                    "description": spec[0],
                }
                for k, spec in SPEC.items()
                if key in k or intent in spec[0]
            ]
            examples = {
                "record_purchase": {
                    "request_id": "purchase-example",
                    "lines": [{"name": "电池", "quantity": "1", "unit": "盒"}],
                },
                "compare_offers": {
                    "offers": [
                        {
                            "name": "甲",
                            "price": 1200,
                            "currency": "CNY",
                            "quantity": "2",
                            "unit": "升",
                        },
                        {
                            "name": "乙",
                            "price": 700,
                            "currency": "CNY",
                            "quantity": "1",
                            "unit": "升",
                        },
                    ]
                },
                "correct_purchase": {
                    "request_id": "correct-example",
                    "purchase_line_id": "所选实购行ID",
                    "expected_revision": 1,
                    "changes": {"amount": 1990, "currency": "CNY"},
                },
            }
            info["example"] = examples.get(
                key, {"tool": "wuxu_get_detail", "arguments": {"id": "已选记录ID"}}
            )
        return info

    def read(self, tx, name, a):
        if name == "get_capabilities":
            return self.capabilities(tx, a)
        if name == "get_operation":
            op = tx.db.execute(
                "SELECT * FROM operations WHERE owner=? AND request=?",
                (tx.owner, a["request_id"]),
            ).fetchone()
            if op:
                return self.op_result(op)
            uncertain = tx.db.execute(
                "SELECT 1 FROM uncertain WHERE owner=? AND request=?",
                (tx.owner, a["request_id"]),
            ).fetchone()
            return {
                "status": "needs_reconciliation" if uncertain else "not_found",
                "summary": "恢复点后结果需重新核对"
                if uncertain
                else "没有这个请求的回执",
                "request_id": a["request_id"],
            }
        if name == "stage_image":
            return stage(tx, self.root, a)
        if name == "preview_import":
            return preview(tx, a)
        if name == "export_records":
            return export(tx, self.root, a)
        if name == "get_detail" and a["id"].startswith("preview_"):
            from .views import page

            return page(tx, tx.resolve(a["id"], "preview")["rows"], a, "import_preview")
        r = query(tx, name, a)
        if name == "get_detail" and r.get("record", {}).get("kind") == "review":
            raw = tx.row(a["id"])
            r["record"]["crop_available"] = bool(
                raw.get("crop") and (self.root / "staging" / raw["crop"]).is_file()
            )
        return r

    def write(self, tx, name, a, parts):
        if name == "capture":
            return capture(tx, self.root, a, parts)
        if name == "resolve_review":
            return resolve_review(tx, a)
        if name == "undo_operation":
            return undo(tx, a)
        if name == "commit_import":
            return commit_import(tx, a)
        return mutate(tx, name, a)

    def op_result(self, op):
        r = json.loads(op["result"])
        return compact(
            {**r, "request_id": op["request"], "operation_state": op["state"]}
        )

    def work(self, owner, req):
        try:
            with self.gate, self.store.conn() as db:
                r = db.execute(
                    "SELECT * FROM operations WHERE owner=? AND request=? AND state='processing'",
                    (owner, req),
                ).fetchone()
                if not r:
                    return
                job = json.loads(r["job"])
            parts = (
                inspect(self.root, job["args"], job["images"])
                if job["name"] == "capture"
                else []
            )
            with self.gate, self.store.conn() as db:
                db.execute("BEGIN IMMEDIATE")
                r = db.execute(
                    "SELECT state,hash FROM operations WHERE owner=? AND request=?",
                    (owner, req),
                ).fetchone()
                if not r or r["state"] != "processing" or r["hash"] != job["hash"]:
                    return
                res = self.write(Tx(db, owner, req), job["name"], job["args"], parts)
                db.execute(
                    "UPDATE operations SET state='completed',result=?,job=NULL WHERE owner=? AND request=?",
                    (dump(res), owner, req),
                )
                if job["images"]:
                    db.executemany(
                        "DELETE FROM refs WHERE owner=? AND id=? AND kind='image'",
                        [(owner, ref) for ref in job["args"]["image_refs"]],
                    )
                    db.commit()
                    self.last_gc = 0
                    self.clean(db)
        except Exception as e:
            err = (
                e.result
                if isinstance(e, Problem)
                else {
                    "status": "failed",
                    "summary": "处理失败，请核对源材料、存储空间与 OCR 安装",
                }
            )
            logging.getLogger("wuxu").warning(
                "Background task failed: %s", type(e).__name__
            )
            with self.gate, self.store.conn() as db:
                db.execute(
                    "UPDATE operations SET state='failed',result=?,job=NULL WHERE owner=? AND request=? AND state='processing'",
                    (dump(err), owner, req),
                )

    def call(self, owner, name, a):
        try:
            require(name in SPEC, "not_found", "工具未开放")
            error = next(VALIDATORS[name].iter_errors(a), None)
            require(
                not error,
                "invalid",
                "参数不符合契约"
                + (
                    "（" + ".".join(map(str, error.path)) + "）"
                    if error and error.path
                    else ""
                ),
            )
            return self.invoke(owner, name, a)
        except Problem as e:
            return e.result
        except (sqlite3.Error, OSError) as e:
            logging.getLogger("wuxu").warning(
                "Storage unavailable: %s", type(e).__name__
            )
            return {
                "status": "storage_unavailable",
                "summary": f"无法读写物序目录 {self.root}，请检查磁盘连接、权限和剩余空间",
                "request_id": a.get("request_id", ""),
            }

    def invoke(self, owner, name, a):
        if name == "get_operation":
            # A portable stdio host may release its child service on disconnect.
            # Allow the restarted worker time to commit before closing this session.
            deadline = time.monotonic() + a.get("wait_seconds", 12)
            while time.monotonic() < deadline:
                with self.gate, self.store.conn() as db:
                    row = db.execute(
                        "SELECT state FROM operations WHERE owner=? AND request=?",
                        (owner, a["request_id"]),
                    ).fetchone()
                if not row or row["state"] != "processing":
                    break
                time.sleep(0.2)
        if name == "inspect_input":
            with self.gate, self.store.conn() as db:
                tx = Tx(db, owner)
                images = [tx.resolve(i, "image") for i in a.get("image_refs", [])]
            parts = inspect(self.root, a, images)
            return {
                "status": "inspected",
                "summary": f"已读取 {len(parts)} 份材料",
                "items": parse(parts, a),
                "materials": [
                    {"index": p["index"], "lines": p["lines"]} for p in parts
                ],
            }
        with self.gate, self.store.conn() as db:
            db.execute("BEGIN IMMEDIATE")
            self.clean(db)
            req = a.get("request_id", "")
            tx = Tx(db, owner, req)
            if not SPEC[name][2]:
                r = self.read(tx, name, a)
                return {
                    "status": "ok",
                    "summary": f"查询到 {r['total']} 项"
                    if "items" in r and isinstance(r.get("total"), int)
                    else "已完成",
                    **r,
                }
            old = db.execute(
                "SELECT * FROM operations WHERE owner=? AND request=?", (owner, req)
            ).fetchone()
            if old and old["hash"] == digest([name, a]):
                return self.op_result(old)
            uncertain = db.execute(
                "SELECT 1 FROM uncertain WHERE owner=? AND request=?", (owner, req)
            ).fetchone()
            require(
                not uncertain or old,
                "needs_reconciliation",
                "备份恢复后无法证明该请求结果，请核对后发起新操作",
            )
            event = a.get("source_event")
            if not old and event:
                prev = db.execute(
                    "SELECT o.* FROM sources s JOIN operations o ON o.owner=s.owner AND o.request=s.request WHERE s.owner=? AND s.event=?",
                    (owner, event),
                ).fetchone()
                if prev:
                    return self.op_result(prev)
            images = []
            normalized = dict(a)
            if a.get("image_refs"):
                keys = db.execute(
                    "SELECT refs,hashes FROM image_keys WHERE owner=? AND request=?",
                    (owner, req),
                ).fetchone()
                if keys and json.loads(keys["refs"]) == a["image_refs"]:
                    hashes = json.loads(keys["hashes"])
                else:
                    images = [tx.resolve(ref, "image") for ref in a["image_refs"]]
                    hashes = [i["sha256"] for i in images]
                normalized["image_refs"] = hashes
            fingerprint = digest([name, normalized])
            if old:
                require(
                    old["hash"] == fingerprint,
                    "request_conflict",
                    "此请求号已被另一组业务参数使用",
                )
                return self.op_result(old)
            if event:
                db.execute("INSERT INTO sources VALUES(?,?,?)", (owner, event, req))
            async_job = bool(images) or name == "commit_import"
            if async_job:
                res = {
                    "status": "processing",
                    "summary": "已接收，正在处理",
                    "retry_after_seconds": 2,
                }
                job = dump(
                    {"name": name, "args": a, "images": images, "hash": fingerprint}
                )
            else:
                parts = inspect(self.root, a, []) if name == "capture" else []
                res = self.write(tx, name, a, parts)
                job = None
            if a.get("image_refs"):
                db.execute(
                    "INSERT INTO image_keys VALUES(?,?,?,?)",
                    (owner, req, dump(a["image_refs"]), dump(hashes)),
                )
            state = "processing" if async_job else "completed"
            db.execute(
                "INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
                (owner, req, fingerprint, state, dump(res), job, now()),
            )
            if async_job:
                db.commit()
                self.pool.submit(self.work, owner, req)
            return compact({**res, "request_id": req, "operation_state": state})
