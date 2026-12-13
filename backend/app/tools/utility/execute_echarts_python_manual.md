# execute_echarts_python 工具指导手册

工具 Schema 要求 Agent 在使用 `execute_echarts_python` 前通过 `read_file` 阅读本手册。该要求由 Agent 按任务场景执行，工具运行时代码不检测阅读状态，也不会因此阻断执行；后续调用可根据任务只重读相关章节。

## 使用边界

- 所有模式先匹配专用业务图型：属于 `create_business_chart` 已支持的六种图型时，必须使用 `create_business_chart`，禁止用 Python/ECharts 重绘替代；此规则优先于模式默认工具。数据准备可使用 Python。
- 其他通用或自定义图表，问数模式以 `execute_echarts_python` 为主要绘图工具；Python 负责计算、整理和自定义静态图。
- 专家和报告模式以 `execute_python` 为主要绘图工具，ECharts 辅助交互探索；前端交互式 ECharts 图表使用 `execute_echarts_python`。
- 交互图登记 `chart-spec` 资源，Web 与 App 在最终回复中使用同一组件渲染。最终回复使用 `[[chart:...]]` 标记控制位置：原样复制工具发布结果中的 `[[chart:<已发布文件路径>]]` 标记。每个标记独占一行，与上下文空行分隔；按分析逻辑组织“说明—图表—结论”，支持多图穿插。禁止编造 ID、输出配置 JSON/HTML 或要求用户去右侧面板寻找图表。
- 正文或正式报告 Word/QMD 所需通用静态图使用 `execute_python`，已支持的专用业务图型必须使用 `create_business_chart`；需要把问数结果写入报告时复用原始数据绘制静态图或复用业务工具图片。
- 数据清洗、中间计算、文件生成和 matplotlib/seaborn/plotly 绘图使用 `execute_python`。

## 参数体积约束（重要）

工具参数是流式生成的，参数越长、被上游网关中途截断的概率越高；截断后整次调用作废，只能减少参数重来。

- `code` 参数控制在约 1500 字符（脚本 ≤150 行）以内，不要内联大段数据或配置。
- 数据一律通过 `load_data(file_path)` 从文件读取，禁止把记录数组直接写进代码。
- 需要复用大段样式/配置时，先写入文件再用 `load_data` 读取，而不是每次调用都重新内联。
- 参数过长被截断时，工具会返回 `tool_arguments_truncated` 错误：不要原样重发，必须压缩参数后重试。

## 标准数据访问流程

Data is passed between tools using canonical absolute file paths.

1. Use the `file_path` returned by a query or analysis tool.
2. Use the query result's inline records and field schema to understand fields; use `load_data(file_path)` only when full-data processing is necessary.
3. In `execute_echarts_python.code`, call the injected `load_data(file_path)` helper directly.

```python
import json

file_path = "backend/backend_data_registry/sessions/agent_session_x/data/air_quality--example.json"
records = load_data(file_path)

x_data = [record.get("time") for record in records]
y_data = [record.get("PM2_5") for record in records]

option = {
    "xAxis": {"type": "category", "data": x_data},
    "yAxis": {"type": "value"},
    "series": [{"type": "line", "data": y_data}],
}
print(json.dumps(option, ensure_ascii=False))
```

Do not guess or rewrite a path. Reuse the exact path returned by the producing tool.

## 执行环境与跨调用复用

每次 `execute_python` 和 `execute_echarts_python` 调用都是独立执行环境，不保留上次脚本变量。跨调用复用中间结果时：

1. In the first Python call, use `saved_file_path = save_data(result)`.
2. In a later call, use `load_data(saved_file_path)`.

不要依赖前一次调用中的局部变量。

## ECharts stdout 协议

- stdout 每行只能输出一个完整、纯 JSON 的 ECharts option。
- option 顶层必须包含 `series` 数组，不能把 `series` 嵌套在自定义 `data` 字段中。
- 使用 `print(json.dumps(option, ensure_ascii=False))` 输出。
- 多图时逐行输出多个 option，并可用 `expected_charts` 校验数量。
- 不要添加 `CHART_1:` 前缀、Markdown 代码块或自然语言说明。
- option 必须可由 JSON 序列化；JavaScript 回调、Python 函数和 lambda 不能放入 option。
- 序列数据中的 Python `None` 会输出为 JSON `null`，可用于折线缺口。

## 布局约束

- 图例（`legend`）统一水平排列，由渲染器固定在横坐标刻度文字下方的底边区域；不要放在顶部或右侧。
- 纵轴名称（`yAxis.name`）放在图表左侧，垂直显示在轴的中部，例如
  `"yAxis": {"name": "PM2.5 (μg/m³)", "nameLocation": "middle", "nameGap": 50, "nameRotate": 90}`。
