// 工作台骨架的纯逻辑：不依赖 Vue，供 useWorkbench 调用，并用 node --test 覆盖。

// 队列排序使用的阶段词表，数组顺序即置顶顺序：等人的排最前，已结束的排最后。
export const WORKBENCH_STAGES = Object.freeze(['review', 'blocked', 'working', 'queued', 'done'])

export const WORKBENCH_STAGE_LABELS = Object.freeze({
  review: '待我处理',
  blocked: '受阻',
  working: '处理中',
  queued: '待开始',
  done: '已结束'
})

// 工作项来源：谁把它放进队列的。
export const WORKBENCH_SOURCES = Object.freeze(['auto', 'manual', 'rerun'])

export const WORKBENCH_SOURCE_LABELS = Object.freeze({
  auto: '自动研判',
  manual: '手动派发',
  rerun: '退回后重跑'
})

// 阶段筛选：空串是默认视图（不含已结束），all 是全部。
export const ALL_STAGES = 'all'

export function isValidStage(stage) {
  return WORKBENCH_STAGES.includes(stage)
}

export function stageMatches(stage, stageFilter) {
  if (!stageFilter) return stage !== 'done'
  if (stageFilter === ALL_STAGES) return true
  return stage === stageFilter
}

export function normalizeStageFilter(value) {
  if (value === undefined || value === null || value === '') return ''
  if (value === ALL_STAGES || isValidStage(value)) return value
  throw new Error(`未知的阶段筛选值 ${JSON.stringify(value)}，合法值为空、${ALL_STAGES} 或 ${WORKBENCH_STAGES.join(' / ')}`)
}

function describe(value) {
  const text = JSON.stringify(value) ?? String(value)
  return text.length > 200 ? `${text.slice(0, 200)}…` : text
}

// 场景取回的行在入口处归一化。缺字段或阶段不合法直接报错，不静默丢弃：
// 少一行时使用者无从察觉，宁可让队列报错。
export function normalizeItem(raw, stageOf, sourceOf) {
  if (!raw || typeof raw !== 'object') throw new Error(`工作项不是对象：${describe(raw)}`)
  const subjectId = String(raw.subjectId ?? '').trim()
  if (!subjectId) throw new Error(`工作项缺少 subjectId：${describe(raw)}`)
  const stage = stageOf ? stageOf(raw) : undefined
  if (!isValidStage(stage)) {
    throw new Error(`工作项 ${subjectId} 的阶段 ${describe(stage)} 不合法，stageOf 必须返回 ${WORKBENCH_STAGES.join(' / ')} 之一`)
  }
  const rawSource = sourceOf ? sourceOf(raw) : undefined
  const source = rawSource === undefined || rawSource === null ? '' : String(rawSource)
  if (source && !WORKBENCH_SOURCES.includes(source)) {
    throw new Error(`工作项 ${subjectId} 的来源 ${describe(source)} 不合法，sourceOf 必须返回 ${WORKBENCH_SOURCES.join(' / ')} 之一或不返回`)
  }
  return {
    ...raw,
    subjectId,
    title: String(raw.title ?? ''),
    site: String(raw.site ?? ''),
    occurredAt: String(raw.occurredAt ?? ''),
    stage,
    source
  }
}

export function normalizeItems(raws, { stageOf, sourceOf } = {}) {
  if (!Array.isArray(raws)) throw new Error(`队列取数结果不是数组：${describe(raws)}`)
  const items = []
  const seen = new Set()
  for (const raw of raws) {
    const item = normalizeItem(raw, stageOf, sourceOf)
    // 同一工作台内以 subjectId 标识工作项，重复会让选中与上一条/下一条指向不明。
    if (seen.has(item.subjectId)) throw new Error(`队列里 subjectId 重复：${item.subjectId}`)
    seen.add(item.subjectId)
    items.push(item)
  }
  return items
}

function occurredTime(item) {
  const time = Date.parse(item.occurredAt)
  // 无法解析的时间排在同阶段最后，不替它猜一个时间。
  return Number.isNaN(time) ? -Infinity : time
}

export function sortItems(items) {
  return [...items].sort((a, b) => {
    const rankDiff = WORKBENCH_STAGES.indexOf(a.stage) - WORKBENCH_STAGES.indexOf(b.stage)
    if (rankDiff !== 0) return rankDiff
    return occurredTime(b) - occurredTime(a)
  })
}

export function filterByStage(items, stageFilter) {
  return items.filter(item => stageMatches(item.stage, stageFilter))
}

export function countByStage(items) {
  const counts = Object.fromEntries(WORKBENCH_STAGES.map(stage => [stage, 0]))
  for (const item of items) counts[item.stage] += 1
  return counts
}

// 上一条/下一条按队列显示顺序移动，不循环。当前项不在列表里时不推算位置，
// 交给调用方重新落位。
export function nextId(items, currentId) {
  if (!currentId) return items[0]?.subjectId ?? null
  const index = items.findIndex(item => item.subjectId === currentId)
  if (index < 0) return null
  return items[index + 1]?.subjectId ?? null
}

