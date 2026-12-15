# 第二阶段 B · 冻结评测数据集 复核材料

2026-12-15 · 对应 [第二部分规划](agent-evaluation-phase2.md) 与 [B 实施方案](agent-evaluation-phase2-b.md)。工作树 `D:\suyuan-app-gateway`，分支 `main`。本轮开工基线 `8ae266b71`（A 部分提交）；交付时工作树 HEAD 为并行会话的 `a8fa5954f`（workbench 修复，非本轮内容）。**未提交、未推送、未部署；C 部分未开始。**

## 1. 文件清单

新增：

- `backend/app/agent/evaluation/trace_dataset.py`：冻结数据集的数据契约与投影。
  - `case_id_for(session_id, run_id)`：`sha256(canonical JSON [session_id, run_id])`，稳定且同一会话不同轮次可区分。
  - `project_diagnostic()`：只保留 `score_context_diagnostic` 读取的结构（`steps_recorded`、`reason`、扫描不完整 `coverage`，以及 summary 的 `evaluator` / `status` / `checks` / `checks_by_name` / `process` / `coverage` / `run.status`），并对嵌套字段按白名单筛选、类型校验；评分必需计数缺失时直接报错。
  - `build_frozen_dataset()`：名称 trim 后 1–80 字符；批次 1–20；重复引用去重；按 case_id 排序；含 `schema_version=1`、`target=agent_trace`、`purpose=frozen_trace_diagnostics`（与旧单次评分的单例数据集区分）、`name`、`cases`。
  - `dataset_digest()` / `is_frozen_dataset()` / `dataset_summary()`：摘要与预览/读取共用的安全视图（状态、checks、coverage、来源），不返回 diagnostic 本体。
- `backend/tests/agent/evaluation/test_trace_dataset.py`：投影与评分一致性、内容确定性、非法输入。

修改：

- `backend/app/api/evaluation_trajectory_routes.py`：
  - `_assessment` 拆出 `_assessment_with(session_id, run_id, steps, models)`，批量预览/确认共用一次诊断读取。
  - 新增 `POST /datasets/preview`、`POST /datasets`、`GET /datasets/{dataset_id}`；请求模型 `extra="forbid"`，不接受 owner/project/路径/诊断内容。
  - 白名单：`TrajectoryReportManager().runs()` 的当前报告运行对，每请求只读一次；无索引 → 409「先生成报告」，来源不在索引 → 400 整批拒绝。
  - 预览与确认都通过 `asyncio.to_thread` 做一次有界批量读取；确认时重新取证计算摘要，与 `preview_hash` 不一致 → 409。
  - GET 只从已保存工件生成摘要；旧单例/错误类型/跨范围一律 404，错误不带绝对路径。
- `backend/tests/test_evaluation_trajectory_api.py`：新增 7 个数据集用例 + 更新非管理员路径表。
- `frontend/src/api/evaluationTrajectory.js`：`previewTrajectoryDataset` / `createTrajectoryDataset` / `getTrajectoryDataset`。
- `frontend/src/components/management/EvaluationTrajectoryPanel.vue`：运行列表勾选（跨筛选保留、上限 20、刷新索引清理过期选择、已选计数与清空）、名称输入、预览状态/缺口/来源表、确认保存、ID 复制、按 ID 打开冻结版本；名称或选择变化立即失效旧预览并丢弃晚到响应；409 清预览并提示重新预览；冻结版本与实时诊断分区展示。
- `frontend/src/components/management/evaluationTrajectoryPanel.test.js`：勾选/清理、预览失效与晚到丢弃、409 恢复、保存与按 ID 打开、模板渲染、API 路由断言。

## 2. 接口样例（字段按实际实现）

`POST /api/evaluation/trajectory/datasets/preview`

```json
// 请求
{"name": "冻结三例", "runs": [{"session_id": "S", "run_id": "R"}]}
// 响应
{
  "name": "冻结三例",
  "schema_version": 1,
  "target": "agent_trace",
  "total": 3,
  "counts": {"scored": 1, "unknown": 1, "unsupported": 1, "failed": 0},
  "scorable_ratio": 0.3333333333333333,
  "checks_failed": 1,
  "preview_hash": "<64位摘要，同 dataset_id>",
  "cases": [{
    "case_id": "<稳定摘要>", "session_id": "S", "run_id": "R",
    "status": "scored", "reason": null,
    "checks": {"pass": 1, "fail": 1, "unknown": 0},
    "coverage": {"session_steps": 1},
    "diagnostic_evaluator": {"name": "context_trajectory_checks", "version": "3"}
  }]
}
```

`POST /api/evaluation/trajectory/datasets`（201）返回 `dataset_id`（= `preview_hash`，内容寻址）与同一摘要；证据/选择变化 → 409「所选证据已变化，请重新预览后再保存」。

`GET /api/evaluation/trajectory/datasets/{dataset_id}` 返回 `dataset_id`、名称、版本（`schema_version`）与同一逐例摘要；无效 ID → 422，不在当前项目/所有者范围或不是冻结类型 → 404。

## 3. 验收结果

