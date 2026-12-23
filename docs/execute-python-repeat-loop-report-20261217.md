# execute_python 重复调用死循环问题报告（2026-12-17）

## 一句话结论

用户问题本身不复杂，但 Agent 陷入了 **“大输出 → 上下文压缩丢掉数值 → 压缩摘要要求回读 → 再次读取同一批文件”** 的死循环；同时 5 个相同脚本轮流调用，绕过了“连续相同调用”和“纯重复轮”两个无进展护栏，最终在 1 小时内发出 293 次工具调用，其中 229 次是重复的 `execute_python`。

## 现象

- 会话：`expert_session_1797466982689_5old8fomd`
- 用户问题：`16日0时，建安区新元大道996号站点PM2.5升高的原因，还有PM10，跟其它站点对比太高了`
- 时间：2026-12-17 08:22:54 — 09:22:49（北京时间，UTC 00:22:54 — 01:22:49）
- 主运行（run `e437706c89974882932db1c07555f3e6`）：
  - 模型请求 **363 次**：正常推理 275 次 + 上下文压缩 **88 次**
  - 工具调用 **293 次**：`execute_python` 259 次、`execute_sql_query` 30 次、气象 3 次、`list_session_resources` 1 次
  - 259 次 Python 调用中，**229 次是 5 个完全相同的读文件脚本**，分别重复：
    - 54 次、53 次、53 次、38 次、31 次
  - 这些脚本只做一件事：读取 session 目录已保存的 `sql_query_result--*.json` 并整表 `print` 明细
- 09:22 压缩请求被取消，循环终止；11:36 续跑才给出最终结论。

## 根因链

### 1. 工具输出过大，上下文很快触顶

- 5 分钟级数据一次 `print` 50～125 行，单次工具结果约 10K～30K token。
- 连续读取 2～3 个文件后，请求输入 token 从 40K 涨到 **156K～167K**，触发压缩。
- 轨迹中 08:27:19 首次压缩后，平均每 3～5 步就压缩一次，共 **88 次**。

### 2. 压缩摘要丢失数值，并主动指示“回读文件”

压缩输出（`kind=compact`）反复出现：

```text
具体数值需回读上述文件（当前历史仅保留行数与路径，未保留数值明细）。

## Open issues
- 尚未从已保存文件中提取16日00时各站点PM2.5/PM10具体数值及对比结论。
- 尚未完成气象条件...分析。
- 尚未形成PM2.5升高原因与PM10偏高的最终解释。

## Next useful actions
- 用 load_data(file_path=...) 读取上述sql_query_result与weather文件，提取16日00时1011A与对比站点的...
```

模型按该摘要指示再次调用相同脚本读取同一批文件，读完又触发压缩。

相关实现：

- `backend/app/agent/memory/context_compressor.py`
  - `COMPACT_MEMORY_PREFIX` 写明：`The session history and persisted files remain authoritative; re-read data or files when exact details matter.`
  - `COMPACT_MEMORY_PROMPT` 要求 `mark details that must be re-read`，且模板包含 `Open issues` / `Next useful actions`，模型自然写出“回读文件/尚未提取数值”的下一步。

### 3. 工具去重只省执行，不省上下文

`backend/app/agent/core/streaming_tool_executor.py`：

- `DEDUPE_SAFE_TOOLS` 包含 `execute_python`。
- 重复命中时只给 `summary` 加前缀并**原样返回上次完整结果**：

```python
reused["summary"] = DEDUPE_HIT_NOTE + str(reused.get("summary") or "")
reused["deduplicated_reuse"] = True
```

因此即使没有真正执行 Python，整段 stdout 仍再次进入上下文，继续把 token 推到压缩线。

### 4. 现有循环护栏被“5 脚本轮换”绕过

