# 第一阶段可观测性底座 · 复核材料

2026-12-14 · 对应 [agent-observability-phase1.md](agent-observability-phase1.md)。工作树 `D:\suyuan-app-gateway`，分支 `main`，基线 HEAD `af892e1a7`。本轮只保留本地差异，未提交、未推送、未部署。

## 1. 基线与现有改动

开工时工作区已有 5 个未提交文件，均为上一轮“报告 v3 + 工具结果状态交叉统计”：

- `backend/app/agent/evaluation/model_trace_report.py`
- `backend/tests/agent/evaluation/test_model_trace_report.py`
- `backend/docs/agent-trajectory-audit.md`
- `frontend/src/components/management/EvaluationTrajectoryPanel.vue`
- `frontend/src/components/management/evaluationTrajectoryPanel.test.js`

本轮保留这些改动，只做增量（新增 `by_result_status` 回归、面板新表与旧缓存回退测试）。上述文件仍为未提交状态。

## 2. 本轮文件清单

后端采集与归属：

- `backend/app/services/model_trajectory.py`：运行范围补 `parent_session_id`；`current_trajectory_ref()` 输出 `root_run_id`，并可按需带当前工具调用 ID。
- `backend/app/tools/agent_tools/call_sub_agent.py`：从子运行事件提取真实 `(session_id, run_id)`，写入 `metadata.child_run_refs`（修复轮按出现顺序保留）。
- `backend/app/agent/workflow/coordinator.py`：新增 `node_runs`（节点 → 真实子运行，含 attempt）与 `parent_run`；随快照持久化/恢复；同 session+run 去重，重试保留。
- `backend/app/tools/agent_tools/run_agent_workflow.py`：编排启动时记录父运行/工具调用；完整节点结果落盘文件增量写入 `parent_run`、`node_sessions`、`node_runs`、`node_statuses`。

后端诊断：

- `backend/app/agent/evaluation/context_assessment.py`：
  - `child_runs` 增量返回 `parent_session_id`、`association{status,reason,parent_tool,delegation_tool_call_ids}`，并标注所属 `workflow{workflow_id,task_id,attempts,execution_status,result_status,association}`。
  - 新增 `workflows[]`：工作流级关联、可归属/无法归属/范围外模型调用数、节点列表。
  - 节点外层 `execution_status` 与内层 `result_status` 分列；结果声明只读取有界结构化 JSON（≤65,536 字符，损坏/截断/非对象/字段缺失 → 未记录或未知）。
  - `coverage` 增量：子运行关联状态计数、工作流文件扫描计数、其他运行工作流跳过数。
  - 关联状态：`linked` / `session_only` / `unknown` / `conflict`；仅唯一明确子会话+运行对才在页面提供下钻。
  - 工作流文件一次扫描（每文件 ≤8MB、总 ≤32MB、最多 50 份），读取失败/超大/截断计入 `workflow_scan`，不逐节点扫全库。

前端：

- `frontend/src/components/management/EvaluationTrajectoryPanel.vue`：子运行区展示工作流/节点、父调用、模型调用数、执行状态、结果声明、关联缺口；新增“工作流节点”表与工作流范围外/无法归属计数；旧缓存缺字段显示“未记录”，不逐行发请求。

测试：

- 新增 `backend/tests/test_delegation_lineage.py`（真实 `CallSubAgentTool.execute` 入口 + asyncio 调度 + 轨迹写读）。
- 新增 `backend/tests/test_dag_lineage_diagnosis.py`（样本 03 关系、重试、无模型节点、冲突、缺失父标识、重复镜像、不可读工作流）。
- 新增 `backend/tests/test_sample_01_regression.py`（13 请求 / 16 工具调用 / 14 步骤的合成重建）。
- `backend/tests/agent/evaluation/test_model_trace_report.py`：新增样本 04 的 110 观测 / 47 错误标记合成回归。
- `backend/tests/test_evaluation_trajectory_api.py`：新增按运行诊断的工作流/节点字段接口测试。
- `backend/tests/tools/agent_tools/test_run_agent_workflow.py`：新增完整结果文件的父运行与节点运行落盘测试。
- `backend/tests/services/test_context_trajectory.py`：既有 `child_runs` 断言同步新字段。

## 3. 阶段 1 结论：首次丢失点 / 无法复现的依据

