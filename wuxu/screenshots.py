"""Recognize labeled fields shared by shopping screens and collection notices."""

import re

CODE_LABEL = r"(?:取件(?:密码|码|号)|取货码|提货码|提取码|开柜(?:密码|码)|取包裹码)"
TOKEN = r"[A-Za-z0-9]+(?:[-－–][A-Za-z0-9]+)*"
CODE = re.compile(
    rf"(?:{CODE_LABEL}|凭码)\s*(?:为|是)?\s*[:：]?\s*({TOKEN})"
    rf"|凭\s*({TOKEN})\s*(?=(?:到|至|前往)[^，。；\n]{{0,45}}(?:取件|领取包裹)|取件|领取包裹|开柜)"
)
TRACK_LABEL = r"(?:运单(?:编号|号码?)|物流单号|快递单号|邮件号码?)"
ORDER_LABEL = r"(?:订单编号|订单号码?|订单流水号)"
TRACK = re.compile(rf"{TRACK_LABEL}\s*[:：]?\s*([A-Za-z0-9-]{{5,40}})")
ORDER_NO = re.compile(rf"{ORDER_LABEL}\s*[:：]?\s*([A-Za-z0-9-]{{4,60}})")
ADDRESS_LABEL = (
    r"(?:取件地址|取货地址|自提地址|网点地址|驿站地址|柜机地址|快递柜地址|取件地点)"
)
PLACE_LABEL = r"(?:站点名称|驿站名称|自提点名称|取件网点|取件点|站点)"
FACILITY = r"(?:智能快(?:递|件)柜|智能柜|快递柜|自提柜|丰巢柜(?:机)?|邮政[\w·]{0,12}?(?:支局|营业所|营业厅|代收点|自提点|服务点|服务站|网点|所)|驿站|快递站|自提点|代收点)"
DELIVERY_TO = re.compile(
    r"已(?:经)?(?:投递至|投至|放入|放至|送至|送达|到达|到|存入)|请(?:前往|到|至)|凭(?:本人)?(?:身份证|证件|[A-Za-z0-9－–-]+)(?:前往|至|到)|寄存于|投递至"
)
FIELD_END = rf"(?=[，,。；;！!\n【】]|{CODE_LABEL}|{TRACK_LABEL}|{ADDRESS_LABEL}|柜号|格口号|收货人|收货地址|手机号|联系电话|$)"
ADDRESS = re.compile(rf"{ADDRESS_LABEL}\s*[:：]?\s*(.{{1,100}}?){FIELD_END}")
PLACE = re.compile(rf"{PLACE_LABEL}\s*[:：]\s*(.{{1,70}}?){FIELD_END}")
FACILITY_NAME = re.compile(rf"([\w·（）()\-]{{0,40}}?{FACILITY})")
CARRIER = re.compile(
    r"中国邮政(?:速递物流)?|邮政快递(?:包裹)?|邮政EMS|EMS|京东(?:物流|快递)|顺丰(?:速运)?|中通快递|圆通(?:速递|快递)|韵达快递|申通快递|极兔速递",
    re.I,
)
METHOD = re.compile(
    r"扫码(?:取件|开柜|取货)|凭(?:本人)?(?:身份证|证件)(?:到[^\s，。]{1,18})?(?:取件|领取)"
)
PLATFORM = re.compile(
    r"^(?:购物平台|订单平台|订单来源|购物渠道|平台)?\s*[:：]?\s*[【\[]?"
    r"(拼多多|(?:手机)?淘宝|京东(?:商城)?)[】\]]?\s*(?:[·|｜-]\s*)?"
    r"(?:订单详情|我的订单|订单信息|交易详情|订单|购物)?$"
)
ORDER_UI = re.compile(
    r"^(?:订单详情|交易详情|订单信息|商品信息|已完成|交易成功|等待买家收货|待收货|待付款|待发货|查看物流|确认收货|联系(?:卖家|客服|商家)|"
    r"申请售后|再买一单|复制|更多|收货(?:人|地址|信息).*|收件(?:人|地址|信息).*|支付方式.*|下单时间.*|创建时间.*|支付时间.*|"
    r"运单详情|物流详情|商品(?:总额|金额).*|柜号.*|格口.*|手机尾号.*)$"
)
ITEM_PRICE = re.compile(
    r"^(?:单价\s*[:：]?\s*)?[¥￥]\s*(\d{1,9}(?:\.\d{1,2})?)\s*[xX×*]\s*(\d{1,4})\s*$"
)
SKU = re.compile(r"^(?:规格|颜色分类|已选规格|型号)\s*[:：]")
PRODUCT_LABEL = re.compile(r"^(?:商品名称|宝贝名称|商品名)\s*[:：]\s*")


