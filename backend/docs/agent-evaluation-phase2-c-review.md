# 第二阶段 C1 · 冻结诊断复评实验 复核材料

2026-12-15 · 对应 [C 实施方案](agent-evaluation-phase2-c.md)。工作树 `D:\suyuan-app-gateway`，分支 `main`。开工基线 `78e93164c`（B 部分提交）；交付时工作树 HEAD 为并行会话的 `5260083d9`（workbench 修复，非本轮内容）。**仅实施 C1；C2 未开始；未提交、未推送、未部署。**

## 1. 变更文件

新增：

- `backend/app/agent/evaluation/experiments.py`：实验服务与 worker handler。
  - `KIND = frozen_trace_rescore`，唯一内置评分器 `context_trajectory_checks` v1（method `code`，输出阶段 `context_diagnostics`），web/worker 共用同一份常量。
  - 数据校验（入队与执行各一次）：`is_frozen_dataset`、1–20 例、案例 ID 唯一、来源标识、diagnostic 与 diagnostic_evaluator 结构；旧单例/其他用途 → 404 语义，结构损坏 → 400。
  - handler：核对作业请求中的评分器版本（不可用即失败，不静默切换）→ 读取冻结数据集 → 固定 snapshot（kind/dataset/评分配置/versions）→ `run_evaluation(continue_on_case_error=True)`，executor 只返回 `case["diagnostic"]`，evaluator 用 `score_context_diagnostic`；`on_progress` 折算为 ≤99 的整数百分比。
  - manifest：target `agent_trace` + dataset_id、`EvaluatorVersion`、`output_stage`、`versions`（数据集结构版本 / 来源诊断版本 / 当前评分版本）、`job_id`；每例来源保留在 case 上，不写首例来源。
  - 读取与比较：核对 `job.kind`、`run.manifest.job_id`、dataset_id、评分身份与输出阶段；用冻结集案例 ID 调 `read_case_scores`；损坏/错配 → 409。比较走 `compare_runs`。
- `backend/tests/agent/evaluation/test_experiments.py`：worker handler 与队列集成（8 项）。
- `backend/docs/agent-evaluation-phase2-c-review.md`：本材料。

修改：

- `backend/app/agent/evaluation/jobs.py`：`evaluation_worker_loop` 在读取 handlers 之前调用 `register_experiment_handlers(settings.project_id)`；重复初始化同一函数安全，保留项目已有 handler。
- `backend/app/api/evaluation_trajectory_routes.py`：新增 `GET /experiments/evaluators`、`POST /experiments`（202）、`GET /experiments`（分页）、`GET /experiments/{job_id}`、`POST /experiments/{job_id}/cancel`、`POST /experiments/compare`；请求模型 `extra="forbid"`；错误映射 404/400/422/409；响应字段白名单。
- `backend/tests/test_evaluation_trajectory_api.py`：新增 5 个实验接口用例并扩充非管理员路径表；registry fixture 挂临时 `EvaluationJobs` 与 experiments 的 registry。
- `frontend/src/api/evaluationTrajectory.js`：6 个实验 API 封装（authFetch）。
- `frontend/src/components/management/EvaluationTrajectoryPanel.vue`：数据集区域新增“运行诊断复评”“实验记录”“对比结果”“实验详情”；提交后只轮询当前可见作业，终态/卸载停止；切换数据集清空作业详情与对比；分页、取消、基线/候选选择（展示两侧数据集与评分器版本）、交换后重算、客户端不匹配提示、A 对比结果展示（中文关系标签、零配对文案、空值“—”、保留 0）。
- `frontend/src/components/management/evaluationTrajectoryPanel.test.js`：新增 6 项实验前端回归（共 21 pass）。

## 2. 接口

| 接口 | 行为 |
| --- | --- |
| `GET /api/evaluation/trajectory/experiments/evaluators` | 返回内置评分器 name/version/method/output_stage/purpose |
| `POST /experiments` | `{dataset_id, evaluator:{name,version}}`，校验后入队，202 返回 `job_id/status` |
| `GET /experiments?offset&limit` | 按项目、用户、kind 分页，返回 `total/offset/limit/jobs[]`（时间、dataset、评分器、progress、status、completed 的成功 run id） |
| `GET /experiments/{job_id}` | 状态、进度、安全错误；completed 附 run id、snapshot id、versions、四态计数、覆盖率、逐例 case_id/status/metrics |
| `POST /experiments/{job_id}/cancel` | 仅 queued/running 生效；已完成状态不被覆盖 |
| `POST /experiments/compare` | 两个不同 completed 作业 → `compare_runs` 结果（dataset_id + evaluator + comparison） |

## 3. 脱敏样例链（本地合成数据，临时目录）

```text
dataset_id:          ea3f594e973cbfefd324415c0e7b34d6b8f475c5b59b8c4f30823d05cadf5c79
job_ids:             ["cf7d6167e5e7413d8d011f846f61418f", "5f39464af9ed442abb6f06141e3af8a3"]
evaluation_run_ids:  ["36ea6e271abbea1b8fc8cc73b119d2796c91d2306b76a8b866d1cf06c0add2a9",
                      "eb10582bb58614bd37178eede1fd77c104c072bb47b60d1095d66f7bd8d9f9d2"]
comparison:          total_cases=3, paired_count=1, paired_coverage=0.3333,
                     baseline/candidate counts = {scored:1, unknown:1, unsupported:1, failed:0},
                     所有指标差值 = 0.0
```

两次运行 ID 不同、结果一致：冻结诊断复评不重新执行智能体。

## 4. 测试与构建

