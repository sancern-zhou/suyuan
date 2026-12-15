项目的运行环境是 conda 环境 `backend_py311`，本机路径为 `M:\suyuan-tools\envs\backend_py311`（Python 解释器 `M:\suyuan-tools\envs\backend_py311\Scripts\python.exe`）。

## 智能体架构与开发理念（提炼自《溯源智能体项目开发规范》2026-11-12，已按 main 代码实际校准）

### 核心架构理念

- **上下文管理是 Agent 项目的核心**：涵盖系统提示词、工具描述（Tools Schema）、对话历史、会话状态、工作记忆（最近 N 轮详细记录 + 压缩摘要）、长期记忆、会话资源目录；Skill 经 `list_skills`/`view_skill` 按需发现（无自动注入层，仅用户显式选中的技能按轮注入正文）；RAG 召回 + web search 的首轮预取证据包为知识问答模式专属（两个工具本身在 expert/ppt 等多模式可用）；知识图谱检索已在问数与运维故障诊断模式落地（`knowledge_graph_query`），问数入口的确定性图谱注入层按项目配置 `graph_entry_modes` 启用（当前各项目默认未开启）。大部分开发调试工作围绕这些内容展开（实现在 `backend/app/agent/context/context_builder.py`）。
- **任务编排三级**：循环编排是各智能体模式的基础编排；固定工作流编排（确定性有序阶段序列，定时任务直接走 workflow handler 绕过 Agent 循环）用于确定性高的定时任务（例行全网巡检日报、站点快速告警推送）；动态 DAG 编排由主 Agent 把大目标自动拆成子任务（数量、依赖每次不同），适合探索性的综合分析报告生成（引擎在 `backend/app/agent/workflow/`）。
- **工具（Tool/MCP）是业务场景的核心区分**，也是本项目区别于通用智能体的主要能力：每个工具仅开放必要资源、解决具体问题（取某一类数据、绘图、专项分析、报告生成）；工具与 Agent 不耦合、可插拔（全局 tool registry + 各模式工具白名单 + 管理端运行时启停）；工具 Schema 默认全量注入上下文，复杂工具说明走渐进式文档读取，工具数量多的模式可 opt-in deferred tools（tool_search 按需注入参数契约，默认关闭）（选型细则见下文"上下文注入选型策略"）。
- **Web 助手能力插件**：项目声明可开放的工具包与默认状态，用户从插件设置调整开关，下一轮对话生效。依赖插件须分别启用。技能是独立资源（插件 `skills` 只声明"启用时进入目录"，同一技能可被多个插件声明）：每个用户回合首次模型调用前把未公告过的技能以"技能名：描述"一行一条追加进会话历史（不进系统提示词、不占工具 schema，压缩后自动补发），模型按描述匹配后 `view_skill` 读正文。助手按任务结构选择直做、单次委派或 DAG，正式报告沿平台报告入口与复核流程。插件初始工具 schema 预算包含按需工具存根及检索入口。详见 `backend/docs/plugin-capability-design.md`。
- **助手入口预设**：`backend.plugins.entries` 把插件组合成命名入口（如综合/监测分析/运维管理），同一助手运行时只换默认能力集合与一小段场景说明，不是新 Agent 模式、不是权限边界；缺省为综合入口。入口存于用户偏好，经 `PUT /api/plugins/entry` 切换、请求体 `entry_id` 传递，下一轮生效。新增业务域（如噪声监测）= 新插件 + 新入口预设，不改框架。
- **业务知识注入五层分工**：系统提示词只写场景定位、工作流程和输出规范，禁止包含具体工具使用说明（存量模式提示词中的工具指引属待收敛项，新写/改写提示词时不得再添加）；工具描述只放路由（是什么/何时用/如何用/红线）；Skill 放灵活、偏业务流程、可跨 Agent 复用的知识（人编常调、改文件即生效）；知识库放非结构化业务知识，由 Agent 主动检索；知识图谱放关系型业务知识（如站点-城市-运维单位-运维人员图谱），自动检索注入与主动检索并用。
- **多 Agent 协作两种方式**：`call_sub_agent`（子代理）适合把单个轻量任务委派给特定 Agent；`run_agent_workflow`（DAG 编排）由主 Agent 以工具调用提交 DAG 定义动态发起工作流（节点数量与依赖由模型每次生成），适合探索性综合任务（如运维风险分析报告），子节点以委派精简子模式执行（不再二次委派或编排）以提高效率。项目可用 `backend.assistant_sub_agent_modes` 把助手单次委派收敛到重任务（如广东只开放工单审核/故障诊断/运维风险分析），轻任务直做或 DAG，DAG 叶节点集合不受影响。
- **跨会话长期记忆两层**：常驻层为确认长期有效的规则与偏好，每次全量注入（一般手动维护，`MEMORY.md`）；事实层为一次性、时间敏感、待观察的事实，注入只读已整理事实索引（≤12K 字符，按类型配额 + 年龄分层 + 当前问题相关度选条，避免当天写入的流水挤掉历史沉淀），核实事实按索引给出的目录与文件名读原文（`backend/app/agent/memory/curated_facts.py`）。注入内容由 `backend/app/agent/memory/memory_context.py` 的 `build_memory_context` 组装（常驻记忆 + 事实索引）；MEMORY.md 只有模板骨架时视为空、不注入。日志型 daily notes / `.dreams` 候选层全仓无写入方，已于 2026-12-12 清除。
- **记忆机制全模式统一（2026-12-11）**：存储、注入、记忆工具写入与后台整合都由一个记忆范围 `MemoryScope(mode, user_id)` 驱动（`backend/app/agent/memory/memory_paths.py`），运行时 `analyze` 不按模式分支；模式区分只剩一张声明表 `USER_SCOPED_MEMORY_MODES`（assistant、enforcement_exam 按用户隔离，其余模式内共享）。记忆三件套（`remember_fact`/`replace_memory`/`remove_memory`）与 `agent_case_library` 经 `ExecutionContext.memory_scope`（后者在不带记忆的运行里回退 `runtime_mode`）取目标，走适配器的 `wants_context` 约定，不用 ContextVar 绑定/清除；缺用户身份的用户隔离运行在解析范围时即拒绝，绝不降级到共享目录。后台整合对用户隔离范围同样生效（队列、锁、游标按范围隔离），不得为某个模式另开记忆代码路径。记忆三件套只供后台整合器使用，不进任何交互面（助手也不给），loader I4 保留名阻止插件把它们声明回来；会话内维护常驻层 MEMORY.md 走 `edit_file`。
- **安全护栏四件套**：文件系统沙箱（读根白名单 + 敏感文件拦截，`backend/app/utils/path_config.py`）、提示词层业务红线（不编造数据）、SQL 数据层护栏（数据只读、表白名单，`backend/app/utils/sql_validator.py`）、会话用户隔离（会话目录/数据文件/流式输出均按 owner 隔离）；鉴权复用公司基础架构，后续引入更完整的权限管理。
- **文件资源统一路径契约**：相对路径统一以仓库根解析（绝对路径输入亦接受并归一化，Agent 可见输出一律为相对路径；安全 + 多服务器多项目部署方便），持久化产物全部收敛在 data registry 目录下，会话内资源经资源目录统一登记与交付，跨会话与多 Agent 共享一律走共享文件路径（细则见"Agent 文件系统路径规范"）。
- **架构层归属 main 共享底座**，项目逻辑代码归 `project/*` 分支（细则见"分支与更新归属规范"）。

