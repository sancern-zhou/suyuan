"""Display names for RF forms used by operations audit reports."""

from __future__ import annotations


RF_FORM_NAMES: dict[str, str] = {
    "SUP_RF_COMMON": "组分网巡检表单（通用数据体，组分站）",
    "RF_W_GASEOUSCHECK_CO": "一氧化碳（CO）分析仪运行状况检查记录表（每周）",
    "RF_W_GASEOUSCHECK_NOX": "氮氧化物（NOx）分析仪运行状况检查记录表（每周）",
    "RF_W_GASEOUSCHECK_O3": "臭氧（O3）分析仪运行状况检查记录表（每周）",
    "RF_W_GASEOUSCHECK_SO2": "二氧化硫（SO2）分析仪运行状况检查记录表（每周）",
    "RF_W_GrainCalibrationCheck_PM10": "PM10颗粒物校准检查记录表（每周）",
    "RF_W_GrainCalibrationCheck_PM25": "PM2.5颗粒物校准检查记录表（每周）",
    "RF_W_GrainCalibrationCheckAttach": "颗粒物校准检查附件表（每周）",
    "RF_W_INSPECTION": "巡检记录表（每周）",
    "RF_W_INSPECTIONSUMMARY": "巡检汇总表（每周）",
    "RF_W_LONGOPTICALPATH": "长光程分析仪运行状况检查记录表（每周）",
    "RF_W_OTHERDEVICECHECK": "其他设备运行状况检查记录表（每周）",
    "RF_W_PMCHECK": "颗粒物PM10/PM2.5自动监测分析仪运行状况检查记录表（每周）",
    "RF_W_STANDARD_ALL": "标准物质检查记录表（每周）",
    "RF_TW_CleanCuttingHead": "颗粒物切割头清洗记录表（两周）",
    "RF_TW_PmFlowCalibrate": "颗粒物流量校准记录表（两周）",
    "RF_TW_PmFlowCheck": "颗粒物流量检查记录表（两周）",
    "RF_M_GASEOUSCALICHECK": "气态分析仪校准检查记录表（月度）",
    "RF_M_GASEOUSCALIDEVICECHECK": "气态校准设备检查记录表（月度）",
    "RF_M_GASEOUSFLOWCHECK": "气态分析仪流量检查记录表（月度）",
    "RF_M_MANUALCOMPARISON": "手工比对记录表（月度）",
    "RF_M_MANUALCOMPARISONDETAIL": "手工比对明细记录表（月度）",
    "RF_M_MEMBRANEWEIGHING": "滤膜称重记录表（月度）",
    "RF_M_PMDEVICEMAINTAIN": "颗粒物仪器维护记录表（月度）",
    "RF_M_STATIONDEVICEMAINTAIN": "站点设备维护记录表（月度）",
    "RF_M_StationMaintainCheck": "站房维护检查记录表（月度）",
    "RF_Q_GASEOUSMULTIPOINT_CO": "一氧化碳（CO）分析仪多点校准记录表（季度）",
    "RF_Q_GASEOUSMULTIPOINT_NO2": "二氧化氮（NO2）分析仪多点校准记录表（季度）",
    "RF_Q_GASEOUSMULTIPOINT_O3": "臭氧（O3）分析仪多点校准记录表（季度）",
    "RF_Q_GASEOUSMULTIPOINT_SO2": "二氧化硫（SO2）分析仪多点校准记录表（季度）",
    "RF_Q_GASEOUSPRECISION_CO": "一氧化碳（CO）分析仪精密度检查记录表（季度）",
    "RF_Q_GASEOUSPRECISION_NO2": "二氧化氮（NO2）分析仪精密度检查记录表（季度）",
    "RF_Q_GASEOUSPRECISION_O3": "臭氧（O3）分析仪精密度检查记录表（季度）",
    "RF_Q_GASEOUSPRECISION_SO2": "二氧化硫（SO2）分析仪精密度检查记录表（季度）",
    "RF_Q_GaseousFlowCheck": "气态分析仪流量检查记录表（季度）",
    "RF_Q_LONGOPTICALPATH_NO2": "二氧化氮（NO2）长光程分析仪检查记录表（季度）",
    "RF_Q_LONGOPTICALPATH_O3": "臭氧（O3）长光程分析仪检查记录表（季度）",
    "RF_Q_LONGOPTICALPATH_SO2": "二氧化硫（SO2）长光程分析仪检查记录表（季度）",
    "RF_Q_PM10RUNSTATUSCHECK": "PM10分析仪运行状态检查记录表（季度）",
    "RF_Q_PM25RUNSTATUSCHECK": "PM2.5分析仪运行状态检查记录表（季度）",
    "RF_Q_PMPRESSURE": "颗粒物压力检查记录表（季度）",
    "RF_Q_STATIONDEVICECLEAN": "站点设备清洁记录表（季度）",
    "RF_Q_StationMaintainCheck": "站房维护检查记录表（季度）",
    "RF_Y_DEVICECHANGE": "设备更换记录表（年度）",
    "RF_Y_DEVICEREPAIR": "设备维修记录表（年度）",
    "RF_Y_PreventiveMaintenance": "预防性维护记录表（年度）",
    "RF_HY_EnvironmentHumidity": "环境湿度校准记录表（半年）",
    "RF_HY_GASEOUSCALIDEVICECHECK": "气态校准设备检查记录表",
    "RF_HY_O3VALUEPASS": "臭氧（O3）校准仪（工作标准）量值传递记录表（每季度）",
    "RF_BCMONITORINSPECTION_HALFYEAR": "BC监测仪半年巡查记录表",
    "RF_BCMONITORINSPECTION_MONTH": "BC监测仪月巡查记录表",
    "RF_BCMONITORINSPECTION_WEEK": "BC监测仪周巡查记录表",
    "RF_BCMONITORINSPECTION_YEAR": "BC监测仪年巡查记录表",
    "RF_D_GREENHOUSECHECK": "碳通量监系统运行状况表（每日）",
    "RF_HY_HUMIDITY": "颗粒物温度、压力校准记录表",
    "RF_HY_NOXCONVERSIONRATE": "氮氧化物分析仪钼炉转化率记录表",
    "RF_HY_RESULTS": "现场检查成效审核-气态",
    "RF_HY_RESULTS_BETA": "现场检查成效审核-β射线法",
    "RF_HY_RESULTS_FIVEPARAMETERS": "气象五参数",
    "RF_HY_RESULTS_TEOM": "现场检查成效审核-振荡天平",
    "RF_HY_STATIONDEVICEMAINTAIN": "站点设备半年维护记录",
    "RF_HY_STATIONMAINTAINCHECK": "运行维护记录表（半年）",
    "RF_HY_VISIBILITYCALI": "能见度分析仪校准记录表",
    "RF_PM1MONITORINSPECTION_HALFYEAR": "PM1监测仪半年巡查记录表",
    "RF_PM1MONITORINSPECTION_MONTH": "PM1监测仪月巡查记录表",
    "RF_PM1MONITORINSPECTION_QUARTER": "PM1监测仪季度巡查记录表",
    "RF_PM1MONITORINSPECTION_WEEK": "PM1监测仪周巡查记录表",
    "RF_Q_GASEOUSMULTIPOINT": "气体分析仪多点校准记录表",
    "RF_Q_GASEOUSPRECISION": "气体仪器精密度审核记录表",
    "RF_Q_LONGOPTICALPATH": "长光程(SO2,NO2,O3)分析仪单点校准检查记录表",
    "RF_Q_PMRUNSTATUSCHECK": "颗粒物自动监测分析仪运行状况检查记录",
    "RF_SEC_INSPECTION": "现场巡检检查单",
    "RF_SEC_INSTRUMENTRECORD": "振荡天平法仪器记录表",
    "RF_SEC_MONITORINGCHECK": "气态污染物监测仪器检查表表",
    "RF_WEEK_MANUALCOMPARE": "手工比对",
    "RF_WEEK_ONLINECOMPARE": "联机比对",
    "RF_W_GASEOUSCHECK": "分析仪运行状况检查记录表",
    "RF_W_GRAINCALIBRATIONCHECK": "陕西省省控空气自动站颗粒监测仪校准检查表PM10",
    "RF_Y_STANDARDSUBSTANCE": "标准物质记录表",

}

