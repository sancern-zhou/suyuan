# 广东项目本地部署说明（Windows / M 盘）

- 部署位置：`M:\suyuan-guangdong`（分支 `project/guangdong`，含完整 git 历史）
- 运行时位置：`M:\suyuan-tools`（Node.js v22.23.4 便携版、Python 3.11.9、backend_py311 虚拟环境）
- 原始克隆（开发用）：`C:\Users\Administrator\.zcode\workspace\draft-f7a71490-1877-447e-a511-279773a49164\suyuan`
- git：`C:\Users\Administrator\Tools\PortableGit\bin\git.exe`

## 组件与端口（全部为 Windows 服务，开机自启、崩溃自动重启）

| 组件 | 端口 | 服务名 |
|------|------|--------|
| 统一入口网关（nginx） | 8092 | `suyuan-gateway-8092` |
| 后端 web (uvicorn，3 workers) | 8000 | `suyuan-web` |
| 后端 worker（须与 web 成对启动） | 内部 8011 | `suyuan-worker` |
| 独立 bge-m3 嵌入服务（web/worker 共享一份权重） | 8020 | `suyuan-embedding` |
| 前端静态服务 + 反向代理 | 5176 | `suyuan-frontend` |
| Redis | 6379 | `suyuan-redis` |
| PostgreSQL（本机主库：会话/气象/运维 mart/应用表） | 5433 | `suyuan-pgsql` |
| Qdrant（本地向量库） | 6334 | `suyuan-qdrant` |

web/worker 服务声明依赖 `suyuan-embedding`（WinSW `<depend>`），开机自启时嵌入服务先起；`.env.guangdong` 的 `EMBEDDING_SERVICE_URL=http://127.0.0.1:8020` 使两者走远程嵌入，不再各自加载约 1G 的 bge-m3 权重，web 多开 worker 不受模型内存约束。

常用操作：

```bat
deploy-local\restart-backend.bat            :: 重启 web + worker（唯一推荐方式）
deploy-local\restart-backend.bat worker     :: 只重启 worker
deploy-local\restart-backend.bat check      :: 只校验：每个后端端口是否只有一个世代持有
deploy-local\restart-backend.bat --dry-run  :: 只打印进程树，不动任何进程
deploy-local\start-web.bat                  :: 启动（已运行则跳过；端口被占则报错而不是叠一代）
deploy-local\stop-all.bat                   :: 停止（后端走树级工具，前端 net stop）
```

**重启一律走 `restart-backend.bat`，禁止手工 `net stop` + `net start`。** 原因见下面两节：本机 `net stop`/`taskkill` 走 WMI 会卡死，netstat 又把监听 socket 记在已退出的父进程上，手工停重启很容易在 8000 上叠出新旧两代、请求随机命中旧代码（2026-12-10 实测叠了 6 代，新接口被旧代接住返回 404）。Windows 允许多进程绑定同一端口，所以这种错误不会报错，只会表现为“新功能没生效”。

