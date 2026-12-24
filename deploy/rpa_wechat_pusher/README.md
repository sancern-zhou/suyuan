# 微信群 RPA 推送 agent（一个 agent 轮询多个后端）

常驻轮询多个后端的待发队列，用 wechatauto 驱动**个人微信 4.x 电脑版**，把告警通报、
派单通报（文字、证据附图、报告附件）发进指定微信群。仅发不收。许昌站点告警和江苏
智能事件派单目前由同一个 agent 推送。

```
后端 A（许昌站点告警）    后端 B（江苏智能事件派单）   …
   pending 队列 ◄──────────── agent（本机常驻，单实例）───────────► 微信 4.x 电脑版（已登录）
   GET  {prefix}/pending?caps=attachments      各后端交替取消息、顺序发送
   POST {prefix}/ack                            按后端回执 sent / failed
```

## 为什么是一个进程轮询多个后端

发送靠真鼠标键盘和剪贴板。每个后端各跑一个 agent 时，两个进程会抢同一个微信窗口，
撞上时会把一方的文案粘进另一方的群；单实例锁（本机端口）和看门狗也只认一个 agent。
合并成一个进程后，所有消息经同一个微信会话按顺序发出。

代价是发送串行：一边在发带多张附图的长消息时，另一边要等。告警是每 5 分钟一批、派单
是人工触发，实际影响很小。

## 目录内容

| 文件 | 作用 |
|---|---|
| `agent.py` | 主程序（轮询、发送、回执、单实例锁） |
| `wechat_gui.py` / `wechat_window.py` | 个人微信主窗口识别与隐藏恢复 |
| `watchdog.py` | 看门狗，每 10 分钟巡检 agent |
| `control.py` | 启停、状态、登录自启（`run-*.bat` 调用它） |
| `check_environment.py` | 环境自检，不发消息 |
| `migrate_legacy_config.py` | 旧版单后端配置一次性升级 |
| `winsdk_shim/` | 把 winsdk 调用转发到 winrt（OCR 兜底用） |
| `_python.bat`、`run-*.bat` | 用包内 `runtime\` 启动的各操作入口（离线便携包用） |
| `install.bat`、`start_agent.bat`、`requirements.txt` | 虚拟环境部署方式 |
| `config.example.toml` | 带注释的配置样例；`config.toml` 是目标机实际配置，含令牌，不入库 |
| `tests/` | 单元测试，全部用替身，不碰真实微信与真实后端 |

除业务源码外不要改 `runtime/`。`runtime\python.exe -I 脚本.py` 是离线便携包统一的运行
方式（`_python.bat` 就是这一行）。

## 配置

每个后端一段 `[[backend]]`，完整样例见 `config.example.toml`。

| 字段 | 说明 |
|---|---|
| `name` | 名字，只用于日志、`--backend` 选择和已发送标记，同一文件内不能重复 |
| `base_url` | 后端部署地址，如 `http://host:port/suyuan/` |
| `token` | 推送令牌，`Authorization: Bearer` 携带；各后端的环境变量名不同，见下文 |
| `prefix` | 推送接口前缀，agent 请求 `{base_url}{prefix}/pending`、`/ack`、`/media`、`/attachment`、`/status` |
| `group_name` | 默认微信群名，消息未带 `target_group` 时发到这里 |
| `message_prefix` | 加在每条消息前的前缀；文案已以「【」开头时不再叠加 |

`[wechat]` 只剩 `enable_ocr`（默认 `true`，OCR 兜底开关）。`[agent]` 段：
`poll_interval_seconds`（默认 15）、`send_retry`（2）、`send_retry_delay_seconds`（3）、
`http_timeout_seconds`（10）、`autostart_shortcut`（登录自启快捷方式的文件名，缺省
「微信群推送agent-看门狗.lnk」）。

agent 只在启动时读配置，改完要重启。缺字段、重名、令牌没填都会在启动时明确报错，
不会带着错配置去发群。

### 多群路由

消息顶层带 `target_group` 时，agent 按它切换会话发送；未带时发该后端的默认群。江苏
按站点解析运维单位、按单位建群，靠的就是这个字段。**群名必须全库唯一**并建议置顶，
否则搜索框定位会找错会话。

### 各后端的准备

- **许昌**：后端 `.env` 配置 `XUCHANG_WECHAT_PUSH_TOKEN`，agent 的 `prefix` 填
  `/api/xuchang-wechat-push`。