- 现场样本 07 采集于 2026-11-04；`parent_run_id` / `parent_tool_call_id` 的采集代码由 `15931501d`（2026-12-09）引入。样本记录早于该字段，空父标识是**历史时代缺口**，不是当前运行时丢了上下文。
- 本机无法读取原始广东 registry：现场 README 指向 `backend_data_registry_guangdong`，该目录不在本工作树，仅有脱敏样本 JSON 与只读提取脚本（`97d767dfb`）。因此无法对历史记录做线上复现，改用当前真实委派入口的离线链路验证。
- `tests/test_delegation_lineage.py` 覆盖：
  - 两个并行委派分别落在各自的 `parent_tool_call_id`；
  - 同一子会话两次运行可由不同 `run_id` 与父调用区分；
  - 取消或异常后的下一个后台任务不再带旧父标识。
- 缺父标识的历史关系不被猜测：`test_missing_parent_ids_are_session_only_and_never_guess_a_call` 中同一子会话被两次委派引用时只返回 `session_only + delegation_tool_call_ids`，不把任一运行分配给具体工具调用；样本 07 的三次委派不会被归给唯一导出的子运行。

## 4. 阶段 2 验收（样本 03 关系，合成重建）

- 节点按 `node_lineage.artifact_source_sessions` 匹配唯一子运行：`node-a=4`、`node-b=3`、`node-c=4`，合计 11。
- 同根另造 35 条其他子运行调用：`workflows[0].model_calls = {"attributable": 11, "unresolved": 0, "out_of_scope": 35}`，验证范围外调用不计入 DAG。
- 三个节点外层均为 `succeeded`；`node-b` 内层结果声明 `failed`，同时展示两层；`node-a` 内层 `success`；`node-c` 自然语言结果无状态 → `result_status=null`（页面显示“未记录”）。
- 其他覆盖：节点重试（attempt [1,2]，4+3=7，重复记录去重）、无模型节点（执行成功、`model_calls=0`、`model_records_observed=false`）、同一运行被两节点引用 → `conflict`、多会话节点 → `conflict`、不可读工作流文件 → `status=partial` 且 `workflow_scan.unreadable_files=1`。
- 旧工作流文件无 `parent_run` 时按 `session_only` 展示；其他运行的工作流文件跳过并计数。

## 4b. 第二轮修正（2026-12-14，按 Codex 复核意见）

### 修正一：多工作流重复归属 → 全局证据裁决

- 原来 `run_nodes` 按文件顺序互相覆盖、各工作流独立求和，同一子运行被两个 DAG 引用时会重复计入双方 `attributable`，且子运行上的工作流标注取决于文件读取顺序。
- 现改为一次全局裁决 `_resolve_workflow_attribution`：每个子运行最多归属一个（工作流, 节点）。证据强度从高到低：
  1. **3** — 子运行自身记录的 `parent_run_id`（等于被诊断运行）与 `parent_tool_call_id` 与该工作流的发起调用一致（父侧直接证据，优先校验）；
  2. **2** — 工作流执行时落盘的 `node_runs` 逐次引用；
  3. **1** — 仅能定位会话、且该会话下只观察到一次运行。
- 同强度多主张无法裁决时：所有主张节点标 `conflict`（同工作流内多节点 → `run_claimed_by_multiple_nodes`；跨工作流 → `run_claimed_by_multiple_workflows`），该运行计入 `unresolved`，不归属任何一方；败诉方标 `run_claimed_by_another_workflow`。
- 平局一律按 `(workflow_id, task_id)` 排序打破，诊断结果与工作流文件读取顺序无关（含子运行标注）。
- `_finalize_workflows` 基于共享归属表计算各工作流 `attributable`：跨工作流的 `attributable` 互斥，合计 ≤ 该根运行的子运行调用总数（测试断言 6=6、3=3、0=0）。`unresolved` 是“本 DAG 引用了但无法证明归属”的逐 DAG 口径，争议运行会在相关 DAG 各自的 `unresolved` 中出现（可归属绝不重复）。

### 修正二：同节点不同 attempt 新会话不再误判

- 原逻辑只要一个节点的显式引用出现多个 `session_id` 就判 `node_has_multiple_sessions`；重试换新会话是合法路径，被误判为冲突。
- 现按 attempt 分组校验：**同一次尝试**出现两个会话才是矛盾（新原因码 `node_attempt_sessions_conflict`）；不同尝试各用各的会话保持 `linked`，各自保留归属。
- 回归：attempt 1（4 次调用）+ attempt 2（新会话 1 次调用）→ 节点 `linked`、`attempts=[1,2]`、总调用 5 次（`test_retry_attempt_in_a_new_session_keeps_both_attributions`）。