export function prevId(items, currentId) {
  if (!currentId) return null
  const index = items.findIndex(item => item.subjectId === currentId)
  if (index <= 0) return null
  return items[index - 1].subjectId
}

// 处置后的去向：从刚处置的那一条的位置往后找下一条仍等人的项，走到队尾再从队首
// 接着找，但不回到刚处置的那一条。
export function nextActionableId(items, currentId, stages = ['review']) {
  const index = items.findIndex(item => item.subjectId === currentId)
  if (index < 0) return items.find(item => stages.includes(item.stage))?.subjectId ?? null
  for (let step = 1; step < items.length; step += 1) {
    const item = items[(index + step) % items.length]
    if (stages.includes(item.stage)) return item.subjectId
  }
  return null
}

export function visibleTabs(tabs, item) {
  if (!item) return []
  return (Array.isArray(tabs) ? tabs : []).filter(tab => !tab.when || tab.when(item))
}

// 行内操作的就地表单：动作声明 fields（多字段），或用 reason 简写一个必填的多行文本。
export const ACTION_FIELD_TYPES = Object.freeze(['text', 'textarea', 'select'])

// 场景在定义里声明的表单字段；reason 简写展开成同一个结构，提交值仍叫 reason。
export function actionFields(action) {
  if (Array.isArray(action?.fields)) return action.fields
  if (!action?.reason) return []
  return [{
    key: 'reason',
    type: 'textarea',
    label: action.reason.label || '原因',
    required: action.reason.required !== false,
    placeholder: action.reason.placeholder || ''
  }]
}

export function actionFieldOptions(field, item) {
  // 场景可以在字段上给函数，打开面板时按工作项再算选项。
  const source = typeof field.options === 'function' ? field.options(item) : field.options
  if (Array.isArray(source)) {
    return source.map(option => (option && typeof option === 'object' ? option : { value: option, label: String(option) }))
  }
  if (source && typeof source === 'object') {
    return Object.entries(source).map(([value, label]) => ({ value, label: String(label) }))
  }
  return []
}

// 表单初始值取场景给的值（或按工作项算出的值）；下拉的值不在选项里时落到第一个选项，
// 否则下拉框显示空白而模型里还留着旧值。
export function initialActionValues(action, item) {
  const values = {}
  for (const field of actionFields(action)) {
    const value = typeof field.value === 'function' ? field.value(item) : field.value
    if (field.type === 'select') {
      const options = actionFieldOptions(field, item)
      values[field.key] = options.some(option => option.value === value) ? value : (options[0]?.value ?? '')
    } else {
      values[field.key] = value == null ? '' : String(value)
    }
  }
  return values
}

export function actionValuesValid(action, values) {
  return actionFields(action).every(field => {
    if (field.required === false) return true
    return String(values?.[field.key] ?? '').trim() !== ''
  })
}

// 提交给动作的值：文本去掉首尾空白，下拉原样。
export function actionPayload(action, values) {
  const payload = {}
  for (const field of actionFields(action)) {
    const value = values?.[field.key]
    payload[field.key] = field.type === 'select' ? value : String(value ?? '').trim()
  }
  return payload
}

// 队列操作列的宽度：按声明的操作按钮估宽（每个按钮 = 内边距与边框 18px + 每个字 12px，按钮间距 6px）。
// 写死一个固定值时，四个按钮的操作列会被单元格裁掉。
export function actionsColumnWidth(actions) {
  return (Array.isArray(actions) ? actions : [])
    .reduce((width, action) => width + 18 + 12 * String(action?.label || '').length, 0)
    + 6 * Math.max(0, (Array.isArray(actions) ? actions.length : 0) - 1)
}

// 平台皮肤（全宽队列页）的列宽，对齐参考产品的固定布局表格：行宽充裕时整行按各列基准成比例分摊，
// 宽屏各列一起变宽，不由标题列独占；行宽不够时固定列保持放得下内容的宽度，由弹性列吸收收缩。
// - 固定列（声明了 width）：基准 = 下限 = width（内容宽度）+ 单元格内边距与列线；
// - 弹性列（没声明 width，如标题）：基准用默认值，收到下限为止；
// - 操作列：width 是按按钮估的宽，同样不收——按钮被裁掉就点不到了。
// 单元格内边距与列线在 WorkbenchQueue 的平台皮肤里（左右各 8px + 列线 1px），改动要同步这里。
export const PLATFORM_CELL_CHROME = 17
export const PLATFORM_FLEX_BASE = 360
const PLATFORM_FLEX_MIN = 160

function platformColumnBox(column) {
  const flexible = !column.width
  const base = (flexible ? PLATFORM_FLEX_BASE : column.width) + PLATFORM_CELL_CHROME
  return { base, floor: flexible ? PLATFORM_FLEX_MIN : base }
}

