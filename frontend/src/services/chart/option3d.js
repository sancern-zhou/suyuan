import { CHART_COLORS, CHART_PRIMARY } from './chartColors.js'

const defaultTitles = {
  scatter3d: '3D散点图',
  surface3d: '3D曲面图',
  line3d: '3D轨迹图',
  bar3d: '3D柱状图',
  volume3d: '3D体素图',
}

function formatCoordinates({ data }) {
  return `X: ${data[0]}<br/>Y: ${data[1]}<br/>Z: ${data[2]}`
}

// 仅处理简化的 v3 数据。完整 ECharts 配置仍由 ChartPanel 直接处理。
export function build3dOption(type, chartData, title) {
  const data = chartData.data || {}
  const labels = data.axis_labels || {}
  const emphasis = { itemStyle: { color: CHART_COLORS[3] } }
  const option = {
    title: {
      text: title || defaultTitles[type],
      left: 'center',
      textStyle: { fontSize: 16, fontWeight: 'bold' },
    },
    tooltip: { formatter: formatCoordinates },
    grid3D: {
      boxWidth: 120,
      boxDepth: 120,
      boxHeight: 80,
      environment: 'auto',
      viewControl: { autoRotate: false },
      light: {
        main: { intensity: 1.2, shadow: true },
        ambient: { intensity: 0.3 },
      },
    },
    xAxis3D: { name: labels.x || 'X轴' },
    yAxis3D: { name: labels.y || 'Y轴' },
    zAxis3D: { name: labels.z || 'Z轴' },
  }

  switch (type) {
    case 'scatter3d':
      option.tooltip.formatter = ({ data }) => `X: ${data.x}<br/>Y: ${data.y}<br/>Z: ${data.z}`
      option.series = [{ type: 'scatter3D', data: data.points || [], emphasis }]
      break
    case 'surface3d':
      option.series = [{ type: 'surface', data: data.z || [] }]
      break
    case 'line3d':
      option.series = [{
        type: 'line3D',
        data: data.trajectory || [],
        lineStyle: { color: CHART_PRIMARY, width: 3 },
        emphasis: { lineStyle: { color: CHART_COLORS[3], width: 5 } },
      }]
      break
    case 'bar3d':
      option.series = [{
        type: 'bar3D',
        data: (data.bars || []).map(bar => [bar.x, bar.y, bar.z]),
        emphasis,
      }]
      break
    case 'volume3d': {
      const range = data.value_range || { min: 0, max: 1 }
      option.tooltip.formatter = params => `${formatCoordinates(params)}<br/>值: ${params.data[3]}`
      option.visualMap = {
        show: false,
        min: range.min,
        max: range.max,
        inRange: {
          color: ['#313695', '#4575b4', '#74add1', '#abd9e9', '#e0f3f8', '#ffffbf', '#fee090', '#fdae61', '#f46d43', '#d73027', '#a50026'],
        },
      }
      option.series = [{ type: 'scatter3D', data: data.voxels || [], symbolSize: 2, emphasis }]
      break
    }
  }
  return option
}