### 新增回归测试（`tests/test_dag_lineage_diagnosis.py`）

| 场景 | 断言要点 |
| --- | --- |
| 两个 DAG 显式引用同一子运行，仅一个父工具调用匹配 | 父调用匹配的一方胜出（3>2）；败方 `run_claimed_by_another_workflow`；双方 `attributable` 合计 = 子运行调用总数，不重复统计 |
| 交换工作流读取顺序 | `workflows`（按 workflow_id 排序）、`child_runs` 标注、各工作流 `model_calls` 完全一致 |
| 仅血缘指向共享子会话的旧 DAG vs 有显式引用的新 DAG | 显式+父调用证据胜出，旧 DAG 节点 conflict、`attributable=0` |
| 双方显式引用且子运行父证据都不匹配 | 双方节点 `run_claimed_by_multiple_workflows`，运行进 `unresolved`，`attributable` 合计 0 |
| 同一节点重试产生新会话 | `linked`、attempts [1,2]、总调用 4+1=5 |

真实子 Agent 入口侧（`tests/test_delegation_lineage.py`，经真实 `CallSubAgentTool.execute` + asyncio 调度，仅模拟外部模型）：并行委派测试补断言落盘模型记录带 `parent_session_id`，与诊断读回的父会话标识一致。

前端 `ASSOCIATION_REASONS` 补三条文案：`node_attempt_sessions_conflict`、`run_claimed_by_multiple_workflows`、`run_claimed_by_another_workflow`，面板单测覆盖新文案渲染。

原因码变更说明：第一阶段材料中的“多会话节点 → `node_has_multiple_sessions`”现在仅用于无逐次引用、只有多个会话级证据的场景；有逐次引用时按 attempt 分组判断（见修正二）。

## 4c. 第三轮修正（2026-12-14，按 Codex 第二轮复核意见）

### 修正三：父调用证据矛盾时排除错误归属（即使只有一个工作流在场）

- 原裁决只在“证据匹配时加权（强度 3）”，没有在“证据矛盾时排除”：子运行明确记录了 `parent_run_id` + `parent_tool_call_id` 且指向工作流 A 的调用，而只加载了工作流 B 的工件、B 又引用了该子会话时，B 仍会凭 `node_runs` 证据把调用归属给自己。
- 现 `_resolve_workflow_attribution` 在收集主张时逐一核对子运行自身的父证据（`parent_run_id` 等于被诊断运行、`parent_tool_call_id` 非空）：
  - 与当前工作流的发起调用一致 → 强度 3（不变）；
  - **不一致 → 该工作流对此运行的主张直接排除**：节点标 `parent_call_evidence_conflict`（面板文案“子运行记录的父调用不属于本工作流，已排除归属”），调用计入该工作流 `out_of_scope`（它属于别的工作流调用，不是“无法归属”），子运行不挂任何工作流标注；
  - 工作流工件缺失父调用（旧工件）或子运行缺失父证据（旧记录）→ 才允许次级证据（`node_runs` / 会话唯一匹配）参与归属。
- 复核必选回归 `test_child_evidence_for_another_call_excludes_loaded_workflow`：根运行存在工作流调用 A、B；子运行含 4 次模型调用且父证据明确属于调用 A；**仅加载工作流 B** → B `attributable=0`（`unresolved=0`、`out_of_scope=4`，节点 conflict、无工作流标注）。对照断言：A、B 同时在场时 4 次调用归属 A，B 仍为 0。
- 既有断言同步：
  - `test_shared_child_run_between_workflows_is_attributed_once` 中工作流 B 的原因码由 `run_claimed_by_another_workflow`（输给更强主张）改为 `parent_call_evidence_conflict`（自身主张被子运行父证据否定）——该场景现在与“仅加载 B”同路径，不依赖 B 在场与否；
  - `test_unresolvable_cross_workflow_claims_are_conflicts` 的子运行改为无父证据的旧记录（`with_parent=False`），保持“等强矛盾无法裁决 → `run_claimed_by_multiple_workflows` + unresolved”路径的覆盖；子运行父证据指向第三方的情形并入上面的排除路径。
