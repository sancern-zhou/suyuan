---
name: guangdong-air-monitoring-answers
description: 用广东正式报表和监测接口回答城市、区县、站点的空气质量、数据质量统计、相对排名与站房告警问题，覆盖同比、趋势、取数口径，并把结果接成图表。
plugin: air_monitoring
required_tools:
  - query_city_standard_report
  - query_city_standard_yoy_report
  - query_gd_suncere_city_day
aliases:
  - 城市空气质量同比
  - 站点空气质量报表
---

# 广东空气质量问答

优先用平台正式报表，不自己重算统计口径：同一问题要得到与平台一致的数，本地重算会在修约和评价标准上产生偏差。

1. 时段统计（综合指数、达标天数、污染物统计浓度、首要污染物、排名）：城市用 `query_city_standard_report`，站点用 `query_station_standard_report`。`ns_type` 默认 2（新国标），旧国标需显式传 `ns_type=1`；不按日期自动切换或拆段。官方发布口径（城市发布浓度/等级与发布名次、官方城市榜单、数据中心发布）不是正式报表也不是原始/审核观测：城市发布用 `query_gd_suncere_city_publish`，官方城市排名用 `query_gd_suncere_city_rank`，数据中心发布用 `query_gd_suncere_data_center_publish`；官方榜单不能用本地重算 `analyze_city_pollutant_rankings` 冒充，两者必须分开说明。
2. 同比、环比、双时段对比与改善恶化分析：用 `query_city_standard_yoy_report`，站点同比用 `query_station_standard_yoy_report`。新标准下 PM2.5 按阶段均值评价，报告口径的对比值与同比变化率取补算字段，接口原始修约字段只用于追溯，两者不要混写。
3. 逐日趋势与多城市日均对比：用 `query_gd_suncere_city_day`；站点逐日用 `query_gd_suncere_station_day_new`；区县小时用 `query_gd_suncere_district_hour`；小时粒度、区县日、区域对比与站点同比是低频入口，经 `tool_search` 取回参数契约后调用；5 分钟级精细取数交 `query_monitoring_station` 固定问数工作者。上述扩展取数归 `guangdong_monitoring_extras` 包（监测分析入口默认装载，综合入口需在插件设置中开启）。
4. 报表返回的 `reporting/data` 是精简视图；`metadata.data_is_complete_for_requested_scope=true` 时直接用它作答。需要完整排名明细、单项指数或原始字段时读 `report_file_path` 的结构化视图，不要据精简视图断言接口没有该字段。区域别名只返回区域汇总行，城市明细在文件里。
5. 用户要趋势图或对比图时，按交付形态选工具：对话内交互图用 `execute_echarts_python`，正式报告静态图用 `execute_python`（以本轮可用工具为准）；分类放日期或城市，序列放浓度或指标值，缺数用 null 不用 0。风玫瑰、污染日历等专用图型改用 `create_business_chart`。
6. 站点数据质量与站房运行补充问题：站点传输率/有效率/接收率/整点实时状态用 `query_station_data_statistics`（可直接给站点名称/编码，也可只给城市、区县、站点类型由本地站点目录解析；实时“全市”行已被剔除，`—` 为 null，平台状态位不等同于数据有效性或超标结论）；站点超标天、臭氧排序、站点/区县/城市相对排名用 `query_station_ranking_statistics`（站点类可按城市/区县/站点类型解析，区县排名可按区县或城市展开；排名只在本次请求对象内计算，不是全省/全市官方排名，不能冒充 `query_gd_suncere_city_rank` 或正式报表排名；区县排名当前部署多区县因平台缺名称会失败；目录属性缺失的站点可改为点名站点）；站房一体化告警日志与当日告警态势用 `query_station_alarm_logs`（告警日志可按站点/城市/区县/站点类型过滤，未指定范围时仅智能站点范围，包含资源/运行/安全等站房事件，不等同于监测数据异常或告警通知工单口径）。这些工具归 `guangdong_monitoring_extras` 包，经 `tool_search` 取回参数契约后调用。
7. 超站组分批量取数不在本能力内，交 `query_component` 固定问数工作者；气象、成因研判和运维指标分别走气象、专家与运维路径，不要用空气质量数据替代。

答复写清城市或站点、时段、指标与单位、评价标准和数据口径（原始或审核），并保留工具返回的数据时点与缺数说明。查询失败与无数据要区分表述，不得把失败说成“该市无数据”。
