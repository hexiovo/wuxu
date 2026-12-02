"""SQLite transactions, revisioned records, audit trail and consistent local backups."""

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, kind TEXT NOT NULL, rev INTEGER NOT NULL, body TEXT, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_kind ON records(kind);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, id TEXT, owner TEXT, request TEXT, effect TEXT, prior TEXT, after TEXT, rev INTEGER, at TEXT);
CREATE INDEX IF NOT EXISTS by_record ON events(id,seq);
CREATE INDEX IF NOT EXISTS by_request ON events(owner,request);
CREATE TABLE IF NOT EXISTS operations(owner TEXT, request TEXT, hash TEXT, state TEXT, result TEXT, job TEXT, created TEXT, PRIMARY KEY(owner,request));
CREATE TABLE IF NOT EXISTS sources(owner TEXT, event TEXT, request TEXT, PRIMARY KEY(owner,event));
CREATE TABLE IF NOT EXISTS image_keys(owner TEXT, request TEXT, refs TEXT, hashes TEXT, PRIMARY KEY(owner,request));
CREATE TABLE IF NOT EXISTS refs(id TEXT PRIMARY KEY, owner TEXT, kind TEXT, body TEXT, expires TEXT);
CREATE TABLE IF NOT EXISTS uncertain(owner TEXT, request TEXT, PRIMARY KEY(owner,request));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def expiry(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(
        timespec="milliseconds"
    )


def uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex}"


