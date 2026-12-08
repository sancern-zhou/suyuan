# 运维源库语义核对单（第一批）

> 用法：逐行标注 ✅确认 / ✏️纠错（写正确含义）/ ⏸待定。**样例值**来自源库实抽，是判断的主要依据。
> 未列出的列保持「未确认」状态，不影响查询；本单也可只挑与查询有关的关键列核对。
> 生成时间：2026-12-08；确认结果将写入 backend/app/services/ops_audit/configs/sup_form_profiles.yaml（列语义，confirmed: true）与登记表（名称）。

## 一、列语义确认（3 个表单类型）

### Sup_RF_HY_NMHCMaintenanceRecord＝甲烷/非甲烷总烃分析仪半年维护记录

- 业务问题：**管路清洗/维护内容与结果在哪一列**
- 承载表：Sup_RF_Common（4 行样例）

| 列 | 样例值（实抽） | 草案/推断含义 | 你的标注 |
|---|---|---|---|
| Time1 | 2026-11-20 00:00:00 ｜ 2026-12-01 00:00:00 ｜ 2026-11-27 00:00:00 | 检查时间（样例与 CheckDate 接近） | |
| Time2 | 2027-11-20 00:00:00 ｜ 2027-02-28 00:00:00 ｜ 2027-05-26 00:00:00 | 下次计划时间（样例为未来日期） | |
| Bool_1..Bool_50（50 列） | 全部样例值相同：0｜0 | 检查项布尔（具体项待业务确认） | |
| Remark | 2026-11-27已清洁采样管道 | 整体备注（样例已见清洗记录） | |
| Remark1 | 正常 | 检查项结论（样例：正常） | |
| Remark2 | 11月19日已经清洁 | 清洁/处理说明（样例：11月19日已经清洁） | |
| String1 | 博清DC100 ｜ TE-146I ｜ TE-146i | 仪器品牌/型号（样例：博清DC100、TE-146I） | |
| String2 | DD-2904-034 ｜ CM14460071 ｜ CM223227033 | 仪器编号（样例：DD-2904-034、CM14460071） | |
| String3 | 0.998 ｜ 0.993 ｜ 0.976 | 校准/读数值（数值） | |
| String4 | 20.972 ｜ 0.031 ｜ 0.049 | 校准/读数值（数值） | |
| String5 | 0.980 ｜ 0.998 ｜ 0.982 | 校准/读数值（数值） | |
| String6 | 0.072 ｜ 0.065 ｜ -0.029 | 校准/读数值（数值） | |

### Sup_RF_MaintenanceRecord＝维护记录（组分网）

- 业务问题：**维护内容与结果在哪一列**
- 承载表：Sup_RF_MaintenanceRecord（4 行样例）