- 测试夹具一致性修正：`_seed_run` 默认 `parent_call` 由 `delegation-call` 改为 `wf-call`，与 `_workflow_record` 的工作流父调用一致（样本 03 的真实关系即“节点子运行的父调用 = 编排调用”）；新增 `with_parent=False` 构造无父证据的旧记录。

### 补充真实子 Agent 执行链路测试（`tests/test_delegation_real_chain.py`）

**真实执行的部分**：`CallSubAgentTool.execute` → `_execute_foreground_as_subagent`（思考策略降档）→ `_execute_foreground`（会话创建、编排运行时、能力策略过滤、子 Agent 构造、`run_child_turn`）→ 子 `ReActAgent.analyze`（serialize 装饰器、上下文构建、规划器流式循环、观察处理、交付收尾）→ `AgentRuntime.run`（**真实 `trajectory_scope` 继承建立父子标识**、`capture_context_step`）→ `trace_model_call` 落盘模型记录 → `child_run_refs` 提取 → 诊断聚合。

**仅 mock 的外部边界（业务 IO + 模型）**：
1. `LLMService._chat_completions_stream`：模型 HTTP 发送，返回与 `ChatCompletionsStreamAdapter` 相同形状的事件流（`data.block`/`data.delta` 为 `AttrDict`）；类级 `api_mode` 属性固定为 `chat_completions`。被 `@trace_model_call` 装饰的 `chat_anthropic_streaming` 与轨迹捕获**全部真实**——子运行的模型记录由真实 Capture 写入。
2. 会话持久化：`call_sub_agent.session_manager`（内存桩）、`ReActAgent._get_or_create_session`（返回 tmp 目录的真实 `HybridMemoryManager`）、`SessionMemory` 目录指向 tmp、`serialize_agent_session` 内的 PG advisory lock 换 no-op、上下文用量按轮落库跳过（无 PG 环境的 fail-soft 路径）。
3. `SessionResourceService.database` 换空资源桩。
4. 无 Redis 环境：steering / view-receipt 注册表换内存 store（经 monkeypatch，测试后还原）；ownership registry 本身就是进程内实现，无需处理。

**断言**：
- 前台委派：结果 `metadata.child_run_refs` 携带真实子会话/子运行；子会话模型轨迹记录 `parent_session_id` / `parent_run_id` / `parent_tool_call_id` / `root_session_id` / `root_run_id` 齐全且 `source=subagent`（由真实 `trajectory_scope` 继承产生，非测试注入）；诊断 `child_runs` 为 `linked`、`parent_tool=call_sub_agent`、`model_calls` 与落盘记录数一致。
- 后台委派（`run_in_background=true`，真实 `asyncio.create_task` 边界）：父标识同样保全，验证跨任务边界不丢上下文。

**已知边界（如实说明）**：
- 父 Agent 侧未跑完整 `AgentRuntime`：父运行的运行范围与工具作用域由测试按 executor/运行时的真实调用约定显式进入（`trajectory_scope` + `trajectory_tool_scope`），因为真实父运行需要完整 LLM 会话与 Web 入口栈。子代理侧的运行范围不是手工创建，而是 `AgentRuntime.run` 真实建立——这正是复核质疑的手工 `trajectory_scope` 缺口，现已补上。
- 助手入口（`AssistantRunService.launch`）路径未走：需要 Web 鉴权栈（`require_assistant_request`/用户解析）；其内部同样是 `asyncio.create_task` 边界，已由后台用例等效覆盖。`office` 子模式仅限助手父模式委派（部署边界校验），真实链路测试按 `expert → expert_analysis`（当前部署允许的精简子模式）执行。
- 测试进程冷启动需加载全局工具注册表（含重 ML 工具导入），单文件约 1.5 分钟；运行期无 Redis/PG，属预期环境。

## 5. 最小响应片段（合成，字段与接口一致）

