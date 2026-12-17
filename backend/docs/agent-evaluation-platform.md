# 智能体评测中心 · 首版开发实施方案

2026-12-15 · main 共享层与广东项目扩展 · 供 Zcode 一次派发、分步验证

## 1. 交付目标

管理员从「系统设置 → 智能体评测中心」进入，能定位一次异常调用、冻结案例、执行诊断复评，也能对同一批问数案例运行两个版本，找到发生变化的案例及判据。广东管理员还能进入已有的工单标注与比较页面。用户重新打开页面后能通过历史记录找回实验。

首版依次完成第 3 至 6 节。每步先保证原功能仍可用，统一回交。沿用现有 Vue、鉴权、队列、不可变存储和报告。禁止新建第二套评测服务、评分标准或作业表。不增加没有可用功能的导航项。

| 一级页签 | 用户要解决的问题 | 首版范围 |
| --- | --- | --- |
| 质量概览 | 最近一次报告发现了什么 | 复用现有全库报告、范围、生成时间、刷新、上次对照、异常下钻 |
| 调用轨迹 | 问题发生在哪一次运行 | 运行列表、筛选、步骤、诊断、勾选案例、预览冻结 |
| 数据集 | 用哪些证据做实验 | 本人冻结集检索、按 ID 打开、查看摘要、问数样例导入、发起实验 |
| 评测实验 | 哪些案例改善或退化 | 诊断复评与问数两个子视图，运行、取消、详情、基线及候选比较 |
| 工单审核 | 如何核实字段及审核结果 | 仅项目声明并授权时出现，复用现有四个子页签 |

后续再评估通用人工复核队列、上下文专项实验 UI、语义评分器和现场报告导入。首版不展示虚构的任务成功率、回答正确率或线上评分趋势。工单候选配置编辑和重放提交仍走原项目工具，页面明示能力边界。

## 2. 开工核查与工作树

- 阅读各树 AGENTS.md、[总体规划](agent-evaluation-plan.md)、[C2 方案](agent-evaluation-phase2-c2.md)、[现场摸底口径](agent-evaluation-phase3a.md)。以实际代码为准。记录 git status -sb、HEAD、与上游差异及现有测试基线。
- main 工作树 D:/suyuan-app-gateway，广东工作树 D:/溯源-guangdong。制定方案时本地 main 落后上游且两树有未提交工作，尤其 C2 问数模块、路由、测试及工单面板。不能用干净分支覆盖它们。先辨认 C2 依赖，确有需要在仓库外临时副本组合最新共享代码和现有增量进行集成验证。不把本次前端单独交付为一个缺少后端依赖的可发布版本。
- main 负责共享入口、组件、问数与诊断接口、共享测试。项目专属代码只改广东树的 frontend/src/projects/guangdong、对应测试及必要的项目配置。正式提交顺序为共享层先入 main，项目合入 main 后提交项目扩展。本次仅开发、测试和交付记录，不提交、推送、合并、部署或重启，不操作线上数据。

## 3. 统一入口与已有功能迁移

### 导航与权限

1. 沿用 evaluation-trajectory 作为管理面板 ID，修改 AssistantSidebar.vue 的名称和描述。沿 ReactAnalysisView.vue → MainLayout.vue 现有打开、关闭流程挂载 EvaluationCenter.vue。保留 adminOnly、返回聊天、旧动作 ID 和原有权限。无需新路由。
2. 复用 frontend/src/config/projectPanels.js 和 #project-management。允许项目面板显式声明嵌入评测中心的标记及页签名称。只呈现通过现有模块、特性、管理员检查的条目，未声明的项目面板行为不变。中心内和原入口都要校验，服务端继续独立鉴权。
3. 广东树在 management.js 对 ops-audit-evaluation 声明嵌入，保留 legacy、ops_audit_evaluation 及 adminOnly 限制。隐藏重复的设置项，旧动作仍能定向打开中心的工单页。注意 MainLayout 当前先判断 activeProjectPanel，避免旧动作绕开中心。main 不导入广东文件、不判断项目名。

### 组件与布局

- 在 frontend/src/components/management/ 下增加中心外壳，沿用现有设置面板尺寸、颜色和交互。顶部一行标题和关闭按钮，下一行页签。只有一个关闭入口。窄屏时页签可横向滚动，表格局部滚动，操作按钮不能被遮挡。
- 先为 EvaluationTrajectoryPanel.vue 增加分区显示能力或提取子组件，复用现有 API 和状态逻辑。避免复制整个面板、挂载多个实例或继续把问数逻辑塞入原大文件。保留原独立打开的兼容行为。项目子面板可提供嵌入模式，避免两层页头。
- 跨页只传递必要的筛选条件和标识。概览点错误归类 → 切换到已筛选的轨迹；轨迹冻结成功 → 打开数据集详情；数据集点运行 → 带入数据集和阶段；实验详情可返回来源集。返回时保留原列表页码与筛选。未保存的选择不可被慢请求覆盖。
- 关闭或切走时停止不可见轮询。作业仍在服务端执行。重复打开、切换标签、手动刷新、切换当前作业时丢弃过期响应及过期 finally。用户或项目变化清空缓存。首次无报告、无数据、加载失败、无权限各有明确提示。概览无报告时仍能打开数据集与实验。

