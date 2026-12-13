# 评测现场样本（脱敏）

2026-12-13 · 对应 [智能体评测规划](../../../../backend/docs/agent-evaluation-plan.md) 的 P0 验收，
以及 [执行轨迹现状与验收标准](../../../../backend/docs/agent-trajectory-audit.md) 的
“从一个问题走完整条链”“现有测试与下一步验收”两节。

本目录是 **脱敏后的真实生产样本**，用来验证：能否由答案回查取数；能否从字段找回证据并区分
规则命中/复核清除/最终清单；能否唯一找到 DAG 子运行；工具四种结果状态能否区分；失败与压缩能否留痕。
仓库只提交脱敏件；原始工件仍在授权 registry 内。

## 文件

| 文件 | 对应问题 | 内容 |
| --- | --- | --- |
| [sample-01-assistant-trajectory.json](sample-01-assistant-trajectory.json) | 现场样本 1 | 一轮助手问答：取数 → 参数形态错误 → 工具失败改参重试 → 最终答复。含逐次模型调用、工具入参、模型可见结果摘要与上下文步骤事件。 |
| [sample-02-audit-field-judgment.json](sample-02-audit-field-judgment.json) | 现场样本 2 | 一张周检工单：同表内 CO 样品温度 48 ℃ 保留为问题，PM 采样管温度项因设备 1020 说明书被语义复核清除。含原始表单行、规则命中、语义排除与原始审核记录。 |
| [sample-03-dag-run-lineage.json](sample-03-dag-run-lineage.json) | 现场样本 3 | 一次 DAG：3 节点、3 子会话、3 子运行；含“节点执行成功但业务结果失败”的节点，以及根运行下不属于本 DAG 的 35 条其它子运行调用。 |
| [sample-04-query-result-states.json](sample-04-query-result-states.json) | P1 查询结果状态 | 同一次取数任务里的 **success / empty / partial / failed** 四态实例，含零行、部分返回（48 条中返回 24 条、带 2 条 warning）、连接超时失败、统计零值。52 次模型调用、110 次工具观测。 |
| [sample-05-memory-layer-name-failure.json](sample-05-memory-layer-name-failure.json) | 头号失败根因 | 记忆整合把层名当路径读取（`read_file(path='memory/facts')`、`'facts'` 均报文件不存在），随后改用 `remember_fact` 正常写入。含失败原文与自愈提示。 |
| [sample-06-context-compaction.json](sample-06-context-compaction.json) | 上下文压缩 | 真实的压缩提示词（“Return plain text only. Do not call tools. Do not invent facts.”）、压缩工作记忆摘要，以及 18 轮逐轮上下文体积与 token 用量。 |
| [sample-07-subagent-delegation.json](sample-07-subagent-delegation.json) | 子代理委派 | 主助手用 `call_sub_agent` 委派 office 子代理的入参、子会话、子运行；同时暴露**父子标识为空**的真实缺口（`parent_run_id`/`parent_tool_call_id` 均空，只能靠 `session_id` 关联）。 |
| [sample-08-audit-negative-control.json](sample-08-audit-negative-control.json) | 负样本 | 人工核验判 `no_issue` 的工单，含证据路径（工单状态、维护类型、附件名）、标签来源与记录时间，并标注 `source_status=not_refetched`。 |
| [extract_samples.py](extract_samples.py) | — | 从 registry 重新生成上述样本的只读脚本。 |
| [verify_samples.py](verify_samples.py) | — | 样本结构与脱敏守门检查（离线，不读 registry）。 |

## 数据来源

均为本机广东部署实例 `backend_data_registry_guangdong` 中的既有工件：

- 样本 1：`model_trajectory/<sha256(session)>` 与 `context_trajectory/<sha256(session)>`，一次 `assistant` 会话。
- 样本 2、8：`evaluations/p-*/o-*/kind-snapshot/` 与 `kind-dataset`（`广东常规站周检 20261207 真实评测`）。
- 样本 3：`sessions/agent_session_<root_session>/data/workflow_*_node_results.json` + 根会话 `model_trajectory`。
- 样本 4、5、6、7：`model_trajectory` 中对应的 `query` / `memory_consolidator` / `assistant` 会话。

原始会话/运行/快照/工单号只写在提取脚本的常量里（脚本本身不入数据流），产物中一律为匿名 ID。

## 脱敏规则

1. **实体匿名**：工单号、站点 ID/编码、设备 ID/编码、运维单位、用户 ID、会话、运行、请求、工具调用、
   快照、数据集、工作流、节点、资源，统一映射为 `类型-序号-短哈希`（如 `ORDER-001-ec7f00`）。
   同一真实值在本批文件内始终映射到同一匿名 ID，哈希带固定 salt，可在本机复现。