服务配置（WinSW）位于 `M:\suyuan-tools\winsvcs\`，修改 `.env` 或 XML 后需重启对应服务生效。

**停止服务必须回收整个进程树**：venv 的 `Scripts\python.exe` 是启动器，会 exec 到 `python311\python.exe` 真实解释器，`app.worker` 实际跑在孙进程上。WinSW XML 缺少 `<stopparentprocessfirst>true</stopparentprocessfirst>` 时，`net stop` 只杀直接子进程，孙进程会变成孤儿继续占用 8011，导致后续每次启动都因 `Errno 10048` 端口占用失败、服务陷入分钟级重启循环。`suyuan-web` / `suyuan-cube-gd` 已配置该项，`suyuan-worker` 已于 2026-11-06 补上。若再遇到 `suyuan-worker` 反复重启且 8011 被占，用以下命令清理孤儿后再启动：

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*app.worker*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

上述"停服务 → 清理端口孤儿 → 启动 → 验证"已固化为 `deploy-local\restart-backend.bat [web|worker|all|check]`（管理员会话运行），内部一律调用树级工具 `restart-backend-tree.py`（见下节），不再自己 `net stop` 或按端口 taskkill。

**2026-12-10 补充（web 重启泄漏与树级重启工具）**：旧版 `restart-backend.bat` 的两条路径在本机都会失手——`net stop`/`taskkill` 走 WMI 会卡死；且 netstat 把 8000 监听 socket 记在**已退出**的 uvicorn 父进程 PID 上（socket 是 spawn 子进程继承的 AFD 句柄），按端口 PID 清理杀的是死 PID，活着的旧代 `spawn_main` worker 继续接请求（当天实测 8000 上叠了 6 代，`/context-trajectory` 新接口被旧代接住返回 404）。现在的做法是按真实进程树重启：

```bat
deploy-local\restart-backend.bat check      :: 只校验单代（不会动进程）
deploy-local\restart-backend.bat --dry-run  :: 只打印 wrapper / supervisor / worker 树
python deploy-local\restart-backend-tree.py suyuan-web 8000
python deploy-local\restart-backend-tree.py suyuan-worker 8011
```

工具只走 toolhelp32 + TerminateProcess（wrapper → `-m uvicorn`/`-m app.worker` 主进程 → `spawn_main` 子进程），顺序是：先停 supervisor（否则它会补杀 worker）→ 等 3 秒看 worker 是否随父退出 → 仍然活着的才强杀 → 等 STOPPED 且端口清空 → 启动 → 校验"单一代际持有端口"。几个刻意的取舍：

- **看门狗生效与否由输出证明**：停止后打印 `workers: N exited after parent death（看门狗生效）, M survived`。M>0 且服务 XML 未配 `SUYUAN_PARENT_EXIT_WATCHDOG=1` 会额外告警——这条告警说明"下次重启还会泄漏"，必须去改 XML。
- **wrapper 杀不动也不报错**：WinSW wrapper 在别的安全上下文里跑，本会话 `TerminateProcess` 会拿到 error 5；它的设计是子进程一死就自行退出，所以工具只等它退，不再尝试强杀，也不把 error 5 当失败。
- **`--check` 可随时跑**：`restart-backend.bat check` 是"单代巡检"，输出 `single-generation check: OK (wrapper / supervisor / workers)`。判据是 1 个 wrapper + 1 个 supervisor + 端口上没有陌生 PID，缺一即失败——服务 RUNNING 但没有监听也算失败。
- **`net start` 的 rc=2 不当失败**：WinSCM 的启动握手常超时（uvicorn 3 workers 冷启动约 30 秒），但 wrapper 实际会起来。工具改为等端口，只有端口一直不监听才失败。

根治手段见共享层 `app/utils/parent_watchdog.py`（`SUYUAN_PARENT_EXIT_WATCHDOG=1` 时服务进程在父进程死亡后 ~30ms 内自杀，已配进 winsvcs 的 web/worker XML）。**改完 XML 后第一次重启才真正开始验证看门狗**：日志里应出现 `parent_exit_watchdog_armed`（启动时，每个进程一条），停止时应出现 `parent_exit_watchdog_firing`；两者都出现且 `restart-backend.bat check` 通过，才说明"以后重启不再泄漏"成立。

**2026-12-10 补充（pywin32 导入链）**：web/worker/embedding 三个 XML 自 12-07 起"基础解释器 + `PYTHONPATH=venv site-packages`"直启，`.pth` 文件不再被处理，`pywin32.pth` 声明的 `win32`、`win32\lib`、`pythonwin`、`pywin32_system32` 缺失导致 `import pywintypes` 失败——`qdrant_client → portalocker` 整条链断掉，worker 知识库索引自 12-07 起每 10 秒失败一次（日志 3 万+ 条 `qdrant_client_init_failed: No module named 'pywintypes'`）。已在三个 XML 的 `PYTHONPATH` 追加上述四个目录（备份 `*.xml.bak.20261210`）；今后给这类 XML 加依赖目录时记得 `.pth` 不会生效。

修改 WinSW XML 后需重新注册才生效：`winsvcs\<服务>\<服务>.exe stop` → `install`（覆盖安装）→ `start`。

## 统一入口网关（8092，公网 113.108.142.147:8093）

防火墙把公网 `113.108.142.147:8093` 映射到本机 `8092`。原运维平台（IIS `Operation` 站点，ASP.NET）独占了该入口；2026-10-27 起改为 nginx 统一分流，两个平台共用一个公网地址：

| 公网地址 | 后端 |
|---|---|
| `http://113.108.142.147:8093/` | 运维平台（IIS `Operation` 站点，绑定已从 8092 改为 **8094**） |
| `http://113.108.142.147:8093/suyuan/` | 智能体平台（`suyuan-frontend` :5176，内部再分流静态/API/认证/WS） |

