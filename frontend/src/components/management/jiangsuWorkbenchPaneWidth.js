// 工作台左栏宽度偏好的通用实现：默认宽度、可拖拽调整、双击恢复默认。
// 只认已知的键并夹到合法区间：存储里的旧值或被改过的值不能把布局弄坏；
// 读写失败（隐私模式、配额满）时退回默认值，不影响工作台本身。
export function createPaneWidthPreference({ storageKey, defaultWidth, limits }) {
  const [min, max] = limits

  const clamp = value => {
    // `Number(null)` 是 0：缺值（null/undefined）必须按非法处理退回默认，不能当成 0 落到下限
    const raw = Number(value ?? NaN)
    if (!Number.isFinite(raw)) return defaultWidth
    return Math.min(max, Math.max(min, Math.round(raw)))
  }

  const read = storage => {
    try {
      return clamp(JSON.parse(storage?.getItem(storageKey) ?? 'null'))
    } catch {
      return defaultWidth
    }
  }

  const write = (storage, value) => {
    try {
      storage?.setItem(storageKey, JSON.stringify(clamp(value)))
    } catch {
      // 写不进去只意味着下次进来回到默认宽度。
    }
  }

  return { storageKey, defaultWidth, limits: [min, max], clamp, read, write }
}
