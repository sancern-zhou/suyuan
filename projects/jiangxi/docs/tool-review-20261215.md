# 江西工具整改与验收

适用分支 `project/jiangxi-noise`。2026-12-15 交接。项目真实环境尚未执行。先按 backend/docs/project-ownership.md 同步 main，核对当前分支、解释器、项目清单和本项目数据目录。遵循 backend/docs/tool-development.md、query-tool-development.md 和 deployment-rules.md。

## 噪声工具真实环境待验

770f654c2 的 projects/jiangxi/project.yaml 声明了噪声专属工具。此轮未确认业务缺陷，以下场景用于筛选需要修复的实现。

1. 用 get_jiangxi_noise_directory 选定有效站点和固定日期。在 projects/jiangxi/backend/noise/events_tool.py 对照事件明细和 event_daily_summary，分别核实事件零行、统计零值、设备离线和查询超时。没有事件不能推出全天达标。
2. 对照 compliance_tool.py、runtime_tool.py 与 alarm_analysis_tool.py。验证昼夜跨日边界、有效监测时长、缺测时段和单位。多站一站超时应点明未知站点，不能将其计为无告警。
3. 在 api_discovery_tool.py 相关链路按 search_jiangxi_noise_apis、describe_jiangxi_noise_api、call_jiangxi_noise_api 依次验证。检查目录候选、必填字段、越界页和关闭插件后的不可用状态。固定同一问题，记录零行后有无无依据重复调用。

## 验收记录

同步共享层后核对 todo_read、todo_write 在授权模式各出现一次，旧白名单及禁用配置仍生效。grep 使用 context_lines，委派使用 context_str。项目工具核查注册、插件启停和实际入口，关闭时不可调用。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| 待填 | | | | | |
