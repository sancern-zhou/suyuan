# 上下文压缩预算优化计划

## 背景

广东分支评测报告 `docs/context-compaction-evaluation-report-20261218.md` 显示，压缩目标此前只用于选择近期保留段，摘要和任务锚点随后在预算外叠加，导致压缩后历史体积中位数仍达到预算线的 94.3%，长会话频繁重新触发压缩。

本次先修复预算口径，并把历史总目标调整为扣除固定上下文后可压缩预算的 75%。75% 是首轮候选值，不是公开证明的最优比例，也不是整个上下文窗口的 75%。

## 当前实现

- [`SimplifiedContextBuilder._history_target_tokens()`](../app/agent/context/context_builder.py) 计算：

  ```text
  allowed = max(0, context_window × compression_threshold - fixed_tokens)
  history_target = int(allowed × 0.75)
  ```

  例如 200K 窗口、80% 压缩线、固定上下文 20K 时，历史目标为 105K，压缩后总上下文约为 125K，距离 160K 触发线约 35K。

- 运行时在构建上下文前组装实际发送给模型的 tool schemas，并用硬预算校验同一估算器 `estimate_final_request_input_tokens()` 计算工具 Schema Token；`total_tokens`、`fixed_tokens` 和压缩目标都包含该固定开销。
- 溢出恢复 `force_compact_history()` 沿用最近一次构建的固定开销（system + 当前输入 + tool schema），压缩后除检查历史是否缩短，还检查 `after_tokens <= 压缩线 - fixed_tokens`；仍超预算时记录 `context_overflow_compaction_still_over_budget` 并停止重试。
- [`ContextCompressor._harness_compact()`](../app/agent/memory/context_compressor.py) 在挑选近期轮次前，把任务锚点、受保护消息、摘要信封（含已有压缩记忆）及摘要输出预留计入同一目标。
- 摘要生成后按完整组装结果重新计量 Token。如果仍超过目标，将最旧的近期轮次逐组并入滚动摘要，直到达标或没有可回填轮次。
- 摘要、锚点和受保护消息本身无法压入目标时，记录 `context_compaction_target_unreachable`，由外层 `_enforce_compact_floor()` 在压缩触发线上做最终兜底，不静默报告目标已达成。
- 对禁用摘要或目标预算不足的输入，不强行保留超出预算的近期轮次。
- `execute_python` 成功结果不再重复附带 `artifact_schema`，也不再同时返回顶层 `stdout` 别名与 `data.output`；子 Agent 修复证据缺失 `stdout` 时回退读取 `data.output`。

## 为什么暂时从 75% 开始

30%、20% 并非技术上不能实现，但会更快把近期对话替换成摘要，可能放大关键数值丢失、重复读取和历史证据缺失的风险。压缩摘要本身也占用上下文，固定设置过低目标可能导致摘要和锚点无法容纳。

75% 是修正“摘要/锚点预算外叠加”后的第一档保守值，目标是先验证预算口径修复是否减少压缩空转，再决定是否继续降低。

## 后续对照验证

在广东冻结会话上对比 75%、60%、50% 三档，固定问题、模型、上下文配置和工具输出，按同一案例配对比较：

- 每百迭代压缩次数及两次压缩间隔；
- 摘要 Token、摘要等待时间和模型调用次数；
- 重复读取/重复取数率；
- 关键数值、单位、来源和文件引用保留率；
- 最终业务答案质量、缺证和文件交付完整性。

若 60% 或 50% 能降低压缩频率且不增加重复读取、不漏关键证据，再考虑采用；否则保留 75%。当前不直接切换到 30% 或 20%。
