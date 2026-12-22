# 江苏智能事件派单 → 运维单位微信群 RPA 推送 agent

智能事件研判派单提交后，后端按站点解析所属运维单位、把派单通报写入待发
队列；本 agent 在 Windows 电脑上常驻轮询队列，用
[wechatauto-replica](https://github.com/fanyuantaier/wechatauto-replica)
驱动**微信 4.x 电脑版**把派单文字发进对应运维单位的个人微信群（UIA 热激活 +
混合驱动，非注入 hook）。

```
服务器后端                                        本机（Windows + 微信4.x电脑版）
派单文案 → pending/*.json（含 target_group）◄────  GET  /api/jiangsu-wechat-push/pending?caps=attachments
                                        ────────►  PersonalWeChatGUI.send_msg(文案, who=target_group)
                                        ────────►  GET  /media/{id}/{序号} → send_image
                                        ────────►  GET  /attachment/{id}/{序号} → send_file
                                        ────────►  POST /api/jiangsu-wechat-push/ack
```

## 多群路由

不同站点归属不同运维单位、按运维单位建微信群：

1. 站点→运维单位：本地 ODS 同步表解析
   （`jiangsu_ods.bsd_usergroup_station.stationcode` →
   `bsd_usergroup.groupcode/institutionname`，班组归属单位）。
2. 运维单位→微信群：线下运营配置，存后端 data registry 的
   `jiangsu_wechat_push/config.json`（不入库）：

   ```json
   {
     "enabled": true,
     "unit_groups": {
       "江苏苏力": {"group_name": "江苏苏力运维群"},
       "武汉天虹": {"group_name": "武汉天虹运维群"}
     }
   }
   ```

3. 解析链上任一环缺失（未启用/站点查不到单位/单位未配群/多单位歧义），
   后端明确跳过并在派单响应 `wechat_push.reason` 里给原因，不兜底乱发。
4. 队列消息顶层 `target_group` 为目标群名；agent 未读到时回落本机
   `config.toml` 的 `group_name`（默认群）。wechatauto 的会话切换按群名
   动态执行（搜索框定位），不同群交替发送自动重搜；**群名必须全库唯一**
   并建议置顶。

仅发不收（群里 @机器人 不会触发任何动作）。整个目录拷到其他电脑即可重新部署。

## 环境要求

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（需有桌面会话，不能跑在 Windows 服务/Session 0） |
| Python | 3.11+（本机 3.13 实测通过） |
| 微信电脑版 | **个人微信 4.x**（4.2.0.12 实测发送通过；不建议也不需要装 3.9.x，见下） |
| 微信号 | **专用小号**（实名、有一点正常使用记录），不要用任何人的主号；小号需已加入全部目标运维群 |

> 窗口识别只接受进程名 `Weixin.exe` 的个人微信主窗；企业微信 `WXWork.exe`
> 即使标题包含"微信"也会被排除，不会被恢复、置前或用于发送。

> **为什么不用微信 3.9.x + 老版 wxauto？** 2025 年 10 月起腾讯对新设备/新号
> 登录 3.9.x 拦截（提示版本过低），绕过法随时失效；开源 wxauto/wxauto4 主线
> 也分别只适配 3.9.x / 4.0.x。wechatauto-replica 明确适配 4.1.12+ 并持续维护，
> 是当前 4.x 客户端的现实解。

## 服务端准备（一次性）

1. 后端 `.env`（江苏实例 `backend/.env.jiangsu-ops`）追加并重启 web：

   ```bash
   MACHINE_API_PREFIX=/api/jiangsu-wechat-push
   MACHINE_ACCESS_TOKEN=<随机串>   # python -c "import secrets; print(secrets.token_urlsafe(24))"
   ```

   这是共享层的部署级机器令牌（见 `backend/docs/project-ownership.md`）：中间件按
   前缀放行带 Bearer 令牌的 GET/POST，路由层复核同一令牌。两个值缺省为空 =
   接口整体禁用（安全默认）。前缀是部署级单值，同一后端再接其他机器令牌
   agent 时要共用 `MACHINE_API_PREFIX`。
2. data registry 下建 `jiangsu_wechat_push/config.json`（见上文多群路由），
   `enabled: false` 或缺文件 = 不推送（派单正常、推送跳过）。
3. 线下运营：按运维单位建群、拉小号入群、群名唯一并置顶。

## 本机部署步骤

1. 把整个 `rpa_wechat_pusher/` 目录拷贝到目标电脑。
2. 运行 `install.bat`（创建 `.venv` 并安装依赖；wechatauto-replica 以
   `--no-deps` 安装以跳过 winsdk，原因见「常见问题」）。
3. 编辑 `config.toml`：填后端 `base_url`、`token`，`group_name` **先填
   `filehelper`（文件传输助手）用于验证**。
4. 微信电脑版登录小号（保持主窗口打开）。
5. 验证微信发送链路（消息发到文件传输助手，只有自己可见）：

   ```bat
   .venv\Scripts\python agent.py --test "江苏派单推送测试消息"
   .venv\Scripts\python agent.py --test-file C:\path\to\测试报告.docx
   ```

   文件传输助手里收到文本与文件即环境 OK。
6. 把 `config.toml` 的 `group_name` 改成默认群名（在微信里置顶该群、
   确保群名唯一），再跑一次 `--test` 实发一条到群里确认。
7. 验证后端链路（不实发）：

   ```bat
   .venv\Scripts\python agent.py --dry-run
   ```

8. 配置登录自启（两者都放 shell:startup 快捷方式，目标均为
   `.venv\Scripts\pythonw.exe`，无窗口运行）：
   - `pythonw.exe agent.py`（工作目录本目录）→ 常驻推送；
   - `pythonw.exe watchdog.py`（工作目录本目录）→ 看门狗，每 10 分钟
     检查 agent：进程缺失则拉起；进程在但存活心跳
     （`data/agent_liveness` mtime，agent 每轮轮询/每条消息处理前刷新）
     超过 10 分钟未更新则判定冻结，杀进程树后拉起新实例。

## 运行注意事项（都是实测坑）

- **微信主窗口最小化/隐藏恢复**：可最小化到任务栏或关闭到托盘；agent 会在
  实际发送前严格识别 `Weixin.exe` 主窗，先恢复再按恢复后的尺寸校验，恢复结果
  写入 `agent.log`。不要多开个人微信；企业微信窗口始终不参与。
- **显示器"关屏幕"与"断电"是两回事**：系统电源计划的关闭显示器/DPMS 待机
  不影响推送；但**显示器物理断电/拔线**会触发 Windows 热插拔检测，系统立即
  降级到小分辨率虚拟显示并压缩重排所有窗口——微信主窗被压小后低于布局
  驱动可用阈值，agent 全部拒发。恢复上电后窗口也不会自动还原。agent 已内置
  自愈：主窗身份正确但尺寸过小时发送前自动调大到标准尺寸再复查。无人值守机
  建议用电源计划关屏而不是断显示器电源。
- **电脑不能睡眠**；如通过远程桌面操作，断开 RDP 会停掉 UI 自动化
  （远程场景用 `tscon <会话id> /dest:console` 把会话切回控制台再断开）。
- **发送那几秒会占用真实的鼠标键盘**：wechatauto 的发送是"微信置顶抢焦点
  → 点击输入框 → Ctrl+A 清空 → 写剪贴板 Ctrl+V 粘贴 → 点发送"的真输入序列，
  单条约 3~8 秒（多群交替时含一次搜索框定位会略长）。期间用户动鼠标/打字会
  互相干扰（鼠标被抢、微信被拽到前台，剪贴板内容会被派单文案覆盖）；撞上时
  该条按失败自动重试，消息不丢不重。**正式部署建议专用机或虚拟机**，
  共用机请知晓此体验。
- **不能锁屏/注销**：真输入注入无法到达锁屏后的微信窗口，发送会失败；
  消息保留在队列，解锁后 agent 自动补发。电源计划设置为不睡眠、从不锁定。
- **剪贴板会被占用**：每条消息发送都经过剪贴板，发送后剪贴板内容是派单文案。
- **多群发送限速**：多群交替发送时每条都含一次会话切换，连续大批量派单
  会拉长发送序列并增加风控暴露面；当前派单为人工触发、天然低频，无需额外
  限流，若未来接自动告警批量推送需先评估发送节奏。
- 首次发送前 wechatauto 要做一次布局校准（约 2 秒），属正常。
- 发送失败重试耗尽后回执 `failed`，后端累计 3 次即归档停发（`failed/` 目录），
  避免故障期间无限刷群；处理完故障后需人工在群里补发。

## 报告附件与升级顺序

- 队列消息里 `media` 只放证据附图；报告等文档走并列的 `attachments`
  字段（`{path, filename, mime}`），web 侧由
  `GET /attachment/{消息id}/{序号}` 下发（扩展名白名单 docx/pdf、
  仅 data registry 内、单文件 ≤50MB），agent 下载后用
  `PersonalWeChatGUI.send_file` 以文件消息发群。
- agent 拉取 `/pending` 时带 `caps=attachments` 上报能力。**旧版 agent
  不带该参数，后端会把带附件的消息留在 pending 不下发**——文本会晚发但
  附件不会被静默丢掉；升级新版 agent 后自动补发。
- 双端升级顺序：**先升级本机 agent（新版对旧后端天然兼容，附件字段为空
  即跳过），再升级后端 web/worker**，最后重启 agent 与看门狗。顺序反了
  会出现"后端已产生附件消息、旧 agent 不能发"的积压窗口（消息不丢，
  但通报会延迟）。

## 日常检查与排障

- 后端侧：管理员登录浏览器访问 `/api/jiangsu-wechat-push/status`
  （或带 `Authorization: Bearer <token>`），看 `pending_count`（积压）、
  `failed_count`、`agent.last_seen_at`（agent 心跳，agent 在线即持续刷新）。
- 派单侧：派单接口响应的 `wechat_push` 字段即推送受理回执
  （`queued`/`skipped`+原因/`failed`），排查"为什么没发群"先看它。
- 本机侧：`data/agent.log`；看门狗日志 `data/watchdog.log`。
- **看门狗（watchdog.py）**：登录自启，每 10 分钟检查 agent——进程缺失则
  无窗口拉起（覆盖误关窗口、被杀、偶发崩溃）；进程在但心跳
  `data/agent_liveness` 超过 10 分钟未更新则判定冻结（UIA/网络调用挂死），
  杀进程树后拉起新实例。杀毒软件（尤其 360 主动防御）
  可能把 wechatauto 的内存操作判定为威胁而终止 python 进程——请把
  `.venv\Scripts\pythonw.exe`、`python.exe`、本目录和微信安装目录加入
  安全软件白名单，否则看门狗会陷入"拉起-被杀"循环（日志可辨）。
- **单实例锁**：agent 启动时占用 `127.0.0.1:47615`，重复启动会立即退出
  （防止双实例同时拉取导致重复发群）。

| 现象 | 处理 |
|---|---|
| 401 token 不正确 | 核对 config.toml 与后端 `.env` 的 token |
| 403 wechat_push_disabled | 后端 `.env` 未配置 prefix/token，或漏重启 web |
| 派单响应 wechat_push.skipped: operation_unit_not_found | 站点在 ODS 无班组责任记录，核对 `bsd_usergroup_station` 同步 |
| 派单响应 wechat_push.skipped: wechat_group_not_configured | 运维单位未配群名，补 `jiangsu_wechat_push/config.json` |
| 派单响应 wechat_push.skipped: operation_unit_ambiguous | 站点命中多个运维单位（配置歧义），人工核对班组责任数据 |
| 初始化微信失败 / 找不到主窗口 | 新版会自动恢复关到托盘的个人微信主窗；仍失败时查微信是否登录、桌面是否锁屏，以及日志中的隐藏窗口恢复结果 |
| 发送失败：找不到会话 | 群名不唯一或不在会话列表，置顶目标群 |
| 心跳有但积压上涨 | 微信掉线或窗口不可用，看 agent.log |
| agent.log 出现 "已有 agent 实例在运行" | 已有常驻实例，正常退出无需处理；确认只需一套自启（快捷方式 + 看门狗） |
| agent 反复消失 | 查安全软件白名单（见上），看门狗日志有拉起记录 |

## 常见问题

- **winsdk 报错（No module named 'winsdk'）？** wechatauto 的 OCR 兜底依赖
  winsdk，而 Python 3.11+ 官方无预编译 wheel。本目录 `winsdk_shim/` 把
  `winsdk.windows.*` 转发到现代 pywinrt 包（`winrt-*`，由 requirements.txt
  安装），agent 启动时自动挂载，OCR 兜底可用——无需再处理。
- **agent 偶发冻结，看门狗反复杀拉？** 个别机器的 WinRT OCR 调用
  （`BitmapDecoder.create_async`）会无限阻塞事件循环；处理：`config.toml`
  的 `[wechat]` 段加 `enable_ocr = false`（发送仅用 UIA，失败照常走重试与
  回执）后重启 agent。
- **微信自动升级到 4.3+ 会失效吗？** wechatauto 依赖微信内部布局与无障碍
  闸门特征，大版本更新可能需要等它适配；因此**关闭微信自动更新**，
  升级前先在 `--test` 模式验证。
- **能不能发图片/文件/@所有人**：图片与文件均已支持——附图走
  `GET /media/{id}/{序号}` + `PersonalWeChatGUI.send_image`；报告文档走
  `GET /attachment/{id}/{序号}` + `PersonalWeChatGUI.send_file`（微信按文件
  消息展示，保留原文件名）。单项失败不影响文本与其余附图/附件，回执
  detail 会记"附图 N/M 张成功；附件 K/L 份成功"。@所有人 为二期计划。
- **换一台电脑部署**：整目录拷贝 → 重跑 install.bat → 新填 config.toml →
  重复「本机部署步骤」4-8。注意同一时刻只应有一个 agent 拉同一后端。
- **与人在用电脑冲突怎么办**：RPA 发送靠真鼠标键盘，无法后台化。三个层级：
  ①共用机可接受——派单低频、单条仅数秒，撞上会自动重试；②一台物理机彻底
  互不干扰的正解是**虚拟机**（VMware/Hyper-V 里跑 Windows + 微信 + agent，
  宿主机正常办公）；③商用后台模式（wxautox4 付费授权）不在本方案内。
