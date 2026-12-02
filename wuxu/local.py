"""Start or reuse the current user's loopback service from any working directory."""

import base64
import hashlib
import hmac
import http.client
import json
import logging
import msvcrt
import os
import secrets
import sqlite3
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import win32crypt

from .store import Problem, dump, require

ENTRY = Path(__file__).resolve().parent.parent / "main.py"


def root():
    custom = os.environ.get("WUXU_TEST_DATA_DIR")
    if custom:
        p = Path(custom)
        require(
            p.is_absolute() and p.resolve() != Path("I:/data/Wuxu").resolve(),
            "invalid",
            "测试目录必须是独立绝对路径",
        )
        return p
    return Path("I:/data/Wuxu")


def command(mode):
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("Wuxu.exe")), mode]
    return [sys.executable, str(ENTRY), mode]


def secret(master, purpose):
    return hmac.new(master.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def endpoint():
    r = root() / "service.key"
    payload = win32crypt.CryptUnprotectData(r.read_bytes(), None, None, None, 0)[1]
    return json.loads(payload)


def post(info, name, args, owner, admin, timeout):
    conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=timeout)
    try:
        api = "/desktop" if admin else "/tools"
        token = secret(info["master"], api + "|" + owner)
        conn.request(
            "POST",
            api,
            dump({"name": name, "args": args}).encode(),
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
                "X-Wuxu-Caller": owner,
            },
        )
        res = conn.getresponse()
        if res.status != 200:
            raise ConnectionError(f"本机服务 HTTP {res.status}")
        return json.loads(res.read())
    finally:
        conn.close()