| 列 | 样例值（实抽） | 草案/推断含义 | 你的标注 |
|---|---|---|---|
| Date1 | 2026-11-23 00:00:00 ｜ 2026-12-03 00:00:00 ｜ 2026-11-26 00:00:00 |  | |
| Date2 | 2026-12-22 00:00:00 ｜ 2027-01-03 00:00:00 ｜ 2026-12-03 00:00:00 |  | |
| Date3 | 2026-11-17 00:00:00 ｜ 2026-06-10 00:00:00 ｜ 2026-06-02 00:00:00 |  | |
| Bool_1..Bool_6（6 列） | 各列取值不同（如需使用请逐列核对） |  | |
| Remarks | 准确度与精密度11月26日执行 ｜ 仪器显示流量为1.000L/MIN，流量计斜率为0.9913，截距为0.0308，,第一小时测量值为0.969L/MIN ｜ 流量稳定性为后面增加内容，之前半年度工单没用 12月补做 |  | |
| string1 | 不适用 ｜ 非雪迪龙设备 |  | |
| string5 | 40 ｜ 1000 ｜ 32 |  | |
| string6 | 李诗莲 ｜ 王祎 ｜ TH |  | |
| string7 | 0.5 ｜ 0.378 ｜ 0.507 |  | |
| string8 | 0.7 ｜ 1.000 ｜ 0.7 |  | |
| string9 | 1 ｜ 1.000 ｜ 1 |  | |
| string10 | 24.45 ｜ 24.45 ｜ 22.45 |  | |
| string11 | 30 ｜ 40 ｜ 32 |  | |
| string12 | 17.52 ｜ 12.4 ｜ 18.36 |  | |
| string13 | 30.36 ｜ 40.33 ｜ 31.41 |  | |
| string14 | 17.735 ｜ 12.5 ｜ 18.021 |  | |
| string15 | 0.2119 ｜ 1.374 ｜ 0.1843/1.429 |  | |
| string16 | 30.38 ｜ 40.32 ｜ 31.37 |  | |
| string17 | 17.744 ｜ 12.48 ｜ 18.001 |  | |
| string18 | 0.2120 ｜ 1.38 ｜ 0.1841/1.430 |  | |
| string19 | 30.37 ｜ 40.34 ｜ 31.45 |  | |
| string20 | 17.735 ｜ 12.5 ｜ 18.044 |  | |
| string21 | 0.2119 ｜ 1.371 ｜ 0.1846/1.428 |  | |
| string22 | 30.39 ｜ 40.34 ｜ 31.51 |  | |
| string23 | 17.75 ｜ 12.5 ｜ 18.082 |  | |
| string24 | 0.2121 ｜ 1.376 ｜ 0.1850/1.427 |  | |
| string25 | 30.4 ｜ 40.43 ｜ 31.48 |  | |
| string26 | 17.751 ｜ 12.52 ｜ 18.064 |  | |
| string27 | 0.2121 ｜ 1.378 ｜ 0.1848/1.428 |  | |
| string28 | 30.39 ｜ 40.42 ｜ 31.47 |  | |
| string29 | 17.748 ｜ 12.45 ｜ 18.061 |  | |
| string30 | 0.2121 ｜ 1.38 ｜ 0.1847/1.428 |  | |
| string31 | 30.45 ｜ 40.32 ｜ 31.49 |  | |
| string32 | 17.785 ｜ 12.5 ｜ 18.070 |  | |
| string33 | 0.2125 ｜ 1.379 ｜ 0.1848/1.427 |  | |
| string34 | 30.39 ｜ 40.357 ｜ 31.45 |  | |
| string35 | 17.749 ｜ 12.49 ｜ 18.049 |  | |
| string36 | 1.30% ｜ 0.893% ｜ -1.46% |  | |
| string37 | 1.31% ｜ 0.749% ｜ -1.69% |  | |
| string38 | 0.10% ｜ 4.716% ｜ 0.14% |  | |
| string39 | 0.10% ｜ 2.050% ｜ 0.16% |  | |
| string69 | 0.7 ｜ - ｜ 0.703 |  | |
| string70 | 0 ｜ - ｜ 0 |  | |
| string71 | 0.5 ｜ - ｜ 0.512 |  | |
| string72 | 0 ｜ - ｜ 0 |  | |
| string73 | 0.695 ｜ - ｜ 0.703 |  | |
| string74 | -0.714 ｜ - ｜ 0 |  | |
| string75 | 0.497 ｜ - ｜ 0.512 |  | |
| string76 | -0.6 ｜ - ｜ 0 |  | |
| string77 | 0.696 ｜ - ｜ 0.702 |  | |
| string78 | -0.57 ｜ - ｜ -0.14 |  | |
| string79 | 0.503 ｜ - ｜ 0.52 |  | |
| string80 | 0.6 ｜ - ｜ 1.56 |  | |
| string81 | 0.692 ｜ - ｜ 0.691 |  | |
| string82 | -1.14 ｜ - ｜ -1.71 |  | |
| string83 | 0.506 ｜ - ｜ 0.512 |  | |
| string84 | 1.2 ｜ - ｜ 0 |  | |

### Sup_RF_DailyInspection＝设备日常巡检记录（组分网）

