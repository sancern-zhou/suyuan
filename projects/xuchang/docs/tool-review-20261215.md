# 许昌工具整改与验收

适用分支 `xuchang`。2026-12-15 交接。项目真实环境尚未执行。先按 backend/docs/project-ownership.md 同步 main，核对当前分支、解释器、项目清单和本项目数据目录。遵循 backend/docs/tool-development.md、query-tool-development.md 和 deployment-rules.md。

## P1 中台截断与文件完整性

已在 009085bec 用模拟客户端复现。检查 backend/app/tools/xuchang/airdata_platform/tool.py 的 _describe_result、query_airdata_platform 和 airdata_calc_report_summary 两条调用路径，以及 client.py 的 query_all。固定一个已知超过 500 行的授权查询，设置 max_rows=500，再与源端同条件总量对照。模拟总量 3000 时 save_data 只收到 500 行，摘要却称完整数据已保存。

- 分别记录源端总量、实际取得、预览和写入行数。已知缺失请求范围时返回 partial，显式请求单页时只说明该页。命中上限且无总数时仅提示可能还有记录。无文件时不能宣称已全部返回，除非确实全部展示。
- 对照零行、恰好 500、超过 500、后续页失败。下载并重读资源核对行数和首尾主键。未返回总数时检查 client.py 是否误将未知总数置零并提前停止分页。

## P2 Cube 与日志

backend/app/tools/query/xuchang_cube_metrics/tool.py 超过 24 行仅展示首尾各 12 行。对照 24、25、50 行，摘要写明实际行数、展示行数、读取引用，保留命中上限提示。确认 execute_crawler_sql_query 省略 limit 与显式 50 的有效值。中台启动日志去掉完整 filters，只留必要计数和耗时。

## 注册与环境

运行 backend/tests/test_xuchang_airdata_platform.py。此前跨项目用例依赖缺失的江西清单，应换成独立测试夹具；query 顺序用例显式绑定许昌配置并同时验证禁用。合并后复测 grep 非法正则，不在项目分支重复修复共享实现。许昌部署机先查 free -m，低于 2G 停止重命令，按部署规范串行限内存执行。

## 验收记录

同步共享层后核对 todo_read、todo_write 在授权模式各出现一次，旧白名单及禁用配置仍生效。grep 使用 context_lines，委派使用 context_str。项目工具核查注册、插件启停和实际入口，关闭时不可调用。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| 待填 | | | | | |
