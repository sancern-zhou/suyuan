# 第一阶段实施方案 · 智能体可观测性底座

2026-12-13｜开发交接给 Zcode，完成后由 Codex 复核。共享工作树为 `D:\suyuan-app-gateway`，分支为 `main`。先阅读仓库 AGENTS.md、[评测规划](agent-evaluation-plan.md)和[轨迹验收标准](agent-trajectory-audit.md)。

## 交付目标

管理员从“调用轨迹评测 → 按运行诊断”打开一次根运行，能追到发起委派的工具调用、子运行及其所属工作流节点，看到节点执行状态与结果声明，了解哪些关联缺少证据。旧轨迹照常可读。以现有诊断接口和面板为交付入口。

本期范围限于共享采集、关联、汇总和展示。业务正确性评分、工单规则调整、问数重放、综合分和 Langfuse 部署留给后续阶段。沿用现有存储与权限，避免增加数据库表、后台任务或第二套日志。采集仅增加必要 ID、状态和计数，避免复制原始对话、工单和结果正文。

## 0. 开工与基线

1. 先核对分支、HEAD、工作区差异。编写本方案时 HEAD 为 `af892e1a7`。保留其他人的修改。当前目录若为 `D:\溯源`，切到上面的 main 工作树执行。
2. 上轮已有报告 v3 和工具状态交叉统计，涉及下列五个文件，交接时尚未提交。以实际 diff 为准，保留并验证已有成果，记录本轮增量。若换机后找不到 `by_result_status`，先在交接记录注明基线差异，继续独立的父子关联工作。
   - `backend/app/agent/evaluation/model_trace_report.py`
   - `backend/tests/agent/evaluation/test_model_trace_report.py`
   - `backend/docs/agent-trajectory-audit.md`
   - `frontend/src/components/management/EvaluationTrajectoryPanel.vue`
   - `frontend/src/components/management/evaluationTrajectoryPanel.test.js`