### 概览口径

复用 frontend/src/api/evaluationTrajectory.js 的 /report、/report/compare、/runs 等接口。保留生成报告的显式按钮，打开页面不自动扫描全库。优先显示模型调用、会话、运行、工具调用、错误标记及 Token 上报覆盖。保留上下文组成、重复调用、耗时与最大请求。注明数据范围和时间，按接口能力显示；没有总数时不能将前 N 名求和当作总量。v2 缺失状态显示未知，v3 区分 empty、partial、failed。重复调用仅提示核查。3A 的人工抽样和模型调用报告分开，不能把 completed 标成任务完成。

## 4. 数据集入口与最小后端补充

先盘点 backend/app/api/evaluation_trajectory_routes.py 和 backend/app/agent/evaluation/ 下的 trace_dataset.py、query_eval.py、query_experiments.py、store.py。下列新增接口为建议命名，统一前缀 /api/evaluation/trajectory。若现场已有等价接口，直接复用。

| 接口 | 约定 |
| --- | --- |
| GET /dataset-catalog | 按类型和名称或 ID 前缀检索，offset、limit 分页。返回 total、items。每条只含 dataset_id、名称、用途、阶段、案例数、可用版本及来源类型 |
| GET /dataset-catalog/{dataset_id} | 只读元数据和案例摘要，显示案例 ID、核验状态、脱敏证据引用。诊断详情沿用 GET /datasets/{dataset_id} |
| POST /query-datasets/preview | 接收 stage、name、cases，复用 C2 构造器，返回摘要、字段级错误和规范化内容摘要值，不写入 |
| POST /query-datasets | 同一请求携带预览摘要值，服务端重新构造并核验后保存至本人 EvaluationStore，返回 ID。内容变化要求重新预览 |

- 目录只识别 B 冻结诊断、query_feedback、query_answer。排除旧单例、上下文实验及项目工单。工单数据集仍在工单页管理。先过滤后分页，排序稳定，不把摘要 ID 顺序称为创建时间。复用 list_ids，限制详情载入和并发，禁止前端逐项请求全集。记录目录扫描规模和耗时，首版不新建索引服务。损坏条目明确告知数量，不能悄悄算作空集。
- 问数样例通过页面选择本地脱敏 JSON，提供能直接预览的两份最小示例或下载模板。不要直接导入原始生产轨迹、C1 诊断或 3A 统计报告。使用 build_query_feedback_dataset、build_query_answer_dataset，沿用 1–20 例限制。预览列明阶段、数量、来源、待人工项、实际可用版本。回答版本取所有案例的交集，交集为空禁止运行。区分合成与录制，禁止缺省成真实执行。导入后存储不可变，修改需生成新数据集。
- 公开导入前明确限定允许的 JSON 字段、类型、文本长度、请求体大小、行数和时间跨度，拒绝超限及非法参数。问数首版只允许离线回放器支持的 ERA5 冻结输入与已录制回答。禁止上传脚本、文件路径、网络地址、凭据或外部数据源配置。校验实际请求键与冻结响应匹配，未知源不得回落到在线取数。用禁网测试验证。预览内容变更后清空确认状态。示例只在用户确认后入库，生产环境不自动造数。
- require_admin_user、服务端 project.manifest.project 和 user.id 决定范围。前端走 authFetch，不接收客户端指定的用户、项目或存储目录。同步 IO 和大对象处理移出事件循环。跨范围访问 404，非法输入 422，证据或版本冲突 409。错误及日志不回显敏感内容。旧接口保持兼容。

## 5. 实验操作与结果展示

沿用两类接口，不混用作业 ID。首版分子视图，避免将两个分页接口拼成一张时间线。

| 子视图 | 接口族 | 可运行的内容 |
| --- | --- | --- |
| 诊断复评 | /experiments | 冻结诊断，同一确定性评分器复评，未重跑智能体 |
| 问数评测 | /query-experiments | query_feedback_rescore 回放工具至模型可见消息；query_answer_rescore 评分已有回答，未重新调用模型 |