### 开发理念

- **查询类工具**：新增、修改或评审取数工具时遵循[查询类工具开发规范](backend/docs/query-tool-development.md)。明确区分零行、统计零值、部分结果与执行失败，只提供有依据的建议，验收时检查模型实际收到的反馈。
- **谨慎使用兜底代码逻辑**，避免真实问题被吞掉忽略。
- **避免字符匹配等硬编码路由策略**，智能体项目尽量由 LLM 推理路由。
- **新场景标准开发流程**：场景定义 → 新增 Agent 模式 → 系统提示词设计 → 工具白名单配置（需要哪些数据、做哪些分析、是否绘图、交互方式、是否生成报告）→ 前端新增入口 → 专属工具开发（已有工具无法满足时）→ 右侧面板调用轨迹核查（工具调用与上下文管理是否符合预期）→ 确认输出结果。
- 环境密钥等敏感信息不入跟踪提交范围；提交与推送是两步操作，先提交后推送。

## Agent 文件系统路径规范

- 所有 Agent、子 Agent、工具和 Skill 接收的文件系统相对路径，统一以项目根目录（git 仓库根）为解析基准。
- 后端文件的项目相对路径必须显式包含 `backend/` 前缀，例如 `backend/app/main.py`。
- 工具返回项目内文件路径时，统一返回相对于项目根的路径；项目外临时文件可以返回规范化绝对路径。
- 禁止依赖进程当前工作目录推断项目根，统一使用 `backend/app/utils/path_config.py` 中的 `PROJECT_ROOT`、`resolve_agent_path()` 和 `format_agent_path()`。
- `/tmp/...` 以及报告包内部的 `assets/...` 等逻辑路径不属于项目相对文件系统路径。

## 构建与部署规范

- 前端源码唯一目录：仓库内的 `frontend/`。
- 前端构建必须在该目录执行：

  ```bash
  cd frontend
  npm run build:standalone
  ```

- 正式前端静态资源唯一来源：`frontend/dist`，由部署环境配置的静态资源服务提供。
- 构建完成后按部署环境的静态资源服务方式重新加载或发布前端资源。

- 禁止在项目根目录直接执行 `npm run build`，禁止维护第二套前端 bundle。

