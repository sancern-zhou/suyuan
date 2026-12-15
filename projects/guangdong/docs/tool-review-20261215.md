# 广东工具整改与验收

适用分支 `project/guangdong`。2026-12-15 交接。项目真实环境尚未执行。先按 backend/docs/project-ownership.md 同步 main，核对当前分支、解释器、项目清单和本项目数据目录。遵循 backend/docs/tool-development.md、query-tool-development.md 和 deployment-rules.md。

## 组分查询回归基线

ca7ac0ccd 的 backend/app/tools/guangdong/component_query/get_pm25_crustal/tool.py 在 elements 为 None 时使用 Al、Si、Fe、Ca、Ti、Mn，与声明一致。未确认默认值缺陷。选同一超级站和固定小时窗，比较省略 elements 与显式六项的请求编码、单位、时间端点和记录。再提交一个无效元素与一个有效元素，核实未静默丢弃无效名称或扩大范围。

## 真实环境待验

- 对照 component_station_catalog 目录，区分站名未匹配、有效站零行、上游空响应和多站部分超时。核查 get_pm25_ionic、get_pm25_carbon、get_vocs_data 同类返回，确认缺测不会填零。
- 对照已知有数的长窗口，验证保存失败时摘要不承诺文件，保存成功时能重读并保持精度。比较站点与城市标准报表的审核口径，不替换为原始值。
- 只使用广东工作树和数据目录。若需重启按部署规范使用 deploy-local/restart-backend.bat，核对单代校验。

## 验收记录

同步共享层后核对 todo_read、todo_write 在授权模式各出现一次，旧白名单及禁用配置仍生效。grep 使用 context_lines，委派使用 context_str。项目工具核查注册、插件启停和实际入口，关闭时不可调用。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| 待填 | | | | | |