3. 现场证据位于 `D:\溯源-guangdong\projects\guangdong\docs\evaluation-samples\`，样本提交 `97d767dfb`。只读参考 README、样本 01/03/04/07 和提取脚本。项目样本留在广东工作树。共享测试用合成数据复现同样的关系，保证 main 可独立执行。

## 1. 先完成单次委派，独立验收

**问题。** 样本 07 有三条委派，只有一条提供可匹配的子会话，子运行两个父标识均为空。先核查提取脚本如何选取记录、如何表达缺失值，再用当前正常调用入口复现。仅凭该历史样本无法认定当前运行时丢失上下文。

**定位路径。** 从 [executor.py](../app/agent/core/executor.py) 的 trajectory_tool_scope 进入 [call_sub_agent.py](../app/tools/agent_tools/call_sub_agent.py)，跟踪前台执行、create_task、会话复用、后台执行到 sub_agent.analyze。核查 [agent_runtime.py](../app/agent/runtime/agent_runtime.py) 建立运行范围、[model_trajectory.py](../app/services/model_trajectory.py) 继承并写入父标识、[context_assessment.py](../app/agent/evaluation/context_assessment.py) 汇总 child_runs 的全过程。

**实施要求**

- 先写一条经过真实委派入口的离线测试。替换外部模型和业务 IO，保留实际运行范围创建、异步调度、轨迹写读与诊断。逐段核对同一组标识，定位首次丢失点。若当前采集已完整，保留回归测试，把改动聚焦到历史数据诊断。
- 根归属使用 root_session_id 与 root_run_id。子运行用自身 session_id 与 run_id 标识。直接父运行和发起调用分别取 parent_run_id、parent_tool_call_id，按父运行范围解析调用。工具内部模型调用与独立子运行各按实际归属记录。
- 如果跨执行边界确实丢失上下文，在该边界显式传递必要的父引用，沿用现有作用域恢复机制。覆盖并发委派、异常或取消后再次运行，检查标识串用。严禁按最后一次调用、工具名或时间邻近推断。
- 一个子会话可包含多次运行。若仅能定位会话，展示“仅关联会话”。缺少唯一依据显示“关联未知”，多条记录互相矛盾显示“关联冲突”。只有明确的子会话和运行对才允许跳转，继续执行原有授权检查。

**验收 A。** 两个并行委派各自指向正确父工具调用。复用同一子会话的两次运行可区分。取消后新任务无旧父标识。样本 07 的历史缺口如实保留，不能把三次委派全部归给唯一导出的子运行。提交复现路径及修复前后的断言结果。

## 2. 再完成 DAG 归属与结果展示

**定位路径。** [run_agent_workflow.py](../app/tools/agent_tools/run_agent_workflow.py) 的节点启动回调 → [coordinator.py](../app/agent/workflow/coordinator.py) 的 bind_node_session、node_sessions、node_results、重试与快照恢复 → [context_trajectory.py](../app/services/context_trajectory.py) 的步骤事件 → 运行诊断。

1. 先确认现有记录能否连接工作流运行、节点、尝试和子运行。缺边时优先在节点启动或完成时补写小型关联记录，确保无模型调用的节点也有执行证据。用真实子运行 ID，避免把 workflow_run_id 当作 Agent run_id。保留重试前的归属，恢复快照时防止重复计数。
2. 用工作流实例和节点确定范围，结合明确的子运行、父工具引用核验。按请求 ID 去重模型调用。根运行总量保留全部可见调用，单个 DAG 只计可证明归属的调用。共享根运行、多个 DAG、多个节点复用会话时，单列范围外与无法归属数量。扫描不完整时展示已观察数量与原因。
3. 节点外层记录执行状态，内层仅取明确结构化结果中的状态。兼容样本 03 的合法 JSON 对象字符串，限制解析大小并处理损坏或截断。自然语言、字段缺失或无适用契约时标未知。执行成功且结果声明 failed 时同时展示两者。诊断逻辑不得改变生产编排、重试或最终交付。
4. 在 [现有接口](../app/api/evaluation_trajectory_routes.py) 的运行诊断响应增量返回关联、状态与覆盖信息，沿用 child_runs 和 coverage。字段名由现有契约决定，交付时给出最小响应示例。旧缓存缺字段时显示“未记录”。若改变评分语义，同步处理评分器版本与历史兼容。
5. 在 [管理面板](../../frontend/src/components/management/EvaluationTrajectoryPanel.vue) 的子运行区展示工作流、节点、父调用、模型调用数、执行状态、结果声明和关联缺口。沿用现有下钻与返回交互，优先复用已有数据，避免逐行发请求。

**验收 B。** 样本 03 中 3 个节点分别按产物来源会话匹配唯一子运行，子运行调用数为 4、3、4，合计 11。范围外 35 次来自样本给出的汇总值。离线测试需另造 35 条同根其他调用，验证实现确实排除它们。三个节点外层成功，其中一个内层明确 failed，另两个按证据展示。再测节点重试、无模型节点、重复记录、缺失父标识及冲突映射。

## 3. 轨迹完整性与回归

| 场景 | 期望 |
| --- | --- |
| 01 普通问数 | 13 个请求、16 个工具调用、14 个步骤可核对。生命周期和末轮交付事件不重复计为两个任务 |
| 04 状态统计 | 110 条观测、47 个错误标记，其中 empty 36、failed 11。按脱敏字段构造输入，注明模拟重建 |
| 缺失和截断 | 识别事件丢弃、记录不可读、扫描截断、子列表截断。摘要缺失不能推断子运行失败。列表展示上限与统计范围分别说明 |
| 性能和隔离 | 复用一次扫描建立索引，避免逐节点扫描全库。同步文件 IO 放到线程。采集故障不得影响原任务。不同用户或项目不可串联 |

## 4. 本机验证与交付

按顺序运行。项目首选指定解释器，本机缺 M 盘时已有同名 Python 3.11 环境。以下命令从 main 工作树根开始。

```powershell
$python = 'M:\suyuan-tools\envs\backend_py311\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) { $python = 'D:\conda\envs\backend_py311\python.exe' }
Set-Location backend
& $python -m pytest -q tests/services/test_model_trajectory.py tests/services/test_context_trajectory.py tests/agent/evaluation/test_model_trace_report.py tests/agent/evaluation/test_trace_evaluator.py tests/test_evaluation_trajectory_api.py tests/test_call_sub_agent_improvements.py tests/tools/agent_tools/test_run_agent_workflow.py --tb=short
Set-Location ../frontend
node --test src/components/management/evaluationTrajectoryPanel.test.js
Set-Location ..
git diff --check
git status --short
```

新增测试文件另行纳入命令。前端测试覆盖新旧响应、未知关联、下钻返回。改动面板后在 frontend 目录按项目规范执行 npm run build:standalone。各项记录通过数、失败项和原因。新测试无需真实模型、生产 registry 或远程业务接口。

**给 Codex 的复核材料**　保留可审阅的本地差异，附基线 HEAD、原有改动和本轮文件清单、首次丢失点或无法复现的依据、A/B 验收结果、脱敏响应片段、测试命令及结果、未验证项。标明哪些来自现场文件、哪些来自合成测试。交付到本地复核为止，推送和部署等复核后安排。
