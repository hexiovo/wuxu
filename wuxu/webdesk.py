"""A browser session bound to the Windows tray application's lifetime."""

import hmac
import json
import re
import secrets
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from .contracts import LINE, SPEC
from .local import call, root
from .store import dump
from .views import HEADERS

ASSETS = Path(__file__).resolve().parent / "web"
LABELS = dict(
    name="商品名称",
    code="取件码",
    station="站点",
    platform="购物平台",
    carrier="承运商",
    pickup_type="取件点类型",
    pickup_method="取件方式",
    pickup_address="取件地址",
    tracking="运单号",
    date="日期",
    due="截止日期",
    picture="凭证",
    quantity="数量",
    unit="单位",
    amount="行金额（分）",
    currency="币种",
    need_id="需求 ID",
    expected_revision="当前版本",
    request_id="请求号",
    project="项目",
    store="门店",
    status="状态",
    recipient="给谁买",
    purpose="用途",
    requirements="必需条件",
    alternatives="可替代品",
    priority="优先级",
    reason="原因",
    budget="预算（分）",
    category="品类",
    product_id="型号 ID",
    model="型号",
    brand="品牌",
    device="适配设备",
    room="房间",
    preference="长期偏好",
    pitfall="避雷记录",
    aliases="别名",
    base_unit="基本单位",
    packages="包装和装量",
    order_id="订单 ID",
    number="订单号",
    total="约定总价（分）",
    discount="优惠（分）",
    shipping="运费（分）",
    lines="商品行",
    changes="更改字段",
    kind="类型",
    paid="已付",
    payment_id="支付节点 ID",
    payment_revision="支付节点版本",
    evidence="付款依据",
    condition="补货条件",
    interval_days="周期天数",
    next_date="下次日期",
    remaining="还缺",
    bought_total="已购",
    due_source="日期依据",
    expected="应退（分）",
    received="已退（分）",
    difference="差额（分）",
    question="待核对",
    missing_field="所缺字段",
    plan="计划",
    price="报价（分）",
    threshold="满减门槛（分）",
    extra="凑单金额（分）",
    pros="优点",
    cons="缺点",
    warranty="保修",
    terms="条件",
    spec="规格",
    type="售后类型",
    line_id="原商品行 ID",
    line_revision="原商品行版本",
    left="记录一 ID",
    right="记录二 ID",
    left_revision="记录一版本",
    right_revision="记录二版本",
    index="材料序号",
    paid_total="已付（分）",
    outstanding="待付（分）",
    due_text="期限原文",
    unit_price="单位价（分）",
    revision="版本",
    created="创建时间",
    allocated_amount="商家分摊（分）",
    id="记录 ID",
    fulfilled_unit="换算单位",
    pack_size="每包装量",
    fulfilled="满足数量",
    external_line="来源行号",
    source_id="来源 ID",
    summary="结果",
    order_line_id="订单行 ID",
    remaining_delivery="待到数量",
    arrived="已到数量",
    source_index="来源序号",
    discount_included="行小计已扣优惠",
    allocation="分摊方式",
    url="链接",
)
STATES = dict(
    planned="待购买",
    wish="愿望",
    waiting="待取",
    picked="已取",
    cancelled="已取消",
    done="完成",
    open="待处理",
    paused="暂缓",
    abandoned="放弃",
    owned="已有",
    borrow="打算借",
    ordered="待到货",
    arrived="已到货",
    signed="已签收",
    inspected="已验货",
    requested="已申请",
    sent="已寄回",
    processing="处理中",
    closed="完成",
    resolved="已核对",
    ignored="已略过",
    suggested="补货建议",
    active="启用",
    stopped="停用",
)
KINDS = dict(
    need="购物需求",
    pickup="待取包裹",
    purchase="实购",
    order="订单",
    order_line="订单商品",
    aftersale="售后",
    product="型号",
    offer="报价",
    payment="支付",
    review="待核对",
    source="材料",
    rule="补货条件",
    restock="补货建议",
    link="关联",
)
VIEWS = [
    ("出门清单", "get_brief", {}),
    ("待买", "list_shopping", {"status": "planned", "fulfilled_status": "open"}),
    ("待取件", "list_pickups", {}),
    ("愿望", "list_shopping", {"status": "wish"}),
    ("待到货", "get_brief", {"kind": "order_line"}),
    ("售后", "get_brief", {"kind": "aftersale"}),
    ("待核对", "list_reviews", {}),
    ("已完成", "completed", {}),
    ("购买档案", "archive", {}),
    ("购物复盘", "get_purchase_summary", {}),
    ("数据管理", "manage", {}),
]
ADMIN = {"ledger", "backup", "backups", "restore", "downloads", "download", "evidence"}
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/icons.js": ("icons.js", "text/javascript; charset=utf-8"),
    "/Geist.woff2": ("Geist.woff2", "font/woff2"),
    "/favicon.ico": ("wuxu.ico", "image/x-icon"),
    "/wuxu.png": ("wuxu.png", "image/png"),
}


