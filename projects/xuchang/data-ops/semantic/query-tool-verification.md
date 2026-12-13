# 许昌查询工具验证记录

2026-12-13 · 第三阶段

## 验证基线

| 分支 | 提交 | 内容 |
| --- | --- | --- |
| `main` | `a8c3b25d6` | 共享查询工具、结果适配、无进展判定 |
| `xuchang` | `1ca5db6fd` | 合入共享修复 |
| `xuchang` | `270eebad6` | Cube 空结果和失败状态、语义信息保留、29 个 Cube 的生成目录 |

验收规则见[查询类工具开发规范](../../../../backend/docs/query-tool-development.md)。以上提交是本次回归使用的代码基线，部署版本以目标环境实际运行的提交为准。

## 已验证

本地回归通过 147 项，其中 34 项使用许昌项目配置，113 项使用共享默认配置。Cube 的正常零行、HTTP 失败和响应缺少 `data` 等用例使用模拟响应。目录生成器的 `--check` 校验通过。

使用可访问的 PostgreSQL 气象库，经许昌配置下的查询工具和适配层对实测站点 `ZzMTA` 做了三组只读查询。下表时间范围均为左闭右开。

| 查询 | 时间范围 | 实际反馈 | 运行时计为进展 |
| --- | --- | --- | --- |
| 明细，按时间倒序，`LIMIT 2` | 2026-08-01 至 2026-12-13 | `success`，返回 2 行，提示可能还有匹配记录 | 是 |
| 明细，`LIMIT 2` | 2010-01-01 至 2010-01-02 | `empty`，匹配 0 行 | 否 |
| 同一过滤条件下的 `COUNT(*)` | 2010-01-01 至 2010-01-02 | `success`，返回 1 行，统计值为 0 | 是 |

历史窗口的零行只表明本次过滤未命中。气象库验证范围限于当前可访问实例。

## 2026-12-13 第二轮：显式状态补齐

复查暴露给许昌问数、专家和报告子模式的查询工具，补齐仍依赖适配层推断或状态值不在规范枚举内的返回。本轮改动覆盖共享 `execute_sql_query`、`execute_postgres_sql_query`、`get_weather_forecast`、`get_platform_weather_image`、`get_current_weather`、`get_universal_meteorology`、`get_observed_meteorology`，以及许昌 `execute_crawler_sql_query`、`xuchang_cube_metrics`、`query_xuchang_emission_inventory`、`query_national_province_air_quality`。

| 工具/场景 | 修正前 | 修正后 |
| --- | --- | --- |
| SQL 类工具参数或执行失败 | 无 `status`/`metadata`，由适配层推断 | 显式 `failed`、`success=false`、`data=null`、含错误阶段元数据 |
| `get_platform_weather_image` 缓存未命中 | `status=not_found` | `empty`、`success=true`，附已缓存日期范围 |
| `get_weather_forecast` 上游零记录 | `empty` 但 `success=false` | `empty`、`success=true` |
| 全国省份空气质量接口成功但无数据 | 抛错转 `failed`，小结果缺 `metadata` | `empty`、`success=true`，成功/失败均带来源与时间范围 |
| `xuchang_cube_metrics` 目录与参数校验 | 部分返回缺 `status`/`metadata` | 目录 `success`、参数校验 `failed`，均含元数据 |
| 许昌源清单资产不可用 | `status=unavailable` | `failed` |

新增回归用例 `backend/tests/tools/query/test_query_result_status_contract.py` 覆盖上述状态契约。共享默认配置回归 114 项通过；许昌项目配置回归 59 项通过。

使用本地真实数据库只读复核：

| 工具 | 查询 | 实际反馈 |
| --- | --- | --- |
| `execute_postgres_sql_query`（气象库 `weather`） | 站点 `ZzMTA` 明细 `LIMIT 2` | `success`，2 行 |
| 同上 | 2010-01-01 至 2010-01-02 明细 | `empty`，0 行 |
| 同上 | 同窗口 `COUNT(*)` | `success`，1 行，统计值 0 |
| 同上 | `UPDATE` 写操作 | `failed`，未执行 |
| `execute_crawler_sql_query`（许昌采集库） | `CityHour` 表结构 | `success`，26 字段 |
| 同上 | 2026-11-01 至 2026-11-02 明细 | `success`，2 行 |
| 同上 | 同窗口不存在的 `CityCode` | `empty`，0 行 |
| 同上 | 2010-01-01 至 2010-01-02 | `failed`，`time_window_out_of_range`，未执行 |
| 同上 | `DELETE` 语句 | `failed`，未执行 |

剩余未纳入本轮的工具：`get_pm25_*`、`get_vocs_data`、`get_particulate_components` 属广东超站历史实现，在许昌未注册或已在隐藏工具名单中，不进入许昌模式上下文。`get_observed_meteorology` 在许昌配置中禁用，仅完成状态语义修正，未做真实环境联调。

## 生产环境待验收

许昌 Cube 实库回放待完成。上一次核验时，本机未配置 Cube 鉴权，且无法连接本地 `4610`。可使用许昌部署机现有的 Cube 运行配置完成下列只读验证。

1. 确认实际运行提交包含 `a8c3b25d6` 和 `270eebad6`，记录部署提交及验证时间。
2. 按部署目录选定一个实际支持的 Cube 成员和业务口径，固定一组源数据可核验的有数窗口和一组同口径零行窗口。记录实际对象、时间、粒度和口径。
3. 对照 Cube 响应、工具状态、下一轮模型可见摘要和最终答复。有数时核对行数及代表性数值，零行时核对 `empty`、已查范围和停止条件。重放同一用户问题，记录总调用数和等价条件下的重复调用数。
4. 将验证样本、实际反馈、是否通过和剩余问题补录到本页。验证期间遇到上游失败时记录失败阶段及可用事实。记录中保留脱敏的证据或轨迹引用。

后续项目可按同一规范建立各自的验证记录，使用该项目真实的数据目录、业务口径和覆盖范围。
