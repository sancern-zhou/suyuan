# execute_python 空气质量单项指数与综合指数计算规范

涉及空气质量单项指数（Ii = Ci / Si）或综合指数计算时，**首次计算前必须先用 `read_file` 阅读本文件**，然后调用 execute_python 自动注入的 `calculate_air_quality_index`（别名 `calculate_composite_index`）。禁止在代码里手写浓度修约、单项指数、权重或综合指数逻辑。

本文件路径：`backend/app/tools/utility/execute_python_air_quality_index_manual.md`。

## 固定计算流程

固定流程由 helper 内部完成，调用方只传未修约的浓度：

1. 先按 GB/T 8170-2008 四舍六入五成双（银行家舍入）修约污染物浓度；
2. 计算单项质量指数 Ii = Ci / Si（Si 取年均标准限值）；
3. 单项指数修约保留 3 位；
4. 按权重加权求和；
5. 综合指数修约保留 3 位。

调用方**不得先自行修约浓度**，也不得手工实现上述任一环节。

## 调用方式

    result = calculate_air_quality_index(
        {
            "PM2_5": "41.78",
            "PM10": "63.4",
            "SO2": "5.9",
            "NO2": "15.69",
            "CO": "0.800",
            "O3_8h": "153.8",
        },
        standard="new",                 # new = HJ 663-2026 加权；old = HJ 663-2013 等权
        data_type="statistical_data",   # 见下方修约类型
    )
    result["composite_index"]           # 固定流程修约后的综合指数，保留 3 位

尾随零有精度含义时用字符串传入（如 `"0.800"`），否则 Python float 会丢失尾随零。

## 修约类型与输入精度要求

| data_type | 适用数据 | 各污染物最少小数位 |
|---|---|---|
| `statistical_data` | 新标准月/季/年及百分位统计值 | PM2.5、PM10、SO2、NO2、O3 1 位；CO 2 位 |
| `statistical_data_old` | 旧标准统计值（standard="old" 默认） | 除 CO 1 位外均为 0 位（整数） |
| `raw_data` | 原始小时/日数据 | 除 CO 1 位外均为 0 位（整数） |
| `evaluation_data` | 达标评价数据 | 除 CO 1 位外均为 0 位（整数） |
| `final_output` | 对外最终输出 | PM2.5、CO 1 位；其余 0 位 |

`data_type` 缺省时：`standard="new"` 用 `statistical_data`，`standard="old"` 用 `statistical_data_old`。

**输入精度校验是强制的**：如果传入浓度的小数位少于上表要求，helper 会抛出 `ConcentrationPrecisionError`，错误信息会指出污染物、输入值和所需小数位。此时不得自行补零或先修约后重试，应改用未修约的原始/统计值重新调用；如果数据源本身只有低精度值，如实说明精度不足。

## 标准限值与权重

- 新标准年均限值（μg/m³，CO 为 mg/m³）：PM2.5 30、PM10 60、SO2 60、NO2 40、O3-8h 160、CO 4。
- 新标准权重：PM2.5 = 3、O3-8h = 2、NO2 = 2、PM10/SO2/CO = 1。
- 旧标准限值：PM2.5 35、PM10 70，其余同新标准；旧标准权重全部为 1。

## 返回值

helper 返回 dict，包含：`concentrations`（修约后浓度）、`single_indices`（3 位单项指数）、`weighted_indices`（加权项）、`composite_index`（3 位综合指数）、`limits`、`weights`、`missing_pollutants`、`complete`。复核时应直接引用这些字段，不要另行重算。

## 常见错误

- `ConcentrationPrecisionError`：输入精度不足，按错误提示换用未修约值，不要自行补零。
- `未知污染物`：键名不支持；使用 PM2_5/PM2.5/PM10/SO2/NO2/CO/O3/O3_8h。
- `未知标准/修约类型`：standard 只支持 new/old，data_type 使用上表枚举。
- 引用综合指数时必须注明“新标准加权”或“旧标准等权”，两者不可混用。
