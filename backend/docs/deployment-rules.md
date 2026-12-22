# 构建与部署

先确认目标主机、项目、工作树与服务管理方式。下列端口和进程数是部署记录，执行前以目标机配置为准。已有托管服务必须沿用服务管理器。

## 通用要求

- 前端源码唯一目录：仓库内的 `frontend/`。
- 前端构建必须在该目录执行：

  ```bash
  cd frontend
  npm run build:standalone
  ```

- 正式前端静态资源唯一来源：`frontend/dist`，由部署环境配置的静态资源服务提供。
- 构建完成后按部署环境的静态资源服务方式重新加载或发布前端资源。

- 禁止在项目根目录直接执行 `npm run build`，禁止维护第二套前端 bundle。
- 每个项目的 web 进程与 worker 进程必须成对启动（worker 缺失时 fetchers/scheduled-tasks 等接口会 503）。
- 配置文件归属必须按工作树确认，不能把环境文件当作跨项目共享配置：`AGENTS.md`、`deploy/nginx/README.md` 和代码中的默认配置属于共享说明/代码层；`backend/.env.guangdong`（广东 Windows）、`backend/.env`、`backend/.env.jiangsu-ops` 是各自部署实例的运行环境文件，只能由对应工作树的 web 与 worker 成对使用。当前工作树若不存在某个环境文件，不得据文档假定它存在或用另一个项目的环境文件替代。
- 所有部署环境的 `DATA_REGISTRY_DIR` 必须在对应后端环境文件中显式配置为绝对路径；同一项目的 web 与 worker 必须使用同一个值。禁止依赖工作树位置推导持久化目录，切换工作树前须先运行 `python -m app.utils.deployment_preflight --env-file <env-file>` 校验。
- 前端部署后必须确认构建产物包含统一资源接口，并且不再包含旧接口：

  ```bash
  grep -R "resources?presentation_type=document" frontend/dist/assets
  ! grep -R "/office-documents" frontend/dist/assets
  ! grep -R "/visualizations" frontend/dist/assets
  ```

## 广东 Windows