- nginx 配置：`deploy-local\nginx-8092\conf\nginx.conf`（独立实例，与 `L:\nginx` 默认实例互不影响；`/suyuan/` 已关闭缓冲并放通 WebSocket，保证对话 SSE 流式输出）。改配置后 `deploy-local\stop-gateway-8092.bat && deploy-local\start-gateway-8092.bat`，或 `net stop/start suyuan-gateway-8092`。
- **禁止**把 IIS `Operation` 站点绑定改回 8092（与网关冲突）。网关停止期间，运维平台在内网仍可经 `:8094` 直达。
- 运维平台经网关后响应头会带 `Server: nginx`，ASP.NET 相关头（`X-Powered-By: Suncereltd` 等）原样透传，属预期。
- **安全现状**：~~`.env.guangdong` 为 `AUTH_MODE=mock`~~ **2026-10-27 已切换为 `AUTH_MODE=operation`（复用运维平台登录）**，详见下一节。

## 运维平台单点登录（AUTH_MODE=operation，2026-10-27）

智能体平台复用本机运维平台（IIS `Operation` 站点，ASP.NET Forms 认证，cookie 名 `GDOperation`，120 分钟超时）的登录态，用户登录运维平台后访问智能体页面免登：

```
浏览器（GDOperation cookie，同源自动携带）
  └─> 智能体前端 POST /suyuan/api/suyuan/auth/operation-session
        └─> 后端 app/auth/operation_client.py 携带 cookie 服务端调用
              http://127.0.0.1:8094/AuthWhoAmI.aspx  （M:\suncereltd\Operation\AuthWhoAmI.aspx）
        └─> 200 {"authenticated":true,"userName":"..."} → CurrentUser(id=ops-<用户名>, auth_source=operation)
```

- **运维平台侧唯一改动**：新增 `M:\suncereltd\Operation\AuthWhoAmI.aspx`（纯增量文件，只读回显 `Request.IsAuthenticated` 与 `User.Identity.Name`；无 cookie/伪 cookie 被 Forms 认证 302 到登录页）。删除该文件即解除集成，运维平台代码零改动。
- **后端**：`AUTH_MODE=operation` + `AUTH_OPERATION_VALIDATE_URL` / `AUTH_OPERATION_COOKIE_NAME` / `AUTH_OPERATION_ADMIN_USERNAMES`（逗号分隔的运维用户名视为管理员）。中间件默认拒绝，凭 cookie 走 Oracle 校验，Redis 缓存 60 秒（`AUTH_IDENTITY_CACHE_TTL_SECONDS`）。
- **智能体会话令牌（2026-10-28 增加，解决运维平台登录态短命问题）**：运维平台自身登录态很短（进程内 Session 未配置、默认 20 分钟；Forms cookie 为非持久化会话 cookie；平台内部还会主动失效），实测空闲约 20–30 分钟就要求重登。因此智能体在**每次运维 cookie 校验成功后额外签发一枚 HMAC 会话令牌**（`AUTH_SESSION_TOKEN_SECRET`，TTL `AUTH_SESSION_TOKEN_TTL_SECONDS`，默认 28800 秒 = 8 小时），浏览器存 localStorage，所有 API 请求自动以 `Authorization: Bearer` 携带；中间件**优先验证令牌**（本地验签，不再问运维平台），令牌失效后才回退到运维 cookie 走 Oracle。每次打开/刷新智能体页面会续发新令牌（滑动续期）。
  - 安全权衡：令牌有效期内即使运维平台会话已退出，智能体仍可用。需要严格跟随运维会话时把 `AUTH_SESSION_TOKEN_TTL_SECONDS=0`（回退为每个请求都校验运维 cookie），或调小 TTL。
  - 令牌路径已验证：有效令牌 200、过期/篡改 401、无凭证 401，公网链路同验；后端测试 `tests/auth/test_session_tokens.py` 6 项。
