# 定时任务面板加载缓慢定位报告（2026-12-21）

> **环境**：广东部署机（Windows Server，build 10.0.14393），工作树 `M:\suyuan-guangdong`，分支 `project/guangdong`。Python 3.11.9（conda `backend_py311`，OpenSSL 3.0.13），uvicorn 0.32.0，httpx 0.27.2，web 以 `--workers 3` 运行。文中时间均为本机时间（UTC+8）。
>
> **数据口径**：标注「实测」的为本次直接测量；标注「推断」的为依据实测作的解释，未单独验证。

## 一句话结论

定时任务接口本身不慢（worker 上多数在 50 毫秒以内，不限时间窗口的结果查询最长约 200 毫秒），慢在 **web 进程的事件循环被两类阻塞卡住**：

1. **`accept()` 竞争（主因，未解决）**：uvicorn 的 3 个子进程共享同一个监听套接字，被新连接同时唤醒后，没抢到连接的进程阻塞在 `accept()` 里，直到下一个新连接到来才返回，期间该进程的全部请求排队。30 分钟采样中它占 web 进程全部阻塞时间的 96%，单次最长 200 秒，历史日志里最长 735 秒。
2. **代理逐请求新建 httpx 客户端（已修复）**：本机新建一个默认校验的 `httpx.AsyncClient()` 需 6~8 秒并同步阻塞事件循环，web→worker 的三个代理中间件每个请求都新建一次。

第 2 项已修复并提交（实测每请求 7.6~8.2 秒 → 2.7~5.4 毫秒），其中定时任务代理部分已随 10:30 的重启生效。第 1 项的处置是把 web 改为 `--workers 1`，**尚未执行**。

## 现象

- 用户反馈：左侧面板点击定时任务后，结果加载很慢。
- 网关访问日志（秒级精度，按响应完成时刻记录）中 09:20–09:25 的面板加载：任务列表返回后，再过 1–4 秒才有执行结果、筛选项、执行记录；09:23:47 那一次到 09:24:00 才返回，间隔 13 秒。
- web 日志同一时间窗：`event_loop_lag lag_ms=19437`、`21062`，`scheduled_task_proxy_slow elapsed_ms=2163`、`2310`。

## 排查过程

| 怀疑点 | 实测 | 结论 |
| --- | --- | --- |
| worker 上的接口耗时（直连 8011，各 5 次） | 任务列表 8~14ms；统计 4~14ms；执行结果 33~47ms（3 天窗口）/ 169~206ms（不限窗口）；筛选项 13~19ms；执行记录 34~65ms | 接口本身不慢 |
| 机器资源 | `M:` 为本地 NTFS 盘；内存 128G 可用约 70G；28 逻辑核、负载低 | 排除 |
| 整机冻结 | 610 秒卡顿期间（07:10–07:20），nginx 持续正常响应 IIS 运维平台页面 | 排除，卡顿只发生在 web 进程 |
| web 事件循环 | 看门狗 13.5 小时记录 110 次不低于 1 秒的卡顿，3 个进程单次最长 86 / 610 / 736 秒 | **问题所在** |
| 阻塞点定位 | `py-spy dump --nonblocking` 每秒采样 30 分钟 | 96% 的阻塞时间卡在 `accept()`，其余主要是 httpx 加载证书 |

## 根因一：多进程共享监听套接字的 `accept()` 竞争

### 证据

**卡住时的栈**（09:56–09:58 对 web 进程抓取，Python 帧与原生帧）：

```
Thread (idle): "MainThread"
    ZwWaitForSingleObject (ntdll.dll)
    ... (mswsock.dll)
    AcceptEx (mswsock.dll)
    WSAAccept (WS2_32.dll)
    accept (WS2_32.dll)
    ...
    accept (socket.py:294)                      ← Python 最内层帧
    _accept_connection (asyncio\selector_events.py:165)
    _run (asyncio\events.py:84)
    _run_once (asyncio\base_events.py)
    run_forever (asyncio\base_events.py:608)
```

线程状态为 idle，即阻塞在系统调用里；此时事件循环的其余协程（看门狗、已建立连接上的请求）全部停摆。

**30 分钟非阻塞采样统计**（09:46–10:15，3 个 web 进程，共 34 次不低于约 1 秒的阻塞，累计 519 秒）：