# 组分站 sup_rf_common 表单类型（ruleitemtag）中文显示名（审核二期补全）。
# 命名依据：案例归档截图、表单业务含义与本地库数据结构；带 * 的为缩写含义待业务确认。
SUP_FORM_NAMES: dict[str, str] = {
    "Sup_RF_VocsSinglePoint": "VOCs 单点核查每周记录",
    "Sup_RF_Week_NMHCQC": "甲烷/非甲烷总烃质控结果每周记录",
    "Sup_RF_HP_DalyHealth": "HP 仪器每日健康检查记录",
    "Sup_RF_WeekSecurityCheck": "站房安全周检查记录",
    "Sup_RF_PRInspectionRecord": "光解速率巡检维护记录表（每周）",
    "Sup_RF_WaterSolubleIonsQuality": "气体-气溶胶水溶性离子质控每周记录",
    "Sup_RF_PANsWeekCheck": "PANs 周检查记录",
    "Sup_RF_OCECJGWeekCheck": "OCEC 分析仪周巡检记录（升温程序）",
    "Sup_RF_VocsSceneCheck": "VOCs 现场检查记录",
    "Sup_RF_PDLIYearCheck": "非常规仪器（激光雷达/BC/PM1 等）年度维护检定记录",
    "Sup_RF_VocsFlowCheck": "VOCs 流量检查记录",
    "Sup_RF_HP_StationCheck": "HP 站房检查记录",
    "Sup_RF_HeavyMetalQuality": "无机元素（重金属）质控每周记录",
    "Sup_RF_MSRoutineCheck": "质谱仪（MS）例行检查记录",
    "Sup_RF_PANsWorkCurveCalibration": "PANs 工作曲线校准记录",
    "Sup_RF_Week_HONOCheck": "HONO 分析仪运行状况检查/校准记录（每周）",
    "Sup_RF_TSIRoutineCheck": "TSI 仪器例行检查记录",
    "Sup_RF_Week_HONOQC": "HONO 质控每周记录",
    "Sup_RF_Week_YT_SingleQC": "甲烷非甲烷总烃在线分析仪空白-单点质控记录表（优泰）",
    "Sup_RF_Week_YT_Check": "甲烷非甲烷总烃在线分析仪周巡检记录表（优泰）",
    "Sup_RF_RULEITEMVOCs": "VOCs 规则项记录",
    "RF_D_GreenHouseCheck": "温室气体巡检记录（每日）",
    "Sup_RF_HY_NMHCMaintenanceRecord": "甲烷/非甲烷总烃分析仪半年维护记录",
    "Sup_RF_VoCsEXPECCheck": "VOCs（聚光 EXPEC）周检查记录",
    "Sup_RF_NMHCAnalyzerRecord": "甲烷/非甲烷总烃分析仪年度标气核查记录",
    "Sup_RF_PANsFlowCheck": "PANs 校准仪流量季度检查记录",
    "Sup_RF_Attex_Check": "Attex 仪器检查记录",
    "Sup_RF_OCECJGMultipointCheck": "OCEC 分析仪多点检查记录",
    "Sup_RF_HCHORepeatTest": "甲醛重复性测试记录",
    "Sup_RF_HCHOCollectPercent": "甲醛采集效率测试记录",
    "Sup_RF_HCHODetectionLimit": "甲醛检出限测试记录",
    "Sup_RF_HCHOMLinearError": "甲醛中间浓度线性误差测试记录",
    "Sup_RF_Month_HONOCheck": "HONO 检查记录（每月）",
    "Sup_RF_Week_TrafficFlowCheck": "交通流量监测因子周检查记录",
    "Sup_RF_TSIFlowCheckRecord": "TSI 流量检查记录",
    "Sup_RF_Month_HONOTest": "HONO 测试记录（每月）",
    "Sup_RF_PTR_MSQuality": "PTR-MS 质控每周记录",
    "Sup_RF_OCECJGSingleCheck": "OCEC 分析仪单点检查记录",
    "Sup_RF_Month_YT_FlowCalibration": "甲烷非甲烷总烃在线分析仪采样流量校准记录表（优泰）",
    "Sup_RF_VoCsChromatotecCheck": "VOCs（Chromatotec）周检查记录",
    "Sup_RF_Month_YT_LeakChecking": "甲烷非甲烷总烃在线分析仪验漏记录表（优泰）",
    "Sup_RF_VOCsAMASamplingFlowRecord": "VOCs（AMA）采样流量记录",
    "Sup_RF_OcecEnvironmentCheck": "OCEC 环境检查记录",
    "Sup_RF_OcecFlowVerificationCheck": "OCEC 流量核查记录",
    "Sup_RF_MSQualityCalibration": "质谱仪（MS）质控校准记录",
    "Sup_RF_MSParticleSizeCalibration": "质谱仪（MS）粒径校准记录",
    "Sup_RF_PANsRepeatabilityCheck": "PANs 重复性检查记录",
    "Sup_RF_VOCsEXPECSamplingFlowRecord": "VOCs（聚光 EXPEC）采样流量记录",
    "Sup_RF_Week_THLiDAR": "天弘（TH）激光雷达周检查记录",
    "Sup_RF_OcecHeliumMethaneCheck": "OCEC 氦甲烷检查记录",
    "Sup_RF_PANsStabilityCheck": "PANs 稳定性检查记录",
    "Sup_RF_Week_BJCCheck": "BC（黑碳）仪周检查记录",
    "RF_W_GreenHouseCheck": "温室气体巡检记录（每周）",
    "Sup_RF_VoCsTianHongCheck": "VOCs（天弘）周检查记录",
    "Sup_RF_Quarter_YT_NMHCRecord": "甲烷非甲烷总烃在线分析仪记录表（优泰）",
    "Sup_RF_OcecOrganicCarbonCheck": "OCEC 有机碳检查记录",
    "Sup_RF_TurbidiMeterRoutineCheck": "浊度仪例行检查记录",
    "Sup_RF_TurbidiMeterCalibration": "浊度仪校准记录",
    "Sup_RF_OCECSamplingFlowCheck": "OCEC 采样流量检查记录",
    "Sup_RF_HP_Precision": "HP 精密度检查记录",
    "Sup_RF_HONOConsumablesReplace": "HONO 耗材更换记录",
    "Sup_RF_Week_FKXLiDAR": "FKX 激光雷达周检查记录*",
    "Sup_RF_HP_Comparability": "HP 可比性检查记录",
    "Sup_RF_MSFlowCheck": "质谱仪（MS）流量检查记录",
    "Sup_RF_HP_Accuracy": "HP 准确度检查记录",
    "Sup_RF_VOCsChromatotecSamplingFlowRecord": "VOCs（Chromatotec）采样流量记录",
    "Sup_RF_thybWeekCheck": "thyb 仪器周检查记录*",
    "Sup_RF_PaperTapeRecord": "纸带记录",
    "Sup_RF_VOCsWHTHSamplingFlowRecord": "武汉天虹-VOCs流量核查记录表（每月）",
    "Sup_RF_HalfYear_HONOCheck": "HONO 检查记录（半年）",
    "Sup_RF_OCECWeekCheck": "OCEC 周检查记录",
    "Sup_RF_DiaphragmCheck": "膜片（隔膜）检查记录",
    "Sup_RF_HP_Calibration": "HP 校准记录",
    "Sup_RF_VOCsWHTHMulityPointCurveRecord": "武汉天虹VOCs多点曲线校准记录表（每月）",
    "Sup_RF_VoCsWHTHDetectionLimitRecord": "武汉天虹-VOCs方法检出限记录表（每月）",
    "Sup_RF_Year_YT_AccuracyRecord": "甲烷非甲烷总烃在线分析仪精密度、准确度记录表（优泰）",
    "Sup_RF_VoCsChromatotecDetectionLimitRecord": "VOCs（Chromatotec）检出限记录",
    "Sup_RF_VOCsSinglePointCheckQC": "VOCs 单点核查质控记录",
    "Sup_RF_VOCsEXPECMulityPointCurveRecord": "VOCs（聚光 EXPEC）多点曲线记录",
    "Sup_RF_VoCsEXPECDetectionLimitRecord": "VOCs（聚光 EXPEC）检出限记录",
    "Sup_RF_Year_HONOCheck": "HONO 检查记录（年度）",
    "Sup_RF_VocsStandardCurveCalibrate": "VOCs 标准曲线校准记录",
    "Sup_RF_TurbidiMeterSamplingCheck": "浊度仪采样检查记录",
    "Sup_RF_Quarter_HONOCheck": "HONO 检查记录（季度）",
    "Sup_RF_Month_THLiDAR": "天弘（TH）激光雷达检查记录（每月）",
    "Sup_RF_QualityCheck": "综合质控检查记录",
    "Sup_RF_VoCsDetectionLimitRecord": "VOCs 检出限记录",
    "Sup_RF_VOCsMulityPointCurveRecord": "VOCs 多点曲线记录",
    "Sup_RF_MTHNMHCAnalyzer": "NMHC分析仪巡检表",
    "Sup_RF_O3LidarRepair": "O3 激光雷达维修记录",
    "RF_HY_GreenHouseCheck": "温室气体检查记录（半年）",
    "Sup_RF_OCECSunsetFlowCalibration": "OCEC（Sunset）流量校准记录",
    "Sup_RF_WholeDiaphargmCalibration": "整膜校准记录",
    "Sup_RF_AmbientTemperature": "仪器环境温度和压力校准记录",
    "Sup_RF_BCYearMaintain": "BC（黑碳）年度维护记录",
    "Sup_RF_CO2DeviceMaintain": "CO2 分析仪设备维护记录",
    "Sup_RF_CO2HalfYearDeviceMaintain": "CO2 分析仪半年维护记录",
    "Sup_RF_CO2Inspection": "CO2 分析仪检查记录",
    "Sup_RF_CO2MulityPointCheck_Q": "CO2 分析仪多点核查记录（季度）*",
    "Sup_RF_CO2YearDeviceMaintain": "CO2 分析仪年度维护记录",
    "Sup_RF_Calibration": "校准记录（NOy 族）*",
    "Sup_RF_ChannelFlowCalibration": "通道流量校准记录",
    "Sup_RF_ChromatotecFlowCheck": "Chromatotec 分析仪流量检查记录",
    "Sup_RF_ChromatotecMonthMaintain": "Chromatotec 分析仪月维护记录",
    "Sup_RF_ChromatotecQuarterMaintain": "Chromatotec 分析仪季维护记录",
    "Sup_RF_ChromatotecWeekCheck": "Chromatotec 分析仪周检查记录",
    "Sup_RF_Co2Analyzerinspection_HalfYear": "CO2 分析仪半年巡检记录*",
    "Sup_RF_ConversionRate": "转化率检查记录（NOy 族）*",
    "Sup_RF_DailyInspection": "设备日常巡检记录（组分网）",
    "Sup_RF_DeviceFlowCheck": "仪器采样流量核查校准记录",
    "Sup_RF_DeviceFlowCheck_PTRMS": "PTR-MS 采样流量核查校准记录*",
    "Sup_RF_EquipmentMaintenance": "设备维护记录（组分网）",
    "Sup_RF_EquipmentStatus": "设备状态记录（组分网）",
    "Sup_RF_GACMonthMaintain": "GAC 月维护记录",
    "Sup_RF_GACQuarterMaintain": "GAC 季维护记录",
    "Sup_RF_GACWeekMaintain": "GAC 周维护记录",
    "Sup_RF_GACWeekMaintainByMARGA": "GAC（MARGA）周维护记录",
    "Sup_RF_GACYearMaintain": "GAC 年维护记录",
    "Sup_RF_HeavyMetalInspection": "重金属分析仪巡检记录",
    "Sup_RF_LeakageRateCalibration_i": "泄漏率校准记录",
    "Sup_RF_MaintenanceRecord": "维护记录（组分网）",
    "Sup_RF_MonitorInspection_Month": "监测仪月巡检记录（BC 族）*",
    "Sup_RF_MonitorInspection_Quarter": "监测仪季巡检记录（BC 族）*",
    "Sup_RF_MonitorInspection_Week": "监测仪周巡检记录（BC 族）*",
    "Sup_RF_MonthDeviceMaintain": "设备月维护记录（NOy 族）*",
    "Sup_RF_MonthNepheloMeterCheck": "浊度仪月检查记录",
    "Sup_RF_MultiCalibration": "多点（多量程）校准记录",
    "Sup_RF_N2OAnalyzerinspection_HalfYear": "N2O 分析仪半年巡检记录*",
    "Sup_RF_N2OAnalyzerinspection_Week": "N2O 分析仪周巡检记录*",
    "Sup_RF_NH3AnalyzerInspection_HalfYear": "NH3 分析仪半年巡检记录*",
    "Sup_RF_NH3Calibration": "NH3 分析仪校准记录",
    "Sup_RF_NH3CalibrationCX": "NH3 分析仪校准记录（CX 型）*",
    "Sup_RF_NH3ConversionRate": "NH3 分析仪转化率检查记录",
    "Sup_RF_NH3DeviceMultipoint": "NH3 设备多点校准记录",
    "Sup_RF_NH3GASEOUSCALIDEVICECHECK": "NH3 气体校准设备检查记录",
    "Sup_RF_NH3InstrumentDetectionLimit": "NH3 仪器检出限记录",
    "Sup_RF_NH3InstrumentPrecision": "NH3 仪器精密度记录",
    "Sup_RF_NH3MonthDeviceMaintain": "NH3 设备月维护记录",
    "Sup_RF_NH3ResponseTimeInspection": "NH3 响应时间检查记录",
    "Sup_RF_NepheloMeterCalibration": "浊度仪校准记录",
    "Sup_RF_O3LaserRadarCalibration": "O3 激光雷达校准记录",
    "Sup_RF_O3LaserRadarCheck": "O3 激光雷达检查记录",
    "Sup_RF_O3LaserRadarMaintenance": "O3 激光雷达维护记录",
    "Sup_RF_OCECHalfYearCheck": "OCEC 半年检查记录",
    "Sup_RF_OCECMonthCheck": "OCEC 月检查记录",
    "Sup_RF_OCECMultipointCheck": "OCEC 多点核查记录",
    "Sup_RF_OCECQuarterhCheck": "OCEC 季度检查记录",
    "Sup_RF_OCECSingleCheck": "OCEC 单点核查记录",
    "Sup_RF_OCECYearCheck": "OCEC 年检查记录",
    "Sup_RF_PM1MonitorInspection_HalfYear": "PM1 监测仪半年巡检记录",
    "Sup_RF_PM1MonitorInspection_Month": "PM1 监测仪月巡检记录",
    "Sup_RF_PM1MonitorInspection_Week": "PM1 监测仪周巡检记录",
    "Sup_RF_PTRMSWeekCheck": "PTR-MS 周检查记录",
    "Sup_RF_QuarterlyEquipment": "季度设备检查记录（组分网）",
    "Sup_RF_RepaireRecord": "维修记录（组分网）",
    "Sup_RF_SpeedMeterMaintain": "风速仪维护记录",
    "Sup_RF_Turbidimeter_HalfYear": "浊度仪半年记录",
    "Sup_RF_Turbidimeter_Month": "浊度仪月记录",
    "Sup_RF_Turbidimeter_Quarter": "浊度仪季度记录",
    "Sup_RF_Turbidimeter_Week": "浊度仪周记录",
    "Sup_RF_URGMonthMaintain": "URG 月维护记录",
    "Sup_RF_URGQuarterMaintain": "URG 季维护记录",
    "Sup_RF_URGWeekMaintain": "URG 周维护记录",
    "Sup_RF_URGYearMaintain": "URG 年维护记录",
    "Sup_RF_VisibilityMeter_HalfYear": "能见度仪半年记录",
    "Sup_RF_VisibilityMeter_Week": "能见度仪周记录",
    "Sup_RF_Week_RadiationRecord": "辐射周检查记录",
    "Sup_RF_Year_RadiationCalibration": "辐射年校准记录",
    "Sup_RF_ZeroSpanCalibration": "零点/跨度校准记录",
    "Sup_RF_thybHalfYearMaintain": "thyb 仪器半年维护记录",
    "Sup_RF_thybMonthMaintain": "thyb 仪器月维护记录",
    "Sup_RF_thybQuarterMaintain": "thyb 仪器季维护记录",
    "Sup_RF_thybYearMaintain": "thyb 仪器年维护记录",
    # NOy 族与按周期分表的族：物理表名带 _NOy 后缀或是不带周期后缀的族名，
    # 键必须与源库 RULEITEMTAG 完全一致（大小写无关索引会兜住表名形态）。
    "Sup_RF_DeviceMultipoint": "设备多点校准记录（NOy 族）",
    "Sup_RF_InstrumentDetectionLimit": "仪器检出限记录（NOy 族）",
    "Sup_RF_AnalyzerInspection_NOy": "分析仪巡检记录（NOy 族）",
    "Sup_RF_ConversionRate_NOy": "转化率检查记录（NOy 族）",
    "Sup_RF_MonthDeviceMaintain_NOy": "设备月维护记录（NOy 族）",
    "Sup_RF_StandardMaterial_NOy": "标准物质检查记录（NOy 族）",
    "Sup_RF_TraceabilityDLivery_NOy": "量值溯源传递记录（NOy 族）",
    # 族表按 RuleItemTag 的周期后缀登记（如 _Week/_Month），物理表名不带后缀，
    # 这里补族级兜底名，避免落到"RF表单（中文名称待配置）"。
    "Sup_RF_MonitorInspection": "监测仪巡检记录（BC 族）",
    "Sup_RF_PM1MonitorInspection": "PM1 监测仪巡检记录",
    "Sup_RF_Turbidimeter": "浊度仪记录",
    "Sup_RF_VisibilityMeter": "能见度仪记录",
    "Sup_RF_CO2Analyzerinspection": "CO2 分析仪巡检记录",
    "Sup_RF_N2OAnalyzerinspection": "N2O 分析仪巡检记录",
    "Sup_RF_NH3AnalyzerInspection": "NH3 分析仪巡检记录",
    "Sup_RF_WaterSolubleIonsBlankCheck": "水溶性离子空白核查记录",
    "Sup_RF_WaterSolubleIonsCalibration": "水溶性离子校准曲线记录",
    "Sup_RF_WaterSolubleIonsSingleCheck": "水溶性离子单点核查记录",
}