- 业务问题：**巡检异常与处理描述在哪一列**
- 承载表：Sup_RF_DailyInspection（4 行样例）

| 列 | 样例值（实抽） | 草案/推断含义 | 你的标注 |
|---|---|---|---|
| Bool_1..Bool_11（11 列） | 各列取值不同（如需使用请逐列核对） |  | |
| remark7 | 原零气发生器故障，由氢空机-1输出 |  | |
| string1 | 400℃ ｜ 400 ｜ 400 |  | |
| string2 | 0.44 Mpa  ｜ 0.40 ｜ 0.3634 |  | |
| string3 | 50 psi ｜ 0.40 ｜ 0.4147 |  | |

## 二、表单类型名称冲突确认（人工/档案名 vs 源库字典名，42 条）

> 规则：同一表单类型（RuleItemTag）人工字典/档案的中文名与源库字典 RULEITEMNAME 实质不同。
> 请标注采用哪个名称（或都保留：人工名进目录，字典名作别名）。

| RuleItemTag（行数） | 人工/档案名 | 源库字典名 | 采用 |
|---|---|---|---|
| RF_D_GreenHouseCheck（288行） | 温室气体巡检记录 | 碳通量监系统运行状况表（每日） | |
| RF_HY_GreenHouseCheck（6行） | 温室气体检查记录 | 碳通量监系统运行状况表（每半年） | |
| RF_W_GreenHouseCheck（84行） | 温室气体巡检记录 | 碳通量监系统运行状况表（每周） | |
| Sup_RF_Attex_Check（294行） | Attex仪器检查记录 | 温廓线巡检记录 | |
| Sup_RF_ChromatotecFlowCheck（249行） | Chromatotec分析仪流量检查记录 | VOCs（科玛特）流量月核查表 | |
| Sup_RF_ChromatotecMonthMaintain（216行） | Chromatotec分析仪月维护记录 | VOCs（科玛特）月维护记录表 | |
| Sup_RF_ChromatotecQuarterMaintain（68行） | Chromatotec分析仪季维护记录 | VOCs（科玛特）季度维护表 | |
| Sup_RF_ChromatotecWeekCheck（1087行） | Chromatotec分析仪周检查记录 | VOCs（科玛特）周巡检记录表、VOCs（鹏宇昌亚）周巡检表 | |
| Sup_RF_DailyInspection（10602行） | 设备日常巡检记录 | 甲烷/非甲烷分析仪周巡检记录表 | |
| Sup_RF_EquipmentStatus（3488行） | 设备状态记录 | 甲醛仪周巡检记录表 | |
| Sup_RF_GACWeekMaintain（2047行） | GAC周维护记录 | 气体-气溶胶水溶性离子分析仪（天虹）周巡检记录表、气体-气溶胶水溶性离子分析仪（鹏宇昌亚）周巡检记录表 | |
| Sup_RF_GACWeekMaintainByMARGA（222行） | GAC周维护记录 | 气体-气溶胶水溶性离子分析仪（MARGA）周巡检记录表 | |
| Sup_RF_HCHOMLinearError（256行） | 甲醛中间浓度线性误差测试记录 | 甲醛仪线性误差季度测定结果表 | |
| Sup_RF_HeavyMetalQuality（1228行） | 无机元素质控每周记录 | 大气重金属监测仪质控记录表 | |
| Sup_RF_HP_Accuracy（32行） | HP准确度检查记录 | 高精度分析仪准确度审核记录表 | |
| Sup_RF_HP_Comparability（34行） | HP可比性检查记录 | 高精度分析仪可比性审核记录表 | |
| Sup_RF_HP_DalyHealth（5658行） | HP仪器每日健康检查记录 | 高精度分析仪每日运行状况表 | |
| Sup_RF_HP_Precision（40行） | HP精密度检查记录 | 高精度分析仪精密度审核记录表 | |
| Sup_RF_HP_StationCheck（1675行） | HP站房检查记录 | 监测子站巡检记录表 | |
| Sup_RF_InstrumentDetectionLimit（1行） | 仪器检出限记录 | NOy分析仪精密度/正确度审核记录表 | |
| Sup_RF_LeakageRateCalibration_i（153行） | 泄漏率校准记录 | Xact625i重金属泄露率和流量校准表、大气重金属监测仪（CES）月度重金属泄露率和流量校准表 | |
| Sup_RF_Month_THLiDAR（10行） | 天弘激光雷达检查记录 | 温湿度拉曼雷达巡检记录表（月） | |
| Sup_RF_MSRoutineCheck（1224行） | 质谱仪例行检查记录 | 单颗粒飞行时间质谱（禾信)周巡检记录表 | |
| Sup_RF_NMHCAnalyzerRecord（320行） | 甲烷/非甲烷总烃分析仪年度标气核查记录 | 甲烷/非甲烷总烃检出限、重复性、准确性记录表 | |
| Sup_RF_PaperTapeRecord（13行） | 纸带记录 | 大气重金属监测仪季度空白核查记录表 | |
| Sup_RF_QualityCheck（3行） | 综合质控检查记录 | 大气重金属监测仪季度空白核查记录表 | |
| Sup_RF_QuarterlyEquipment（272行） | 季度设备检查记录 | 甲醛仪季度维护记录表 | |
| Sup_RF_SpeedMeterMaintain（4818行） | 风速仪维护记录 | 光解速率仪周巡检记录表（含暗校准） | |
| Sup_RF_thybHalfYearMaintain（149行） | thyb仪器半年维护记录 | VOCs半年维护记录表、VOCs（天虹）半年维护记录表 | |
| Sup_RF_thybMonthMaintain（299行） | thyb仪器月维护记录 | VOCs月度维护记录表、VOCs（天虹）月度维护记录表 | |
| Sup_RF_thybQuarterMaintain（240行） | thyb仪器季维护记录 | VOCs季度维护记录表、VOCs（天虹）季度维护记录表 | |
| Sup_RF_thybWeekCheck（4004行） | thyb仪器周检查记录 | VOCs周巡检记录表、VOCs（天虹、鹏宇昌亚）周巡检表 | |
| Sup_RF_thybYearMaintain（54行） | thyb仪器年维护记录 | VOCs年度维护记录表、VOCs（天虹）年度维护记录表 | |
| Sup_RF_TSIFlowCheckRecord（170行） | TSI流量检查记录 | 粒径谱仪（TSI）采样流量月核查校准记录表 | |
| Sup_RF_TSIRoutineCheck（786行） | TSI仪器例行检查记录 | 粒径谱仪（TSI)周巡检记录表 | |
| Sup_RF_TurbidiMeterRoutineCheck（25行） | 浊度仪例行检查记录 | Aurora3000_浊度计巡检维护记录表（每周） | |
| Sup_RF_TurbidiMeterSamplingCheck（4行） | 浊度仪采样检查记录 | Aurora3000_浊度计采样流量核查（每月） | |
| Sup_RF_URGWeekMaintain（480行） | URG周维护记录 | 气体-气溶胶水溶性离子分析仪（URG）周巡检记录表 | |
| Sup_RF_Week_FKXLiDAR（46行） | FKX激光雷达周检查记录 | 风廓线雷达每周运行状况检查记录表 | |
| Sup_RF_Week_HONOCheck（1122行） | HONO分析仪运行状况检查/校准记录 | 在线HONO监测仪周巡检表 | |
| Sup_RF_WholeDiaphargmCalibration（1行） | 整膜校准记录 | 大气重金属监测仪标准膜片核查记录表 | |
| Sup_RF_ZeroSpanCalibration（3490行） | 零点/跨度校准记录 | 甲醛仪零跨检查表 | |

