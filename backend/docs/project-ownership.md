# 分支与更新归属

- 定位分工：`main` 承载平台架构与跨项目机制；`project/*` 分支承载具体项目的定时任务、业务场景与业务资产。需求只属于单个项目的代码，归该项目分支。
- 共享层改动一律提交到 `main`：`backend/app` 不带项目名的路径、`backend/tests` 共享测试、`backend/config`、`frontend/src` 公共组件与配置、CI、`.gitignore`、`AGENTS.md`。
- 项目改动提交到对应 `project/*` 分支：`backend/app` 下带项目名的路径（如 `tools/jiangsu/**`、`fetchers/jiangsu_*`、`fetchers/weather/jiangsu_*`、`scenarios/xuchang_*`）、`backend/app/db/repositories/jiangsu_*`、`backend/app/db/models` 中的项目模型、`projects/<project>/**`（project.yaml、scheduled_tasks、项目文档与技能）、`backend/tests/test_jiangsu_*`、`backend/tests/project_config/test_<project>_*`（如 test_guangdong_modes.py）、项目专属前端（如 StationhouseInspectionPanel）。
- 判定准则（需求归属优先于实现耦合）：为单一项目需求编写、或当前只有单个项目使用的代码，归该项目分支，并应放在带项目名的路径下，使归属可按路径识别；内容依赖 `projects/*/project.yaml`、`settings.project_id` 分支逻辑的一律归项目分支。反之，把代码放入共享路径即视为承诺跨项目复用，该文件此后在项目分支上的改动必须回合 main，不得长期单侧演化。
- 混合文件（如 `tools/__init__.py`、`tool_registry.py`）：先在 main 提交共享部分，项目分支合并后再叠加项目部分。项目专属注册块在一个文件内只允许出现一次；合并共享文件后必须重启对应服务验证启动（曾因 main 侧复制了广东工具注册块，合并后 guangdong 全部进程重复注册崩溃）。
- 工作流程：先在 main 提交共享改动 → 项目分支 `git merge main` → 再提交项目改动。禁止在项目分支直接修改共享层文件而不回合 main（带项目名的路径与上条存量备注所列文件除外）。
- 项目分支每天开工先 `git merge main`；共享层文件的改动永远以 main 为准。
- 提交归属的判定口径（2026-12-22 确认）：只有跨项目共用的应用能力才提交 `main`；只服务单个项目的更新，不论合入后对其他分支有无影响，都不提交 `main`——"合入后无害"不是把项目内容放进共享层的理由。已经落在共享文件里的项目专属内容不提升到 main，而是迁到项目扩展点，让共享文件回到与 main 一致。
- 项目扩展点：项目专属 API 路由写在 `projects/<project>/backend/routes/__init__.py` 的 `ROUTERS`（由 `app.core.routing.project_router_specs` 接到共享路由之后、系统兜底路由之前），不要写进共享的 `ROUTER_REGISTRY`。无法携带网关凭证的常驻 agent 接口（推送/回执队列）用共享层的部署级机器令牌 `MACHINE_API_PREFIX` / `MACHINE_ACCESS_TOKEN` 放行，并在项目自己的路由里复核同一令牌；不要在共享中间件或 `config/settings.py` 里加项目命名的放行方法与配置项。
- 禁止提交：`backend/.env.*`（模板除外）、`frontend/dist-*`、`backend/backend_data_registry*`、`suncere*/`（见 .gitignore）。

## 存量特例与迁移记录

- 存量归属备注：`backend/app/services/station_operation_monitor/`（站点运行日报与小时采集引擎）为广东专属需求，历史上仅在 `project/guangdong` 演化，按项目层对待、无需回合 main；其他项目复用前，须先提炼为共享引擎提交 main（含把广东专属文案配置化），再由项目分支合并使用。
- 存量归属备注（组分查询，2026-12-11 核定，2026-12-11 迁移完成）：`tools/query/get_pm25_ionic|carbon|crustal`、`tools/query/get_vocs_data`、`utils/vocs_api_client.py`、`utils/particulate_api_client.py`、`utils/particulate_token_manager.py`、`utils/particulate_geo_matcher.py`、`config/external_api_config.yaml` 虽曾在共享路径，实际是广东超级站专用（接口写死 `113.108.142.147:20065`、站点表是广东超站编码、凭据来自广东省级平台，`geo_mappings.json` 在 main 上不存在，main 上这些工具站点解析返回空）。**广东分支已把一期 4 工具、二期 5 工具、上述客户端/配置统一迁到 `tools/guangdong/component_query/` 并改为广东门控注册；共享路径不再保留这套实现。** 其他项目需要组分取数时须自建实现或先把实现提炼成可配置共享引擎提交 main。`backend/config/geo_mappings.json` 仍是广东项目资产（main 无此文件，共享的 `utils/geo_matcher.py`、`services/ops_audit/sup_station_geo.py` 在 main 上缺该文件时按空映射降级）。`utils/query_window_limits.py` 为纯通用模块，保持共享。已删全分支零引用的 `utils/particulate_multi_city_mapper.py`、`utils/vocs_multi_city_mapper.py`（读的两个 mapping JSON 从未提交）。
- 存量备注（后台 fetcher 管线，2026-12-11 盘点、2026-12-12 清除）：未建完的巡检管线 `city_pollution_event_monitor`（污染过程巡检，默认城市广州/深圳/佛山/东莞）、`air_quality_data_quality_monitor`、`fault_diagnosis` 及配套服务、脚本、测试已于 2026-12-12 从 main 整条删除（24 个文件约 6500 行，连同仅为它服务的 `utils/component_station_directory.py`；删除前的最后版本见 `e59892a5`，需要时从历史取回）。删除依据：evidence pack 指向的两个技能文件（`docs/skills/city_pollution_process_analysis.md`、`air_quality_data_quality_analysis.md`）**任何分支都不存在**；组分站点映射从未入库（组分恒空）；`event_conclusion.json` 没有写入方；产物在仓内没有任何代码消费。通用的 `knowledge_base/graph_guidance.py`、`project_bindings.py` 保留（其他项目分支在用）。`lifecycle_manager._configured_fetchers` 在项目未声明 `backend.fetchers` 时仍按历史默认行为启用全部 fetcher。 `jining_era5`、`jining_quick_trace` 是风清气智上有意保留的济宁试点（2026-12-11 确认），不是遗留代码，勿清理。