| 最内层帧 | 次数 | 累计 | 单次最长 |
| --- | --- | --- | --- |
| `accept (socket.py)` ← `_accept_connection` | 21 | 500.0 秒 | 200.8 秒 |
| `load_ssl_context_verify (httpx/_config.py)` | 5 | 11.0 秒 | 4.0 秒 |
| asyncio 内部瞬态帧（采样瞬间的 1 秒级样本） | 8 | 约 8 秒 | 1 秒 |

`accept()` 类阻塞中不低于 3 秒的记录（开始时刻 / 时长）：09:55:59 / 200.8 秒，10:04:14 / 74.0 秒，10:09:23 / 52.0 秒，10:11:10 / 45.0 秒，10:12:14 / 25.0 秒，09:46:37 / 21.0 秒，10:05:28 / 18.0 秒，09:47:16 / 13.0 秒，10:02:11 / 13.0 秒，10:05:50 / 13.0 秒。

**看门狗历史统计**（`event_loop_lag`，不低于 1 秒，2026-12-20 21:57 至 12-21 09:26 共 13.5 小时）：

| web 进程 | 次数 | 平均 | 单次最长 |
| --- | --- | --- | --- |
| 1702268 | 32 | 20.2 秒 | 86.3 秒 |
| 1702280 | 40 | 69.5 秒 | 609.8 秒 |
| 1702400 | 38 | 57.1 秒 | 735.6 秒 |

长卡顿在夜间低流量时段（23:52–00:38，单次最长 736 秒）和早间使用高峰（07:20–09:30，单次最长 610 秒）都出现过；卡顿次数随流量上升：10:30 重启后的 57 分钟内 108 次、累计 825 秒，单次最长 39.0 / 19.2 / 16.2 / 15.0 / 14.9 秒。

**积压请求集中返回的特征**：07:20:35–07:25:56 两个 web 进程卡 321 秒，期间 nginx 访问日志在 07:22–07:24 零记录，07:25:56 起的 4 秒内集中写入 109 条。

### 机理

- uvicorn 0.32.0 在 `--workers N` 时给每个子进程套上 `WindowsSelectorEventLoopPolicy`（实测临时实例：3 进程时子进程为 `_WindowsSelectorEventLoop`，1 进程时为 `ProactorEventLoop`）。子进程通过 `WSADuplicateSocket` 得到同一个监听套接字的副本。
- 新连接到来时，所有子进程的 `select()` 同时报告可读并同时调用 `accept()`。抢到的进程正常返回；未抢到的进程阻塞在 `WSAAccept → AcceptEx` 的事件等待上。
- **受控复现**（不涉及生产服务，回环地址、临时端口，3 个子进程共享一个监听套接字）：

| 场景 | 结果 |
| --- | --- |
| 竞争失败者在 0.4 秒后才调用 `accept()`（没有真正同时） | 立即抛 `BlockingIOError`，不阻塞 |
| 3 个进程被同一连接同时唤醒、同时 `accept()`，200 个连接 | 2 个子进程在流量停止后 20 秒仍未返回；第 3 个只接了 52 个连接，17 次 `accept()` 耗时恰为到下一个连接的间隔（50 / 100 毫秒） |
| 同上，监听套接字设 20 毫秒超时 | 3 个子进程全部未返回 |

- 生产中为什么能卡很久（推断）：阻塞要等**新的**连接到来才可能返回；而浏览器、nginx、Node 静态服务到 web 之间多为 keep-alive 长连接，新连接稀疏，尤其在只有少数用户在线、且他们的请求正卡住时。

### 已验证无效的办法

- 给监听套接字设超时：阻塞发生在 WS2_32 内部，Python 层超时不起作用（见上表）。

### 可行方向（均未执行）

| 方向 | 依据 | 代价 |
| --- | --- | --- |
| web 改 `--workers 1` | 单进程不竞争，且走 Proactor 事件循环。用临时实例验证了 HTTP、FastAPI WebSocket 路由、aiohttp WebSocket 客户端（实时语音转发）在 Proactor 下可用；`restart-backend-tree.py` 的单代校验对单进程同样成立 | 失去进程级隔离，其余阻塞会影响全部请求而不是三分之一。容量上余量充足：10:30 起 54 分钟内 3 个进程合计 237 CPU 秒，约相当于单核的 7% |
| 每个进程独立监听，由前置代理分发 | 从结构上消除共享监听 | 需要新增端口与分发配置 |
| 自定义启动脚本，多进程下强制 Proactor | 保留进程级隔离 | uvicorn 命令行没有跳过事件循环设置的选项（`--loop` 只有 auto / asyncio / uvloop），要自写启动脚本并改服务定义 |