- 横轴名称（`xAxis.name`）放在横轴右侧，例如 `"xAxis": {"name": "时间", "nameLocation": "end", "nameGap": 30}`。
- 图例必须紧贴横坐标刻度文字下方，不得与刻度重叠；渲染器会自动设置 `legend.bottom` 与 `grid.bottom`，无需自行估算图例与刻度的间距。

## 地图图表（series.type = "map"）

- 省/市级填色地图直接输出 map 系列：`series: [{"type": "map", "map": "<区域>", "data": [...]}]`；
  逐小时播放用 `timeline` + `options`（每帧 `series[0].data` 与 base 同结构），`visualMap` 分级着色。
- `map` 名称支持任意省份的全名/简称/拼音/adcode（如 `"河南"`/`"henan"`/`"410000"`）与全国
  （`"china"`/`"中国"`）；前端会按需注册对应 GeoJSON，禁止引用外部地图库、瓦片或 CDN。
- `data` 必须是 `[{"name": "郑州市", "value": 42}, ...]` 对象数组，`name` 与城市全名
  （带"市"）一致才能命中边界区域；`[name, value]` 数组会被自动兼容转换，但优先写对象。
- 区县地图：`map` 用城市名（如 `"许昌市"`/`"xuchang"`），前端按项目区县边界资产解析；
  `name` 可用区县短名（如 `禹州`/`襄城`）或全名，会自动对齐到边界要素。
  无行政边界的功能区（如示范区/东城区/开发区）不要伪造边界；项目配置了点位时前端会
  自动叠加按值着色的散点并在图上标注数值，缺失点位时才改用表格或站点散点说明。
- 缺测城市不要补 0；让该时次地图上该城市不着色即可。
- 交互：前端默认给地图开启 `roam`（拖拽平移与滚轮缩放），option 无需显式设置；
  确需禁用时才写 `"roam": false`。

### 污染浓度/AQI 标准配色（已内置，无需自行配置颜色）

执行环境已自动注入与 `create_business_chart` 城市边界地图同源的标准配色
（HJ 633-2026 附录 A 六级：`AQI_COLORS`、`AQI_LABELS`、`MISSING_COLOR`）。
污染浓度/AQI 地图（含 timeline 逐小时播放）必须复用它们，禁止自拟渐变、彩虹色或随意填色：

- 分级标准用 `scale = get_six_level_scale(pollutant="PM2.5")` 获取，返回
  `{"pollutant", "average_time", "breaks", "colors", "labels", "standard"}`；
  `visualMap` 的 `pieces` 由它组装（浓度值着色）：

  ```python
  scale = get_six_level_scale(pollutant="PM2.5")
  pieces, low = [], 0
  for i, upper in enumerate(scale["breaks"]):
      pieces.append({"min": low, "max": upper, "color": scale["colors"][i],
                     "label": f"{scale['labels'][i]}"})
      low = upper
  pieces.append({"min": low, "color": scale["colors"][-1]})
  option["visualMap"] = {"type": "piecewise", "pieces": pieces}
  ```

- AQI 地图用 `get_six_level_scale(pollutant="AQI")`；基本污染物默认 24h 口径
  （O3 默认日最大 8 小时），口径不同时显式传 `average_time="1h"` 等；传了该指标
  没有的口径会报错，错误信息会给出可用口径。
- 逐点着色直接用 `level_color(value, scale)` 或 `aqi_color(value)`（返回十六进制
  色串，JSON 安全）；缺测返回 `MISSING_COLOR`，缺测城市不要补 0、也不要放进 data。
- 仅当指标不在标准内置范围（如 VOCs）时才自定义配色，并须在图上注明非标准色。

## 最小正确示例

```json
{
  "expected_charts": 1,
  "code": "import json; records = load_data('/absolute/session/data/file.json'); option = {'xAxis': {'type': 'category', 'data': [r.get('time') for r in records]}, 'yAxis': {'type': 'value'}, 'series': [{'type': 'line', 'data': [r.get('value') for r in records]}]}; print(json.dumps(option, ensure_ascii=False))"
}
```

## 常见错误

- `load_data` reports a missing file: use the exact `file_path` returned by the producing tool.
- 没有生成 visuals：检查 stdout 是否为纯 JSON、option 顶层是否有 `series`。
- 图表数量不匹配：让输出行数与 `expected_charts` 一致。
- JSON 序列化失败：移除 option 中的函数、lambda 或其他不可序列化对象，先在 Python 中计算为静态值。
- 数据文件找不到：不要修补或猜测路径，重用工具返回的 `file_path`。
