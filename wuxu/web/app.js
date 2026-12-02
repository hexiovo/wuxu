"use strict";

const el = (id) => document.getElementById(id);
const node = (tag, text, className) => {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
};
function button(text, action) {
  const item = node("button", text);
  item.type = "button";
  item.addEventListener("click", handle(action));
  return item;
}

const hash = location.hash.slice(1);
if (/^[\w-]{43}$/.test(hash)) {
  sessionStorage.setItem("wuxu-token", hash);
  history.replaceState(null, "", location.pathname);
}
const token = sessionStorage.getItem("wuxu-token");

function notice(text, error = false) {
  el("notice").textContent = text;
  if (el("composer").open) {
    el("capture-status").textContent = text;
    el("capture-status").toggleAttribute("data-error", error);
  }
  el("notice").toggleAttribute("data-error", error);
}
function handle(fn) {
  return async (event) => {
    try {
      await fn(event);
    } catch (error) {
      notice(error.message, true);
    }
  };
}
function on(id, event, fn) {
  el(id).addEventListener(event, handle(fn));
}

async function post(path, body, type = "application/json") {
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": type },
      body,
    });
    if (response.status === 403) throw new Error("请从物序托盘菜单重新打开网页。");
    if (!response.ok) throw new Error("请求失败，请刷新后重试。");
    return response;
  } catch (error) {
    if (error instanceof TypeError) throw new Error("本机连接已断开，请重新打开物序。");
    throw error;
  }
}
async function api(name, args = {}) {
  return (await post("/api", JSON.stringify({ name, args }))).json();
}
function checked(result) {
  if (result.status !== "ok") throw new Error(result.summary);
  return result;
}
async function read(name, args) {
  return checked(await api(name, args));
}

let config;
let generation = 0;
let rows = [];
let current;
let cursor;
let files = [];
let receipts = [];
const detailFields = [
  "name",
  "code",
  "station",
  "pickup_address",
  "pickup_type",
  "pickup_method",
  "carrier",
  "tracking",
  "platform",
  "number",
  "status",
  "due",
  "due_text",
  "expected",
  "received",
  "difference",
  "arrived",
  "recipient",
  "purpose",
  "quantity",
  "unit",
  "bought_total",
  "remaining",
  "remaining_delivery",
  "amount",
  "currency",
  "store",
  "project",
  "requirements",
  "alternatives",
  "question",
  "reason",
  "missing_field",
  "total",
];
const actionLabels = {
  pickup: "办理取件",
  need: "办理购物项",
  review: "回答核对项",
  purchase: "更正实购",
  source: "打开凭证",
};
const managed = [
  ["备份数据库与凭证", backup],
  ["预览并恢复备份", restore],
  ["保存 CSV 模板", template],
  ["预览并导入 CSV", csvImport],
  ["导出购物明细", () => csvExport(false)],
  ["领取已有导出", () => csvExport(true)],
  ["查看数据位置", async () => show("数据位置", [fields(await read("get_capabilities"))])],
];

function format(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return Object.hasOwn(config.states, value) ? config.states[value] : String(value);
}
function rowTitle(row) {
  return (
    row.code || row.pickup_method || row.question || row.name || row.number || config.kinds[row.kind] || row.id
  );
}
function fields(row, order = Object.keys(row)) {
  const list = node("dl", undefined, "fields");
  for (const key of order) {
    const value = row[key];
    if (value === null || value === undefined || value === "") continue;
    const label = Object.hasOwn(config.labels, key) ? config.labels[key] : key;
    list.append(node("dt", label), node("dd", format(value)));
  }
  return list;
}
const modes = [
  ["shopping", "购物清单", "list-plus", "加入待买清单"],
  ["pickup", "取件通知", "package-plus", "录入短信、截图或完整取件码"],
  ["receipt", "实购小票", "receipt-text", "登记实购商品和金额"],
  ["order", "订单", "clipboard-list", "登记订单及商品行"],
  ["wish", "愿望", "heart", "记下想买的东西"],
  ["inspect", "仅识别", "scan-text", "查看识别结果，不新增购物记录"],
  ["auto", "自动识别", "scan-line", "判断材料类型，默认只查看结果"],
];
const lanes = {
  all: "全部待办",
  review: "待核对",
  pickup: "待取件",
  need: "待买",
  order_line: "待到货",
  aftersale: "售后",
  wish: "愿望",
  done: "已完成",
  archive: "购买档案",
};
const groups = [
  [
    "shopping-basket",
    "买东西",
    [
      ["待买清单", "need"],
      ["愿望清单", "wish"],
      ["比较报价", "compare_offers"],
    ],
  ],
  [
    "package",
    "收货与订单",
    [
      ["待取件", "pickup"],
      ["待到货", "order_line"],
      ["登记订单", "update_order"],
    ],
  ],
  [
    "wallet",
    "款项与售后",
    [
      ["登记付款", "record_payment"],
      ["核算订单", "reconcile_order"],
      ["处理售后", "aftersale"],
    ],
  ],
];
let state = { page: "home" },
  active = [],
  wishes = [],
  summary;