- 本机（许昌部署机，4C/15G，内存长期紧张、swap 常年占满）部署纪律：
  - `backend/restart_server.sh`（阻塞约 2 分钟直到 health 通过）与 `npm run build:standalone`、pytest 等重命令**严禁并发**，必须串行并等待上一条命令完全退出。
  - 构建/测试等重命令用 systemd-run 包内存上限：`systemd-run --scope -p MemoryMax=3G npm run build:standalone`；pytest 用 `-p MemoryMax=2G`。
  - 重命令执行前先 `free -m`；`available` 低于 2G 时不启动新的构建/重启/pytest。
  - 整机护栏：`/etc/cron.d/suyan-oom-guard`（每分钟检查，MemAvailable<1500MB 时杀 oom_score 最高的非受保护进程）；opencode 容器限 3G；suyuan-web 限 MemoryMax=5G。2026-12-02 上午的整机卡死即构建与重启并发所致，勿重演。
  - **PyTorch 已换 CPU 版**（2026-12-02）：`torch 2.14.0+cpu`，单进程 import 从 647MB 降到 258MB；nvidia-*/triton pip 包已卸载。**勿再安装 cu 版本或 nvidia-* 依赖**（回滚记录在 /root/torch_migration_backup.txt）。服务 unit 的 LD_PRELOAD 保留 torch 库预载（aarch64 TLS 规避），已去掉 nvpl 条目。
  - uvicorn web 已从 `--workers 3` 调整为 `--workers 2`；swap 已扩至 12G（/dev/dm-1 4G + /swapfile 8G，fstab 持久化），2026-12-02 13:00 已排空积压。
  - `suyan-embedding.service` unit 文件曾被宿主安全机制异常删除并已重建（2026-12-02）；若再遇 unit 文件失踪，用 `systemctl cat` 核对并从本文档记录恢复。