## 根因二：代理逐请求新建 httpx 客户端

### 证据

- py-spy 采样中 5 次、累计 11 秒卡在 `load_ssl_context_verify (httpx/_config.py:149)` ← `load_ssl_context`，即 `httpx.AsyncClient()` 的构造过程，发生在代理中间件里。
- 本机计时（同一解释器，单位毫秒）：

| 操作 | 耗时 |
| --- | --- |
| 读 `cacert.pem` 文件 | 0~1 |
| `load_verify_locations`，1 张证书 | 5~28 |
| `load_verify_locations`，5 张 | 32~64 |
| `load_verify_locations`，20 张 | 167~571 |
| `load_verify_locations`，120 张（certifi 全量） | 6433~6534 |
| `ssl.create_default_context()`（Windows 证书库） | 29~36 |
| `cryptography` 解析 20 张证书 | 约 1 |
| `httpx.AsyncClient()`，默认校验 | 8369~8426 |
| `httpx.AsyncClient(verify=False)` | 2~3 |

证书数增加 6 倍，耗时增加约 37 倍，是平方级增长；慢在 OpenSSL 把证书加入证书仓，不在读文件或 PEM 解析。

### 修复前后对比

真实 HTTP、同一事件循环、未打桩的 httpx 客户端，经真实的代理中间件转发到临时上游：

| | 首个请求 | 后续每个请求 |
| --- | --- | --- |
| 修复前（每请求新建客户端） | 8225 毫秒 | 7629~8158 毫秒 |
| 修复后（复用一个客户端） | 60 毫秒 | 2.7~5.4 毫秒 |

## 已做改动

| 文件 | 内容 |
| --- | --- |
| `backend/app/core/worker_http_client.py`（新增） | `WorkerHttpClient`：进程内复用一个 `httpx.AsyncClient`；worker 为明文 HTTP 时不加载证书包；超时按请求传递；lifespan 结束时关闭；空闲连接 3 秒过期（短于 worker 端 5 秒的 keep-alive） |
| `backend/app/core/scheduled_task_worker_proxy.py` | 改用共用客户端 |
| `backend/app/core/fetcher_worker_proxy.py` | 同上 |
| `backend/app/core/social_account_worker_proxy.py` | 同上 |
| `backend/tests/scheduled_tasks/test_scheduled_task_worker_proxy.py` | 新增 2 个用例：只构建一次客户端、超时按请求传递；lifespan 结束时关闭 |
| `backend/tests/core/test_worker_proxies_share_client.py`（新增） | 抓取器、社交账号代理复用客户端 |
| `backend/docs/async-isolation.md`、`backend/docs/deployment-rules.md` | 记录上述两条约束与处置步骤 |

测试：相关 38 个用例全部通过（两个代理用例文件 12 个、抓取器管理路由与其代理用例 8 个、阻塞调用静态守门 1 个、`tests/core` 其余 17 个）。

## 当前线上状态（截至 11:30）

- **定时任务代理的修复已生效**。10:29 重启 web 时，磁盘上已有该代理的第一版修复（行为与提交版本一致）。对比两代进程：09:39 一代（旧代码）9 个定时任务 GET 中 1 个超过 2 秒；10:30 一代 98 个 GET 中 0 个超过 2 秒，`scheduled_task_proxy_slow` 为 0。网关日志里面板加载基本在任务列表返回的同一秒内完成。
- **`accept()` 竞争仍在**，表现为偶发的数秒等待，例如 10:51:59–10:52:01 一次面板加载前后跨 3 秒。
- 抓取器、社交账号代理的修复以及抽取后的共用客户端类在 10:30 重启**之后**才写入磁盘，尚未被运行中的进程加载，下次重启 web 生效。

## 待执行