def dump(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


class Problem(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.result = dict(status=code, summary=message, **extra)


def require(ok, code, msg, **extra):
    if not ok:
        raise Problem(code, msg, **extra)


def revision_base(db):
    row = db.execute("SELECT value FROM meta WHERE key='revision_base'").fetchone()
    return int(row[0]) if row else 0


def shift_revisions(value, offset):
    """Store embedded version references relative to the database's restore epoch."""
    if not offset:
        return value
    if isinstance(value, dict):
        return {
            k: v + offset
            if isinstance(v, int) and (k == "revision" or k.endswith("_revision"))
            else shift_revisions(v, offset)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [shift_revisions(v, offset) for v in value]
    return value


def evidence_files(db, history=True):
    sql = "SELECT body FROM records WHERE kind='source' AND body IS NOT NULL"
    if history:
        for column in ("prior", "after"):
            sql += f" UNION SELECT e.{column} FROM events e JOIN records r ON r.id=e.id WHERE r.kind='source' AND e.{column} IS NOT NULL"
    files = {
        path
        for (raw,) in db.execute(sql)
        if (path := json.loads(raw).get("attachment"))
    }
    require(
        all(
            re.fullmatch(r"attachments/[0-9a-f]{64}\.(png|webp|jpg)", f) for f in files
        ),
        "invalid",
        "凭证路径无效",
    )
    return files


class Tx:
    def __init__(self, db, owner, request=""):
        self.db, self.owner, self.request = db, owner, request
        self.effect = uid("effect")
        self.original_revisions = {}
        self.base = revision_base(db)

    def row(self, key, kind=None, rev=None):
        r = self.db.execute(
            "SELECT * FROM records WHERE id=? AND body IS NOT NULL", (key,)
        ).fetchone()
        require(r and (not kind or r["kind"] == kind), "not_found", "找不到这条记录")
        item = self.unpack(r)
        if r["kind"] in ("source", "review"):
            require(
                item.get("owner") == self.owner, "forbidden", "来源材料属于另一调用方"
            )
        require(
            rev is None
            or item["revision"] == rev
            or self.original_revisions.get(key) == rev,
            "version_conflict",
            "记录已变，请先查看当前版本",
            current=item,
            next={"tool": "wuxu_get_detail", "id": key},
        )
        return item

    def unpack(self, row):
        return {
            **shift_revisions(json.loads(row["body"]), self.base),
            "id": row["id"],
            "kind": row["kind"],
            "revision": self.base + row["rev"],
            "created": row["created"],
        }

    def all(self, kind=None):
        sql = "SELECT * FROM records WHERE body IS NOT NULL"
        rows = self.db.execute(
            sql + (" AND kind=?" if kind else "") + " ORDER BY rowid",
            (kind,) if kind else (),
        )
        return [
            v
            for r in rows
            if (v := self.unpack(r))["kind"] not in ("source", "review")
            or v.get("owner") == self.owner
        ]

    def put(self, kind, body, key=None):
        key = key or uid(kind)
        old = self.db.execute("SELECT * FROM records WHERE id=?", (key,)).fetchone()
        self.original_revisions.setdefault(key, self.base + old["rev"] if old else 0)
        rev = old["rev"] + 1 if old else 1
        created = old["created"] if old else now()
        data = (
            {
                k: v
                for k, v in body.items()
                if k not in ("id", "kind", "revision", "created")
            }
            if body is not None
            else None
        )
        raw = dump(shift_revisions(data, -self.base)) if data is not None else None
        self.db.execute(
            "INSERT INTO records VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "kind=excluded.kind, rev=excluded.rev, body=excluded.body",
            (key, kind, rev, raw, created),
        )
        self.db.execute(
            "INSERT INTO events(id,owner,request,effect,prior,after,rev,at) VALUES(?,?,?,?,?,?,?,?)",
            (
                key,
                self.owner,
                self.request,
                self.effect,
                old["body"] if old else None,
                raw,
                rev,
                now(),
            ),
        )
        return dict(
            data or {}, id=key, kind=kind, revision=self.base + rev, created=created
        )

    def edit(self, key, changes, rev=None, kind=None):
        row = self.row(key, kind, rev)
        return self.put(row["kind"], {**row, **changes}, key)

    def ref(self, kind, body, hours=24):
        key = uid(kind)
        self.db.execute(
            "INSERT INTO refs VALUES(?,?,?,?,?)",
            (key, self.owner, kind, dump(body), expiry(hours)),
        )
        return key

    def resolve(self, key, kind):
        row = self.db.execute(
            "SELECT * FROM refs WHERE id=? AND owner=? AND kind=? AND expires>?",
            (key, self.owner, kind, now()),
        ).fetchone()
        require(
            row, "stale_reference", "引用已过期或不属于当前调用方，请刷新或重新提供材料"
        )
        return json.loads(row["body"])


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / "wuxu.sqlite3"
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("attachments", "staging", "logs", "backups"):
            (self.root / name).mkdir(exist_ok=True)
        with self.conn(create=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO meta VALUES('schema','1')")
            require(
                db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0]
                == "1",
                "storage_unavailable",
                "数据库版本与程序不兼容",
            )

    @contextlib.contextmanager
    def conn(self, create=False):
        db = sqlite3.connect(
            self.path.as_uri() + ("?mode=rwc" if create else "?mode=rw"),
            uri=True,
            timeout=20,
        )
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def backup(self):
        name = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6] + ".zip"
        target = self.root / "backups" / name
        with tempfile.TemporaryDirectory(dir=self.root / "backups") as tmp:
            snap = Path(tmp) / self.path.name
            with self.conn() as src, contextlib.closing(sqlite3.connect(snap)) as dst:
                src.backup(dst)
            with contextlib.closing(sqlite3.connect(snap)) as db:
                files = evidence_files(db)
            paths = {self.path.name: snap, **{f: self.root / f for f in files}}
            manifest = {"format": 2, "at": now(), "files": {}}
            out = Path(tmp) / "backup.zip"
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for key, path in paths.items():
                    with path.open("rb") as stream:
                        manifest["files"][key] = hashlib.file_digest(
                            stream, "sha256"
                        ).hexdigest()
                    z.write(path, key)
                z.writestr("manifest.json", dump(manifest))
            os.replace(out, target)
        return {"name": name, **manifest}

    def archive(self, name):
        require(
            name == Path(name).name and name.endswith(".zip"),
            "invalid",
            "请选择物序备份",
        )
        return self.root / "backups" / name

    def restore(self, name, expected=None):
        path = self.archive(name)
        with zipfile.ZipFile(path) as z:
            manifest = json.loads(z.read("manifest.json"))
            require(
                manifest["format"] in (1, 2) and self.path.name in manifest["files"],
                "invalid",
                "备份格式错误",
            )
            for key, h in manifest["files"].items():
                allowed = key == self.path.name or re.fullmatch(
                    r"attachments/[0-9a-f]{64}\.(png|webp|jpg)", key
                )
                require(
                    allowed and hashlib.sha256(z.read(key)).hexdigest() == h,
                    "invalid",
                    "备份文件完整性校验失败",
                )
            token = digest(manifest)
            if expected is None:
                return {"manifest": manifest, "fingerprint": token}
            require(expected == token, "version_conflict", "备份内容已变")
            saved = self.backup()
            with self.conn() as current:
                current_max = (
                    revision_base(current)
                    + current.execute(
                        "SELECT COALESCE(MAX(rev),0) FROM records"
                    ).fetchone()[0]
                )
                prior = list(
                    current.execute(
                        "SELECT owner,request FROM operations UNION SELECT owner,request FROM uncertain"
                    )
                )
            with tempfile.TemporaryDirectory(dir=self.root / "backups") as tmp:
                snap = Path(tmp) / "restore.sqlite3"
                snap.write_bytes(z.read(self.path.name))
                with contextlib.closing(sqlite3.connect(snap)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    require(
                        db.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                        "invalid",
                        "数据库完整性校验失败",
                    )
                    require(
                        db.execute(
                            "SELECT value FROM meta WHERE key='schema'"
                        ).fetchone()
                        == ("1",),
                        "invalid",
                        "备份数据库版本不兼容",
                    )
                    docs = evidence_files(db, history=manifest["format"] == 2)
                    require(
                        docs == set(manifest["files"]) - {self.path.name},
                        "invalid",
                        "凭证清单与数据库不一致",
                    )
                    if manifest["format"] == 1:
                        for key in evidence_files(db) - docs:
                            f = self.root / key
                            require(
                                f.is_file()
                                and hashlib.sha256(f.read_bytes()).hexdigest()
                                == f.stem,
                                "invalid",
                                "旧备份缺少撤销历史中的长期凭证，请从原设备找回："
                                + key,
                            )
                    imported_max = (
                        revision_base(db)
                        + db.execute(
                            "SELECT COALESCE(MAX(rev),0) FROM records"
                        ).fetchone()[0]
                    )
                    base = max(time.time_ns() // 1000, current_max, imported_max)
                    db.execute(
                        "INSERT OR REPLACE INTO meta VALUES('revision_base',?)",
                        (str(base),),
                    )
                    for key, raw in db.execute(
                        "SELECT id,body FROM records WHERE kind='review' AND body IS NOT NULL"
                    ):
                        crop = json.loads(raw).get("crop")
                        require(
                            not crop
                            or (
                                re.fullmatch(r"review_[0-9a-f]{32}", key)
                                and crop == key + ".png"
                            ),
                            "invalid",
                            "核对裁图引用无效",
                        )
                    db.execute("DELETE FROM refs")
                    db.executemany("INSERT OR IGNORE INTO uncertain VALUES(?,?)", prior)
                    db.execute(
                        "UPDATE operations SET state='failed',job=NULL,result=? WHERE state='processing'",
                        (
                            dump(
                                {
                                    "status": "failed",
                                    "summary": "备份中任务未提交，请重新提供原始材料",
                                }
                            ),
                        ),
                    )
                    db.commit()
                    for key in manifest["files"]:
                        if key != self.path.name:
                            f = self.root / key
                            payload = z.read(key)
                            # Evidence names are content hashes. Verify before reusing shared files.
                            require(
                                f.stem == hashlib.sha256(payload).hexdigest(),
                                "invalid",
                                "凭证名称和内容不符",
                            )
                            if not f.exists() or f.read_bytes() != payload:
                                temp = Path(tmp) / f.name
                                temp.write_bytes(payload)
                                os.replace(temp, f)
                    with self.conn() as dest:
                        db.backup(dest)
        return {"restored": name, "before_backup": saved["name"]}
