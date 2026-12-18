# 溯源开发约定

项目的运行环境是 conda 环境 `backend_py311`，本机路径为 `M:\suyuan-tools\envs\backend_py311`（Python 解释器 `M:\suyuan-tools\envs\backend_py311\Scripts\python.exe`）。
执行前核对当前工作树、分支和解释器。不同部署机路径不同，禁止借用其他项目的环境文件。

## 开发前按任务阅读

- 新增或调整场景、模式、委派和工作流，先读[智能体开发规范](backend/docs/agent-development.md)。先复用现有助手。方法用 Skill，操作用 Tool，能力组合用 Plugin，默认入口用 Entry。只有明确需要独立职责或执行流程时才新增模式。
- 工作台场景、共同操作与回执按[工作台规范](backend/docs/workbench-development.md)开发。插件清单、依赖、开关与发布确认按[插件规范](backend/docs/plugin-development.md)开发。
- 评测设计、轨迹诊断、数据集冻结和版本对比遵循[评测规范](backend/docs/agent-evaluation.md)。区分业务结果、诊断信号与未评分案例。
- 文档按读者选型。工具渐进式说明仅供智能体按需阅读。Skill 面向用户和智能体，须方便用户阅读、编辑，并让智能体能据此执行。
- 修改提示词、技能、工具加载、记忆或资源上下文，读[上下文与记忆](backend/docs/agent-context-rules.md)。系统提示词只放定位、流程和输出规范。禁止加入具体工具说明。记忆统一用 `MemoryScope`，禁止为单个模式另开读写路径。
- 新增、修改或评审工具，先读[工具开发规范](backend/docs/tool-development.md)。核对接口、上下文、并发与副作用、结果契约和实际开放范围。
- **查询类工具**：新增、修改或评审取数工具时遵循[查询类工具开发规范](backend/docs/query-tool-development.md)。明确区分零行、统计零值、部分结果与执行失败，只提供有依据的建议，验收时检查模型实际收到的反馈。
- 修改异步代码、数据库访问或后台任务，读[事件循环隔离](backend/docs/async-isolation.md)。禁止在事件循环直接执行阻塞 IO 或重计算，优先异步客户端，同步批次用 `asyncio.to_thread`，长批处理走独立进程。
- 涉及共享与项目归属、合并或提交，读[分支与存量特例](backend/docs/project-ownership.md)。项目分支每天开工先合并 main。共享改动先提交 main，项目合并后再提交专属改动。项目专属注册块只保留一份，合并注册文件后重启验证。
- 构建、部署、重启或在部署机测试前，读[部署规范](backend/docs/deployment-rules.md)。仅在 `frontend/` 执行 `npm run build:standalone`，只发布 `frontend/dist`。web 与 worker 成对运行，显式配置同一绝对路径 `DATA_REGISTRY_DIR`。
- 许昌部署机重命令前检查 `free -m`，可用内存低于 2G 禁止启动。重启、构建、pytest 串行执行，构建和测试按部署规范限内存。广东 Windows 后端重启只用 `deploy-local\restart-backend.bat`，必须通过单代校验。

## 所有改动遵守

- **避免过度工程化**。先验证通用模型、现有工具和 Skill 能否满足需求。优先投入行业数据与口径、专业计算、专家案例和业务闭环。为弥补模型短板而加的逻辑应易于移除，业务评测确认可替代后及时清理，保留必要的权限、复核与审计保障。

- 业务意图由模型判断，避免关键词硬编码路由。权限、数据口径和必要的复核由代码强制执行。禁止用兜底掩盖失败或编造数据。
- 委派面向特定场景与需求：仅当目标模式具备当前会话没有的执行链路时才单次委派（`call_sub_agent`，如工单审核、站点故障诊断），不根据任务的复杂情况或耗时决定是否委派。并行取证用 DAG（`run_agent_workflow`）编排叶子子 Agent。
- 文件访问遵守沙箱和敏感文件限制，SQL 只读且受表白名单限制。会话目录、资源和流式输出按 owner 隔离。用户隔离模式缺身份时禁止回退共享范围。
- Agent、工具、技能与子任务统一以仓库根解析相对路径。使用 `backend/app/utils/path_config.py` 的 `PROJECT_ROOT`、`resolve_agent_path()` 和 `format_agent_path()`，禁止依赖当前目录。后端路径带 `backend/`，项目内返回相对路径，外部临时文件可返回规范绝对路径。逻辑路径 `/tmp/...` 与报告包 `assets/...` 除外。
- 持久化产物进入 data registry，会话资源统一登记，跨会话和跨 Agent 通过共享文件路径交付。
- 变更后运行相关测试。智能体行为变更还要核查右侧调用轨迹、模型实际收到的上下文和最终交付，说明未验证项。
- 环境文件、真实密钥、数据目录和构建产物不入库。提交与推送分开执行。历史接入记录见[许昌单点登录](backend/docs/xuchang-sso-history.md)。