class Workbench(ThreadingHTTPServer):
    def __init__(self):
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"
        self.url = f"{self.origin}/#{self.token}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def headers_for(self, length, media):
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
            "connect-src 'self'; img-src 'self' blob:; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'none'",
        )

    def respond(self, raw, media="application/json; charset=utf-8"):
        self.headers_for(len(raw), media)
        self.end_headers()
        self.wfile.write(raw)

    def json(self, result):
        self.respond(dump(result).encode())

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            self.send_error(403)
            return
        if self.path not in STATIC:
            self.send_error(404)
            return
        name, media = STATIC[self.path]
        self.respond((ASSETS / name).read_bytes(), media)

    def do_POST(self):
        if (
            self.headers.get("Host") != self.server.host
            or self.headers.get("Origin") != self.server.origin
            or not hmac.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + self.server.token
            )
        ):
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.path == "/backup/upload" and length > 0:
                self.json(self.upload_backup(length))
            elif self.path in ("/api", "/backup/download") and 0 < length <= 20 * 1024**2:
                request = json.loads(self.rfile.read(length))
                if self.path == "/api":
                    self.json(self.api(request))
                else:
                    self.download_backup(request["name"])
            else:
                self.send_error(400)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        except (KeyError, TypeError, ValueError):
            self.json({"status": "invalid", "summary": "请核对提交的参数"})
        except OSError:
            self.json({"status": "service_unavailable", "summary": "请检查物序服务和数据盘"})

    def api(self, request):
        name = request["name"]
        args = request.get("args", {})
        if not isinstance(args, dict):
            raise ValueError("Invalid arguments")
        if name == "workbench":
            return {"status": "ok", "labels": LABELS, "states": STATES, "kinds": KINDS,
                    "views": VIEWS, "tools": SPEC, "line": LINE, "headers": list(HEADERS.values())}
        if name in SPEC or name in ADMIN:
            return call(name, args, admin=name in ADMIN)
        return {"status": "not_found", "summary": "没有这项工作台操作"}

    def upload_backup(self, length):
        ready = call("get_capabilities")
        if not ready.get("ready"):
            return ready
        path = root() / "backups" / f"import-{uuid4().hex}.zip"
        keep = False
        try:
            with path.open("xb") as dest:
                while length:
                    data = self.rfile.read(min(length, 1024**2))
                    if not data:
                        raise ValueError("Incomplete upload")
                    dest.write(data)
                    length -= len(data)
            result = call("restore", {"name": path.name}, admin=True)
            keep = result["status"] == "ok"
            return {**result, "name": path.name} if keep else result
        finally:
            if not keep:
                path.unlink(missing_ok=True)

    def download_backup(self, name):
        if not re.fullmatch(r"(?:\d{8}-\d{6}-[0-9a-f]{6}|import-[0-9a-f]{32})\.zip", name):
            raise ValueError("Invalid backup name")
        path = root() / "backups" / name
        with path.open("rb") as source:
            self.headers_for(path.stat().st_size, "application/zip")
            self.end_headers()
            shutil.copyfileobj(source, self.wfile)
