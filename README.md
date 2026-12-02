# 物序

Windows 本机购物工作台。桌面与 CuteDuck 可通过同一本机服务管理待买、取件、订单、实购与退款。图片在本机使用随包的 RapidOCR 中文模型识别。

## 使用

解压完整的 `dist/Wuxu-Windows-x64.zip`，双击 `Install.cmd` 创建当前用户的桌面快捷方式。也可直接运行解压目录的 `Wuxu-Desktop.exe`。物序在默认浏览器打开本机 HTML 工作台。关闭网页后，物序留在 Windows 通知区域。右键托盘图标可打开网页或退出工作台，也可双击图标重新打开。图标可能收在任务栏右侧的隐藏图标菜单中。安装目录需要同时保留 `_internal`。安装、运行和识别均可离线。启动时自动建立 `I:\data\Wuxu`。数据管理可查看实际路径、导出 CSV、备份及按截止时间恢复。恢复前会自动保存当前快照。程序接收本人提供的材料和确认结果。

在主页或详情页的“录入材料”选择购物清单、取件通知、愿望、实购小票或订单，粘贴文字或最多 12 张图片，按 Enter 录入，Shift+Enter 换行。可勾选长期存凭证。在自动模式下，勾选“识别出取件通知时录入”才会将明确的取件通知存入待取。资料不清时在“待核对”中逐项回答。从“修改经过”选回执可撤销对应效果。通过“全部功能”登记订单行、付款、售后等结构化信息。

**订单截图**　在“订单”中粘贴拼多多、淘宝或京东截图。平台标题、订单号、商品行和实付款分开读取。商品单价与件数同时可见时可计算行金额。裁掉平台名的截图仍可录入，平台留空。多张图的平台或订单号冲突时，工作台会列出待核对材料；可以逐单提交。

**取件通知**　在“取件通知”中粘贴短信、物流页或柜机通知。待取件详情分别显示承运商、站点、取件地址和完整码。例如中国邮政投到丰巢柜，仍可按“中国邮政”或具体地址查找。通知写明扫码或凭身份证领取且能定位包裹时，工作台显示该取件方式。只看到柜号、运单号、手机尾号或被遮挡的码时，可在“待核对”补齐已到站包裹的信息。

安装程序会登记当前用户的按需启动任务“Wuxu Local Service”，由工作台或 MCP 在连接时启动。它使用当前用户的普通权限，没有登录或定时触发器。便携版可在首次使用前打开一次工作台，以便它独立承接耗时任务。

0.3.0 将出门清单设为主页。点击包裹或待买物品进入待办与详情，宽屏并排显示功能、记录和详情，窄屏优先显示详情。取件卡按期限排序，今天到期或已过期的包裹以黄色提示。录入旧通知时请调整通知日期。按 Ctrl+K 查找功能或搜索记录，也可按地点筛选。

0.2.1 修复了双击快捷方式时的托盘启动错误。

0.2.0 起，物序使用浏览器界面，程序、快捷方式、托盘和网页标签采用同一图标。关闭托盘会结束网页工作台，MCP 仍可连接共享的本机服务。

## CuteDuck 与其他 MCP 客户端

0.1.3 修复了小票补核重复计费、按订单复盘漏计和跨单位抵扣。更换待买单位时若历史包装无法换算，先登记包装装量，再提交修改。同名需求可在桌面按项目和收件人选择。恢复备份后请重新读取当前记录版本再编辑。新版 ZIP 备份包含撤销历史引用的长期凭证；旧备份遗漏的历史凭证需要从原设备找回。

0.1.1 修正了中文数量、部分实购的金额核对以及清单翻页期间的变化查询。升级后，首次携带旧版变更游标查询会返回当前完整清单，之后沿用新返回的游标即可。订单核对返回 `partial_line_ids` 提示仍按原订单金额计算的商品行；遇到历史混币记录时，`currency_conflict_ids` 会列出需要核实的行。

