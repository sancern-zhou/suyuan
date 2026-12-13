# 本机应用数据 PostgreSQL（会话历史 / 定时任务执行记录）

远端 `DATABASE_URL`（如火山引擎 weather_db）公网带宽有限（实测 ~30-70KB/s），会话消息与
任务执行记录含大 JSONB 负载，加载一次需数秒到数十秒。本目录在本机部署专用 PostgreSQL，
通过 `SESSION_DATABASE_URL` 承载以下低容量、高延迟敏感表：

- 会话与消息：`sessions`、`session_messages`、`conversation_catalog`
- 会话资源目录：`session_resources`、`session_resource_versions`
- 定时任务执行记录：`scheduled_task_executions`
- Draw.io 数据：`drawio_boards`、`drawio_board_versions`
- 社交账号与任务：`social_users`、`social_session_mappings`、`weixin_scan_tasks`
- 社交报告结果：`social_report_results`

其余表（气象数据、知识库、上传文件等）继续走 `DATABASE_URL`，代码按 URL 自动路由：
`SESSION_DATABASE_URL` 未设置时回退 `DATABASE_URL`，行为与旧版完全一致。

> **2026-12-11 广东主库切换后更新**：广东部署已把 `DATABASE_URL` 整体切到本机库
> （见下方"主库整体迁移"一节），知识库经 `KNOWLEDGE_DATABASE_URL` 显式钉在远端。
> 上文"其余表走 DATABASE_URL"描述的是共享层的默认回落行为，仍适用于未做主库切换的部署。

已知限制：知识问答（KNOWLEDGE_QA）的目录条目由 `knowledge_base/conversation_store.py`
经主库 session 写入，未路由到本机库，因此知识问答会话不出现在会话列表；本部署知识库为空，
暂不影响。若启用知识库，需一并规划该写入路径。

## 启动

```bash
cd deploy/postgres
cp .env.example .env   # 修改 LOCAL_PG_PASSWORD
docker compose -p suyuan-main -f docker-compose.local.yml up -d
```

不同项目分支用不同 Compose 项目名与端口（如 `-p suyuan-jiangsu-ops`、`LOCAL_PG_PORT=5434`）。
注意宿主机 5432 已被 skillhub-postgres 占用，本项目固定使用 5433。

## 后端接入

在对应项目的 `backend/.env` 中设置（web 与 worker 必须同值）：

```dotenv
SESSION_DATABASE_URL=postgresql+asyncpg://suyuan:<password>@127.0.0.1:5433/suyuan_app
```

首次启动前初始化 schema 并迁移数据：

```bash
cd backend
python -m app.db.init_session_db
```

## 数据迁移与回补

`backfill_session_tables.py` 负责从远端库把上述表搬到本机（凭据从 backend/.env 与
本目录 .env 读取，不写死在脚本里）：

```bash
cd deploy/postgres
python backfill_session_tables.py recent --days 7                 # 首次：最近 7 天
python backfill_session_tables.py delta --since 2026-09-21T08:51:58  # 切换前追平增量
python backfill_session_tables.py history --before 2026-09-14T00:00:00  # 后续按会话分批回补历史
```

`recent` 会清空目标表后导入，`delta`/`history` 只增不删。历史会话未回补前，UI 历史列表
只显示已迁移的会话；远端数据保持不变，可随时在带宽空闲时用 `history` 分批补齐。

## 主库整体迁移（2026-12-11，广东）

远端 `weather_db` 持续不稳定后，广东把主库 `DATABASE_URL` 整体切到本机
`127.0.0.1:5433/suyuan_app`（与会话/气象/mart 同库），同时：

- `KNOWLEDGE_DATABASE_URL` 显式钉在远端 `weather_db`（知识库含 PG 大对象原文件，
  且该库是其他分支 `SHARED_KNOWLEDGE_DATABASE_NAME=weather_db` 的共享知识中心，
  远端库对象一律不做删改）；
- 发布数据不经 PG 主库（`query_xcai_city_history` 读远端 SQL Server XcAiDb 的
  `CityAQIPublishHistory` 等发布历史表），保持不动；
- 气象链路 2026-10-29 起已落本地气象库，无需迁移；远端遗留的 era5 副本（~1.9GB）
  冻结作档案，历史补数用 `backend/scripts/fetch_era5_history.py` 从 Open-Meteo 拉取。

活跃应用表存量用 `backfill_main_tables.py` 从旧主库回补到新主库（upsert 幂等，
逐表重试适配不稳定源；默认拒绝知识库域表防止数据分裂）：

```bash
export SRC_DATABASE_URL=postgresql://user:pass@old-host:5432/weather_db  # 旧主库
cd deploy/postgres
python backfill_main_tables.py                    # 默认表：快捷提示词/上传元数据/路由审计/题库
python backfill_main_tables.py --tables report_templates   # 按需追加表
```

前置：新主库先建好 schema（`python -m app.db.prepare_database`，create_all
checkfirst 不会覆盖已有会话/气象表）。回滚：`DATABASE_URL` 换回旧远端地址并删除
`KNOWLEDGE_DATABASE_URL`，重启即可。

## 共享知识库注意

`weather_db` 曾同时充当共享知识库中心（`SHARED_KNOWLEDGE_DATABASE_NAME=weather_db`）。
应用数据迁离远端后，若本项目的知识库数据也随 `sessions` 之外的主库迁移，其他分支的
`SHARED_KNOWLEDGE_DATABASE_NAME`（基于其自身 DATABASE_URL 推导）会指向旧库；跨机场景应
改用完整 `SHARED_KNOWLEDGE_DATABASE_URL` 指向新的中心库。

## 备份

数据迁入本机后为单盘存储，用 `backup.sh` 定时逻辑备份（crontab 示例见脚本头部注释）。