| 场景 | 结果 |
| --- | --- |
| 三例混合 | 有观测检查 / 无上下文 / 扫描不完整 → 预览与冻结均为 scored / unsupported / unknown 各一，三条来源完整保留；`checks_failed=1` |
| 独立重评分 | 冻结后把实时 `ContextTrajectoryStore.read` 与 `ModelTrajectoryStore.iter_session_records` 改为抛错，GET 仍返回冻结摘要；用现有 `run_evaluation` 两次（execute 只取 `case.diagnostic`，evaluate 用 `score_context_diagnostic`），`compare_runs` 得 `total_cases=3`、`paired_count=1`、`paired_coverage=1/3`、各项差值 0 |
| 不可变与并发 | 逆序、重复引用、相同名称/证据均得到同一 `preview_hash` 与 `dataset_id`；预览后篡改选择或新增步骤 → 409；重新预览生成新 ID，旧 ID 仍读到原值；8 线程并发 `store.put` 同一数据集 → 同一 ID，工件仅 1 份 |
| 权限与原子性 | 非管理员（含 3 个新接口）403；跨所有者/跨项目 GET 404；伪造来源 preview 与 create 均 400 且不新增 dataset 文件；旧单例类型 404；无效 ID/额外字段 422；预览本身不落盘 |
| 最小证据 | 模块测试：混入 SECRET 正文/工具内容/消息的诊断投影后，`json.dumps(projected)` 不含 SECRET，评分状态、指标、details 与原诊断一致；API 测试：路由返回含 SECRET 的诊断时，预览响应、创建响应与落盘 JSON 均不含 SECRET |

## 4. 测试与构建

```powershell
cd backend
& 'D:\conda\envs\backend_py311\python.exe' -m pytest -q `
  tests/test_evaluation_trajectory_api.py tests/agent/evaluation/test_evaluation.py `
  tests/agent/evaluation/test_evaluation_jobs.py tests/agent/evaluation/test_trace_evaluator.py `
  tests/agent/evaluation/test_context_suite.py tests/agent/evaluation/test_trace_dataset.py --tb=short
# 91 passed, 14 warnings（约 36s）

cd ../frontend
node --test src/components/management/evaluationTrajectoryPanel.test.js
# 15 pass, 0 fail（含复核边界新增 3 项）

npm run build:standalone
# ✓ built（首轮 26.36s；复核修正后复跑 3m23s，均仅既有 chunk >500kB 警告）

cd ..
git diff --check   # 干净（仅 CRLF 提示）
```

## 5. 复核修正（前端边界，2026-12-15）

- **冻结数据集独立访问**：按 ID 打开入口、已保存回执与冻结摘要已移出 `v-if="runs.length"`。现在运行索引为空、报告未生成或历史轨迹已清理时，仍可通过 `dataset_id` 打开并展示冻结摘要；运行区只保留“勾选 → 名称 → 预览 → 确认”流程，空索引提示改为“生成报告后可勾选运行；已有冻结数据集仍可按 ID 打开”。数据集错误提示同样在运行区外展示。
- **保存期间交互一致性**：
  - 保存请求发出后禁用名称输入、运行勾选与“清空选择”（预览/确认按钮本身已有 `saving` 守卫）。
  - 请求参数在点击时快照（名称、选中运行、`preview_hash`）。
  - 成功回执不再受 `previewGeneration` 约束：保存期间即使预览失效或运行索引刷新，返回的 `dataset_id` 仍写入已保存回执与冻结摘要，不会丢失。
  - 409/错误仍清空旧预览并提示重新预览。
- **新增前端回归**（`evaluationTrajectoryPanel.test.js`，总计 15 pass）：
  - `frozen dataset opens by id when the run index is empty`：`report=null`、`runs=[]` 时按 ID 打开并渲染冻结摘要/缺口。
  - `successful dataset save stays visible when preview or index changes in flight`：保存悬挂期间执行 `invalidatePreview()` + `loadRuns()`（选择被清空），成功返回后 `savedDataset`/`frozenDataset` 仍持有 ID，请求参数为点击时快照。
  - `dataset name and selection are disabled while saving`：模板断言名称输入、勾选、清空在 `saving` 时禁用。
  - 既有预览过期、409 冲突、晚到响应丢弃测试保留并通过。

## 6. 未验证项 / 边界

- 测试使用临时 `EvaluationStore` 与合成轨迹；未对广东/许昌现场 registry 的冻结做真机验证。
- 运行索引在测试中通过 monkeypatch `TrajectoryReportManager.runs` 提供；未在真实报告生成后做端到端预览（报告索引形状与 `index_runs` 输出一致，字段为 `session_id`/`run_id`）。
- 未在浏览器中人工目检面板（SSR 模板测试 + 生产构建通过）；剪贴板复制仅在浏览器环境生效，Node 测试未覆盖。
- 并发提交在存储层验证内容寻址幂等；未对同一 TestClient 做多线程 POST（TestClient 非并发安全，实际部署为多 worker 同一内容寻址路径）。
- 既有跨会话资源目录/权限体系复用；GET 不二次校验冻结时的来源是否仍存在（按方案设计，冻结后允许轨迹清理）。
- 未实现 C 部分的实验执行/对照界面；本轮未改动评分器语义与 A 部分 `compare_runs` 行为。