```powershell
cd backend
& 'D:\conda\envs\backend_py311\python.exe' -m pytest -q tests/agent/evaluation tests/test_evaluation_trajectory_api.py --tb=short
# 133 passed, 14 warnings（约 3 分 14 秒，含 C1 复核修正回归）
# 注：本分支不存在 tests/core/test_async_no_blocking_calls.py，按方案跳过

cd ../frontend
node --test src/components/management/evaluationTrajectoryPanel.test.js
# 26 pass, 0 fail（含复核修正回归）
npm run build:standalone
# ✓ built（首轮 25.30s；复核修正后复跑 2m21s，均仅既有 chunk >500kB 警告）

cd ..
git diff --check   # 干净
```

验收覆盖：

- 两个作业经 `poll_once` 实际消费，run 独立、manifest/versions 可查、同批 scored/unknown/unsupported 一致、配对差值 0。
- 单例异常 → 该例 failed、作业仍 completed、案例不丢；整批损坏/旧单例 → 作业 failed 且无成功引用；排队后评分器版本不可用 → 明确失败、不换评分器。
- 取消排队（不被认领）与运行中取消（运行工件已写但终态 cancelled、result 为 None、详情无结果）；其他项目/用户/kind 无法列出、读取、取消、比较；非管理员 403。
- 覆盖率 100%→80%（10 例中 2 例 failed）：丢失两个 case_id 可查、配对覆盖率 0.8、配对差值 0；全员 failed → 零配对、空均值/差值、`no_paired_cases`。
- 同一作业比较 422；未完成/不同数据集/损坏运行引用 → 409；旧单轨迹接口与 B 的预览、保存、按 ID 打开测试继续通过。

## 5. 未验证项 / 边界

- 未在本机启动/重启真实 worker 进程做端到端验证；测试直接调用 `evaluation_worker_loop` 的注册路径与 `poll_once` 消费，未覆盖 Windows 服务托管与部署环境 env 文件。
- 未做浏览器人工目检（SSR 模板测试 + 状态级测试 + 生产构建通过）；轮询计时器在测试中为手动触发，未验证真实 2s 间隔下的长期行为。
- 未验证多 worker 并发领取/租约过期恢复（沿用现有队列实现与其既有测试语义）。
- 未做真实生产数据集上的实验（仅临时目录、合成诊断样本）；C2 业务场景与真实版本对照未开始。
- 前端未做“明显不匹配”之外的服务端错误文案映射（409 原文直接展示）；未实现实验删除/重跑按钮（按方案最小路径）。
- 未提交、未推送、未部署、未重启服务。

## 6. C1 复核修正（2026-12-15）

按 [C1 复核修正清单](agent-evaluation-phase2-c-fixes.md) 修正，未进入 C2。

### 6.1 比较按钮锁死

- `setCompareSide` / `swapCompareSides` / `resetExperimentView` 同步释放 `comparing`；旧请求的响应与 `finally` 仍受 `compareGeneration` 约束，不得修改新请求。
- 对比选择按 `job_id` 缓存两侧数据集与评分器版本（`compareJobInfo`），跨页仍可展示与判定不匹配；交换时若两侧不匹配则不自动重算。
- 回归：`compare busy state is released when the selection changes`（改选后立即再比较；旧请求成功晚到不覆盖新结果；重置视图释放忙状态）。

### 6.2 提交、详情与轮询异步状态

- 提交：请求参数在点击时快照；两次 `await` 后校验数据集与当前作业未变才自动打开，错误提示也只在当前数据集上展示；旧作业仍可在实验记录中找回。
- 轮询：详情请求与轮询共用 `experimentDetailGeneration`，切换/手动刷新/取消会推进代次并清理定时器与轮询令牌；旧 running 响应不能覆盖手动刷新后的 completed/cancelled；新作业不会被旧轮询的全局 busy 阻塞。
- 首次详情失败时按 `currentExperimentJobId` 展示作业 ID、“状态未知（详情尚未加载）”与手动刷新；评分器加载失败禁用提交并展示“评分器信息未加载 + 重试”。
- 回归：`submit does not auto-open after the dataset or job selection changed`、`stale poll responses cannot overwrite a manual refresh or block a new job`、`detail retry and evaluator retry stay reachable`。

### 6.3 时间单位

- `jobs.py` 的 `created_at/updated_at` 是秒级 `time.time()`；面板新增 `experimentTime()` 仅在实验时间入口换算为毫秒，ISO 字符串仍走 `localTime`。
- 回归：`experiment times are seconds and render in the current era`（真实秒值 1735689600 → 渲染为 2025，且不出现 1970）。

### 6.4 历史评分身份与引用完整性

- `_verified_run` 不再引用当前 `EVALUATOR`：以作业请求（name/version）+ 运行 manifest（name/version/method/output_stage/job_id/dataset target）+ 已保存 snapshot（kind/dataset/evaluator/output_stage/snapshot_id）交叉验证；比较使用 baseline 运行的历史身份，`compare_runs` 的不可比校验保留。
- 快照文件或评分文件丢失、作业结果指向其他运行、来源/评分身份错配 → 安全 409（不透传本机路径）；越权/未知作业仍 404。
- 回归（`test_experiments.py`）：`test_historical_identity_remains_readable_after_upgrade`（v1 详情/比较可读且标 v1；排队 v1 在 v2 明确失败；v1 对 v2 拒绝）、`test_corrupt_snapshot_or_score_references_are_reported_safely`（快照丢失、评分文件丢失、作业与运行身份错配）；API 层 `test_experiment_missing_snapshot_is_a_safe_conflict`（409 且响应不含 registry 路径）。