def call(name, args=None, admin=False, timeout=90):
    owner = os.environ.get("WUXU_CALLER", "personal")
    require(
        owner.isascii()
        and owner.replace("-", "").replace("_", "").isalnum()
        and len(owner) <= 60,
        "invalid",
        "调用方名称仅使用英文、数字、横线或下划线",
    )
    args = args or {}
    try:
        info = endpoint()
        return post(info, name, args, owner, admin, timeout)
    except (ConnectionRefusedError, FileNotFoundError):
        pass
    except (OSError, ValueError) as e:
        return {
            "status": "service_unavailable",
            "summary": f"本机连接中断，请查原请求回执。{type(e).__name__}",
            "request_id": args.get("request_id", ""),
        }
    data = root()
    if not data.anchor or not Path(data.anchor).is_dir():
        return {"status": "storage_unavailable", "summary": f"物序数据盘不可用：{data}"}
    # An installed copy has a normal, on-demand per-user service task.
    # Its lifetime is independent of the stdio host's Windows Job Object.
    marker = Path(sys.executable).with_name("service-task.txt")
    installed = (
        getattr(sys, "frozen", False)
        and not os.environ.get("WUXU_TEST_DATA_DIR")
        and marker.is_file()
    )
    if installed:
        launch = [
            str(Path(os.environ["SystemRoot"]) / "System32" / "schtasks.exe"),
            "/Run",
            "/TN",
            marker.read_text(encoding="ascii").strip(),
        ]
    else:
        launch = command("serve")
    p = subprocess.Popen(
        launch,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    for _ in range(100):
        time.sleep(0.12)
        try:
            return post(endpoint(), name, args, owner, admin, timeout)
        except (FileNotFoundError, ConnectionRefusedError):
            pass
        if p.poll() not in (None, 0):
            break
    return {
        "status": "storage_unavailable",
        "summary": f"无法启动本机服务，请检查 {data} 的读写权限、剩余空间及安装完整性",
    }


def maintenance(engine, owner, name, a):
    from .store import Tx

    store = engine.store
    if name == "backup":
        return store.backup()
    if name == "backups":
        return {
            "items": [
                p.name
                for p in sorted((store.root / "backups").glob("*.zip"), reverse=True)
            ]
        }
    if name == "restore":
        return store.restore(a["name"], a.get("fingerprint"))
    with store.conn() as db:
        tx = Tx(db, owner)
        if name == "ledger":
            from .views import page, visible, matches, joined

            rows = [
                visible(tx, r)
                for r in reversed(tx.all())
                if r["kind"] in ("purchase", "order", "product", "offer")
                and matches(joined(tx, r), a)
            ]
            return page(tx, rows, a, "archive")
        if name == "downloads":
            return {
                "items": [
                    dict(id=r["id"], expires=r["expires"])
                    for r in db.execute(
                        "SELECT id,expires FROM refs WHERE owner=? AND kind='download' AND expires>strftime('%Y-%m-%dT%H:%M:%S','now') ORDER BY rowid DESC",
                        (owner,),
                    )
                ]
            }
        if name == "download":
            f = store.root / "staging" / tx.resolve(a["id"], "download")["file"]
        elif name == "evidence":
            r = tx.row(a["id"])
            if r["kind"] == "review":
                require(r.get("crop"), "not_found", "没有裁图")
                f = store.root / "staging" / r["crop"]
            else:
                require(
                    r["kind"] == "source" and r.get("attachment"),
                    "not_found",
                    "此材料没有长期凭证",
                )
                f = store.root / r["attachment"]
        else:
            raise Problem("not_found", "没有这项维护操作")
        require(f.is_file(), "not_found", "材料已清理，请补图或提交文字")
        return {"data": base64.b64encode(f.read_bytes()).decode(), "name": f.name}


def serve():
    from .engine import Engine

    data = root()
    data.mkdir(parents=True, exist_ok=True)
    lock = (data / "service.lock").open("a+b")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        return
    engine = Engine(data)
    logging.basicConfig(
        filename=data / "logs" / "service.log",
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    master = secrets.token_hex(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            stopping = False
            owner = self.headers.get("X-Wuxu-Caller", "")
            if (
                self.path not in ("/tools", "/desktop")
                or self.headers.get("Origin")
                or not hmac.compare_digest(
                    self.headers.get("Authorization", ""),
                    "Bearer " + secret(master, self.path + "|" + owner),
                )
            ):
                self.send_error(403)
                return
            try:
                length = int(self.headers["Content-Length"])
                require(0 < length <= 20 * 1024 * 1024, "too_large", "请求过大")
                d = json.loads(self.rfile.read(length))
                if self.path == "/desktop":
                    with engine.gate:
                        if d["name"] == "shutdown":
                            with engine.store.conn() as db:
                                require(
                                    not db.execute(
                                        "SELECT 1 FROM operations WHERE state='processing' LIMIT 1"
                                    ).fetchone(),
                                    "busy",
                                    "后台任务正在处理，完成后再退出服务",
                                )
                            result = {
                                "status": "ok",
                                "summary": "本机服务已停止接收新任务",
                            }
                            stopping = True
                        else:
                            result = {
                                "status": "ok",
                                "summary": "已完成",
                                **maintenance(engine, owner, d["name"], d["args"]),
                            }
                else:
                    result = engine.call(owner, d["name"], d["args"])
            except Problem as e:
                result = e.result
            except (sqlite3.Error, OSError):
                result = {
                    "status": "storage_unavailable",
                    "summary": "请检查数据盘、文件及权限",
                }
            except Exception as e:
                logging.warning("Local request failed: %s", type(e).__name__)
                result = {
                    "status": "failed",
                    "summary": "请求处理失败，请核对材料与参数",
                }
            raw = dump(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
            if stopping:
                self.server.shutdown()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    info = {"port": httpd.server_port, "master": master, "pid": os.getpid()}
    protected = win32crypt.CryptProtectData(
        dump(info).encode(), "Wuxu local service", None, None, None, 0
    )
    tmp = data / "service.key.tmp"
    tmp.write_bytes(protected)
    tmp.replace(data / "service.key")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        engine.pool.shutdown()
        (data / "service.key").unlink(missing_ok=True)
        lock.close()