- `ToolLoopGuard.before_call()` 只统计**连续相同签名**的调用；5 个脚本轮流调用时每次签名都变，`streak` 反复重置为 1，从未触发“连续相同调用 3 次”提醒（上限也只有 3 次提醒且不拦截）。
- `_round_progress()` 的 `pure_repeat` 只在“本轮签名集合 == 上一轮签名集合”时判为无进展；5 个脚本按不同顺序轮换，相邻两轮签名集合不一致，每轮都被当成“有进展”。
- `INTERNAL_COMPACTION` 明确 `state.progress_seq += 1`，压缩本身也被视为有效进展。
- `NO_PROGRESS_ITERATION_LIMIT = 8` 因此永远不会命中；主循环 `max_iterations` 默认 `None`（无步数上限），没有硬熔断。

## 复现条件

满足以下条件即可稳定复现：

1. 用户问题需要对比多站点 5 分钟级明细；
2. 模型把明细整表 `print` 而不是在 Python 内聚合；
3. 单轮工具结果足以在 2～4 步内触发压缩；
4. 压缩摘要按模板写出“数值需回读 / Open issues / Next useful actions”；
5. 模型在多个文件之间轮换读取，而非连续调用同一脚本。

参考轨迹目录：

```text
/root/suyuan/backend/backend_data_registry/model_trajectory/43c88cf61cfb4f8220747ee6b1851f31b69d638398b224e6966a36d97809de69/
```

统计文件特征（以本次为例）：

- `kind=main` 请求 275 条、`kind=compact` 88 条；
- `execute_python` 的 5 个脚本签名分别出现 54/53/53/38/31 次；
- 重复调用返回的 `summary` 带 `[同轮已执行过完全相同的调用，复用上次成功结果，未重复执行]`。

## 修复建议

### P0：打断死循环

1. **重复调用熔断而非仅提醒**
   - 同一运行内按 `(tool_name, normalized_args)` 统计累计次数（不是连续次数）。
   - 对确定性只读工具累计 ≥3 次时，不再返回完整缓存结果，改为返回短提示（如“该调用本轮已执行过，结果已在上下文中；请基于已有结果继续或换参数”），并注入一次强制收尾提醒；≥5 次直接终止工具阶段，强制模型总结已有结果。
2. **去重命中返回短结果**
   - `deduplicated_reuse=True` 时不要重复塞入完整 stdout，可返回 `summary + 结果引用/size + 提示`，或仅保留首次结果并做引用，避免上下文二次膨胀。
3. **压缩后必须保留关键数值**
   - `COMPACT_MEMORY_PROMPT` 增加硬约束：已获取的数值结果必须写入 `Evidence and results`，不得只留路径并写“需回读”；禁止把“重新读取同一文件”作为唯一的 `Next useful actions`。
   - 对 `Files and artifacts` 中已列出且已解析过的文件，若再次读取应被识别为循环。
4. **修正无进展判定**
   - `ToolLoopGuard` / `_round_progress` 对“同一组签名的任意轮换重复”判为无进展（比较签名集合的并集/历史频次，而不是相邻轮完全相等）。
   - `INTERNAL_COMPACTION` 不应无条件 `progress_seq += 1`；如果压缩后连续多轮仍重复同一批调用，应计入无进展。
5. **工具输出聚合约束**
   - `execute_python` 返回前按 token 截断并提示“输出过大，请在 Python 内聚合后只打印汇总”；
   - 明细数据类结果建议只返回前 N 行 + 行数 + 文件路径，或提供结构化聚合摘要。

### P1：运行级兜底

- 给无 `time_budget` 的普通问答设置合理的迭代上限（例如 50～80）或墙钟上限，超限时强制用已有证据生成结论而不是继续调用工具。

## 验收标准

- 同类问题（多站点 5 分钟数据对比）请求数 ≤ 20，`execute_python` 调用 ≤ 10，不出现压缩后重复读取同一文件。
- 人为构造“5 个相同脚本轮换读取”的轨迹时，累计重复达到阈值后能触发熔断并输出结论。
- 压缩摘要保留关键数值，重新进入主循环后不再调用已解析文件的相同读取脚本。