def platform_name(text):
    m = PLATFORM.fullmatch(text.strip())
    if m:
        return m[1].removeprefix("手机").removesuffix("商城")


def notice_fields(text):
    data = {}
    text = text.replace("蜂巢", "丰巢")
    address = ADDRESS.search(text)
    if address and address[1].strip(" ：:"):
        data["pickup_address"] = address[1].strip(" ：:")
    if match := TRACK.search(text):
        data["tracking"] = match[1]
    carrier_text = ADDRESS.sub("", text)
    if match := CARRIER.search(carrier_text):
        data["carrier"] = match[0].upper()
    elif re.search(r"【邮政】|(?:承运商|快递公司|物流公司)\s*[:：]\s*邮政", text):
        data["carrier"] = "中国邮政"
    place = PLACE.search(text)
    station_text = text if not address else address[1]
    facility = FACILITY_NAME.search(station_text)
    if place:
        data["station"] = place[1].strip()
    elif facility:
        segments = DELIVERY_TO.split(facility[1])
        name = segments[-1]
        data["station"] = name
        if (
            len(segments) > 1
            and not address
            and re.search(r"路|街|巷|小区|号楼|栋|大道", name)
        ):
            data["pickup_address"] = name
    elif re.search(r"【丰巢】|^丰巢$|丰巢(?:柜机|柜)", text):
        data["station"] = "丰巢"
    name = data.get("station", "")
    if "柜" in name or name == "丰巢":
        data["pickup_type"] = "快递柜"
    elif "邮政" in name:
        data["pickup_type"] = "邮政网点"
    elif "驿站" in name:
        data["pickup_type"] = "驿站"
    elif name:
        data["pickup_type"] = "自提点"
    return data


def combine(left, right):
    merged = {
        "text": left["text"] + " " + right["text"],
        "score": min(left["score"], right["score"]),
    }
    if left.get("box") and right.get("box"):
        x, y, x2, y2 = left["box"]
        a, b, c, d = right["box"]
        merged["box"] = [min(x, a), min(y, b), max(x2, c), max(y2, d)]
    return merged


def neighboring(left, right):
    a, b = left.get("box"), right.get("box")
    return not a or not b or b[1] - a[3] <= 2 * max(a[3] - a[1], b[3] - b[1])


def screen_lines(lines):
    """Pair a lone OCR label only with a compatible value on the following line."""
    i = 0
    while i < len(lines):
        line = lines[i]
        label = line["text"].rstrip("：: ").strip()
        if i + 1 < len(lines) and neighboring(line, lines[i + 1]):
            nxt = lines[i + 1]
            value = nxt["text"].strip()
            if (
                (
                    re.fullmatch(rf"{CODE_LABEL}|{ORDER_LABEL}|{TRACK_LABEL}", label)
                    and re.fullmatch(TOKEN, value)
                )
                or (
                    re.fullmatch(
                        r"(?:单价\s*[:：]?\s*)?[¥￥]\s*\d{1,9}(?:\.\d{1,2})?", label
                    )
                    and re.fullmatch(r"[xX×*]\s*\d{1,4}", value)
                )
                or (
                    re.fullmatch(
                        r"实付(?:款|金额)?|实际付款|实付款金额|订单总价|应付(?:金额)?|合计",
                        label,
                    )
                    and re.fullmatch(r"[¥￥]?\s*\d+(?:\.\d{1,2})?\s*元?", value)
                )
                or (
                    re.fullmatch(ADDRESS_LABEL, label)
                    and not re.search(
                        rf"{CODE_LABEL}|{TRACK_LABEL}|{ORDER_LABEL}|[:：]|收货|收件|手机号|柜号|格口",
                        value,
                    )
                    and re.search(
                        r"路|街|巷|小区|门|栋|号楼|柜|驿站|邮政|自提点", value
                    )
                )
            ):
                line = combine(line, nxt)
                i += 1
        yield line
        i += 1


def item_card(lines, pos):
    line = lines[pos]
    title = PRODUCT_LABEL.sub("", line["text"])
    j = pos
    inline = re.fullmatch(r"(.+?)\s*((?:单价\s*[:：]?\s*)?[¥￥].+)", title)
    if inline:
        title, value = inline.groups()
    else:
        j += 1
        if j < len(lines) and SKU.match(lines[j]["text"]):
            j += 1
        if j >= len(lines) or not all(
            neighboring(lines[k], lines[k + 1]) for k in range(pos, j)
        ):
            return None
        value = lines[j]["text"]
    price = ITEM_PRICE.fullmatch(value)
    if (
        not price
        or int(price[2]) == 0
        or not re.search(r"[\u4e00-\u9fffA-Za-z]", title)
        or re.search(r"[:：¥￥]|实付|合计|优惠券|运费|地址|手机号", title)
    ):
        return None
    return title.strip(), price, j, combine(line, lines[j]) if j > pos else line


