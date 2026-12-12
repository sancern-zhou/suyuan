// 工作台注册表：场景包在应用启动时注册，应用壳与侧栏只读注册表，不认识具体场景。

const registry = new Map()

const isComponent = value => typeof value === 'function' || Boolean(value && typeof value === 'object')

const FILTER_TYPES = Object.freeze(['select', 'text', 'date', 'dateRange'])

import { ACTION_FIELD_TYPES, WORKBENCH_STAGES } from './workbenchCore.js'

// 返回问题列表而不是逐个抛错，接入时一次看全。
export function validateWorkbenchDefinition(definition) {
  if (!definition || typeof definition !== 'object') return ['定义不是对象']
  const problems = []
  if (definition.id !== undefined && (typeof definition.id !== 'string' || !definition.id.trim())) {
    problems.push('id 必须是非空字符串')
  }
  if (definition.title === undefined || typeof definition.title !== 'string' || !definition.title.trim()) {
    problems.push('title 必须是非空字符串')
  }
  if (definition.order !== undefined && !Number.isFinite(definition.order)) problems.push('order 必须是有限数字')

  const { queue } = definition
  if (!queue || typeof queue.fetch !== 'function') problems.push('queue.fetch 必须是函数')
  if (!queue || typeof queue.stageOf !== 'function') problems.push('queue.stageOf 必须是函数')
  if (queue?.sourceOf !== undefined && typeof queue.sourceOf !== 'function') problems.push('queue.sourceOf 必须是函数')
  if (queue?.component != null && !isComponent(queue.component)) problems.push('queue.component 必须是组件')
  if (queue?.overlayWidth !== undefined
      && (!Number.isFinite(queue.overlayWidth) || queue.overlayWidth <= 0)) {
    problems.push('queue.overlayWidth 必须是正数')
  }
  if (queue?.first !== undefined && typeof queue.first !== 'boolean') {
    problems.push('queue.first 必须是布尔值')
  }
  if (queue?.filters !== undefined && !Array.isArray(queue.filters)) problems.push('queue.filters 必须是数组')
  // 阶段筛选的用户口径：声明了就只显示这些阶段（键必须是骨架词表里的内部阶段，值是展示文案）
  if (queue?.stageLabels !== undefined) {
    if (!queue.stageLabels || typeof queue.stageLabels !== 'object' || Array.isArray(queue.stageLabels)) {
      problems.push('queue.stageLabels 必须是对象')
    } else {
      if (!Object.keys(queue.stageLabels).length) problems.push('queue.stageLabels 不能为空对象')
      for (const [stage, label] of Object.entries(queue.stageLabels)) {
        if (!WORKBENCH_STAGES.includes(stage)) problems.push(`queue.stageLabels.${stage} 不是已知阶段（${WORKBENCH_STAGES.join(' / ')}）`)
        if (typeof label !== 'string' || !label.trim()) problems.push(`queue.stageLabels.${stage} 必须是非空字符串`)
      }
    }
  }
  for (const [index, filter] of (queue?.filters || []).entries()) {
    if (typeof filter?.key !== 'string' || !filter.key) problems.push(`queue.filters[${index}].key 必须是非空字符串`)
    if (typeof filter?.label !== 'string' || !filter.label) problems.push(`queue.filters[${index}].label 必须是非空字符串`)
    if (!FILTER_TYPES.includes(filter?.type)) {
      problems.push(`queue.filters[${index}].type 必须是 ${FILTER_TYPES.join(' / ')} 之一`)
    }
  }
  if (queue?.columns !== undefined && !Array.isArray(queue.columns)) problems.push('queue.columns 必须是数组')
  for (const [index, column] of (queue?.columns || []).entries()) {
    if (typeof column?.key !== 'string' || !column.key) problems.push(`queue.columns[${index}].key 必须是非空字符串`)
    if (typeof column?.label !== 'string' || !column.label) problems.push(`queue.columns[${index}].label 必须是非空字符串`)
  }
  if (queue?.rowActions !== undefined && !Array.isArray(queue.rowActions)) problems.push('queue.rowActions 必须是数组')
  for (const [index, action] of (queue?.rowActions || []).entries()) {
    if (typeof action?.key !== 'string' || !action.key) problems.push(`queue.rowActions[${index}].key 必须是非空字符串`)
    if (typeof action?.label !== 'string' || !action.label) problems.push(`queue.rowActions[${index}].label 必须是非空字符串`)
    if (action?.when !== undefined && typeof action.when !== 'function') problems.push(`queue.rowActions[${index}].when 必须是函数`)
    if (action?.close !== true && action?.open !== true && typeof action?.run !== 'function') {
      problems.push(`queue.rowActions[${index}].run 必须是函数`)
    }
    if (action?.reason !== undefined && (typeof action.reason !== 'object' || action.reason === null)) {
      problems.push(`queue.rowActions[${index}].reason 必须是对象`)
    }
    // 多字段表单与 reason 简写只能声明一个，否则表单里会出现两套字段
    if (action?.fields !== undefined) {
      if (!Array.isArray(action.fields) || !action.fields.length) {
        problems.push(`queue.rowActions[${index}].fields 必须是非空数组`)
      }
      if (action?.reason !== undefined) problems.push(`queue.rowActions[${index}].fields 与 reason 只能声明一个`)
      for (const [fieldIndex, field] of (Array.isArray(action?.fields) ? action.fields : []).entries()) {
        const where = `queue.rowActions[${index}].fields[${fieldIndex}]`
        if (typeof field?.key !== 'string' || !field.key) problems.push(`${where}.key 必须是非空字符串`)
        if (typeof field?.label !== 'string' || !field.label) problems.push(`${where}.label 必须是非空字符串`)
        if (!ACTION_FIELD_TYPES.includes(field?.type)) {
          problems.push(`${where}.type 必须是 ${ACTION_FIELD_TYPES.join(' / ')} 之一`)
        }
        if (field?.type === 'select' && field.options === undefined) problems.push(`${where} 是下拉字段，必须声明 options`)
        if (field?.options !== undefined && field.options !== null && typeof field.options !== 'function'
            && typeof field.options !== 'object') {
          problems.push(`${where}.options 必须是数组、对象或返回选项的函数`)
        }
        if (field?.value !== undefined && typeof field.value !== 'function'
            && !['string', 'number'].includes(typeof field.value)) {
          problems.push(`${where}.value 必须是字符串、数字或按工作项取值的函数`)
        }
      }
    }
  }

  const { work } = definition
  if (!work || !isComponent(work.component)) problems.push('work.component 必须是组件')
  if (work?.decision != null) {
    if (!isComponent(work.decision.component)) problems.push('work.decision.component 必须是组件')
    if (work.decision.when !== undefined && typeof work.decision.when !== 'function') {
      problems.push('work.decision.when 必须是函数')
    }
  }

  if (definition.tabs !== undefined && !Array.isArray(definition.tabs)) problems.push('tabs 必须是数组')
  const tabIds = new Set()
  for (const [index, tab] of (definition.tabs || []).entries()) {
    if (typeof tab?.id !== 'string' || !tab.id) problems.push(`tabs[${index}].id 必须是非空字符串`)
    if (tabIds.has(tab?.id)) problems.push(`tabs[${index}].id 重复：${tab?.id}`)
    tabIds.add(tab?.id)
    if (typeof tab?.label !== 'string' || !tab.label) problems.push(`tabs[${index}].label 必须是非空字符串`)
    if (!isComponent(tab?.component)) problems.push(`tabs[${index}].component 必须是组件`)
    if (tab?.when !== undefined && typeof tab.when !== 'function') problems.push(`tabs[${index}].when 必须是函数`)
  }
  if (definition.afterDecide !== undefined && typeof definition.afterDecide !== 'function') {
    problems.push('afterDecide 必须是函数')
  }

  // 对话浮窗：agentMode 是场景声明的智能体，title 是浮窗与浮球上的名字。
  const { conversation } = definition
  if (conversation !== undefined) {
    if (!conversation || typeof conversation !== 'object') problems.push('conversation 必须是对象')
    else {
      if (typeof conversation.agentMode !== 'string' || !conversation.agentMode.trim()) {
        problems.push('conversation.agentMode 必须是非空字符串')
      }
      if (conversation.title !== undefined && (typeof conversation.title !== 'string' || !conversation.title.trim())) {
        problems.push('conversation.title 必须是非空字符串')
      }
    }
  }
  return problems
}

export function registerWorkbench(definition) {
  const problems = validateWorkbenchDefinition(definition)
  if (problems.length) throw new Error(`工作台定义不合法：${problems.join('；')}`)
  // 重复注册会让侧栏出现两个同名入口，属于接入错误，不静默覆盖。
  if (registry.has(definition.id)) throw new Error(`工作台 ${definition.id} 重复注册`)
  registry.set(definition.id, definition)
  return definition
}

export function getWorkbench(id) {
  return registry.get(id) || null
}

// 声明了 order 的按 order 升序排在前面，没声明的按注册先后排在后面。
const orderOf = definition => (Number.isFinite(definition.order) ? definition.order : Infinity)

export function listWorkbenches() {
  return [...registry.values()]
    .map((definition, index) => ({ definition, index }))
    .sort((a, b) => (orderOf(a.definition) - orderOf(b.definition)) || (a.index - b.index))
    .map(entry => entry.definition)
}

// 仅供测试隔离与场景包重载时清空注册表。
export function resetWorkbenches() {
  registry.clear()
}