export function platformCellStyle(column) {
  const { base, floor } = platformColumnBox(column)
  return { flex: `${base} 1 0px`, minWidth: `${floor}px` }
}

// 弹性列也收到下限时的行宽：比这还窄就整行横向滚动，不再继续压列。
export function platformRowMinWidth(columns) {
  return (Array.isArray(columns) ? columns : []).reduce((width, column) => width + platformColumnBox(column).floor, 0)
}

// 贴着触发按钮的浮窗定位：优先放在按钮正下方，下方放不下就翻到按钮上方；两边都放不下完整高度时
// 取较宽裕的一侧并让浮窗内部滚动（不盖住按钮），连 160px 都腾不出才盖住按钮贴视口下缘。
// 水平方向以按钮居中，并夹在视口两侧留白之内。
export const FLOATING_PANEL_MIN_SPACE = 160

export function floatingPanelPosition(anchor, panel, viewport, { gap = 6, margin = 8 } = {}) {
  const limit = viewport.width - panel.width - margin
  const left = Math.min(Math.max(anchor.left + anchor.width / 2 - panel.width / 2, margin), Math.max(margin, limit))
  const below = anchor.bottom + gap
  const above = anchor.top - gap - panel.height
  const result = { left, top: below, maxHeight: viewport.height - margin * 2 }
  if (below + panel.height <= viewport.height - margin) return result
  if (above >= margin) return { ...result, top: above }
  const spaceBelow = viewport.height - margin - below
  const spaceAbove = anchor.top - gap - margin
  if (Math.max(spaceBelow, spaceAbove) < FLOATING_PANEL_MIN_SPACE) {
    return { ...result, top: Math.max(margin, viewport.height - margin - panel.height) }
  }
  return spaceBelow >= spaceAbove
    ? { ...result, maxHeight: spaceBelow }
    : { ...result, top: margin, maxHeight: spaceAbove }
}

// 默认宽度按"标题列 + 三个固定列"估计；放不下时固定列按比例收缩，使用者可拖拽调宽。
// conversationBall 是对话浮球距视口右侧与底部的偏移，默认停在助手浮球（右 24、下 112）的上方。
export const LAYOUT_DEFAULTS = Object.freeze({
  queueWidth: 360,
  queueCollapsed: false,
  sideWidth: 420,
  conversationBall: Object.freeze({ x: 24, y: 180 })
})

const LAYOUT_LIMITS = Object.freeze({ queueWidth: [220, 560], sideWidth: [280, 720] })
// 浮球偏移的下限与浮球自身的边距一致；上限只挡住离谱的值，真正的边界由浮球按视口夹取。
const BALL_OFFSET_LIMITS = Object.freeze([8, 10000])

export function layoutStorageKey(workbenchId) {
  return `workbench.layout.v1.${workbenchId}`
}

// 每次给一份新的默认布局：嵌套的浮球位置不能让各工作台共用同一个对象。
export function defaultLayout() {
  return { ...LAYOUT_DEFAULTS, conversationBall: { ...LAYOUT_DEFAULTS.conversationBall } }
}

// 只认已知的字段并夹到合法区间：存储里的旧值或被改过的值不能把布局弄坏。
// 旧的存储里没有 conversationBall，按默认位置处理。
export function sanitizeLayout(value) {
  const source = value && typeof value === 'object' && !Array.isArray(value) ? value : {}
  const width = key => {
    const [min, max] = LAYOUT_LIMITS[key]
    const raw = Number(source[key])
    if (!Number.isFinite(raw)) return LAYOUT_DEFAULTS[key]
    return Math.min(max, Math.max(min, Math.round(raw)))
  }
  const ball = source.conversationBall && typeof source.conversationBall === 'object' ? source.conversationBall : {}
  const offset = axis => {
    const [min, max] = BALL_OFFSET_LIMITS
    const raw = Number(ball[axis])
    if (!Number.isFinite(raw)) return LAYOUT_DEFAULTS.conversationBall[axis]
    return Math.min(max, Math.max(min, Math.round(raw)))
  }
  return {
    queueWidth: width('queueWidth'),
    queueCollapsed: source.queueCollapsed === true,
    sideWidth: width('sideWidth'),
    conversationBall: { x: offset('x'), y: offset('y') }
  }
}

// 布局只是偏好，读写失败（隐私模式、配额满）时退回默认值，不影响工作台本身。
export function readLayout(storage, workbenchId) {
  try {
    const raw = storage?.getItem(layoutStorageKey(workbenchId))
    return sanitizeLayout(raw ? JSON.parse(raw) : null)
  } catch {
    return defaultLayout()
  }
}

export function writeLayout(storage, workbenchId, layout) {
  try {
    storage?.setItem(layoutStorageKey(workbenchId), JSON.stringify(sanitizeLayout(layout)))
  } catch {
    // 写不进去只意味着下次进来回到默认布局。
  }
}