2. **业务实体词**：自由文本里的站名、站点编码、运维单位替换为 `<STATION_NAME>`、`<STATION_CODE>`、
   `<OPERATION_UNIT>`；城市/区县属公开行政区划，保留以维持口径可读性。
3. **网络与路径**：内网 `IP:端口` → `<INTERNAL_HOST>`；`M:\suyuan-guangdong\backend\backend_data_registry_guangdong`
   → `<registry>`，仓库根 → `<repo>`；JSON 转义后的多重反斜杠同样处理。
4. **保留影响判定的数值关系**：浓度、温度、量程上下限、记录条数、缺失条数、月份清单、token 用量、耗时一律不改。
5. **保留相对顺序**：工具调用顺序、模型调用顺序、上下文步骤迭代号保持原样。
6. **截断**：长工具结果只留前若干字符并注明原长，不做改写；`model_visible` 与 `raw_meta` 分开记录，
   避免把“模型看到的摘要”当成“原始结果”。
7. **哈希失效声明**：每份样本 `source.original_hash_invalidated = true`。脱敏改写了正文，原哈希不能
   再验证新文本，这是预期行为，不是数据损坏。

## 限用范围

- 仅用于评测方法与追溯链路的开发验证；**不得**据此推断线上准确率、漏报率。样本是小批定向挑选，
  不是随机抽样。
- 样本 2 的标签来自规则引擎与语义复核输出，**不是**业务人员的人工金标准。字段级判定可复核，
  整单结论仍待人工确认。样本 8 是唯一一则人工标签，且只有 1 例。
- 样本 1、3、4、6、7 不含原始逐条数据明细，只有摘要与计数；需要逐条核对时回到授权 registry。

## 复现

在仓库根目录、Python 3.11 环境（`backend_py311`）下：

```bash
python -I projects/guangdong/docs/evaluation-samples/extract_samples.py \
    --registry backend/backend_data_registry_guangdong \
    --out projects/guangdong/docs/evaluation-samples

python -I projects/guangdong/docs/evaluation-samples/verify_samples.py
```

`extract_samples.py` 只读 registry；若源工件被清理，脚本会显式报错而不是产出空样本。

## 逐例：已验证 / 缺证据 / 不适用

| 样本 | 已验证 | 缺证据 | 不适用 |
| --- | --- | --- | --- |
| 1 | 最终答复条数可回查取数；两次真实失败（JSON 字符串传参、图表缺 records）与改参重试成功；可见值与原始规模分列 | 未内联 118 条站点明细；未记录供应商实际收到的完整消息体 | 无子代理委派 |
| 2 | 48 ℃ 与 THERMO 8–47 ℃ 的数值关系可复核；规则命中、语义清除、最终清单三层可回溯 | 无业务人员独立书面判定，`label` 不是人工金标准 | 未做候选阈值回放 |
| 3 | 节点 → 子会话 → 子运行可唯一确定；节点执行成功与业务失败可区分 | 未保留子运行完整上下文步骤 | 不评测节点内容正确性 |
| 4 | 四态齐全且可区分：`empty`（record_count=0、success=true）≠ `failed`（连接超时）；`partial` 的 48/24 与 `data_complete=false` 可核对 | 未保留接口分页游标与原始请求 ID | 不评测数值正确性 |
| 5 | 失败原文含可自愈提示（路径拼写、相近文件建议）；失败后改用正确工具而非原地重试 | 未记录整合器提示词版本，无法定位层名指引来自哪一版 | 不涉及委派 |
| 6 | 压缩提示词与工作记忆摘要原文可核；逐轮 `request_chars`/`input_tokens` 可对照看到压缩回落 | 未记录触发压缩的阈值与上下文预算版本 | 不评测压缩后答案质量 |
| 7 | 委派入参 `session_id` 可唯一对应子会话；子会话调用次数与最终答复可回查 | 父子标识 `parent_run_id`/`parent_tool_call_id` 为空，只能靠 `session_id` 兜底 | 不评测子代理产出 |
| 8 | 人工标签来源、作者、记录时间齐全；证据指向原始快照具体字段 | `source_status=not_refetched`，标注后未回源核对；仅 1 例 | 不比较候选规则 |

## 待补

- 样本 2 补一位业务人员对 “48 ℃ 是否应报” 的独立判定，把 `expected_judgment` 从规则输出升级为人工标签。
- 样本 1 补一条“工具明确返回零行、回答仍声称零次”的反例（样本 4 已具备零行工具反馈，缺最终答复侧的反例）。
- 用 20–30 例冻结 RF 周检字段做一次小批量真实对照（见评测规划 P0 最后一步）。
- 负样本目前只有 1 例（样本 8），需要扩到能支撑配对指标的规模。