```json
{
  "coverage": {
    "child_model_calls": 3,
    "child_runs_linked": 1,
    "child_runs_session_only": 0,
    "child_runs_unknown": 0,
    "child_runs_conflict": 0,
    "workflow_files_read": 1
  },
  "child_runs": [{
    "session_id": "CHILD-A", "run_id": "RUN-A",
    "parent_session_id": "SESSION-R", "parent_run_id": "RUN-R",
    "parent_tool_call_id": "wf-call", "model_calls": 3,
    "association": {"status": "linked", "reason": null, "parent_tool": "run_agent_workflow"},
    "workflow": {"workflow_id": "WORKFLOW-X", "task_id": "NODE-A", "attempts": [1],
                 "execution_status": "succeeded", "result_status": "failed",
                 "association": {"status": "linked", "reason": null}}
  }],
  "workflows": [{
    "workflow_id": "WORKFLOW-X", "status": "succeeded",
    "association": {"status": "linked", "reason": null, "parent_tool_call_id": "wf-call",
                    "parent_tool": "run_agent_workflow", "parent_run_id": "RUN-R"},
    "model_calls": {"attributable": 3, "unresolved": 0, "out_of_scope": 0},
    "nodes": [{
      "task_id": "NODE-A", "target_mode": "expert_analysis", "attempts": [1],
      "execution_status": "succeeded", "result_status": "failed", "has_result": true,
      "association": {"status": "linked", "reason": null},
      "child_runs": [{"session_id": "CHILD-A", "run_id": "RUN-A", "attempt": 1,
                      "model_calls": 3, "model_records_observed": true}],
      "model_calls": 3
    }]
  }]
}
```

## 6. 阶段 3 回归

| 场景 | 结果 | 证据来源 |
| --- | --- | --- |
| 01 普通问数 13 请求 / 16 工具 / 14 步骤，交付事件只记一次 | 通过 | `test_sample_01_regression.py`，合成重建 |
| 04 状态统计 110 观测 / 47 错误标记（empty 36、failed 11） | 通过 | `test_model_trace_report.py::test_sample_04...`，按脱敏字段合成 |
| 缺失与截断：事件丢弃、记录不可读、扫描截断、子列表截断 | 通过（沿用既有测试） | `test_context_trajectory.py`；新增不可读工作流用例 |
| 性能与隔离：一次扫描建索引、同步文件 IO 在线程、采集故障不影响原任务 | 通过（设计沿用） | 诊断接口经 `asyncio.to_thread`；工作流文件一次读取；既有写入失败不影响模型调用测试 |
| 不同用户/项目不串联 | 通过（沿用既有隔离） | 只按请求给出的 session 目录读取；路径逃逸有 `resolve()` 边界校验 |

## 7. 测试命令与结果

```powershell
cd backend
& 'D:\conda\envs\backend_py311\python.exe' -m pytest -q `
  tests/services/test_model_trajectory.py tests/services/test_context_trajectory.py `
  tests/agent/evaluation/test_model_trace_report.py tests/agent/evaluation/test_trace_evaluator.py `
  tests/test_evaluation_trajectory_api.py tests/test_call_sub_agent_improvements.py `
  tests/tools/agent_tools/test_run_agent_workflow.py tests/test_delegation_lineage.py `
  tests/test_dag_lineage_diagnosis.py tests/test_delegation_real_chain.py `
  tests/test_sample_01_regression.py --tb=short
# 第三轮：155 passed, 14 warnings（约 2 分 47 秒；真实链路两用例含全局工具注册表冷启动导入）

cd ../frontend
node --test src/components/management/evaluationTrajectoryPanel.test.js
# 第三轮：7 pass, 0 fail（含新增 parent_call_evidence_conflict 文案与归属另一工作流文案渲染）

npm run build:standalone
# ✓ built（第一轮 23.61s；第二轮 27.73s；第三轮 3m58s，均仅既有 chunk >500kB 警告）

cd ..
git diff --check
# 0（仅 CRLF 提示）
```

## 8. 未验证项 / 边界

- 未读取广东现场 registry 原始记录（目录不在本机工作树），样本 03/07 关系来自脱敏 JSON 与合成重建。
- 未做真实模型、真实 DAG、真实广东工单的端到端运行；`node_runs` 的新落盘字段需部署后在现场轨迹中复核。
- 多 DAG 争议运行的 `unresolved` 采用逐 DAG 口径（相关 DAG 各自列出，可归属列绝不重复）；若复核希望改为全局唯一归属口径需另行确认。
- 未在浏览器中人工目检面板（仅 SSR 模板测试与生产构建通过）。
- 未验证多 worker 部署下的并发写入（沿用现有 `data_registry` 原子写路径）。
- 未改变评分语义：`context_trajectory_checks` 仍为 v3，`score_context_diagnostic` 仍为 v1；旧缓存缺新字段时页面按“未记录”展示。
- 未提交、未推送、未部署。
