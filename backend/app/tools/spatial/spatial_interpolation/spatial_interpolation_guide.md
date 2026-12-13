# spatial_interpolation 使用说明

`spatial_interpolation` 用于执行污染物浓度空间插值分析。它只负责生成可用于地图分析渲染的会话数据文件，不生成静态图片；需要把插值结果显示到问数地图时，必须继续调用 `visual_interaction` 创建地图图层。

## 适用场景

- 站点浓度插值：例如 PM2.5、O3、NO2、VOCs 浓度空间分布。
- 监测点稀疏但需要连续面表达：例如城市或区县范围内的浓度趋势图。
- 地图展示插值渲染面：例如把插值后的浓度连续面新增为地图分析图层。
- 可选叠加等值线：例如在插值渲染面上叠加浓度等值线辅助读数。
- 快速分析渲染：无 PyKrige 时可使用 `idw`，或在 `kriging` 缺依赖时设置 `allow_fallback=true`。

## 推荐流程

1. 先获得真实点位浓度数据文件 `file_path`，数据必须包含经度、纬度和值字段。
2. 调用 `spatial_interpolation`，指定 `file_path`、`lon`、`lat`、`value`、`pollutant`、`unit`、`method`。
3. 检查返回结果是否 `success=true`，并读取 `data.outputs`。
4. 地图展示优先使用 `outputs` 中 `id="surface"` 的 `file_path`。
5. 调用 `visual_interaction`：

```json
{
  "family": "map-spec",
  "action": "create",
  "kind": "interpolation-layer",
  "file_path": "<outputs 中 surface 的 file_path>",
  "layer_id": "pm25_interpolation_surface",
  "name": "PM2.5插值渲染",
  "fit_bounds": true
}
```

6. 如用户需要等值线辅助读数，可再使用 `outputs` 中 `id="contours"` 的 `file_path` 调用 `visual_interaction map-spec create line-layer` 叠加等值线。
7. 调用 `wait_map_program_receipt` 等待前端回执。没有有效回执前，不得声称插值分析图层已经显示成功。

## 输入数据链路

`spatial_interpolation` 的 `file_path` 必须是已经存在的会话数据文件（SQL 查询结果、`execute_python` 计算结果等返回的路径）。不得手工构造类似 `city_pm25_interpolation:v1:20260623` 的语义 ID，也不得把没有落盘的想象文件名当成可用 `file_path`。

如果当前还没有点位数据文件，必须先把经度、纬度和值字段整理成点位记录并保存为会话数据文件（例如通过 SQL 查询工具或 `execute_python` 落盘），随后只把真实存在的 `file_path` 传给 `spatial_interpolation`。

当 `spatial_interpolation` 返回 `file_path not found` 时，说明传入路径不存在或不在会话数据目录内。此时不要反复使用同一个路径重试；应回到上一步创建真实点位数据文件，再重新调用插值工具。插值成功后，地图渲染必须使用返回结果中的 `surface.file_path` 创建 `visual_interaction interpolation-layer`，而不是使用原始点位数据文件或手工推测的路径。

## spec 示例

```json
{
  "file_path": "<会话点位数据文件路径>",
  "lon": "longitude",
  "lat": "latitude",
  "value": "pm25",
  "pollutant": "PM2.5",
  "unit": "ug/m3",
  "method": "idw",
  "grid_size": 60,
  "contour_levels": 10,
  "allow_fallback": true
}
```

## 字段说明

- `file_path`：已存在的会话数据文件路径（点位记录列表）。
- `lon` / `lat`：经度、纬度字段名。
- `value`：浓度字段名，必须是可转成数字的值。
- `pollutant`：污染物名称，用于输出标题和资产元数据。
- `unit`：浓度单位，例如 `ug/m3`。
- `method`：`kriging`、`idw`、`linear`、`cubic`、`nearest`。
- `grid_size`：插值网格边长，建议 40-100。过大会增加计算和渲染成本。
- `contour_levels`：等值线级数，建议 6-15。
- `allow_fallback`：`kriging` 缺少 PyKrige 时是否允许退回 `idw`。

## 方法选择

- `kriging`：适合需要地统计插值表达的正式分析；需要 PyKrige。
- `idw`：稳健、依赖少，适合问数模式快速生成插值图层。
- `linear` / `cubic`：适合点位较多且分布较均匀的数据。
- `nearest`：适合快速粗略分区，不适合平滑浓度面表达。

如果用户明确要求“克里金”，优先使用 `method="kriging"`。若环境缺少 PyKrige 且用户允许快速渲染，可以设置 `allow_fallback=true`，并在回答中说明实际使用了 IDW fallback。

## 输出解释

`spatial_interpolation` 成功后通常返回：

- `outputs[id="grid"]`：插值网格点数据文件，适合后续分析或表格检查。
- `outputs[id="surface"]`：插值渲染面数据文件，适合用 `visual_interaction interpolation-layer` 作为地图主图层。
- `outputs[id="contours"]`：等值线数据文件，适合用 `visual_interaction line-layer` 作为可选叠加层。

不要把 `grid` 点数据或单独的 `contours` 等值线当成最终地图插值图层。用户要求“在地图上新增插值分析图层”时，应使用 `surface.file_path` 创建 `interpolation-layer`，并等待前端回执。

## 结果校验

调用后至少检查：

- `success` 是否为 `true`。
- `metadata.method_applied` 是否符合预期。
- `outputs` 是否包含 `surface`，且 `record_count > 0`。
- 如果叠加等值线，再检查 `contours.record_count > 0`。
- 地图展示是否收到 `wait_map_program_receipt` 的有效完成信号。

不得在以下情况声称图层已显示：

- 只生成了 `interpolation_records.json` 或 GeoJSON 点网格。
- 只生成了 `map_point_asset`。
- 只生成了 `contours` 等值线，没有生成或渲染 `surface` 插值面。
- `surface.record_count` 为 0。
- `visual_interaction` 没有返回 map program。
- 没有收到地图前端回执。