1. 把 `M:\suyuan-tools\winsvcs\suyuan-web\suyuan-web.xml` 中的 `--workers 3` 改为 `--workers 1`。
2. 在管理员命令行执行 `deploy-local\restart-backend.bat web`（worker 不受影响，web 中断约 1 分钟）。
3. 验收：重启后 `backend\logs\suyuan-web.out.log` 不应再出现 `event_loop_lag`；定时任务与抓取器请求不应再出现 `*_proxy_slow`。

## 未解决问题（供下一步分析）

1. **`accept()` 竞争**：待部署决策，见上文可行方向。
2. **worker 进程自身的卡顿**：看门狗记录 09:30:02（整 5 分钟的调度时刻）卡 11.0 秒，09:41:12 与 10:31:42（都在重启后约 2 分钟内）各卡约 8.5 秒，10:52:00 卡 1.2 秒。定时任务管理接口跑在这个进程的事件循环上，撞上时面板仍会等待。具体是哪段同步调用没有定位。
3. **其余逐次新建 httpx 客户端的调用点**：静态扫描共 43 处构造，其中 7 处在对象初始化时只建一次、3 处为本次修复的代理，其余 33 处位于函数体内、每次调用新建。本机每处每次可能付出 6~8 秒；这一点只在独立进程里对 httpx 客户端本身实测过，在常驻进程里用 py-spy 抓到的是每次 3~4 秒。这些调用点是否都在请求或工具调用路径上逐次执行，**未逐个核实**。清单：

   | 文件 | 行 |
   | --- | --- |
   | `app/services/llm_service.py` | 1955、2179、2720、2802、2878 |
   | `app/tools/social/web_search/tool.py` | 419、450、476、495、551、570、607、912、941 |
   | `app/external_apis/openmeteo_client.py` | 172、262、454 |
   | `app/api/social_app_routes.py` | 195、213 |
   | `app/social/company_oauth.py` | 53、77 |
   | `app/utils/http_client.py` | 239 |
   | `app/knowledge_base/remote_embedding.py` | 204（同步 `httpx.Client`） |
   | `app/knowledge_base/remote_reranker.py` | 103 |
   | `app/tools/utility/analyze_image_tool.py` | 276 |
   | `app/tools/utility/parse_pdf_tool.py` | 734 |
   | `app/api/knowledge_qa.py` | 536 |
   | `app/core/social_broadcast_worker_client.py` | 43 |
   | `app/external_apis/nasa_firms_client.py` | 106 |
   | `app/external_apis/noaa_hysplit_api.py` | 157 |
   | `app/services/voice_service.py` | 146 |
   | `app/services/semantic_governance/cube_client.py` | 91 |
   | `app/services/tenders/qianlima_client.py` | 477（上下文未核对） |

4. **证书加载平方级耗时的环境原因**：只知道是 conda 自带 OpenSSL 3.0.13 在这台机器上的表现，没有查是 OpenSSL 自身还是终端安全软件干预。
5. **worker 事件循环上的同步调用**：定时任务结果查询、统计、执行记录查询经同步的 `run_db()` 执行，结果列表还对每行做报告目录的磁盘探测，合计每次 33~185 毫秒，直接占用 worker 事件循环。
6. **前端**：点左侧的任务工作区入口时，先 `await fetchTasks()` 取完整个任务列表（约 63KB）才打开面板，再并发请求结果、筛选项、执行记录。

## 复现与验收方法

- **定位阻塞帧**：对每个 web 进程每秒执行 `py-spy dump --pid <pid> --nonblocking`（约 0.17 秒一次，不暂停目标进程），主线程最内层帧不是 `_select (selectors.py:...)` 的样本即视为阻塞；持续约 1 秒以上的记为一次卡顿并输出栈。不要用不带 `--nonblocking` 的轮询采样，它会暂停目标进程。
- **复现 `accept()` 竞争**：父进程在回环地址监听，用 `socket.share(子进程 pid)` 把监听套接字复制给 3 个子进程；子进程 `setblocking(False)` 后在 `select()` 上等待，可读即 `accept()`；父进程每隔 50 毫秒新建一个连接，共 200 个，然后停止。预期至少 2 个子进程的 `accept()` 不再返回。
- **验收**：改单进程并重启后，`backend\logs\suyuan-web.out.log` 中 `event_loop_lag` 的计数应不再增长；网关访问日志中面板加载的多个请求应在同一秒内完成。