安装生成的 `mcp.local.json` 提供当前用户的可执行路径。源码目录也提供 `mcp.example.json`。在宿主已有的 stdio MCP 配置中登记物序，将命令指向 `Wuxu.exe`，参数设置为 `mcp`。可从任意工作目录启动。双方读取相同数据盘。相同信任范围使用固定的 `WUXU_CALLER`（默认 personal），独立来源使用不同名称。身份由启动配置指定。接入 QQ 时，宿主负责核验发件人、明确本次意图，并将授权图片字节传给 stage_image。

1. 调用 `wuxu_get_capabilities` 或 `tools/list` 查看当前 32 个接口、必填字段和限制。所有金额是最小货币单位整数，例如 19.90 元填 1990、CNY。数量可用十进制字符串。未报出的金额留空。
2. 购物录入示例为 `{"request_id":"qq-event-17","intent":"shopping","text":"七号电池两盒、洗衣液一瓶"}`，传给 `wuxu_capture`。保存本人 QQ 事件号可用 `source_event`。再次送达相同事件可查回原回执。
3. 根据清单的 ID 和 revision 调用 `wuxu_record_purchase`。示例行是 `{"name":"七号电池","need_id":"清单返回的ID","expected_revision":1,"quantity":"1","unit":"盒"}`。改价使用 `wuxu_correct_purchase`，只填写变更字段。各次动作需各自稳定的 request_id。遇到 version_conflict 先读取当前值。撤销可指定 operation_id 及 effect_id。
4. 图片通过 `wuxu_stage_image` 传 Base64，单张上限 12 MiB。按原有顺序提交 image_refs。只问内容使用 inspect_input。写入图片或确认 CSV 导入先取得 processing，再按原请求号用 get_operation 查回。同一权限范围可跨会话续办。短回执的明细用 get_detail 分页。
5. get_brief 返回出门清单、snapshot_id 和 change_cursor。后续查询复用原过滤条件取得新增、变化与移出项。按“第二个拿了”操作时传用户看到的 snapshot_id 与从 1 开始的 position。分页查询传原条件、cursor 和 limit。
6. 办理购物使用标准化工具参数。核对项的 missing_field、next 和当前版本用于接着回答。预览 CSV 有新增、重复、冲突和待核对四类，get_detail 分页展开 preview_id 后只选择新增行。下载引用在同身份工作台的“领取已有导出”中取回。

## 开发与验证

使用 64 位 Windows、Python 3.12 和 uv。在仓库目录执行以下 PowerShell 命令。

```powershell
uv sync --frozen --group build --python 3.12
.venv/Scripts/python main.py desktop
.venv/Scripts/python main.py status
.venv/Scripts/python -m unittest discover -s tests -v
./build.ps1
.venv/Scripts/python tests/verify_windows.py --exe dist/Wuxu/Wuxu.exe
```

自动化验证使用临时目录。`WUXU_TEST_DATA_DIR` 可显式指定独立的绝对测试路径。默认生产路径固定为 `I:\data\Wuxu`，启动失败会返回存储错误。备份 ZIP 包含一致的 SQLite 快照、长期凭证和 SHA-256 清单。恢复会废止预览、短期图片引用和清单游标，恢复点之后的已知请求需重新核对。

Windows 联调脚本可追加 `--cuteduck K:/main/repository/cuteduck` 通过本机 CuteDuck 的 McpBridge 调用物序。自动样张覆盖印刷体取件通知、长图、JPEG 和 WebP、多图订单及无关小票。真实手机 QQ 会话和本人手写样张需要单独验收。

服务仅监听 127.0.0.1，端口及本机认证材料用 Windows 当前用户 DPAPI 保护。服务随首个客户端启动，关闭工作台后可继续通过 stdio 办理。运行日志仅记故障类别。暂存图限时两小时，核对裁图最多七天，长期凭证由本人选择保存。打包使用 PyInstaller、Qt for Python、RapidOCR、ONNX Runtime 和 PP-OCRv4 模型，版本见 uv.lock。