## 三、白名单表中文名确认（起草待确认 38 条）

> 中文名按表名/列结构/数据集说明起草，未经业务确认。请标注 ✅ / ✏️（写正确名称）。

| 表名 | 当前中文名 | 起草依据 | 你的标注 |
|---|---|---|---|
| drt_beta | β射线法PM2.5监测仪比对记录（DRT） | 数据集说明 | |
| drt_gasanalyzer | 二氧化硫/一氧化碳/臭氧分析仪比对记录（DRT） | 数据集说明 | |
| drt_gasanalyzer_fiveparameters | 气象五参数仪比对记录（DRT） | 数据集说明 | |
| drt_gasanalyzer_nox | 氮氧化物分析仪比对记录（DRT） | 数据集说明 | |
| drt_teom | 微量振荡天平法颗粒物监测仪比对记录（DRT） | 数据集说明 | |
| pw_unitplan | 运维单位巡检计划 | 数据集说明 | |
| rf_bcmonitorinspection | BC（黑碳）监测仪巡查记录表（周/月/半年/年检共用，按 FormType 区分周期） | 源库字典派生 | |
| rf_pm1monitorinspection | PM1 监测仪巡查记录表（周/月/季/半年检共用，按 FormType 区分周期） | 源库字典派生 | |
| rf_ruleitemtask | 主网表单周期计划表（站点×表单类型） | 数据集说明 | |
| sec_blackoutreport | 停运报告主表（2019 年后停更） | 源库字典派生 | |
| sec_checkscore_sx | 现场质控检查评分表（SX 旧版，仅数行历史数据） | 数据集说明 | |
| sec_checkscore_sxnew | 现场质控检查评分表（SX 新版，仅十余行历史数据） | 数据集说明 | |
| sec_configdata | 现场检查项评分与整改记录（主网，ConfigId 区分检查项） | 数据集说明 | |
| sec_flightcheck | 飞行检查记录 | 数据集说明 | |
| sec_scoresheet | 现场检查评分表（主网） | 数据集说明 | |
| sup_contractsetting | 合同站点设置 | 源库字典派生 | |
| sup_device | 组分站设备台账 | 源库字典派生 | |
| sup_devicelog | 组分网设备日志 | 数据集说明 | |
| sup_devicemodel | 组分网设备型号字典 | 数据集说明 | |
| sup_effectrate | 数据获取率/有效率平台原值（站点×月） | 数据集说明 | |
| sup_monthreport | 组分网月度报告提交记录 | 数据集说明 | |
| sup_nmhc_curveverificationpoint | 甲烷/非甲烷总烃质控曲线核查点数据 | 数据集说明 | |
| sup_nmhc_systemblank | 甲烷/非甲烷总烃系统空白与检出限记录 | 数据集说明 | |
| sup_powerfailurereport | 组分网停运/停电报告主表 | 数据集说明 | |
| sup_powerfailurereportdetail | 组分网停运/停电报告明细（设备×时点） | 数据集说明 | |
| sup_pw_task | 组分网巡检计划 | 数据集说明 | |
| sup_pw_taskitem | 组分网巡检任务项 | 源库字典派生 | |
| sup_quarterlyreportupload | 组分网季度报告上传记录 | 数据集说明 | |
| sup_referencematerial | 组分网标准物质台账 | 数据集说明 | |
| sup_rf_nmhc_qualitycontroldatadetail | 甲烷/非甲烷总烃质控数据明细 | 数据集说明 | |
| sup_rf_ruleitemtask | 组分网表单周期计划表（设备×表单类型） | 数据集说明 | |
| sup_rf_vocqualitycontroldatadetail | VOCs 质控数据明细（物种响应与曲线） | 数据集说明 | |
| sup_scoresheet | 现场检查评分表（组分网） | 数据集说明 | |
| sup_sec_configdata | 现场检查项评分与整改记录（组分网，ConfigId 区分检查项） | 数据集说明 | |
| sup_vocs_curveverificationpoint | VOCs 曲线核查点数据 | 数据集说明 | |
| sup_vocs_internalstandard | VOCs 内标响应记录 | 数据集说明 | |
| sup_vocs_systemblank | VOCs 系统空白与检出限记录 | 数据集说明 | |
| sys_departmentstation | 部门-站点关联 | 源库字典派生 | |
