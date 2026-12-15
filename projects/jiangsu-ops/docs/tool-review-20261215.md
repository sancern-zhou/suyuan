# 江苏工具整改与验收

适用分支 `project/jiangsu-ops`。2026-12-15 交接。项目真实环境尚未执行。先按 backend/docs/project-ownership.md 同步 main，核对当前分支、解释器、项目清单和本项目数据目录。遵循 backend/docs/tool-development.md、query-tool-development.md 和 deployment-rules.md。

## P2 核对查询失败和空查

c793ea480 的 backend/app/tools/query/jiangsu_cube_metrics/tool.py 异常分支约第 669 行返回 success=false、data=[]，缺少显式 status 和 metadata。按失败无数据约定改为 failed、false、null，保留脱敏阶段与原因。检查成功分支和适配结果，不能靠空列表推断失败或成功。

固定运维站点与日期，比较正常明细、零行、count=0、均值 NULL、恰好达到 limit 和超一行。验证额外行仅用于判断截断，源端计数与展示数分开。对照 jiangsu_ops_sql_query、jiangsu_ops_metrics 的相同业务口径。

## 写工具待验

检查 backend/app/tools/jiangsu/work_order_dispatch.py、device_control.py 和 submit_smart_event_judgment.py。用隔离目标或模拟客户端验证审批缺失、重复提交和提交后超时。记录真实调用次数、受理标识和回执核对路径。状态未知时先查回执，不重复派单或控制设备。

## 验收记录

同步共享层后核对 todo_read、todo_write 在授权模式各出现一次，旧白名单及禁用配置仍生效。grep 使用 context_lines，委派使用 context_str。项目工具核查注册、插件启停和实际入口，关闭时不可调用。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| 待填 | | | | | |