_SUP_FORM_NAMES_UPPER: dict[str, str] = {}


def sup_form_display_name(tag: str | None) -> str | None:
    if not tag:
        return None
    tag = str(tag).strip()
    if not tag:
        return None
    return SUP_FORM_NAMES.get(tag, f"组分站表单（{tag}，中文名称待配置）")


def _sup_form_names_by_upper() -> dict[str, str]:
    """SUP_FORM_NAMES keyed by upper-case name.

    Component-station forms are registered under their RULEITEMTAG (CamelCase,
    e.g. ``Sup_RF_NH3ResponseTimeInspection``) while issue evidence carries the
    physical table (``SUP_RF_NH3RESPONSETIMEINSPECTION``). Upper-casing bridges
    the two spellings without a second hand-maintained dictionary.
    """

    index = _SUP_FORM_NAMES_UPPER
    if not index:
        index = {str(key).upper(): value for key, value in SUP_FORM_NAMES.items()}
        _SUP_FORM_NAMES_UPPER.update(index)
    return _SUP_FORM_NAMES_UPPER


def rf_form_display_name(rf_table: str | None) -> str | None:
    if not rf_table:
        return None
    table = str(rf_table).strip()
    if not table:
        return None
    name = RF_FORM_NAMES.get(table)
    if name:
        return name
    # 组分站表单的物理表名（SUP_RF_*）与登记名（RULEITEMTAG）仅大小写不同，
    # 精确匹配落空时回落到大小写无关索引，避免报告出现"RF表单（中文名称待配置）"。
    upper = table.upper()
    index = _sup_form_names_by_upper()
    if upper in index:
        return index[upper]
    # NOy 族分表的物理表名带 _NOy 后缀，RULEITEMTAG 不带
    # （Sup_RF_DeviceMultipoint_NOy 行的 tag 是 Sup_RF_DeviceMultipoint）。
    if upper.endswith("_NOY"):
        stripped = index.get(upper[: -len("_NOY")])
        if stripped:
            return stripped
    return "RF表单（中文名称待配置）"