- **江苏**：后端 `.env.jiangsu-ops` 配置 `MACHINE_API_PREFIX=/api/jiangsu-wechat-push` 与
  `MACHINE_ACCESS_TOKEN`（部署级机器令牌，缺省为空即接口禁用），并在 data registry 建
  `jiangsu_wechat_push/config.json` 配置运维单位到微信群的映射。base_url 二选一：
  内网 `http://11.54.200.200:5175`（推送机连 VPN），或外网入口
  `http://sdwan.suncereltd.cn:26013/suyuan/`（机器令牌接口已在外网 8183 的
  `/suyuan/api/jiangsu-wechat-push/` 放行，无需 VPN）。细节见江苏分支的
  `projects/jiangsu-ops/rpa_wechat_pusher/README.md`。

## 目标机要求

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10/11 64 位；必须有已登录的交互桌面（不能作为 Windows 服务运行） |
| 微信 | 个人微信 4.x，4.2.0.12 起实测发送通过（许昌推送机当前为 4.2.1.11）；在微信设置里关闭自动升级 |
| 微信账号 | 已在全部目标群里的账号；**正式使用建议专用号**。注意一个微信客户端只能登一个号，多个后端只能共用这个账号发 |
| 网络 | 能访问 `config.toml` 里每个后端的地址 |
| 桌面 | 不能锁屏、不能睡眠；关屏幕不影响 |
| 安全软件 | 若装了 360 等，必须加白名单（见「运行注意事项」） |

## 部署

两种形态，源码相同：

- **离线便携包**（给目标机的推荐方式）：本目录源码 + `runtime/`（便携 Python 3.13.9 +
  全部依赖 + VC++/MFC 运行库）+ `MANIFEST.sha256`。目标机不需要安装 Python、不需要
  pip、不需要联网下载依赖。随包运行时与清单由打包机上的脚本生成，未随仓库入库。
- **虚拟环境**：运行 `install.bat` 创建 `.venv` 并安装依赖（机器上有多个 Python 版本时
  先 `set PYTHON=py -3.12` 指定）。日常操作直接调用
  `.venv\Scripts\python control.py start|stop|restart|status`，`run-*.bat` 只适用于便携包。

### 部署步骤（便携包）

1. **解压**到本地磁盘，放在当前用户可写的位置，不要放在 U 盘或网络盘。目录名没有要求。
   如果压缩包是经微信、浏览器等下载来的，解压前先右键压缩包 → 属性 → 勾选「解除锁定」，
   否则解压出来的脚本每次双击都会弹 Windows 安全提示。
2. **登录微信**电脑版，确认账号已在目标群；微信窗口最小化或收到托盘都可以。
3. 双击 `run-environment-check.bat`。它会逐项检查运行时、包完整性、依赖、OCR、微信、
   电源、配置和**每个后端**的连通，全程不发送任何消息。有 `[FAIL]` 先处理；`[WARN]`
   是需要知晓的降级或注意事项。
4. **先用文件传输助手验证微信发送**：`edit-config.bat` 把第一个后端的 `group_name` 改成
   `"filehelper"`，保存后 `run-test.bat`。文件传输助手里收到测试消息即环境可用（这一步
   只有你自己能看到）。再把一个文件拖到 `run-test-file.bat` 上，确认文件也能发。
   首次发送前会做一次微信界面布局校准（约几秒，期间会点击微信窗口），属正常现象。
5. **改成真实群名**，再跑一次 `run-test.bat`，到群里确认收到。配了多个后端时用
   `run-test.bat --backend 名称 消息内容` 指定发到哪个后端的默认群。
6. **确认旧电脑上的 agent 已停**（换电脑部署时，见下节），然后双击 `run-start.bat`。
   约 30 秒后 agent 在后台启动，双击 `run-status.bat` 能看到进程、心跳和各后端积压。
7. 双击 `run-autostart-install.bat`，以后开机登录自动运行。

> 顺序很重要：`run-start.bat` 之后 agent 就会消费各后端队列里的真实消息。如果群名不对、
> 微信没登录，真实消息发送失败 3 次后会被后端归档停发，需要人工补发。所以一定先做第 4、5 步。

### 换电脑 / 迁移必读

**同一后端同一时刻只能有一个 agent。** 单实例锁只在同一台电脑内生效，两台电脑同时
运行会重复发群或互相抢消息。迁移步骤：

1. 旧电脑：停止 agent 并移除登录自启（`run-stop.bat` 和 `run-autostart-remove.bat`）。
2. 新电脑：按上面「部署步骤」操作。
3. 新电脑自检时如果提示「后端显示另一台电脑的 agent 仍在轮询」，说明旧实例还没停。

停止期间产生的消息留在后端队列，新 agent 启动后依次补发（积压多时约每条几秒）。

`run-start.bat` 会替你把一道关：启动前查**每个**后端的心跳，发现别的 agent 最近 90 秒内
还在轮询就拒绝启动。它依赖后端时钟与本机基本一致，且后端不可达时不做判断，所以上面的
第 1 步仍要照做。

### 从旧版单后端 agent 升级