- 每个项目的 web 进程与 worker 进程必须成对启动（worker 缺失时 fetchers/scheduled-tasks 等接口会 503）。
- 本机即广东项目的部署机（Windows，工作树 `M:\suyuan-guangdong`，分支 `project/guangdong`）。全部组件为 WinSW Windows 服务（配置在 `M:\suyuan-tools\winsvcs\`，开机自启、崩溃自动重启），用 `net start|stop <服务名>` 或 `deploy-local\start-web.bat`、`deploy-local\stop-all.bat` 等脚本操作，禁止在前台 shell 里长期挂进程：

  | 组件 | 端口 | 服务名 |
  |------|------|--------|
  | 统一入口网关（nginx，配置在 `deploy-local/nginx-8092/`） | 8092 | `suyuan-gateway-8092` |
  | 前端静态服务 + 反向代理 | 5176 | `suyuan-frontend` |
  | 后端 web（uvicorn 3 workers，`backend/.env.guangdong`） | 8000 | `suyuan-web` |
  | 后端 worker（`app.worker`，与 web 成对） | 内部 8011 | `suyuan-worker` |
  | 独立 bge-m3 嵌入服务（权重全机一份，web/worker 经 `EMBEDDING_SERVICE_URL` 调用） | 8020 | `suyuan-embedding` |
  | Redis | 6379 | `suyuan-redis` |
  | PostgreSQL | 5433 | `suyuan-pgsql` |
  | Qdrant | 6334 | `suyuan-qdrant` |

  **重启后端只走 `deploy-local\restart-backend.bat`，禁止手工 `net stop` + `net start`**（`restart-backend.bat check` 只做单代校验，`--dry-run` 只打印进程树）。本机 `net stop`/`taskkill` 走 WMI 会卡死（2189 / 1061），netstat 又把监听 socket 记在已退出的 uvicorn 父进程上，手工重启极易在 8000/8011 上叠出新旧两代；Windows 允许重复绑定同一端口，所以不会报错，只表现为新代码不生效（2026-12-10 实测 8000 叠了 6 代，新接口被旧代返回 404）。重启后必须看到 `single-generation check: OK`（1 wrapper + 1 supervisor + 端口无陌生 PID）才算完成；只看“服务 RUNNING”不够。`start-web.bat`/`start-worker.bat`/`start-frontend.bat` 只用于启动未运行的服务，端口被占会直接报错而不是叠一代；三者内部一律 `net start <服务名>`，禁止再用 `start cmd /c python/npm ...` 起非托管进程。

  修改 `.env.guangdong` 或 `winsvcs` 下服务 XML 后需重启对应服务生效；完整布局、公网入口与运维细节以 `deploy-local/README.md` 为准。
- Linux 部署环境（其他机器）的 web 与 worker 必须在独立于当前终端的会话中启动，禁止依赖前台 shell 或临时工具会话；否则终端会话结束后进程退出，网关将返回 502。启动时使用 `setsid` 脱离会话，并使用 `nohup`、独立日志和 PID 文件：

  ```bash
  cd backend
  BACKEND_PYTHON=/path/to/conda/envs/backend_py311/bin/python
  nohup setsid "$BACKEND_PYTHON" -m uvicorn app.main:app \
    --host 0.0.0.0 --port 8000 --workers 1 --env-file .env --no-proxy-headers \
    > /tmp/suyuan-web.log 2>&1 < /dev/null &
  echo $! > /tmp/suyuan-web.pid

  nohup setsid "$BACKEND_PYTHON" -m app.worker \
    > /tmp/suyuan-worker.log 2>&1 < /dev/null &
  echo $! > /tmp/suyuan-worker.pid
  ```

  启动后必须检查 `ss -ltnp` 中 web 端口和 worker 内部端口均在监听；停止或重启时使用 PID 文件操作对应进程，不能只关闭当前终端。
- 许昌（xuchang）分支的部署环境 web 进程使用 3 个 uvicorn worker 启动（`--workers 3`），用于支撑多并发对话任务；对话（agent SSE）请求由 web 进程处理，跨进程 cancel/steer 依赖环境文件中的 Redis 配置（`REDIS_HOST`/`REDIS_PORT`/`REDIS_DB`/`REDIS_PASSWORD`）。`app.worker` 后台进程仍为单实例，不随 web worker 数量扩展。bge-m3 嵌入权重已收敛到独立服务（`python -m app.services.embedding_server`，默认 `127.0.0.1:8020`）：web/worker 配置 `EMBEDDING_SERVICE_URL` 后走 HTTP 调用、不再各自加载约 1G 权重，多开 worker 不再受模型内存约束；未配置该变量的部署仍按进程本地加载，小内存机器的 worker 上限（如 6.5G 内存机器 ≤3 个 web worker）继续适用。
- Linux 部署机（非本机）按项目分工作树部署，布局如下（其他项目如 jiangxi、xuchang 部署时按实际环境单独规划，不受本条约束，详见 `deploy/nginx/README.md`）：
  - 风清气智（main 共享项目，工作树 `/home/xckj/suyuan-main`）：前端 5174（容器 `suyuan-nginx`，挂载该工作树 `frontend/dist`）→ 后端 8000（`backend/.env`，用 `backend/restart_server.sh` 重启）+ 配套 worker（内部端口 8011）。
  - 江苏运维（project/jiangsu-ops 分支，工作树 `/home/xckj/suyuan`）：前端 5175（容器 `suyuan-nginx-jiangsu`，挂载该工作树 `frontend/dist`）→ 后端 8001（`backend/.env.jiangsu-ops`）+ 配套 worker（`python -m app.worker --env-file .env.jiangsu-ops`，内部端口 8012）。
  - 两个 Nginx 容器禁止挂载同一个 `frontend/dist`；风清气智 web/worker 固定从 `/home/xckj/suyuan-main/backend` 启动并使用该目录下的 `backend_data_registry`，江苏运维 web/worker 从 `/home/xckj/suyuan/backend` 启动并使用项目专属 registry。
- 配置文件归属必须按工作树确认，不能把环境文件当作跨项目共享配置：`AGENTS.md`、`deploy/nginx/README.md` 和代码中的默认配置属于共享说明/代码层；`backend/.env.guangdong`（本机）、`backend/.env`、`backend/.env.jiangsu-ops` 是各自部署实例的运行环境文件，只能由对应工作树的 web 与 worker 成对使用。当前工作树若不存在某个环境文件，不得据文档假定它存在或用另一个项目的环境文件替代。
  - 每个项目的 web 进程与 worker 进程必须成对启动（worker 缺失时 fetchers/scheduled-tasks 等接口会 503）。
- 所有部署环境的 `DATA_REGISTRY_DIR` 必须在对应后端环境文件中显式配置为绝对路径；同一项目的 web 与 worker 必须使用同一个值。禁止依赖工作树位置推导持久化目录，切换工作树前须先运行 `python -m app.utils.deployment_preflight --env-file <env-file>` 校验。
- 前端部署后必须确认构建产物包含统一资源接口，并且不再包含旧接口：

  ```bash
  grep -R "resources?presentation_type=document" frontend/dist/assets
  ! grep -R "/office-documents" frontend/dist/assets
  ! grep -R "/visualizations" frontend/dist/assets
  ```

## 后台任务与事件循环隔离规范（后台任务不得与前端竞争）

web/worker 进程的事件循环同时承载前端 API：worker 还承载 web 代理过来的全部 `/api/scheduled-tasks` 管理接口，AsyncIOScheduler 把所有 fetcher、scheduled-task 执行器把所有 agent 工具都跑在同一循环上。一次同步阻塞调用（哪怕只带 30~60 秒超时）会冻结整个循环，让同进程全部前端请求排队。生产实例：NMC 小时抓取任务用同步 requests 把 worker 卡住每小时约 70 秒，定时任务面板点击响应 2~4 秒。规则：

- async 代码内禁止直接调用同步阻塞 IO：`requests`/`urllib`、`httpx` 同步入口、`time.sleep`、`subprocess.run/call/check_*` 等；必须经 `asyncio.to_thread()`（或 `loop.run_in_executor()`）调度到线程。`subprocess.Popen` 仅构造进程不阻塞，可用；其 `wait()/communicate()` 必须走 to_thread。
- 同步客户端方法（如 `gd_suncere_api_client` 的 `query_*`/`_make_request`）在 async 中只能作为 to_thread 的参数出现，不得直接调用，也不得 `await`（await 同步方法会立刻 TypeError）。
- 新后台任务优先用异步客户端（`httpx.AsyncClient`、async SQLAlchemy）；确需同步库时，把同步逻辑收拢为一个同步函数，在 async 入口处一次性 to_thread，不要在循环上散落多次小段同步调用。
- 重 CPU 工作（pandas、openpyxl 大表、报表渲染、SVG 转码）与长批处理同样不得占用事件循环：小批量收拢 + to_thread；小时级批处理放独立进程，不与 web/worker 共循环。
- 守门测试 `backend/tests/core/test_async_no_blocking_calls.py` 静态扫描全部 async def（含同文件同步调用链的传递闭包与跨文件登记的同步客户端方法），违规即测试失败。新增同步客户端的网络方法必须在该测试的 `BLOCKING_METHOD_NAMES` 登记；一次性独立脚本可在 `ALLOWED_FILES` 说明豁免。
- 定位事件循环卡顿：web/worker 日志中的 `event_loop_lag`（loop_watchdog）与 web 的 `scheduled_task_proxy_slow` 告警即阻塞信号；采样用 `py-spy dump`。
- 同步存储层（`scheduled_task_*_storage`）经 `app/db/sync_bridge.py` 的 `run_db()` 落到常驻线程池：**每个池线程持有私有事件循环和池化引擎**（asyncpg 连接不能跨事件循环复用）。禁止退回"每次查询 `create_async_engine` + `NullPool`"——本机 asyncpg 单次握手约 200ms，会让每个定时任务管理接口固定多付 200~300ms，并在 fetcher 批量落库时（每小时 504 行）造成连接风暴和数秒级尖峰。
- `run_db()` 内部用 `loop.run_until_complete` 而非 `run_coroutine_threadsafe`（后者要求目标循环已在 `run_forever`）。池大小 6 容纳 1 层嵌套调用（协程内再同步调 `run_db`，见 `tests/scheduled_tasks/test_runtime_monitor_tool.py`）；加深嵌套层级必须同步调大 `_DB_POOL_SIZE`，否则会耗尽线程死锁。

## 上下文注入选型策略（工具描述 / skill / describe_table / deferred tools）

写入请求上下文的约束文本按"稳定性 × 内容类型"三选一，禁止把长文档整体内联进工具描述或系统提示词（单工具 schema 与单模式注入总量受 `backend/tests/test_agent_mode_context_budget.py` 预算上限守门）：

- **工具描述**：只放路由（是什么/何时用/红线）与高频速查，保持缓存稳定前缀精炼。少变的基础规范（SQL 方言、白名单红线、路径约定等）通过引用固定文档路径渐进读取（read_file 按需整读）；引用路径优先由工具结果或错误信息给出（确定性触发），描述内只留一行指引。硬约束优先做成运行时校验，错误信息即召回钩子，不依赖模型自觉读文档。
- **运行时校验与错误反馈设计**（2026-11-27 示范区案例定版）：工具是服务意图的，不是审查参数形态的。校验分两层——**业务红线必须硬校验**（standard/periodType/caliber 等口径红线，错误信息写明合法值与理由）；**参数形态不做死板拒绝**（如"describe_cube 不能与查询参数同时传入"这类形态校验），意图明确时直接服务意图（混合调用按查询执行、summary 轻注被忽略项），参数问题交给成员校验器给具体纠错。校验错误必须可自愈：带相近成员召回（difflib）、带正确用法指引，一条错误要让模型下一步就能修对；否则模型原地重试形成乒乓（曾因 describe+查询硬拒绝致真实对话 3 轮弹回，改为按查询执行后一轮出数）。误导性建议比没有建议更糟：沙箱/契约类错误要区分"路径写错"与"路径正确但未挂载/未声明"（会话数据文件裸 FileNotFoundError 应指引 input_files/read_session_resource，勿说"检查路径"）。重复无效行为的收口提醒放工具结果 summary 轻注（进程内计数、fail-open，第 3 次起提示），不改熔断、不加查询模板——工具描述与提示词给业务口径和纪律，具体参数由模型自主决策。目录/能力类信息在两个确定性时机送达（2026-11-27 同比案例补充）：校验失败附该 Cube 紧凑成员速查（错误即目录，`_member_digest`）；成功结果发现 Cube 含本次完全未查的同类能力成员（如 *YoY 官方同比）时 summary 附一行提示（`_related_member_hint`）——已在查询过同类成员时不重复提示，避免噪音。
- **skill（list_skills/view_skill）**：灵活、偏业务流程的知识（编排方法、领域拆分、成稿风格等），人编常调、改文件即生效。技能目录（`backend/docs/skills`、项目 `skills_dir`）是**用户可维护资产**：Agent 的 `write_file`/`edit_file` 对该目录放行（`path_config.agent_skill_write_roots()`），写入后自动重建 `SKILLS_INDEX.md`，因此"生成/修改技能"可在会话内闭环；写法契约见技能 `skill-authoring`。工具描述在入口点名技能（如"编排前先 view_skill: xxx"），并配失败可见的确定性校验兜底。
- **describe_table（工具参数按需取数）**：具体表/字段信息等由数据管道生成的契约，单一来源零漂移、按表粒度取用；支持批量与表名索引（如 `describe_table='tables'`），错误信息带模糊纠错提示。
- **deferred tools（tool_search 按需注入 schema）**：解决"模式工具**数量**多"（与前三通道解决"单工具**内容**大"正交、可叠加）。模式 opt-in 后非 always_on 工具以薄存根常驻（name+路由描述，参数契约不注入；≤600 字符小工具豁免），运行时注入 `tool_search` 检索入口（算法移植自 ZCode：切词/`+`必含/`select:` 批量/打分，结果体积守门）；模型调用存根工具即升级回全 schema，发现状态经会话历史派生跨轮次持久（ZCode 派生思想：历史是唯一状态源），盲调失败时 observation 附完整契约兜底。配置三层：共享表 `DEFERRED_TOOL_MODES`（`app/agent/prompts/tool_registry.py`，默认空=零行为变化）、项目声明 `backend.agent_mode_deferred_tools`（project.yaml，优先于共享表）、全局缰绳 `AGENT_DEFERRED_TOOLS_ENABLED`。高频工具必须进 always_on（发现多一轮 LLM 往返）；机制实现 `app/tools/agent_tools/tool_search_tool.py` + `app/agent/tool_adapter.py:apply_deferred_tool_stubs`。
- 选型口诀：真相在管道 → 工具参数按需取；真相在人且常调 → skill；少变基础规范 → 引用文档渐进读取；真相在子模式 → 父侧只留一行定位；工具数量多 → 模式 opt-in deferred tools。参考实现：`execute_guangdong_mart_sql`（describe_table 契约）、技能 `agent-workflow-orchestration`（编排细则）、`tool_search` 三件套（deferred tools，江西 api_catalog 的运行时级推广）。

## 分支与更新归属规范

- 定位分工：`main` 承载平台架构与跨项目机制；`project/*` 分支承载具体项目的定时任务、业务场景与业务资产。需求只属于单个项目的代码，归该项目分支。
- 共享层改动一律提交到 `main`：`backend/app` 不带项目名的路径、`backend/tests` 共享测试、`backend/config`、`frontend/src` 公共组件与配置、CI、`.gitignore`、`AGENTS.md`。
- 项目改动提交到对应 `project/*` 分支：`backend/app` 下带项目名的路径（如 `tools/jiangsu/**`、`fetchers/jiangsu_*`、`fetchers/weather/jiangsu_*`、`scenarios/xuchang_*`）、`backend/app/db/repositories/jiangsu_*`、`backend/app/db/models` 中的项目模型、`projects/<project>/**`（project.yaml、scheduled_tasks、项目文档与技能）、`backend/tests/test_jiangsu_*`、`backend/tests/project_config/test_<project>_*`（如 test_guangdong_modes.py）、项目专属前端（如 StationhouseInspectionPanel）。
- 判定准则（需求归属优先于实现耦合）：为单一项目需求编写、或当前只有单个项目使用的代码，归该项目分支，并应放在带项目名的路径下，使归属可按路径识别；内容依赖 `projects/*/project.yaml`、`settings.project_id` 分支逻辑的一律归项目分支。反之，把代码放入共享路径即视为承诺跨项目复用，该文件此后在项目分支上的改动必须回合 main，不得长期单侧演化。
- 存量归属备注：`backend/app/services/station_operation_monitor/`（站点运行日报与小时采集引擎）为广东专属需求，历史上仅在 `project/guangdong` 演化，按项目层对待、无需回合 main；其他项目复用前，须先提炼为共享引擎提交 main（含把广东专属文案配置化），再由项目分支合并使用。
- 存量归属备注（组分查询，2026-12-11 核定，2026-12-11 迁移完成）：`tools/query/get_pm25_ionic|carbon|crustal`、`tools/query/get_vocs_data`、`utils/vocs_api_client.py`、`utils/particulate_api_client.py`、`utils/particulate_token_manager.py`、`utils/particulate_geo_matcher.py`、`config/external_api_config.yaml` 虽曾在共享路径，实际是广东超级站专用（接口写死 `113.108.142.147:20065`、站点表是广东超站编码、凭据来自广东省级平台，`geo_mappings.json` 在 main 上不存在，main 上这些工具站点解析返回空）。**广东分支已把一期 4 工具、二期 5 工具、上述客户端/配置统一迁到 `tools/guangdong/component_query/` 并改为广东门控注册；共享路径不再保留这套实现。** 其他项目需要组分取数时须自建实现或先把实现提炼成可配置共享引擎提交 main。`backend/config/geo_mappings.json` 仍是广东项目资产（main 无此文件，共享的 `utils/geo_matcher.py`、`services/ops_audit/sup_station_geo.py` 在 main 上缺该文件时按空映射降级）。`utils/query_window_limits.py` 为纯通用模块，保持共享。已删全分支零引用的 `utils/particulate_multi_city_mapper.py`、`utils/vocs_multi_city_mapper.py`（读的两个 mapping JSON 从未提交）。
- 存量备注（后台 fetcher 管线，2026-12-11 盘点、2026-12-12 清除）：未建完的巡检管线 `city_pollution_event_monitor`（污染过程巡检，默认城市广州/深圳/佛山/东莞）、`air_quality_data_quality_monitor`、`fault_diagnosis` 及配套服务、脚本、测试已于 2026-12-12 从 main 整条删除（24 个文件约 6500 行，连同仅为它服务的 `utils/component_station_directory.py`；删除前的最后版本见 `e59892a5`，需要时从历史取回）。删除依据：evidence pack 指向的两个技能文件（`docs/skills/city_pollution_process_analysis.md`、`air_quality_data_quality_analysis.md`）**任何分支都不存在**；组分站点映射从未入库（组分恒空）；`event_conclusion.json` 没有写入方；产物在仓内没有任何代码消费。通用的 `knowledge_base/graph_guidance.py`、`project_bindings.py` 保留（其他项目分支在用）。`lifecycle_manager._configured_fetchers` 在项目未声明 `backend.fetchers` 时仍按历史默认行为启用全部 fetcher。 `jining_era5`、`jining_quick_trace` 是风清气智上有意保留的济宁试点（2026-12-11 确认），不是遗留代码，勿清理。
- 混合文件（如 `tools/__init__.py`、`tool_registry.py`）：先在 main 提交共享部分，项目分支合并后再叠加项目部分。项目专属注册块在一个文件内只允许出现一次；合并共享文件后必须重启对应服务验证启动（曾因 main 侧复制了广东工具注册块，合并后 guangdong 全部进程重复注册崩溃）。
- 工作流程：先在 main 提交共享改动 → 项目分支 `git merge main` → 再提交项目改动。禁止在项目分支直接修改共享层文件而不回合 main（带项目名的路径与上条存量备注所列文件除外）。
- 项目分支每天开工先 `git merge main`；共享层文件的改动永远以 main 为准。
- 禁止提交：`backend/.env.*`（模板除外）、`frontend/dist-*`、`backend/backend_data_registry*`、`suncere*/`（见 .gitignore）。

## 2026-11-27 统一鉴权平台第三方单点登录接入（已提交推送，5b28ad7f xuchang / 03251af0 main / e1662feb merge）

- **方案**：统一门户  以第三方系统单点打开 ，复用江苏分支已验证代码移植到 SUYUAN 语境。三种入口形态全支持：①getThirdUrl （主路径）②directAuthorize 授权码回跳  ③dockingThirdUrl （菜单需单点登录）
- **后端**（backend/app/auth/）：oauth_client.py（directAuthorize 提码+/auth/oauth/token 换令牌）、third_party_entry.py（JWT 验签+des 解密）、routes.py 5 端点、middleware 白名单 4 路径、core/middleware.py 注册 oauth_client、settings.py 7 项（AUTH_OAUTH_*、AUTH_THIRD_*）
- **前端**（frontend/src/auth/）：entryToken.js（三形态凭证提取，hash 内 query 兼容）、oauthApi.js、authStore/routerGuard/http 接线（401 跳登录、入口凭证地址栏清洗）
- **平台 DB 配置**（mysql8 容器 XuChangAuth）：sys_business_system id=4 溯源智能体/SUYUAN；sys_dictionary_item id=76 JWT_SECRET_KEY.SECRET_KEY（is_sensitive 0）、id=86 SJZX_THIRD_SYSTEM/SUYUAN=**JSON 格式** （getThirdUrl 把该 value 当 JSON parse，纯 URL 串会失败——与旧 THIDEMO 纯串条目不同）、id=87 THIRD_CALL_BACK_URL/SUYUAN=jwt-login URL（directAuthorize 回调白名单 equals 校验）；nacos 网关白名单加 （CFG_PLATFORM_GATEWAY_WHITELIST，nacos 凭据 nacos/suncere*0915）
- **backend/.env**（未提交，备份 .env.bak-oauth-*）：AUTH_SYS_CODE=SUYUAN、AUTH_OAUTH_CLIENT_ID/SECRET=SUYUAN/suyuan2026secret、AUTH_THIRD_JWT_SECRET=2A3D1678-64D2-4527-B3C3-621BB622C0DD、AUTH_THIRD_MINT_REDIRECT_URI=jwt-login URL
- **关键踩坑**：①directAuthorize 回 **303**（非 302），oauth_client 只认 302 导致静默拒绝——已兼容 301/302/303/307；②web 重启后 uvicorn 3 workers 启动慢（~30s），health 检查别太早；③directAuthorize 参数语义（反汇编 OauthController）：secretName 必须是 sys_user.user_name（登录名如 ScGuanLy），userMark 任意非空、timestamp 仅 SYS_AUTH_TYPE=1 时校验；④getThirdPathJwt/JwtUtils.createToken（反汇编 SysDockingThirdUrlController）：JWT claims jti=平台用户ID、sub=user_name、custom=字典 param（#{userName} 替换姓名）、HS256 key=Base64(SECRET_KEY 字节)、exp=120s；⑤getThirdUrl 入口分支：type=1 走 getThirdPathToLogin（需登录）、其余走 getThirdPathJwt 拼回调 URL
- **端到端已验证**：模拟平台签 JWT → 公网入口 （前端 standalone base=/suyuan/api/suyuan，网关 rewrite ）→ 200 accessToken →  返回超级管理员（authSource=company）。前端已 build + nginx 重启（容器 aef07405863d）
- **部署状态**：web 已重启生效；平台菜单挂 SUYUAN 入口（urlType=2 window.open）待管理员在门户配置；测试 auth 130/130 过（1 存量失败 ml_predictor StandardScaler NameError 为并行会话区域）；测试债：tests/test_visual_id_protocol.py 收集错误（StandardScaler，非本次）
- **遗留**：菜单点击的门户端 getThirdUrl 全链路需平台管理员配菜单后实测（JWT 签发/验签/换令牌各环节均已单测+实测覆盖）；des 入口未实测（密钥反汇编确认，3DES 实现有单测）

## 2026-11-27 统一鉴权平台第三方单点登录接入（已提交推送，5b28ad7f xuchang / 03251af0 main / e1662feb merge）

- **方案**：统一门户 `http://117.159.53.11:60787` 以第三方系统单点打开 `/suyuan/`，复用江苏分支已验证代码移植到 SUYUAN 语境。三种入口形态全支持：①getThirdUrl 带 token 参数（HS256 JWT，主路径）②directAuthorize 授权码回跳带 code ③dockingThirdUrl des 加密串（菜单"需单点登录"）
- **后端**（backend/app/auth/）：oauth_client.py（directAuthorize 提码+/auth/oauth/token 换令牌）、third_party_entry.py（JWT 验签+des 解密）、routes.py 5 端点、middleware 白名单 4 路径、core/middleware.py 注册 oauth_client、settings.py 7 项（AUTH_OAUTH_*、AUTH_THIRD_*）
- **前端**（frontend/src/auth/）：entryToken.js（三形态凭证提取，hash 内 query 兼容）、oauthApi.js、authStore/routerGuard/http 接线（401 跳登录、入口凭证地址栏清洗）
- **平台 DB 配置**（mysql8 容器 XuChangAuth）：sys_business_system id=4 溯源智能体/SUYUAN；sys_dictionary_item id=76 JWT_SECRET_KEY.SECRET_KEY（is_sensitive 0）、id=86 SJZX_THIRD_SYSTEM/SUYUAN=JSON 格式 {"url":".../suyuan/api/auth/oauth/jwt-login","paramKey":"token"}（getThirdUrl 把该 value 当 JSON parse，纯 URL 串会失败——与旧 THIDEMO 纯串条目不同）、id=87 THIRD_CALL_BACK_URL/SUYUAN=jwt-login URL（directAuthorize 回调白名单 equals 校验）；nacos 网关白名单加 /api/auth/oauth/**（CFG_PLATFORM_GATEWAY_WHITELIST，nacos 凭据 nacos/suncere*0915）
- **backend/.env**（未提交，备份 .env.bak-oauth-*）：AUTH_SYS_CODE=SUYUAN、AUTH_OAUTH_CLIENT_ID/SECRET=SUYUAN/suyuan2026secret、AUTH_THIRD_JWT_SECRET=2A3D1678-64D2-4527-B3C3-621BB622C0DD、AUTH_THIRD_MINT_REDIRECT_URI=jwt-login URL
- **关键踩坑**：①directAuthorize 回 303（非 302），oauth_client 只认 302 导致静默拒绝——已兼容 301/302/303/307；②web 重启后 uvicorn 3 workers 启动慢（约 30s），health 检查别太早；③directAuthorize 参数语义（反汇编 OauthController）：secretName 必须是 sys_user.user_name（登录名如 ScGuanLy），userMark 任意非空、timestamp 仅 SYS_AUTH_TYPE=1 时校验；④getThirdPathJwt/JwtUtils.createToken（反汇编 SysDockingThirdUrlController）：JWT claims jti=平台用户ID、sub=user_name、custom=字典 param（#{userName} 替换姓名）、HS256 key=Base64(SECRET_KEY 字节)、exp=120s；⑤getThirdUrl 入口分支：type=1 走 getThirdPathToLogin（需登录）、其余走 getThirdPathJwt 拼回调 URL
- **端到端已验证**：模拟平台签 JWT → 公网入口 /suyuan/api/suyuan/auth/oauth/jwt-login（前端 standalone base=/suyuan/api/suyuan，网关 rewrite /suyuan/api/(.*) → /api/$1）→ 200 accessToken → /auth/me 返回超级管理员（authSource=company）。前端已 build + nginx 重启（容器 aef07405863d）
- **部署状态**：web 已重启生效；平台菜单挂 SUYUAN 入口（urlType=2 window.open）待管理员在门户配置；测试 auth 130/130 过（1 存量失败 ml_predictor StandardScaler NameError 为并行会话区域）；测试债：tests/test_visual_id_protocol.py 收集错误（StandardScaler，非本次）
- **遗留**：菜单点击的门户端 getThirdUrl 全链路需平台管理员配菜单后实测（JWT 签发/验签/换令牌各环节均已单测+实测覆盖）；des 入口未实测（密钥反汇编确认，3DES 实现有单测）