def pickup_rows(lines):
    """Bind labels inside one notice. Consecutive codes consume their own preceding fields."""
    labels = []
    metadata = []
    handled = set()
    for i, line in enumerate(lines):
        s = line["text"]
        if re.search("示例|例如|广告", s):
            handled.add(i)
            continue
        clauses = [
            piece
            for piece in re.split(r"[，,；;。]", s)
            if not re.search(
                r"验证码|登录|校验码|优惠码|收货地址|收件地址|收货人|收件人", piece
            )
        ]
        safe = "，".join(clauses)
        fields = notice_fields(safe)
        if fields:
            handled.add(i)
            metadata.append((i, fields, line))
        if re.search(CODE_LABEL, safe) or CODE.search(safe) or METHOD.search(safe):
            handled.add(i)
            labels.append((i, safe, line))
    if len(labels) > 1:
        # A second instruction on a single card can describe another way to collect the same parcel.
        anchor_rows = []
        for i, safe, line in labels:
            if (
                METHOD.search(safe)
                and not re.search(CODE_LABEL, safe)
                and not CODE.search(safe)
                and anchor_rows
            ):
                prev = anchor_rows[-1][0]
                if not any(
                    prev < pos <= i and ("station" in d or "tracking" in d)
                    for pos, d, _ in metadata
                ):
                    metadata.append(
                        (i, {"pickup_method": METHOD.search(safe)[0]}, line)
                    )
                    continue
            anchor_rows.append((i, safe, line))
        labels = anchor_rows
    if not labels:
        arrived = next(
            (
                (i, line)
                for i, line in enumerate(lines)
                if re.search(
                    r"待取件|请.{0,28}(?:领取包裹|取件)|包裹已到站|扫码取件|凭证件领取",
                    line["text"],
                )
                and not re.search(r"验证码|登录|广告|示例|例如", line["text"])
            ),
            None,
        )
        if arrived and any(
            d.get("station") or d.get("pickup_address") for _, d, _ in metadata
        ):
            i, line = arrived
            labels.append((i, "", line))
            handled.add(i)
    rows = {}
    start = 0
    # Stacked cards can put the large pickup code above the station and address.
    code_first = (
        len(labels) > 1
        and not any(pos <= labels[0][0] for pos, _, _ in metadata)
        and any(pos > labels[-1][0] for pos, _, _ in metadata)
    )
    for n, (idx, safe, line) in enumerate(labels):
        if code_first:
            start = idx
            end = labels[n + 1][0] if n + 1 < len(labels) else len(lines)
        else:
            end = len(lines) if len(labels) == 1 else idx + 1
        data = {}
        conflicts = set()
        evidence = line
        for pos, fields, source in metadata:
            if start <= pos < end:
                for k, v in fields.items():
                    if k in data and data[k] != v:
                        # A provider header can accompany a more precise locker name.
                        if k == "station" and data[k] == "丰巢" and "柜" in v:
                            data[k] = v
                        elif not (k == "station" and v == "丰巢" and "柜" in data[k]):
                            conflicts.add(k)
                    else:
                        data[k] = v
                if pos != idx:
                    evidence = combine(evidence, source)
        start = idx + 1
        for k in conflicts:
            data.pop(k, None)
        hits = list(CODE.finditer(safe))
        if len(hits) == 1:
            hit = hits[0]
            code = hit[1] or hit[2]
            tail = safe[hit.end() :]
            if (
                3 <= len(code) <= 18
                and re.search(r"\d", code)
                and not re.fullmatch(r"\d{11,}", code)
                and not re.match(
                    r"\s*[\-－–?？*＊／/…]|\s+[0-9]|\s*(?:或|、)\s*[A-Za-z0-9]", tail
                )
                and code != data.get("tracking")
            ):
                data["code"] = code
        if method := METHOD.search(safe):
            data["pickup_method"] = method[0]
        if (
            data.get("pickup_method")
            and not data.get("code")
            and not any(data.get(k) for k in ("station", "pickup_address", "tracking"))
            and not conflicts
        ):
            continue
        data.setdefault("station", "站点待补")
        rows[idx] = (data, evidence, bool(conflicts))
    return rows, handled