旧版只支持一个后端，配置是 `[backend]` 表，推送接口前缀写死在 agent.py 里。升级步骤：

1. 备份部署目录，停 agent：`run-stop.bat`。
2. 用本目录的源码覆盖部署目录里的 `.py` 文件和 `tests/`（不要动 `runtime/`、`data/`、
   `config.toml`）。
3. 在部署目录里运行：

   ```bat
   runtime\python.exe -I migrate_legacy_config.py --name xuchang --prefix /api/xuchang-wechat-push
   ```

   它把 `config.toml` 升级为 `[[backend]]`（原文件备份为 `config.toml.bak-<时间>`），并把
   已发送标记的键改成「后端名:消息 id」。令牌原样搬运，不出现在输出里。升级结果先用
   agent 实际加载一遍，通过了才替换原文件。**在 Git Bash 里运行时要加
   `MSYS_NO_PATHCONV=1`**，否则 `--prefix /api/...` 会被自动转成 Windows 路径。
4. 需要加后端的话，往 `config.toml` 再追加一段 `[[backend]]`。
5. `run-dry-run.bat` 连一次每个后端，确认没有 401/403，再 `run-start.bat`。

## 日常操作

| 双击 | 作用 |
|---|---|
| `run-environment-check.bat` | 环境自检，不发消息 |
| `run-status.bat` | 进程、心跳、各后端积压与心跳、日志尾部 |
| `run-start.bat` | 后台启动（看门狗常驻，负责拉起并守护 agent）。任一后端显示别的 agent 还在轮询时会拒绝启动；确认无误可用 `run-start.bat --force` |
| `run-stop.bat` | 停止本目录的 agent 与看门狗 |
| `run-restart.bat` | 重启。**改完 `config.toml` 必须重启**（agent 只在启动时读配置） |
| `run-test.bat` | 向配置的默认群发一条测试消息；`run-test.bat 自定义文字` 可指定内容；多个后端时 `run-test.bat --backend 名称 消息内容`。agent 运行期间不可用（同一时刻只允许一个实例），先 `run-stop.bat` |
| `run-test-file.bat` | 把文件拖到它上面，向配置的默认群发送该文件；多个后端时同理加 `--backend 名称` |
| `run-dry-run.bat` | 连一次每个后端，只打印待发消息，不实发、不回执，也不占单实例锁；`run-dry-run.bat --backend 名称` 只查一个 |
| `run-self-test.bat` | 运行内置单元测试（全部用替身，不碰真实微信），应显示 `OK` |
| `run-autostart-install.bat` / `run-autostart-remove.bat` | 安装 / 移除登录自启 |
| `run-agent.bat` / `run-watchdog.bat` | 前台窗口方式运行，便于实时看日志；关闭窗口即停止 |
| `edit-config.bat` | 编辑 `config.toml` |
| `open-log.bat` | 打开 `data\agent.log` |

后台运行的 agent 没有窗口，日志在 `data\agent.log`，每行带 `[后端名]`；看门狗日志在
`data\watchdog.log`。登录自启装的是看门狗，快捷方式按「是否指向本目录」识别，早期按
固定名字安装的照样有效，不会重复装出第二个。

后端侧：浏览器访问 `<后端地址><prefix>/status`（或带 `Authorization: Bearer <token>`），
看 `pending_count`（积压）、`failed_count`、`agent.last_seen_at`（agent 心跳）。

## 运行注意事项（都是线上实测的坑）

- **发送时会占用真实的鼠标键盘**：wechatauto 的发送是「微信置顶抢焦点 → 点输入框 →
  写剪贴板粘贴 → 点发送」的真输入，单条约 3~8 秒，不同群交替发送时多一次会话切换。
  期间有人操作会互相干扰（该条自动重试，消息不丢不重），剪贴板内容会被覆盖。正式部署
  建议用专用机或虚拟机。
- **不能锁屏、不能睡眠**：电源计划把睡眠设为从不。锁屏期间消息保留在队列，解锁后自动补发。
- **显示器"关屏幕"与"断电"是两回事**：系统电源计划的关闭显示器不影响推送；但**显示器
  物理断电/拔线**会触发 Windows 热插拔检测，系统降级到小分辨率虚拟显示并压缩所有窗口，
  微信主窗被压小后低于布局驱动可用阈值，agent 全部拒发（2026-11-29 夜间实测连败 17 条）。
  agent 已内置自愈：主窗身份正确但尺寸过小时发送前自动调大到标准尺寸；屏幕工作区小到
  调无可调时日志会明确提示、消息保留队列等待补发。无人值守机建议用电源计划关屏而不是
  断显示器电源。
- **远程桌面**：断开 RDP 连接会停掉界面自动化。需要无人值守时，先用
  `tscon <会话id> /dest:console` 把会话切回控制台再断开。