- **前端**：`runtime-config` 返回 `authMode=operation`；静默换取会话，失败/未登录时整窗跳转运维平台登录页 `/Home/LogOn?ReturnUrl=<当前路径>`（iframe 内会用 `window.top` 跳出）。前端测试 `npm run test:auth` 35 项全过。
- **验证**：无 cookie/伪 cookie 时 runtime-config 200、`operation-session` 401（经 Oracle 真实拒绝）、业务 API 401。**正向路径（运维登录→免登进入智能体）需用真实运维账号在浏览器验证。**
- **角色映射**：运维平台角色不同步，统一为 `SUYUAN_USER`；`AUTH_OPERATION_ADMIN_USERNAMES` 中列出的用户名授予 `SUYUAN_ADMIN`。
- **运维单位访问白名单（2026-10-30 增加）**：`AUTH_OPERATION_ACCESS_CONTROL_ENABLED=true` 时，worker/web 每 `AUTH_OPERATION_ACCESS_SYNC_INTERVAL_SECONDS`（默认 300 秒）从运维平台库（`OPS_SQLSERVER_*` 指向的 `Operation_SC_GD`@172.20.105.179）同步 `SYS_USER`+`SYS_DEPARTMENT`+`SYS_USERROLE/SYS_ROLE/SYS_ROLETYPE` 名册（含登录名、姓名、用户类型、部门、运维单位、角色名），快照落盘 `backend_data_registry\operation_access\roster.json`。判定规则（白名单制）：`AUTH_OPERATION_ALLOWED_USERTYPES`（默认 `1,5` = 省中心/市级 局方账号）放行；`AUTH_OPERATION_ALLOWED_USERNAMES`（逗号分隔）与 admin 用户名无条件放行；`AUTH_OPERATION_BLOCKED_USERNAMES` 无条件拒绝；其余用户类型（2=技术支持、3=运维单位、4=现场检查、6=数据复审）及名册同步成功后的未知账号一律拒绝（403 `operation_account_blocked`，前端显示 `/suyuan/access-denied` 无权限页，不跳回运维登录页）。拦截在网关中间件按请求生效，**8 小时会话令牌不能绕过**；名册从未同步成功时（冷启动且运维库不可达）暂时放行并告警。重复登录名与同名冲突的取值规则：登录名优先于显示名别名（显示名撞他人登录名时不得覆盖真实账户）；同一登录名有多条 `SYS_USER` 记录时按记录活性取活账户（`DATASTATE=1` → `STATUS=Enabled` → 局方类型），避免取到失效/已禁用的旧记录。管理员可用 admin 账号查 `GET /api/suyuan/auth/operation-access` 核对名册与判定。后端测试 `tests/auth/test_operation_access.py` 20 项。
- 切回 mock/company：改 `.env.guangdong` 的 `AUTH_MODE` 并 `net stop/start suyuan-web suyuan-worker`。company 模式依赖 10.10.204.80:8025（当前本机不可达）。
- 页面嵌入运维平台：运维平台菜单是数据库驱动的，可在其菜单管理里添加指向 `/suyuan/` 的条目（同源 iframe，cookie 自动携带），或直接把 `http://113.108.142.147:8093/suyuan/` 作为入口链接分发。

## 启动前必须完成的配置（`backend\.env.guangdong`）

部署已完成代码、依赖和构建，但以下外部依赖需要真实凭据/服务才能完整工作：

1. **LLM API Key** [必填]：`DOUBAO_API_KEY`（或改用其他 provider）
2. **PostgreSQL** [必填]：`DATABASE_URL` 当前指向 `localhost:5432`，本机尚未安装 PostgreSQL，需安装或指向现有库
3. **Qdrant** [必填]：本地知识库向量服务 `localhost:6334`，尚未安装
4. **Redis** [可选]：`localhost:6379`，未配置时部分接口（cancel/steer 跨进程）不可用
5. **广东数据源凭据**：`GD_SUNCERE_API_USERNAME` / `GD_SUNCERE_API_PASSWORD`
6. **公司认证网关**：`AUTH_SERVICE_URL=http://10.10.204.80:8025`（内网地址，确认本机可达）

## 与标准部署的差异（Windows 本地版）