function box(tag, cls, ...children) {
  const n = node(tag, undefined, cls);
  n.append(...children);
  return n;
}
function icon(name) {
  const n = node("span", undefined, "symbol");
  n.setAttribute("aria-hidden", "true");
  n.innerHTML = icons[name];
  return n;
}
function action(label, fn, cls, art) {
  const n = button("", fn);
  n.className = cls || "";
  if (art) {
    n.classList.add("ib");
    n.append(icon(art));
  }
  n.append(node("span", label));
  return n;
}
function queue(lane = "all", id, filters = {}) {
  return go({ page: "queue", lane, id, ...filters });
}
async function go(next, back = false) {
  if (el("dialog").open) el("dialog").oncancel(new Event("cancel"));
  if (el("composer").open) el("composer").close();
  const method = state.page === next.page ? "replaceState" : "pushState";
  state = next;
  if (!back) history[method](state, "", "#" + state.page);
  await refresh();
  el("main").focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
function byLane(key) {
  return key === "all" ? active : key === "wish" ? wishes : active.filter((r) => r.kind === key);
}
function laneName(key) {
  if (key === "search") return "搜索结果";
  return lanes[key] + (["done", "archive"].includes(key) ? "" : "  " + byLane(key).length);
}
const home = () => go({ page: "home" });
function header(label, ...actions) {
  return box("header", "page-head", node("h1", label), box("div", "controls", ...actions));
}
function services(side = false) {
  return box(
    "section",
    "business " + (side ? "side" : "strip"),
    ...groups.map(([art, name, items]) => {
      const links = items.map(([label, key]) => {
        const b = action(label, () => (lanes[key] ? queue(key) : business(key)), "job");
        if (side) {
          if (lanes[key]) b.append(node("span", byLane(key).length, "qty"));
          b.append(icon("chevron-right"));
        }
        return b;
      });
      return box("section", "group", box("h3", "ib", icon(art), name), box("div", "links", ...links));
    }),
  );
}
function intake() {
  return box(
    "section",
    "short",
    node("h2", "录入材料"),
    ...modes.map(([key, label, art, sub]) => {
      const b = action(label, () => compose(key), "", art);
      b.dataset.intent = key;
      b.title = sub;
      return b;
    }),
  );
}
function chooseMode(key) {
  if (el("submit").disabled) return;
  el("intent").value = key;
  el("received-date").hidden = key !== "pickup" && key !== "auto";
  for (const n of el("tabs").children) n.setAttribute("aria-pressed", n.dataset.mode === key);
  el("auto-option").hidden = key !== "auto";
  el("description").textContent = modes.find((m) => m[0] === key)[3];
  el("submit").textContent = ["auto", "inspect"].includes(key) ? "识别" : "录入";
  el("capture-status").textContent = "";
}
function compose(key) {
  if (!el("input").value && !files.length) el("notice-date").value = localDate();
  chooseMode(key);
  el("composer").showModal();
  el("input").focus();
}
const localDate = (offset = 0) => {
  const n = new Date();
  n.setDate(n.getDate() + offset);
  return [n.getFullYear(), String(n.getMonth() + 1).padStart(2, "0"), String(n.getDate()).padStart(2, "0")].join(
    "-",
  );
};
function deadline(r) {
  if (!r.due) return r.due_text ? "通知写明「" + r.due_text + "」" : "未注明期限";
  if (r.due < localDate()) return "已过期 · " + r.due;
  const day = r.due === localDate() ? "今天" : r.due === localDate(1) ? "明天" : r.due;
  const time = r.due_source?.match(
    /(?:截止|有效期至|请于)\s*[:：]?\s*(\d{4}-\d\d-\d\d|今天|明天|后天)\s*(\d{1,2}[:：]\d\d)/,
  );
  return time && (time[1] === r.due || time[1] === r.due_text) ? day + " " + time[2] + " 前" : day + "截止";
}
function copyButton(code, compact) {
  const b = action(
    compact ? "" : "复制完整码",
    async () => {
      try {
        await navigator.clipboard.writeText(code);
      } catch {
        await show("请手动复制完整码", [node("strong", code, "digits")]);
        return;
      }
      b.replaceChildren(icon("check"));
      if (!compact) b.append("已复制");
      setTimeout(() => b.replaceChildren(...(compact ? [icon("copy")] : ["复制完整码"])), 1400);
      notice("已复制完整取件码");
    },
    compact ? "copy" : "secondary",
    compact ? "copy" : null,
  );
  b.title = "复制完整取件码";
  b.setAttribute("aria-label", "复制完整取件码");
  return b;
}
function ticket(row) {
  const open = () => queue("all", row.id);
  const station = row.station || row.pickup_address || "取件点待补充";
  const card = box(
    "article",
    "pass" + (row.due && row.due <= localDate() ? " due" : ""),
    box("div", "station", box("strong", "ib", icon("map-pin"), station), node("span", deadline(row))),
    box(
      "div",
      "codemid",
      node("strong", row.code || row.pickup_method || "查看取件方式", row.code ? "digits" : "method"),
      ...(row.code ? [copyButton(row.code, true)] : []),
    ),
    box(
      "div",
      "stub",
      node(
        "span",
        [row.carrier, row.name || row.platform || row.tracking].filter(Boolean).join(" · ") || "待取包裹",
      ),
      action("取件详情", open, "openPickup", "arrow-right"),
    ),
  );
  card.addEventListener(
    "click",
    handle((ev) => {
      if (!ev.target.closest("button") && !getSelection().toString()) return open();
    }),
  );
  return card;
}
function homePage() {
  const packs = byLane("pickup").sort((a, b) => (a.due || "9999").localeCompare(b.due || "9999"));
  const needs = byLane("need");
  const link = (key) => action(laneName(key) + "  ›", () => queue(key), "inlineLink");
  function section(title, key, items, cls, empty) {
    const label = modes.find((x) => x[0] === key)[1];
    return box(
      "section",
      "col",
      box(
        "header",
        "rowhead",
        node("h2", title + " · " + items.length),
        action(label, () => compose(key), "inlineLink", "plus"),
      ),
      items.length
        ? box("div", cls, ...items)
        : box(
            "div",
            "panel blank",
            icon(key === "pickup" ? "package" : "shopping-basket"),
            node("p", empty),
            action("添加" + label, () => compose(key), "secondary"),
          ),
    );
  }
  const shopping = needs.map((r) => {
    const b = button("", () => queue("all", r.id));
    b.className = "item";
    const sub = [
      r.store || r.project,
      r.remaining != null ? "还差 " + r.remaining + " " + (r.unit || "") : r.requirements,
    ]
      .filter(Boolean)
      .join(" · ");
    b.append(
      box("span", "", node("strong", r.name), node("span", sub, "hint")),
      node("span", "查看详情"),
      icon("chevron-right"),
    );
    return b;
  });
  return [
    header("出门清单", link("review"), link("all")),
    box(
      "div",
      "outing",
      section("待取包裹", "pickup", packs.map(ticket), "passes", "暂无待取包裹"),
      section("顺路买", "shopping", shopping, "panel shopping", "暂无待买物品"),
    ),
    intake(),
    services(),
  ];
}
function statusLabel(r) {
  if (r.kind === "need" && r.fulfilled_status === "done") return "已买齐";
  if (r.kind === "review" && r.status === "open") return "待核对";
  return { waiting: "待取件", planned: "待买" }[r.status] || format(r.status) || config.kinds[r.kind];
}
function displayTitle(r) {
  return r.kind === "pickup"
    ? r.name || r.station || r.pickup_address || rowTitle(r)
    : r.name || r.number || rowTitle(r);
}
function details(r) {
  if (!r) return box("section", "panel current", node("p", "这组暂无记录", "empty"));
  const fieldsToShow = detailFields.filter(
    (k) =>
      !["status", "code"].includes(k) &&
      !(["name", "question"].includes(k) && r[k] === displayTitle(r)) &&
      !(k === "due_text" && r.due),
  );
  const panel = box(
    "section",
    "panel current",
    box("header", "section-head", node("h2", displayTitle(r)), node("span", statusLabel(r), "hint")),
  );
  const body = box("div", "detail");
  if (r.code)
    body.append(
      box(
        "div",
        "ticket",
        box("div", "", node("span", "取件码", "hint"), node("strong", r.code, "digits")),
        copyButton(r.code, false),
      ),
    );
  const values = fields(
    {
      ...r,
      due: r.kind === "pickup" && r.due ? deadline(r) : r.due,
      missing_field: config.labels[r.missing_field] || r.missing_field,
    },
    fieldsToShow,
  );
  body.append(values.children.length ? values : fields(r));
  const main = box("div", "controls");
  const add = (label, fn) => main.append(action(label, fn, main.children.length ? "quiet" : "primary"));
  const run = (label, choice) => add(label, () => recordAction(choice));
  if (r.kind === "pickup") {
    if (r.status === "waiting") run("标记已取", "picked");
    else run("恢复待取", "waiting");
    run("更正取件信息", "edit");
  } else if (r.kind === "need") {
    if (r.status !== "planned") run("转为待买", "planned");
    if (r.fulfilled_status !== "done") run("记实购", "purchase");
    run("修改需求", "edit");
    if (r.status === "planned" && r.fulfilled_status !== "done") run("暂缓", "paused");
  } else if (r.kind === "order_line") {
    add("处理到货", () => receiveOrderLine(r));
    add("核算订单", () => business("reconcile_order", { order_id: r.order_id }));
  } else if (r.kind === "order" || r.kind === "aftersale") {
    add(r.kind === "order" ? "修改订单" : "更新售后", () => editBusiness(r));
    if (r.kind === "order") add("核算订单", () => business("reconcile_order", { order_id: r.id }));
  } else if (actionLabels[r.kind] && (r.kind !== "review" || r.status === "open")) run(actionLabels[r.kind]);
  body.append(
    main,
    box("div", "controls minor", action("关联与凭证", related, "quiet"), action("修改经过", timeline, "quiet")),
  );
  panel.append(body);
  return panel;
}
function queuePage() {
  const { lane } = state;
  current = rows.find((r) => r.id === state.id) || rows[0];
  state.id = current?.id;
  history.replaceState(state, "", location.href);
  const filter = node("select", undefined, "queue-filter");
  filter.setAttribute("aria-label", "按状态筛选");
  for (const key of [...Object.keys(lanes), ...(lane === "search" ? ["search"] : [])]) {
    const opt = node("option", laneName(key));
    opt.value = key;
    filter.append(opt);
  }
  filter.value = lane;
  filter.onchange = handle(() => queue(filter.value));
  const list = box("div", "records");
  function pick(b, row) {
    current = row;
    state.id = row.id;
    history.replaceState(state, "", location.href);
    list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
    b.setAttribute("aria-pressed", "true");
    const next = details(row);
    document.querySelector(".current").replaceWith(next);
    if (matchMedia("(max-width:820px)").matches) {
      next.tabIndex = -1;
      next.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }
  rows.forEach((r) => {
    const b = button("", () => pick(b, r));
    b.className = "pick";
    b.setAttribute("aria-pressed", String(r === current));
    const name = displayTitle(r);
    b.append(
      node("span", statusLabel(r), "hint"),
      node("strong", name + (r.code && name !== r.code ? " · " + r.code : "")),
      icon("chevron-right"),
    );
    list.append(b);
  });
  if (!rows.length) list.append(node("p", "没有匹配的记录", "empty"));
  if (cursor) list.append(action("加载更多", () => refresh(true), "secondary"));
  const inbox = box("section", "panel inbox", box("header", "section-head", node("h2", "记录列表"), filter), list);
  if (state.query || state.place)
    inbox.insertBefore(
      action(
        "筛选 · " + [state.query, state.place].filter(Boolean).join(" · ") + " ×",
        () => queue(lane === "search" ? "all" : lane),
        "inlineLink",
      ),
      list,
    );
  if (lane === "aftersale")
    inbox.append(action("登记售后", () => business("update_aftersale"), "inlineLink", "plus"));
  return [
    header("待办与详情", action("返回主页", home, "secondary back", "arrow-right")),
    intake(),
    box("div", "split", services(true), inbox, details(current)),
  ];
}
async function pages(name, args) {
  const items = [];
  let at;
  do {
    const part = await read(name, { ...args, limit: 50, ...(at ? { cursor: at } : {}) });
    items.push(...part.items);
    at = part.cursor;
  } while (at);
  return items;
}
async function completed(args) {
  const groups = await Promise.all([
    pages("list_pickups", { ...args, status: "picked" }),
    pages("list_shopping", { ...args, status: "planned", fulfilled_status: "done" }),
    pages("list_reviews", { ...args, status: "resolved" }),
    pages("list_shopping", { ...args, status: "done" }),
  ]);
  const items = groups.flat();
  return { items, total: items.length, summary: "已完成 " + items.length + " 项" };
}
function directory() {
  const utility = (key) => [names[key], () => business(key)];
  return [
    ["录入材料", modes.map(([key, label, , desc]) => [label, () => compose(key), desc])],
    ["出门与待办", [["出门清单", home], ...Object.entries(lanes).map(([key, label]) => [label, () => queue(key)])]],
    [
      "订单、付款与售后",
      ["update_order", "record_payment", "update_aftersale", "reconcile_order", "resolve_review"].map(utility),
    ],
    [
      "购物工具",
      ["compare_offers", "link_records", "set_product_packaging", "set_product_preference", "set_restock_rule"].map(
        utility,
      ),
    ],
    [
      "记录与复盘",
      [["购物复盘", () => go({ page: "history" })], ["录入回执", receiptLog], utility("get_operation")],
    ],
    ["数据管理", managed],
  ];
}
function menu(title, items) {
  return box(
    "section",
    "panel menu",
    node("h2", title),
    ...items.map(([name, fn, desc]) => {
      const n = action(name, fn, "job");
      if (desc) n.append(node("span", desc, "hint"));
      n.append(icon("chevron-right"));
      return n;
    }),
  );
}
async function find() {
  const q = node("input"),
    place = node("input");
  q.type = place.type = "search";
  q.placeholder = "功能名、商品、平台或取件码";
  place.placeholder = "限定地点或站点（选填）";
  q.setAttribute("aria-label", "搜索内容");
  place.setAttribute("aria-label", "地点或站点");
  q.value = state.query || "";
  place.value = state.place || "";
  const results = box("div", "find-results");
  const entries = directory().flatMap(([, items]) => items);
  function update() {
    const text = q.value.trim();
    const hits = text ? entries.filter(([name]) => name.includes(text)) : [];
    results.replaceChildren(
      ...hits.map(([label, fn]) =>
        action(
          label,
          () => {
            el("cancel").click();
            return fn();
          },
          "job",
        ),
      ),
    );
  }
  q.oninput = update;
  update();
  const value = await modal(
    "搜索功能与记录",
    [q, place, results],
    () => {
      const query = q.value.trim(),
        location = place.value.trim();
      if (!query && !location) throw new Error("请输入内容或地点。");
      return { query, place: location };
    },
    "查询记录",
  );
  if (!value) return;
  if (!value.query && state.page === "history") return go({ page: "history", place: value.place });
  return queue(value.query ? "search" : lanes[state.lane] ? state.lane : "all", null, value);
}
function historyPage() {
  const sums = Object.entries(summary.currencies).map(([currency, totals]) => {
    const items = Object.entries({ ...totals, net: totals.paid - totals.refunded }).map(([key, value]) => {
      const label =
        {
          turnover: "成交",
          paid: "已付",
          refunded: "已退款",
          outstanding: "待付",
          refund_pending: "待退款",
          count: "记录数",
          unknown_count: "金额未知",
          unpriced_line_count: "未标价商品行",
          net: "净支出",
        }[key] || key;
      const text = key.endsWith("count")
        ? value + " 项"
        : currency === "CNY"
          ? "¥" + (value / 100).toFixed(2)
          : value + " 最小货币单位";
      return box("div", "sum", node("span", label, "hint"), node("strong", text));
    });
    return box("section", "panel totals", node("h2", currency === "unknown" ? "未注明币种" : currency), ...items);
  });
  const quick = menu("记录", [
    ["购买档案", () => queue("archive", null, { place: state.place })],
    ["已完成", () => queue("done", null, { place: state.place })],
    ["录入回执", receiptLog],
    ["按请求号查回执", () => business("get_operation")],
  ]);
  const filter = state.place
    ? action(state.place + " ×", () => go({ page: "history" }), "secondary")
    : action("按地点筛选", find, "secondary", "map-pin");
  return [
    header("记录与复盘", filter),
    box(
      "div",
      "catalog",
      quick,
      box(
        "div",
        "col",
        ...sums,
        ...(sums.length ? [] : [node("p", "暂无购物统计", "empty")]),
        node("p", summary.basis, "hint"),
      ),
    ),
  ];
}
function render() {
  const { page } = state;
  document.body.className = page;
  for (const b of el("nav").children) {
    if (b.dataset.page === page) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  }
  const content =
    page === "home"
      ? homePage()
      : page === "queue"
        ? queuePage()
        : page === "history"
          ? historyPage()
          : [header("全部功能"), box("div", "catalog", ...directory().map(([title, items]) => menu(title, items)))];
  el("main").replaceChildren(...content);
}
async function refresh(append = false, keepNotice = false) {
  const version = ++generation,
    { page, lane, place, query } = state;
  const main = el("main");
  main.inert = true;
  if (!keepNotice) notice("正在读取…");
  const args = place ? { locations: [place] } : {};
  try {
    if (page === "history") {
      const result = await read("get_purchase_summary", args);
      if (version !== generation) return;
      summary = result;
    } else if (page !== "catalog") {
      if (!append) {
        const [brief, review, wish] = await Promise.all([
          pages("get_brief", {}),
          pages("list_reviews", {}),
          pages("list_shopping", { status: "wish" }),
        ]);
        if (version !== generation) return;
        active = [...review, ...brief];
        wishes = wish;
      }
      if (page === "queue") {
        if (lane === "archive" || lane === "search" || lane === "done") {
          if (query) args.query = query;
          if (append && cursor) args.cursor = cursor;
          const result =
            lane === "done" ? await completed(args) : await read(lane === "archive" ? "ledger" : "search", args);
          if (version !== generation) return;
          rows = append ? rows.concat(result.items) : result.items;
          cursor = result.cursor;
        } else {
          rows = byLane(lane).filter((r) => !place || [r.store, r.station, r.pickup_address].includes(place));
          cursor = null;
        }
      }
    }
    const y = append ? main.querySelector(".records")?.scrollTop : 0;
    render();
    const records = main.querySelector(".records");
    if (records) {
      const choice = records.querySelector('[aria-pressed="true"]');
      records.scrollTop = append ? y : choice ? choice.offsetTop - records.offsetTop - records.clientHeight / 2 : 0;
    }
    if (!keepNotice) notice("本机服务已连接");
  } catch (error) {
    if (version !== generation) return;
    main.replaceChildren(
      node("p", error.message, "empty"),
      action("重新读取", () => refresh(), "secondary"),
    );
    notice(error.message, true);
  } finally {
    if (version === generation) main.inert = false;
  }
}

async function receiveOrderLine(row) {
  const order = (await read("get_detail", { id: row.order_id })).record;
  const need = row.need_id ? (await read("get_detail", { id: row.need_id })).record : null;
  const values = await promptFields(
    "处理到货",
    { quantity: {}, arrived: {} },
    { quantity: row.quantity, arrived: row.quantity },
    ["quantity", "arrived"],
    row.name + " · 填写订购数量和累计到货数量。",
  );
  if (!values) return;
  const line = {
    id: row.id,
    revision: row.revision,
    ...values,
    status: Number(values.arrived) >= Number(values.quantity) ? "arrived" : "ordered",
  };
  if (need) line.expected_revision = need.revision;
  await write("update_order", { id: order.id, expected_revision: order.revision, changes: {}, lines: [line] });
}
async function editBusiness(row) {
  const which = row.kind === "order" ? "update_order" : "update_aftersale";
  const changes = await promptFields(
    names[which],
    config.tools[which][1].properties.changes.properties,
    {},
    [],
    "只填要更正的字段",
  );
  if (changes && Object.keys(changes).length)
    await write(which, { id: row.id, expected_revision: row.revision, changes });
}
function modal(title, content, readValue, confirm = "确定") {
  const dialog = el("dialog");
  const form = el("dialog-form");
  el("dialog-title").textContent = title;
  el("dialog-body").replaceChildren(...content);
  el("dialog-error").hidden = true;
  el("cancel").hidden = !readValue;
  el("confirm").textContent = readValue ? confirm : "关闭";
  return new Promise((resolve) => {
    function close(value) {
      dialog.close();
      resolve(value);
    }
    form.onsubmit = (event) => {
      event.preventDefault();
      try {
        close(readValue ? readValue() : true);
      } catch (error) {
        el("dialog-error").textContent = error.message;
        el("dialog-error").hidden = false;
      }
    };
    el("cancel").onclick = () => close();
    dialog.oncancel = (event) => {
      event.preventDefault();
      close();
    };
    dialog.showModal();
  });
}
async function show(title, content) {
  await modal(title, content);
}
function choose(title, choices, question) {
  const select = node("select");
  select.setAttribute("aria-label", title);
  choices.forEach(([label], i) => {
    const option = node("option", label);
    option.value = i;
    select.append(option);
  });
  return modal(title, [...(question ? [node("p", question)] : []), select], () => choices[select.value][1]);
}
function promptFields(title, properties, initial = {}, required = [], intro) {
  const controls = Object.entries(properties).map(([key, schema]) => {
    const choices = schema.enum || (schema.type === "boolean" ? [true, false] : null);
    const value = initial[key];
    const structured = ["object", "array"].includes(schema.type);
    let input;
    if (choices) {
      input = node("select");
      const empty = node("option", "请选择");
      empty.value = "";
      input.append(empty);
      choices.forEach((x) => {
        const option = node("option", format(x));
        option.value = String(x);
        input.append(option);
      });
    } else {
      input = node(structured ? "textarea" : "input");
      if (structured) input.placeholder = schema.type === "array" ? "JSON 数组" : "JSON 对象";
      if (schema.format === "date") input.type = "date";
      if (schema.type === "integer") input.inputMode = "numeric";
    }
    input.required = required.includes(key);
    if (value != null) input.value = structured ? JSON.stringify(value) : String(value);
    const label = node("label", config.labels[key] || key, "field");
    label.append(input);
    return { label, input, key, schema, choices, structured };
  });
  return modal(title, [...(intro ? [node("p", intro)] : []), ...controls.map((c) => c.label)], () => {
    const values = {};
    for (const { input, key, schema, choices, structured } of controls) {
      const value = input.value.trim();
      if (!value) continue;
      if (choices) values[key] = choices.find((x) => String(x) === value);
      else if (structured || schema.type === "integer") {
        try {
          const parsed = JSON.parse(value);
          const valid =
            schema.type === "integer"
              ? Number.isSafeInteger(parsed)
              : schema.type === "array"
                ? Array.isArray(parsed)
                : parsed && typeof parsed === "object" && !Array.isArray(parsed);
          if (!valid) throw new Error();
          values[key] = parsed;
        } catch {
          throw new Error("请核对字段格式：" + (config.labels[key] || key));
        }
      } else values[key] = value;
    }
    return values;
  });
}

const bytes = (data) => Uint8Array.from(atob(data), (char) => char.charCodeAt(0));
function save(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = node("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}
function base64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(new Error("无法读取图片：" + file.name));
    reader.readAsDataURL(file);
  });
}
function renderFiles() {
  const box = el("attachments");
  box.hidden = !files.length;
  box.replaceChildren(
    ...files.map((file, i) => {
      const remove = button((file.name || "截图") + " ×", () => {
        files.splice(i, 1);
        renderFiles();
      });
      remove.disabled = el("submit").disabled;
      remove.setAttribute("aria-label", "移除 " + (file.name || "截图") + " " + (i + 1));
      return remove;
    }),
    button("清除图片", () => {
      files = [];
      renderFiles();
    }),
  );
  box.lastElementChild.disabled = el("submit").disabled;
}
function addFiles(items) {
  if (el("submit").disabled) return;
  let skipped = 0;
  for (const file of items) {
    if (
      !["image/png", "image/jpeg", "image/webp"].includes(file.type) ||
      file.size > 12 * 1024 ** 2 ||
      files.length >= 12
    ) {
      skipped++;
    } else files.push(file);
  }
  renderFiles();
  if (skipped) notice("有 " + skipped + " 张图片未添加。最多 12 张 PNG、JPEG 或 WebP，每张不超过 12 MiB。", true);
}
async function finish(result) {
  while (result.status === "processing") {
    notice(result.summary);
    await new Promise((resolve) => setTimeout(resolve, 1000 * (result.retry_after_seconds || 2)));
    result = await api("get_operation", { request_id: result.request_id });
  }
  receipts.unshift(result);
  const success = ["ok", "completed", "replayed", "inspected"].includes(result.status);
  notice(result.summary, !success);
  if (success || result.status === "version_conflict") await refresh(false, true);
  return result;
}
async function write(name, args) {
  const request_id = args.request_id || crypto.randomUUID();
  try {
    return await finish(await api(name, { ...args, request_id }));
  } catch (error) {
    throw new Error(error.message + " 请求号 " + request_id);
  }
}

async function capture(event) {
  event.preventDefault();
  const text = el("input").value.trim();
  if (el("submit").disabled) return;
  if (!text && !files.length) return notice("请输入文字或添加图片", true);
  const intent = el("intent").value;
  const options = {
    text,
    intent,
    keep_evidence: el("keep").checked,
    auto_pickup: intent === "auto" && el("auto").checked,
  };
  if (!el("received-date").hidden && el("notice-date").value) {
    options.notice_date = el("notice-date").value;
    options.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  }
  el("submit").disabled = true;
  el("submit").textContent = "处理中…";
  el("input").readOnly = true;
  el("pick").disabled = true;
  renderFiles();
  notice("正在录入…");
  try {
    const image_refs = [];
    for (const file of files) {
      image_refs.push((await read("stage_image", { data: await base64(file) })).image_ref);
    }
    const result = await write("capture", { ...options, image_refs });
    if (["ok", "completed", "replayed", "inspected"].includes(result.status)) {
      el("input").value = "";
      files = [];
      el("composer").close();
      if (result.status === "inspected") await show("识别结果", [fields(result)]);
    }
  } finally {
    el("input").readOnly = false;
    el("submit").disabled = false;
    el("submit").textContent = "录入";
    el("pick").disabled = false;
    renderFiles();
  }
}

async function recordAction(choice) {
  const row = current;
  const key = { id: row.id, expected_revision: row.revision };
  if (row.kind === "pickup") {
    const changes =
      choice === "edit"
        ? await promptFields("更正取件通知", config.tools.update_pickup[1].properties.changes.properties, row)
        : { status: choice };
    if (changes) await write("update_pickup", { ...key, changes });
  } else if (row.kind === "need") {
    if (choice === "purchase") {
      const properties = Object.fromEntries(
        ["name", "quantity", "unit", "amount", "currency", "store", "pack_size"].map((key) => [
          key,
          config.line[key],
        ]),
      );
      const line = await promptFields(
        "本次实际买到",
        properties,
        { name: row.name, unit: row.unit, quantity: row.remaining, currency: "CNY" },
        ["name", "quantity", "unit"],
      );
      if (line)
        await write("record_purchase", { lines: [{ ...line, need_id: row.id, expected_revision: row.revision }] });
    } else {
      const changes =
        choice === "edit"
          ? await promptFields("修改购物需求", config.tools.update_shopping[1].properties.changes.properties, row)
          : { status: choice };
      if (changes) await write("update_shopping", { ...key, changes });
    }
  } else if (row.kind === "purchase") {
    const changes = await promptFields(
      "更正实购 · 只填要改的字段",
      config.tools.correct_purchase[1].properties.changes.properties,
    );
    if (changes && Object.keys(changes).length) {
      await write("correct_purchase", { purchase_line_id: row.id, expected_revision: row.revision, changes });
    }
  } else if (row.kind === "review") {
    await resolveReview(row, key);
  } else if (row.kind === "source") {
    await evidence(row.id);
  } else {
    await related();
  }
}

async function resolveReview(row, key) {
  if (row.missing_field === "need_id" && row.candidates?.length) {
    const results = await Promise.all(row.candidates.map((item) => api("get_detail", { id: item.id })));
    const options = results
      .filter((result) => result.status !== "not_found")
      .map((result) => {
        const item = checked(result).record;
        const label = [item.name, item.project, item.recipient, item.purpose, item.id].filter(Boolean).join(" · ");
        return [label, { action: "link", candidate_id: item.id, candidate_revision: item.revision }];
      });
    options.push(["清单外购买", { action: "new" }], ["忽略此项", { action: "ignore" }]);
    const choice = await choose("选择购物需求", options, row.question);
    if (choice) await write("resolve_review", { ...key, ...choice });
  } else if (row.missing_field === "confirmation") {
    if (await modal("核对商品或通知", [node("p", row.question)], () => true)) {
      await write("resolve_review", { ...key, action: "confirm" });
    }
  } else {
    const values = await promptFields(
      "核对商品或通知",
      { answer: { type: "string" } },
      {},
      ["answer"],
      row.question,
    );
    if (values) await write("resolve_review", { ...key, ...values, action: "confirm" });
  }
}

function recordGroup(row) {
  const group = node("section", undefined, "group");
  group.append(node("h2", rowTitle(row)), fields(row));
  if (row.kind === "source" || row.kind === "review") {
    group.append(
      button("查看凭证", async () => {
        const image = await evidenceImage(row.id);
        const previous = group.querySelector("img");
        if (previous) URL.revokeObjectURL(previous.src);
        previous?.remove();
        group.append(image);
      }),
    );
  }
  return group;
}
async function related() {
  const row = current;
  const result = await read("get_detail", { id: row.id, limit: 50 });
  const items = [...(result.items || [])];
  let at = result.cursor;
  while (at) {
    const part = await read("get_detail", { id: row.id, limit: 50, cursor: at });
    items.push(...part.items);
    at = part.cursor;
  }
  const groups = [result.record || row, ...items].map(recordGroup);
  await show("记录及关联", groups);
  for (const group of groups) {
    const image = group.querySelector("img");
    if (image) URL.revokeObjectURL(image.src);
  }
}
async function evidenceImage(id) {
  const result = await read("evidence", { id });
  const image = node("img");
  const fileType = { png: "image/png", webp: "image/webp", jpg: "image/jpeg" };
  image.src = URL.createObjectURL(
    new Blob([bytes(result.data)], {
      type: fileType[result.name.split(".").at(-1)] || "image/png",
    }),
  );
  image.alt = "来源凭证";
  return image;
}
async function evidence(id) {
  const image = await evidenceImage(id);
  const group = node("section", undefined, "group");
  group.append(image);
  await show("来源凭证", [group]);
  URL.revokeObjectURL(image.src);
}
async function timeline() {
  const items = await pages("get_timeline", { id: current.id });
  const groups = items.map((item) => {
    const group = node("section", undefined, "group");
    group.append(node("h2", item.at + " · 版本 " + item.revision), fields(item, ["before", "after"]));
    if (item.reversible)
      group.append(
        button("撤销此项", async () => {
          el("confirm").click();
          await write("undo_operation", { operation_id: item.operation_id, effect_id: item.effect_id });
        }),
      );
    return group;
  });
  await show("修改经过", groups.length ? groups : [node("p", "暂无修改记录")]);
}
const names = {
  update_order: "登记或修改订单",
  record_payment: "登记或更正付款",
  update_aftersale: "登记或修改售后",
  link_records: "关联记录",
  set_product_packaging: "登记包装装量",
  set_product_preference: "登记型号偏好",
  set_restock_rule: "设置补货条件",
  compare_offers: "比较报价",
  reconcile_order: "核算订单",
  get_operation: "按请求号查回执",
  resolve_review: "处理核对项",
};
async function business(name, initial = {}) {
  const [, schema, writes] = config.tools[name];
  const properties = Object.fromEntries(
    Object.entries(schema.properties).filter(([key]) => !writes || key !== "request_id"),
  );
  const args = await promptFields(names[name], properties, initial, schema.required);
  if (!args) return;
  if (writes) await write(name, args);
  else {
    const result = await api(name, args);
    await show(names[name], [fields(result)]);
  }
}
async function receiptLog() {
  await show(
    "本次工作台回执",
    receipts.length
      ? receipts.map((receipt) => {
          const group = node("div", undefined, "group");
          group.append(node("h2", receipt.summary), fields(receipt, ["request_id", "items"]));
          return group;
        })
      : [node("p", "本次尚未录入。")],
  );
}

function pickFile(title, accept) {
  const input = node("input");
  input.type = "file";
  input.accept = accept;
  input.required = true;
  input.setAttribute("aria-label", title);
  return modal(title, [input], () => input.files[0]);
}
async function backup() {
  notice("正在备份…");
  const result = await read("backup");
  notice("已备份 " + result.name);
  if (await modal("备份完成", [node("p", result.name)], () => true, "下载副本")) {
    const response = await post("/backup/download", JSON.stringify({ name: result.name }));
    if (!response.headers.get("Content-Type")?.startsWith("application/zip")) {
      throw new Error((await response.json()).summary);
    }
    save(await response.blob(), result.name);
  }
}
async function restore() {
  const result = await read("backups");
  const name = await choose("选择备份", [...result.items.map((name) => [name, name]), ["从文件选择…", "upload"]]);
  if (!name) return;
  let preview;
  notice("正在验证备份…");
  if (name === "upload") {
    const file = await pickFile("选择物序备份", ".zip");
    if (!file) {
      notice("已取消恢复");
      return;
    }
    preview = checked(await (await post("/backup/upload", file, "application/zip")).json());
  } else preview = await read("restore", { name });
  const count = Object.keys(preview.manifest.files).length - 1;
  if (
    await modal(
      "确认恢复备份",
      [node("p", "恢复至 " + preview.manifest.at + "，包含数据库和 " + count + " 份凭证。当前状态会先备份。")],
      () => true,
      "恢复",
    )
  ) {
    const result = await read("restore", { name: preview.name || name, fingerprint: preview.fingerprint });
    notice(result.summary);
    await refresh(false, true);
  } else notice("已取消恢复");
}
function template() {
  save(
    new Blob(["\uFEFF" + config.headers.join(",") + "\n"], { type: "text/csv;charset=utf-8" }),
    "物序导入模板.csv",
  );
}
async function csvImport() {
  const file = await pickFile("选择 CSV 文件", ".csv,text/csv");
  if (!file) return;
  const kind = await choose("选择导入类型", [
    ["购物需求", "shopping"],
    ["实购", "purchase"],
  ]);
  if (!kind) return;
  const preview = await read("preview_import", { csv: await file.text(), kind });
  const items = await pages("get_detail", { id: preview.preview_id });
  const classification = { new: "新增", duplicate: "重复", conflict: "冲突", needs_review: "待核对" };
  const controls = items.map((row) => {
    const label = node("label", undefined, "check");
    const input = node("input");
    input.type = "checkbox";
    input.checked = row.classification === "new";
    input.disabled = !input.checked;
    label.append(
      input,
      "第 " +
        row.row +
        " 行 · " +
        classification[row.classification] +
        " · " +
        (row.data.name || "") +
        " " +
        (row.reason || ""),
    );
    return { label, input, index: row.row };
  });
  const selected = await modal(
    "选择要导入的新增行",
    controls.map((c) => c.label),
    () => controls.filter((c) => c.input.checked).map((c) => c.index),
    "导入",
  );
  if (selected?.length) await write("commit_import", { preview_id: preview.preview_id, rows: selected });
}
async function csvExport(existing) {
  let id;
  if (existing) {
    const result = await read("downloads");
    if (!result.items.length) {
      notice("暂无可领取的导出");
      return;
    }
    id = await choose(
      "领取已有导出",
      result.items.map((item) => [item.id + " · " + item.expires, item.id]),
    );
  } else id = (await read("export_records")).download_ref;
  if (!id) return;
  const data = await read("download", { id });
  save(new Blob([bytes(data.data)], { type: "text/csv;charset=utf-8" }), "物序购物明细.csv");
  notice("已准备购物明细下载");
}

async function start() {
  if (!token) throw new Error("请从物序托盘菜单打开工作台。");
  config = await read("workbench");
  const links = [
    ["home", "主页"],
    ["queue", "待办"],
    ["history", "记录与复盘"],
    ["catalog", "全部功能"],
  ];
  for (const [page, label] of links) {
    const b = button(label, () => (page === "queue" ? queue() : go({ page })));
    b.dataset.page = page;
    el("nav").append(b);
  }
  el("finder").append(icon("search"), node("span", "搜索功能与记录"), node("kbd", "Ctrl K"));
  on("finder", "click", find);
  on("brand", "click", (ev) => {
    ev.preventDefault();
    return home();
  });
  window.addEventListener(
    "popstate",
    handle((ev) => go(ev.state || { page: "home" }, true)),
  );
  document.addEventListener(
    "keydown",
    handle((ev) => {
      if (ev.ctrlKey && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        if (!document.querySelector("dialog[open]")) return find();
      }
    }),
  );
  for (const [key, label] of modes) {
    const n = button(label, () => chooseMode(key));
    n.dataset.mode = key;
    el("tabs").append(n);
  }
  on("close-capture", "click", () => el("composer").close());

  on("capture", "submit", capture);
  on("input", "keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      el("capture").requestSubmit();
    }
  });
  on("input", "paste", (event) => {
    const images = Array.from(event.clipboardData.files).filter((file) => file.type.startsWith("image/"));
    if (images.length) {
      event.preventDefault();
      addFiles(images);
    }
  });
  for (const event of ["dragover", "drop"]) {
    el("capture").addEventListener(event, (e) => {
      if (!e.dataTransfer.types.includes("Files")) return;
      e.preventDefault();
      if (event === "drop") addFiles(e.dataTransfer.files);
    });
  }
  on("pick", "click", () => el("files").click());
  on("files", "change", () => {
    addFiles(el("files").files);
    el("files").value = "";
  });
  on("refresh", "click", () => refresh());
  on("receipts", "click", receiptLog);
  state = history.state || { page: "home" };
  await refresh();
}

start().catch((error) => {
  el("main").replaceChildren(node("p", error.message, "empty"));
  notice(error.message, true);
});
