"""Shared JSON schemas for the local API, desktop forms and MCP discovery."""


def obj(fields, required=()):
    return {
        "type": "object",
        "properties": fields,
        "required": list(required),
        "additionalProperties": False,
    }


def arr(items, maximum=200):
    return {"type": "array", "items": items, "maxItems": maximum}


def choice(*values):
    return {"type": "string", "enum": list(values)}


S = {"type": "string", "minLength": 1, "maxLength": 2000}
ID = {"type": "string", "minLength": 1, "maxLength": 160}
INT = {"type": "integer", "minimum": 0, "maximum": 10**14}
REV = {"type": "integer", "minimum": 1}
Q = {
    "type": ["string", "number"],
    "pattern": r"^\d{1,12}(\.\d{1,6})?$",
    "exclusiveMinimum": 0,
    "maximum": 10**12,
    "description": "正数量，小数建议用字符串表示",
}
MONEY = {
    "type": "string",
    "pattern": "^[A-Z]{3}$",
    "description": "ISO 币种。金额均为最小货币单位整数",
}
DATE = {"type": "string", "format": "date"}
TEXT = {"type": "string", "maxLength": 100000}
PAGES = {"cursor": ID, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}
FILTER = {
    k: S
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
    )
}
FILTER.update(
    {
        "from_date": DATE,
        "to_date": DATE,
        "due_from": DATE,
        "due_to": DATE,
        "locations": arr(S, 10),
    }
)
NEED = {
    "name": S,
    "quantity": Q,
    "unit": S,
    "product_id": ID,
    "project": S,
    "store": S,
    "purpose": S,
    "recipient": S,
    "priority": S,
    "date": DATE,
    "due": DATE,
    "category": S,
    "requirements": S,
    "alternatives": S,
    "budget": INT,
    "currency": MONEY,
    "reason": S,
    "status": choice(
        "wish", "planned", "paused", "abandoned", "owned", "borrow", "done"
    ),
}
DEADLINES = arr(
    obj(
        {
            "type": choice(
                "pickup", "inspection", "return", "price_protection", "warranty"
            ),
            "date": DATE,
            "source": S,
        },
        ["type", "date", "source"],
    ),
    20,
)
LINE = {
    "deadlines": DEADLINES,
    "name": S,
    "quantity": Q,
    "unit": S,
    "amount": INT,
    "currency": MONEY,
    "need_id": ID,
    "expected_revision": REV,
    "product_id": ID,
    "pack_size": Q,
    "order_id": ID,
    "order_revision": REV,
    "order_line_id": ID,
    "store": S,
    "project": S,
    "category": S,
    "date": DATE,
    "source_id": ID,
    "external_line": ID,
    "outcome": choice("bought", "unavailable"),
}
PICK = {
    "code": ID,
    "station": S,
    "tracking": ID,
    "platform": S,
    "carrier": S,
    "pickup_type": S,
    "pickup_method": S,
    "pickup_address": S,
    "due": DATE,
    "due_text": S,
    "due_source": S,
    "status": choice("waiting", "picked", "cancelled"),
}
OFFER = {
    "name": S,
    "need_id": ID,
    "product_id": ID,
    "price": INT,
    "currency": MONEY,
    "quantity": Q,
    "unit": S,
    "store": S,
    "url": S,
    "date": DATE,
    "shipping": INT,
    "discount": INT,
    "threshold": INT,
    "extra": INT,
    "terms": S,
    "spec": S,
    "pros": S,
    "cons": S,
    "warranty": S,
    "reason": S,
}
ORDER = {
    "deadlines": DEADLINES,
    "name": S,
    "number": ID,
    "platform": S,
    "currency": MONEY,
    "total": INT,
    "discount": INT,
    "shipping": INT,
    "discount_included": {"type": "boolean"},
    "store": S,
    "project": S,
    "category": S,
    "date": DATE,
    "due": DATE,
    "due_source": S,
    "status": choice("ordered", "cancelled", "arrived", "signed", "inspected"),
    "allocation": choice("none", "merchant", "proportional"),
}
OL = {
    **LINE,
    "id": ID,
    "revision": REV,
    "arrived": {"type": ["string", "number"]},
    "allocated_amount": INT,
    "status": choice("ordered", "arrived", "signed", "inspected", "cancelled"),
    "due": DATE,
    "due_source": S,
}
AFTER = {
    "line_id": ID,
    "line_revision": REV,
    "type": choice(
        "return", "exchange", "replacement", "refund", "shipping", "price_protection"
    ),
    "name": S,
    "quantity": Q,
    "expected": INT,
    "received": INT,
    "currency": MONEY,
    "due": DATE,
    "due_source": S,
    "status": choice("requested", "sent", "processing", "replaced", "closed"),
    "reason": S,
}
IMAGE = {
    "image_refs": arr(ID, 12),
    "text": TEXT,
    "note": S,
    "notice_date": DATE,
    "timezone": S,
}
CTL = {"id": ID, "expected_revision": REV}
REQ = {"request_id": ID}
INTENT = choice(
    "auto",
    "shopping",
    "wish",
    "pickup",
    "offer",
    "order",
    "receipt",
    "aftersale",
    "restock",
    "inspect",
)
SPEC = {}


