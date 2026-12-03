---
name: guangdong-meteorology-lookup
description: 区分广东气象实况、历史与预报，选择 NMC 观测、ERA5 历史网格或 Open-Meteo 预报，并正确处理时间、单位和缺数。
plugin: meteorology
required_tools:
  - get_weather_data
  - get_weather_forecast
  - get_current_weather
aliases:
  - 气象实况
  - 边界层高度预报
---

# 广东气象问答

先按时段和数据性质选来源，再合并；不同来源混称会让结论失去依据。

1. 当前天气用 `get_current_weather`。站点或城市的逐小时观测用 `get_weather_data` 的 `data_type="observed"`（城市名或 station_id）；历史网格气象、边界层高度和短波辐射用 `data_type="era5"`（城市名或经纬度）。ERA5 是 0.25° 网格插值，不是站点实测，作兜底时必须声明网格口径。
2. 今天和未来、以及历史库未覆盖的近 5 天，用 `get_weather_forecast`；纯 ERA5 有发布延迟，不能用来补当天。跨历史与未来的请求分段查询，按带时区的 timestamp 去重并保留每段 `data_source`。
3. 历史库一般只覆盖近 90 天，更早时段需在线补采或后台排队；排队不代表已获取数据，也不要对早期历史空查后断言“无数据”。实际覆盖以 `actual_time_range` 为准。
4. 预报与站点气象需要经纬度：坐标取自项目城市代表点、用户指定位置或 `monitoring_station_catalog` 返回的站点坐标，不要猜坐标。站点级完整气象与风廓线用 `get_universal_meteorology`。
5. 时间已是北京时间（+08:00），不要再次加减 8 小时；统计“截至某时刻”先过滤掉尚未到来的小时。缺数保留缺失，不补 0，也不用日累计辐射替代小时平均。

轨迹、输送与污染成因研判交专家或对应专业工作者，本能力只提供气象事实。查询失败与缺数分别说明，并给出来源与时段。