- 广东项目的部署机（Windows，工作树 `M:\suyuan-guangdong`，分支 `project/guangdong`）。全部组件为 WinSW Windows 服务（配置在 `M:\suyuan-tools\winsvcs\`，开机自启、崩溃自动重启），用 `net start|stop <服务名>` 或 `deploy-local\start-web.bat`、`deploy-local\stop-all.bat` 等脚本操作，禁止在前台 shell 里长期挂进程：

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

  **重启后端只走 `deploy-local\restart-backend.bat`，禁止手工 `net stop` + `net start`**（`restart-backend.bat check` 只做单代校验，`--dry-run` 只打印进程树）。广东主机 `net stop`/`taskkill` 走 WMI 会卡死（2189 / 1061），netstat 又把监听 socket 记在已退出的 uvicorn 父进程上，手工重启极易在 8000/8011 上叠出新旧两代；Windows 允许重复绑定同一端口，所以不会报错，只表现为新代码不生效（2026-12-10 实测 8000 叠了 6 代，新接口被旧代返回 404）。重启后必须看到 `single-generation check: OK`（1 wrapper + 1 supervisor + 端口无陌生 PID）才算完成；只看“服务 RUNNING”不够。`start-web.bat`/`start-worker.bat`/`start-frontend.bat` 只用于启动未运行的服务，端口被占会直接报错而不是叠一代；三者内部一律 `net start <服务名>`，禁止再用 `start cmd /c python/npm ...` 起非托管进程。

  修改 `.env.guangdong` 或 `winsvcs` 下服务 XML 后需重启对应服务生效；完整布局、公网入口与运维细节以 `deploy-local/README.md` 为准。

- web 服务的 `--workers 3` 在本机会触发 `accept()` 竞争并卡死事件循环，表现为前端请求随机挂起数秒到数分钟（见[事件循环隔离](async-isolation.md)）。已验证的处置：把 `M:\suyuan-tools\winsvcs\suyuan-web\suyuan-web.xml` 中的 `--workers 3` 改为 `--workers 1`，再执行 `deploy-local\restart-backend.bat web`（单进程 uvicorn 走 Proactor 事件循环；重启脚本的单代校验同样适用）。截至 2026-12-21 服务 XML 仍为 3 workers，尚未变更。

## 许昌 Linux

- 许昌 Linux 部署机（4C/15G，内存长期紧张、swap 常年占满）部署纪律：
  - `backend/restart_server.sh`（阻塞约 2 分钟直到 health 通过）与 `npm run build:standalone`、pytest 等重命令**严禁并发**，必须串行并等待上一条命令完全退出。
  - 构建/测试等重命令用 systemd-run 包内存上限：`systemd-run --scope -p MemoryMax=3G npm run build:standalone`；pytest 用 `-p MemoryMax=2G`。
  - 重命令执行前先 `free -m`；`available` 低于 2G 时不启动新的构建/重启/pytest。
  - 整机护栏：`/etc/cron.d/suyan-oom-guard`（每分钟检查，MemAvailable<1500MB 时杀 oom_score 最高的非受保护进程）；opencode 容器限 3G；suyuan-web 限 MemoryMax=5G。2026-12-02 上午的整机卡死即构建与重启并发所致，勿重演。
  - **PyTorch 已换 CPU 版**（2026-12-02）：`torch 2.14.0+cpu`，单进程 import 从 647MB 降到 258MB；nvidia-*/triton pip 包已卸载。**勿再安装 cu 版本或 nvidia-* 依赖**（回滚记录在 /root/torch_migration_backup.txt）。服务 unit 的 LD_PRELOAD 保留 torch 库预载（aarch64 TLS 规避），已去掉 nvpl 条目。
  - uvicorn web 已从 `--workers 3` 调整为 `--workers 2`；swap 已扩至 12G（/dev/dm-1 4G + /swapfile 8G，fstab 持久化），2026-12-02 13:00 已排空积压。
  - `suyan-embedding.service` unit 文件曾被宿主安全机制异常删除并已重建（2026-12-02）；若再遇 unit 文件失踪，用 `systemctl cat` 核对并按部署机备份恢复。

历史示例中的 3 个 web worker 已由上述 2 个替代。后台 app.worker 保持单实例。跨进程取消与补充消息依赖同一 Redis 配置。web 与 worker 通过 EMBEDDING_SERVICE_URL 使用独立嵌入服务（默认 127.0.0.1:8020），未配置时各进程会单独加载权重。

## 其他 Linux 实例

- Linux 部署机按项目分工作树部署，布局如下（其他项目如 jiangxi、xuchang 部署时按实际环境单独规划，不受本条约束，详见 `deploy/nginx/README.md`）：
  - 风清气智（main 共享项目，工作树 `/home/xckj/suyuan-main`）：前端 5174（容器 `suyuan-nginx`，挂载该工作树 `frontend/dist`）→ 后端 8000（`backend/.env`，用 `backend/restart_server.sh` 重启）+ 配套 worker（内部端口 8011）。
  - 江苏运维（project/jiangsu-ops 分支，工作树 `/home/xckj/suyuan`）：前端 5175（容器 `suyuan-nginx-jiangsu`，挂载该工作树 `frontend/dist`）→ 后端 8001（`backend/.env.jiangsu-ops`）+ 配套 worker（`python -m app.worker --env-file .env.jiangsu-ops`，内部端口 8012）。
  - 两个 Nginx 容器禁止挂载同一个 `frontend/dist`；风清气智 web/worker 固定从 `/home/xckj/suyuan-main/backend` 启动并使用该目录下的 `backend_data_registry`，江苏运维 web/worker 从 `/home/xckj/suyuan/backend` 启动并使用项目专属 registry。

### 仅限未托管的 Linux 服务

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