- **微信窗口**：可以最小化或收到托盘，发送前会自动恢复。窗口识别只认进程名 `Weixin.exe`，
  企业微信不参与、不会被误用。不要多开个人微信。
- **安全软件**：wechatauto 会写微信进程内存来激活无障碍树，360 主动防御等容易把它判成
  威胁强杀 python 进程。请把 `runtime\pythonw.exe`、`runtime\python.exe`、本目录和微信
  安装目录加入白名单，否则 agent 会「消失 → 被看门狗拉起 → 再消失」反复循环
  （`data\watchdog.log` 可见）。
- **看门狗**：每 10 分钟巡检，agent 进程缺失就拉起；进程在但心跳 10 分钟没更新（卡死在
  自动化调用里）就杀掉重拉。只管本目录的进程，按「解释器路径在本目录内」识别。
- **同一条消息出现两遍（已根治的坑）**：驱动库按「输入框是否清空」判断发送成功，微信窗口
  刚恢复/调大、界面未稳时会误报「发送未确认」，旧版 agent 一律重试导致群里两条一模一样
  （2026-12-12/13/23 实测）。现行版本发送前先拍微信本地消息库的落库水位，遇「未确认」
  先回读查证：已落库按成功回执绝不重发，查不到才重试——消息不丢也不重。
- **一个后端连不上时**：连接超时会让同一轮里其他后端跟着白等一个 http 超时，所以连接级
  失败后该后端暂停 30 秒再试（连续失败 60 秒封顶），其余后端照常轮询；401/403 这类立刻
  返回的错误不暂停，每轮照常报错。VPN 断开时江苏后端就是这种情况。
- **发送失败重试耗尽后回执 `failed`**，后端累计 3 次即归档停发（`failed/` 目录），避免
  故障期间无限刷群；处理完故障后需人工在群里补发。
- **多群发送限速**：多群交替发送时每条都含一次会话切换，大批量推送会拉长发送序列并
  增加风控暴露面；若未来接自动告警批量推送到多个群，需先评估发送节奏。
- **日志体积**：`wechatauto_logs\app_日期.log` 是 wechatauto 自己的详细日志，不会自动清理
  （线上约每天几 MB 到几十 MB），可定期删除。

## 排障

| 现象 | 处理 |
|---|---|
| 自检提示文件缺失 | 多为安全软件隔离或解压不完整：加白名单后重新解压 |
| 自检卡死在「OCR 兜底」节 / OCR 节报实测超时 | 本机 WinRT OCR 调用挂起：config.toml 的 `[wechat]` 段加 `enable_ocr = false` 后 `run-restart.bat`；日常发送只在 UIA 偶发失败时才会碰到兜底 |
| 启动报 config.toml 不可用 | 按提示补齐对应后端的字段；旧版单后端写法要先跑 `migrate_legacy_config.py` |
| 401 token 不正确 | 核对 config.toml 里该后端的 token 与后端配置的推送令牌 |
| 403 wechat_push_disabled | 后端未配置推送接口，或改完没重启 web |
| 后端不可达：timed out | 内网地址先连 VPN；公网入口偶发抖动时 agent 会自动重试，持续几分钟以上再查网络 |
| 派单响应 wechat_push.skipped: wechat_group_not_configured | 江苏后端未配该运维单位的群名，补 `jiangsu_wechat_push/config.json` |
| 发送失败：找不到会话 | 群名与微信会话列表显示的不一致、不唯一，或群不在列表里（置顶该群） |
| 找不到个人微信主窗口 | 微信没登录（停在登录页）、桌面锁屏，或微信版本不兼容；看 `data\agent.log` |
| 心跳正常但积压上涨 | 微信掉线或窗口不可用，看 `data\agent.log` |
| agent 反复消失 | 安全软件白名单；`data\watchdog.log` 里有反复拉起记录 |
| 群里每条消息出现两条 | 「发送未确认」盲重试的旧缺陷，2026-12-23 版已根治（落库水位 + 回读查证）；若仍复现看 `data\agent.log` 是否有「查证未落库」 |
| `--test` 报「必须用 --backend 指定」 | 配了多个后端时必须指明发到哪一个：`run-test.bat --backend 名称 消息内容` |

## 测试

单元测试全部用替身，不碰真实微信、不发网络请求、不占单实例锁端口：

```bat
runtime\python.exe -I -m unittest discover -s tests      :: 便携包
.venv\Scripts\python -m unittest discover -s tests       :: 虚拟环境
```

`tests/test_agent_round.py` 覆盖多后端行为：按后端交替发送、`target_group` 路由、前缀、
已发送标记按后端区分、连接失败后的暂停与恢复、鉴权错误照常报错、单条消息异常不拖累其他
后端、dry-run 与 `--backend` 选择规则。