- `requirements.windows.txt`：将 `python-dateutil==2.9.0` 调整为 `2.9.0.post0`（原版本与 htmldate 依赖冲突，pip 无法解析）。更新代码后如重新安装依赖请使用此文件。
- 前端通过 `frontend\.env.standalone.local`（`PROJECT=guangdong`）注入项目标识构建，不改动 git 跟踪的 `.env.standalone`。
- `deploy-local\serve-frontend.mjs` 替代 Linux 部署中的 nginx 容器：静态资源 + `/suyuan/api/suyuan` → `:8000/api` 反向代理 + WebSocket 转发。
- `.env.guangdong` 中 `NACOS_REGISTER_ENABLED=false`：本地部署不向公司内网 Nacos 注册。
- ~~`ENABLE_AUTO_FETCHING=False`~~：`.env.guangdong` 实际未设置该变量（默认 `true`），fetcher 调度器运行中（`/api/fetchers/status` → `scheduler_running:true`，当前 38 个 fetcher；未配置凭据的许昌等外部 fetcher 会周期性报错，属预期噪音）。
- **LibreOffice 26.8.1** 已安装（`C:\Program Files\LibreOffice`）：站点运行日报的 PDF 渲染依赖 `soffice`，缺失时日报工作流在 render_pdf 阶段失败（WinError 2）。
- **Quarto 1.10.19** 已安装（`C:\Program Files\Quarto\bin`）：`render_report_package`（工单月报 docx/html 渲染）依赖 `quarto` CLI，缺失时报告包只有 report.qmd 无渲染产物。安装后需重启 web+worker 服务使进程 PATH 生效。
- **bge-m3 本地模型**：`backend\models\bge-m3-model\`（自 hf-mirror.com 下载）。由独立嵌入服务 `suyuan-embedding`（127.0.0.1:8020，启动即加载，`M:\suyuan-tools\winsvcs\suyuan-embedding\`）持有全机唯一一份权重；web/worker 经 `EMBEDDING_SERVICE_URL` 远程调用，仅在嵌入服务不可用回退时才各自加载。
- **本地 Qdrant**（Windows 服务 `suyuan-qdrant`，`M:\suyuan-tools\winsvcs\suyuan-qdrant\`）：HTTP 127.0.0.1:6334（gRPC 6335），存储 `M:\suyuan-tools\qdrant\storage`。知识库 `vector_store_scope=local` 走 `LOCAL_QDRANT_*`。中心 Qdrant（`180.184.30.94:6333`）当前对创建集合等写请求重置连接（读正常），新建知识库须用 `local` scope。
- **主库已本地化（2026-12-11）**：远端 `weather_db`（180.184.30.94:5432）不稳定，`DATABASE_URL` 已整体切到本机 `127.0.0.1:5433/suyuan_app`（与会话/气象/mart 同库），存量活跃表经 `deploy\postgres\backfill_main_tables.py` 回补。远端仅保留两类连接：`KNOWLEDGE_DATABASE_URL`（知识库，含 PG 大对象原文件）与发布数据走的 SQL Server `XcAiDb`（`query_xcai_city_history`）。回滚：`DATABASE_URL` 换回远端地址、删除 `KNOWLEDGE_DATABASE_URL` 后重启。远端 `weather_db` 中遗留的 era5 副本（~1.9GB）与旧会话档案冻结，不删不迁。

## 更新代码

```bat
cd /d M:\suyuan-guangdong
C:\Users\Administrator\Tools\PortableGit\bin\git.exe pull
cd frontend && set PATH=M:\suyuan-tools\node;%PATH% && call npm run build:standalone
deploy-local\restart-backend.bat                 :: web + worker（含单代校验）
deploy-local\start-web.bat frontend              :: 前端静态服务（构建产物已更新时）
```

前端构建可以先用暂存目录避免"构建中产物不完整"的窗口，校验通过后再切换：

```bat
cd /d M:\suyuan-guangdong\frontend
set VITE_BUILD_OUT_DIR=dist-staging
call npm run build:standalone
:: 产物校验（统一资源接口在、旧接口不在）
findstr /C:"resources?presentation_type=document" dist-staging\assets\* >nul
rmdir /s /q dist & move dist-staging dist
```

`frontend/dist-*` 已被 `.gitignore` 覆盖，暂存目录不会进仓库。

## 后端服务停止卡死（venv 启动器间接层，2026-12-07 事故与修复）

**症状**：`net stop suyuan-worker` 报 2189（服务未及时响应停止请求）、`sc stop` 报 1061，wrapper 日志（`backend\logs\suyuan-worker.wrapper.log`）里**没有**对应时间的 "Stopping suyuan-worker" 行——SCM 停止请求根本没到达服务进程。

**根因**：服务 XML 用 venv 的 `Scripts\python.exe` 启动。该文件是启动器外壳，真实解释器是它派生的孙进程（wrapper 日志里的 PID ≠ 持端口 PID），WinSW 的停止信号与强杀树都可能到不了真实解释器；SCM 停止请求悬空后控制通道卡死，后续 `net stop` 全部 2189、`sc stop` 全部 1061。

**修复（2026-12-07，已落地）**：
- worker / web / embedding 三个服务 XML 弃用 venv 启动器，改基础解释器直启 + `PYTHONPATH` 指向 venv site-packages（`M:\suyuan-tools\winsvcs\<服务>\<服务>.xml`，改动前备份 `.bak.20261207`）。worker 另加 `<stoptimeout>30 sec</stoptimeout>` 给运行中任务留退出时间。worker 已重启验证；web/embedding 下次自然重启生效。
- `restart-backend.bat` 增加 SCM 卡死自愈：net stop 32s 未停时按端口 LISTENING PID 强杀（用 PowerShell `Stop-Process`——`taskkill` 会卡 WMI 超时）→ 清 wrapper 残留 → `sc stop` 促清算 → 轮询 STOPPED 后照常拉起。

**人工兜底**（自愈也失败时）：PowerShell `Stop-Process -Id <持端口PID> -Force` → `sc stop <服务名>` 等到 STOPPED → `net start`。验证服务树单 PID：wrapper 日志里 "Started process <pid>" 应与 `netstat` 持端口 PID 一致（新 XML 生效后必然一致）。
