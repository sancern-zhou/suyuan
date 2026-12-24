import { h } from 'vue'
import { SMART_EVENT_ICON_PATHS } from './jiangsuSmartEventTimeline.js'

// 节点图标：单色线性 SVG（currentColor 描边），形状随 icon 键取自 SMART_EVENT_ICON_PATHS，
// 颜色随节点类型的 data-kind 配色走；事件与工单两条时间线共用同一套形状与配色。
export const TimelineNodeIcon = props => h('svg', {
  viewBox: '0 0 24 24',
  class: props.iconClass,
  'data-kind': props.kind,
  'aria-hidden': 'true',
  fill: 'none',
  stroke: 'currentColor',
  'stroke-width': 2,
  'stroke-linecap': 'round',
  'stroke-linejoin': 'round',
}, [h('path', { d: SMART_EVENT_ICON_PATHS[props.icon] || SMART_EVENT_ICON_PATHS.dot })])
TimelineNodeIcon.props = {
  icon: { type: String, required: true },
  kind: String,
  iconClass: { type: String, default: 'sev-event-icon' },
}