def tool(name, description, fields=None, required=(), write=False):
    fields = fields or {}
    if write:
        fields = {**REQ, **fields}
        required = ("request_id", *required)
    SPEC[name] = (description, obj(fields, required), write)


tool(
    "get_capabilities", "查询安装版本、数据位置、OCR 和按意图的调用示例", {"intent": S}
)
tool(
    "get_brief",
    "按地点或项目生成出门清单；沿用 change_cursor 看变化，snapshot_id 查原顺序",
    {**FILTER, **PAGES, "change_cursor": ID, "snapshot_id": ID},
)
tool(
    "search",
    "跨实体按名称、型号、取件码等检索",
    {"query": S, **FILTER, **PAGES},
    ["query"],
)
tool(
    "get_detail",
    "按 ID 查记录、关联和来源；也可分页展开操作回执",
    {"id": ID, **PAGES},
    ["id"],
)
tool(
    "list_shopping",
    "查询愿望、待买及已购数量，可筛选尚缺或已买齐",
    {**FILTER, **PAGES, "fulfilled_status": choice("open", "done")},
)
tool(
    "list_pickups",
    "按站点分组查询待取，完整码或尾号可筛选",
    {**FILTER, **PAGES, "code": ID, "suffix": ID},
)
tool("list_reviews", "查询待补字段、问题和下一步", {**FILTER, **PAGES})
tool(
    "get_product_history",
    "读取型号的历史成交、适配及偏好",
    {"product_id": ID, **PAGES},
    ["product_id"],
)
tool("get_purchase_summary", "按订单成交、支付和退款分币种统计，可按范围下钻", FILTER)
tool("get_timeline", "查询实体历史与可撤销效果", {"id": ID, **PAGES}, ["id"])
tool(
    "reconcile_order",
    "按订单或临时分项核算整单成交、差额、分摊",
    {
        "order_id": ID,
        **ORDER,
        "lines": arr(obj({"amount": INT, "allocated_amount": INT})),
    },
)
tool(
    "get_operation",
    "用原请求号查持久回执及进度",
    {**REQ, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 30}},
    ["request_id"],
)
tool(
    "stage_image",
    "暂存 PNG/JPEG/WebP，返回本人可跨会话使用的短期引用",
    {"data": {"type": "string", "maxLength": 16777216}, "source": S},
    ["data"],
)
tool(
    "inspect_input",
    "只读提取文字、通知和商品，保留图片序号",
    {**IMAGE, "intent": INTENT},
)
tool(
    "compare_offers",
    "比较报价的实际单位价及凑单增量",
    {"offers": arr(obj(OFFER), 30), "offer_ids": arr(ID, 30)},
)
tool(
    "capture",
    "按当前意图保存材料；图片异步办理，原请求号可查",
    {
        **IMAGE,
        "intent": INTENT,
        "source_event": ID,
        "keep_evidence": {"type": "boolean"},
        "auto_pickup": {"type": "boolean"},
        "items": arr(obj(NEED)),
        "offer": obj(OFFER),
        "order": obj(ORDER),
        "order_lines": arr(obj(OL)),
        "receipt_lines": arr(obj(LINE)),
        "aftersale": obj(AFTER),
        "restock_rule_id": ID,
        "trigger": ID,
        "new_item": {"type": "boolean"},
    },
    ["intent"],
    True,
)
tool(
    "update_shopping",
    "按版本修改需求，区分追加数量和修正目标",
    {**CTL, "changes": obj(NEED), "add_quantity": Q, "repeat_product_id": ID},
    [],
    True,
)
tool(
    "record_purchase",
    "一次登记多行实购，按当时装量满足关联需求",
    {"lines": arr(obj(LINE, ["name"]))},
    ["lines"],
    True,
)
tool(
    "correct_purchase",
    "仅更正指定实购行，金额为行总额",
    {
        "purchase_line_id": ID,
        "expected_revision": REV,
        "changes": obj(
            {
                k: LINE[k]
                for k in (
                    "name",
                    "quantity",
                    "unit",
                    "amount",
                    "currency",
                    "pack_size",
                    "date",
                    "store",
                )
            }
        ),
        "clear": arr(choice("amount", "store", "date")),
    },
    ["purchase_line_id", "expected_revision"],
    True,
)
tool(
    "update_pickup",
    "按 ID 或本人快照中的序号核销、恢复或更正",
    {**CTL, "snapshot_id": ID, "position": REV, "changes": obj(PICK)},
    ["changes"],
    True,
)
tool(
    "update_order",
    "登记或更正订单与订单行，收货数量按行填写",
    {**CTL, "changes": obj(ORDER), "lines": arr(obj(OL))},
    ["changes"],
    True,
)
tool(
    "link_records",
    "按双方版本关联或解除证据、实购、包裹和订单行",
    {
        "left": ID,
        "left_revision": REV,
        "right": ID,
        "right_revision": REV,
        "quantity": Q,
        "unlink": {"type": "boolean"},
    },
    ["left", "left_revision", "right", "right_revision"],
    True,
)
tool(
    "update_aftersale",
    "按订单行或实购行登记退换及实际到账",
    {**CTL, "changes": obj(AFTER)},
    ["changes"],
    True,
)
tool(
    "set_product_preference",
    "保存型号、用途、适配设备及购物经验",
    {
        **CTL,
        "name": S,
        "model": S,
        "brand": S,
        "device": S,
        "room": S,
        "preference": S,
        "pitfall": S,
    },
    [],
    True,
)
tool(
    "set_product_packaging",
    "按型号登记别名和包装换算",
    {
        **CTL,
        "name": S,
        "model": S,
        "brand": S,
        "aliases": arr(S),
        "base_unit": S,
        "packages": arr(obj({"unit": S, "size": Q}, ["unit", "size"])),
    },
    ["base_unit", "packages"],
    True,
)
tool(
    "record_payment",
    "登记或更正订单的订金、尾款或到付节点",
    {
        "order_id": ID,
        "expected_revision": REV,
        "payment_id": ID,
        "payment_revision": REV,
        "kind": choice("deposit", "balance", "cod", "payment"),
        "amount": INT,
        "paid": {"type": "boolean"},
        "date": DATE,
        "evidence": S,
    },
    ["order_id", "expected_revision", "kind", "amount", "paid"],
    True,
)
tool(
    "set_restock_rule",
    "登记周期或事件补货条件",
    {
        **CTL,
        "product_id": ID,
        "condition": S,
        "interval_days": REV,
        "next_date": DATE,
        "status": choice("active", "paused", "stopped"),
    },
    [],
    True,
)
tool(
    "resolve_review",
    "回答指定核对项，原材料和其他项各自保留",
    {
        **CTL,
        "answer": S,
        "fields": obj(
            {
                **NEED,
                **PICK,
                "pack_size": Q,
                "amount": INT,
                "line_id": ID,
                "expected_revision": REV,
                "order_revision": REV,
            }
        ),
        "action": choice("confirm", "new", "link", "ignore"),
        "candidate_id": ID,
        "candidate_revision": REV,
    },
    ["id", "expected_revision", "action"],
    True,
)
tool(
    "undo_operation",
    "撤销本人指定请求或其中一个效果",
    {"operation_id": ID, "effect_id": ID},
    ["operation_id"],
    True,
)
tool(
    "preview_import",
    "逐行预览 CSV 和字段映射",
    {
        "csv": TEXT,
        "mapping": {"type": "object", "additionalProperties": S},
        "kind": choice("shopping", "purchase"),
    },
    ["csv"],
)
tool(
    "commit_import",
    "仅提交预览中选定的行；处理状态可按请求号查询",
    {"preview_id": ID, "rows": arr(REV, 2000)},
    ["preview_id", "rows"],
    True,
)
tool(
    "export_records",
    "生成带凭证对应关系的 UTF-8 CSV，工作台领取",
    {**FILTER, "fields": arr(S, 60)},
)

OUTPUT = {
    "type": "object",
    "required": ["status", "summary"],
    "properties": {
        "status": {"type": "string"},
        "summary": {"type": "string"},
        "request_id": {"type": "string"},
        "items": {"type": "array"},
        "counts": {"type": "object"},
        "next": {"type": "object"},
    },
    "additionalProperties": True,
}
