// 工作台左栏（原始工单）宽度偏好：默认 500px，可在分割线上拖拽调整、双击恢复默认。
// 只认已知的键并夹到合法区间：存储里的旧值或被改过的值不能把布局弄坏；
// 读写失败（隐私模式、配额满）时退回默认值，不影响工作台本身。
export const ORDER_PANE_DEFAULT_WIDTH = 500
export const ORDER_PANE_WIDTH_LIMITS = Object.freeze([320, 720])

const ORDER_PANE_WIDTH_KEY = 'workbench.orderPaneWidth.v1'

export function clampOrderPaneWidth(value) {
  const [min, max] = ORDER_PANE_WIDTH_LIMITS
  // `Number(null)` 是 0：缺值（null/undefined）必须按非法处理退回默认，不能当成 0 落到下限
  const raw = Number(value ?? NaN)
  if (!Number.isFinite(raw)) return ORDER_PANE_DEFAULT_WIDTH
  return Math.min(max, Math.max(min, Math.round(raw)))
}

export function readOrderPaneWidth(storage) {
  try {
    return clampOrderPaneWidth(JSON.parse(storage?.getItem(ORDER_PANE_WIDTH_KEY) ?? 'null'))
  } catch {
    return ORDER_PANE_DEFAULT_WIDTH
  }
}

export function writeOrderPaneWidth(storage, value) {
  try {
    storage?.setItem(ORDER_PANE_WIDTH_KEY, JSON.stringify(clampOrderPaneWidth(value)))
  } catch {
    // 写不进去只意味着下次进来回到默认宽度。
  }
}