1. 复用两族各自 /evaluators、POST 创建、GET 列表与详情、POST 取消、POST /compare。问数请求传 dataset_id、kind、evaluator 的 name/version 和 variant。反馈版本取服务端 variants，回答版本取数据集交集。不要将 CLI 私有目录的 ID 当作当前用户数据。禁止自动触发成对任务，每次明确提交一侧，历史记录再指定基线和候选。
2. 创建后保留 job_id，展示排队、运行、进度、完成、失败、取消。完成后显示短运行 ID、阶段、数据集、实际变体、评分器版本、时间及来源，详情可复制完整 ID。秒级时间戳要正确转换。支持跨页选择、交换、手动刷新、取消、失败后重试读取。若接口缺少变体或来源，仅给现有返回增加白名单字段，旧数据缺证据显示未知。
3. 仅允许同场景同阶段两个不同 completed 作业。数据集、目标、评分器版本与方法、输出阶段、实际版本条件由服务端最终核验。C1 取 comparison，问数取 report.comparison、report.experiment、business_changes、cases 和 review，保留历史评分身份。请求报错或结果不可比时清除旧业务结论，显示原因与已知事实。
4. 固定展示基线 → 候选的短运行 ID 和版本、计划变化、四态数量、双方覆盖率、配对数、配对覆盖率和配对均值差。分母为全量，差值为候选减基线。0 与缺值分开。零配对显示无可配对案例。同版本复现、合成回答、录制回答有显眼标识。
5. 只有业务判据明确且可比才展示修复、退化、持续正确、持续错误。失去评分、新增评分、双方未评分另列。点击分类过滤逐例结果，显示独立预期、两侧实际、原因、证据引用。开放回答 unknown 显示待人工复核，不伪装为已创建审核任务。禁止展示完整原始请求、未过滤详情或直接渲染不可信 HTML。
6. 广东保留待标注、诊断、历史清单评分、比较与变化明细。工单规则覆盖与评分覆盖继续分开。共享报告可提取通用只读展示组件，广东专属指标和语义仍在项目侧。不破坏现有标注及预览。

## 6. 验收与回交

| 用例 | 必须看到的结果 |
| --- | --- |
| 默认项目、广东开关开与关、普通用户 | 合法入口唯一，旧动作可用，无越权加载或请求。后端验证非管理员、跨用户和跨项目 |
| 空环境首次打开 | 无需真实轨迹即可预览脱敏问数模板、冻结、运行两次、比较并重开。无报告与无 worker 均有可理解的状态 |
| C1 原流程 | 从报告筛选至轨迹、冻结、复评、对照全部可用。重复运行结果一致时不能宣称能力提升 |
| 问数两个阶段 | 真实队列 submit → poll_once → detail → compare。反馈能看到部分缺失范围变化；回答含修复、退化和待人工。合成案例不出线上改善结论 |
| 异常与竞态 | 跨页、切换、关闭、取消、迟到响应、重复提交、ID 错配、版本不可比、0 配对、覆盖率下降均有回归 |
| 数据集导入 | 预览不落盘、摘要失效、无公共版本、错误阶段、超过 20 例、超大输入、缺冻结源、无外部请求、跨域隔离 |
| 广东集成 | 加载 main 的 runner.py、diff_report.py，记录实际模块来源。点击比较明细、筛选、不可比隐藏结论、切任务无旧数据 |

保留原测试并补充组件挂载和实际交互测试，避免只用源码正则。开发机用合成数据及临时隔离目录，不连接线上队列。按 AGENTS.md 串行验证，使用 backend_py311。在对应 backend、frontend 目录运行，新增测试也要列入命令。

```powershell
# main / backend
python -m pytest -q tests/test_evaluation_trajectory_api.py tests/agent/evaluation/test_evaluation_jobs.py tests/agent/evaluation/test_trace_dataset.py tests/agent/evaluation/test_diff_report.py tests/agent/evaluation/test_query_eval.py tests/agent/evaluation/test_query_experiments.py tests/agent/evaluation/test_query_experiment_cli.py --tb=short
# main / frontend
node --test src/components/management/settingsMenu.test.js src/components/management/evaluationTrajectoryPanel.test.js
npm run build:standalone
# 广东集成树 / backend
python -m pytest -q tests/test_gd_ops_audit_shared_report.py tests/test_gd_ops_audit_evaluation.py --tb=short
# 广东集成树 / frontend
node --test src/projects/guangdong/opsAuditEvaluationPanel.test.js
npm run build:standalone
```

交付时分树列变更与依赖，附入口位置、两个脱敏模板、可复现实验步骤、一组对比摘要、测试与构建结果、未验证项及 git diff --check、git status。请明确区分本地开发、临时集成与部署验证。交给 Codex 复核后再安排提交。
