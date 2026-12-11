"""广东超站组分查询工具族（一期 + 二期全部在此）。

一期：get_vocs_data、get_pm25_ionic/carbon/crustal；
二期：get_vocs_species/get_vocs_ofp/get_ofp_top10/get_pm25_recovery/get_pm25_trace。

2026-11-17 二期先迁入；2026-12-11 一期 4 工具与 API 客户端、token 管理器、
站点映射器、external_api_config.yaml 一并迁入——这些实现的接口写死广东超站
（113.108.142.147:20065）、站点表是广东超站编码、凭据来自广东省级平台，
共享路径上其他项目既无法使用也无数据文件，按 AGENTS.md 归属规范归项目层。
通用能力（utils/query_window_limits.py 跨度上限表）仍留共享层。
"""
