---
name: guangdong-air-monitoring-answers
description: 用广东正式报表和监测接口回答城市、区县、站点的空气质量问题，覆盖同比、趋势、排名与取数口径，并把结果接成图表。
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

1. 时段统计（综合指数、达标天数、污染物统计浓度、首要污染物、排名）：城市用 `query_city_standard_report`，站点用 `query_station_standard_report`。`ns_type` 不传时按时段自动选新旧国标；2025-01-01 之前只有旧国标，跨该日期会分段返回，答复要保留分段口径。
2. 同比、环比、双时段对比与改善恶化分析：用 `query_city_standard_yoy_report`，站点同比用 `query_station_standard_yoy_report`。新标准下 PM2.5 按阶段均值评价，报告口径的对比值与同比变化率取补算字段，接口原始修约字段只用于追溯，两者不要混写。
3. 逐日趋势与多城市日均对比：用 `query_gd_suncere_city_day`；站点逐日用 `query_gd_suncere_station_day_new`；小时粒度、区县、区域对比与站点同比是低频入口，经 `tool_search` 取回参数契约后调用；5 分钟级精细取数交 `query_monitoring_station` 固定问数工作者。
4. 报表返回的 `reporting/data` 是精简视图；`metadata.data_is_complete_for_requested_scope=true` 时直接用它作答。需要完整排名明细、单项指数或原始字段时读 `report_file_path` 的结构化视图，不要据精简视图断言接口没有该字段。区域别名只返回区域汇总行，城市明细在文件里。
5. 用户要趋势图或对比图时，按交付形态选工具：对话内交互图用 `execute_echarts_python`，正式报告静态图用 `execute_python`（以本轮可用工具为准）；分类放日期或城市，序列放浓度或指标值，缺数用 null 不用 0。风玫瑰、污染日历等专用图型改用 `create_business_chart`。
6. 超站组分批量取数不在本能力内，交 `query_component` 固定问数工作者；气象、成因研判和运维指标分别走气象、专家与运维路径，不要用空气质量数据替代。

答复写清城市或站点、时段、指标与单位、评价标准和数据口径（原始或审核），并保留工具返回的数据时点与缺数说明。查询失败与无数据要区分表述，不得把失败说成“该市无数据”。
