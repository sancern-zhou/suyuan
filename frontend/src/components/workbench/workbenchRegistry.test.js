import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'

import {
  getWorkbench,
  listWorkbenches,
  registerWorkbench,
  resetWorkbenches,
  validateWorkbenchDefinition
} from './workbenchRegistry.js'

const WorkSurface = { render() {} }
const Panel = { render() {} }

function definition(overrides = {}) {
  return {
    id: 'demo',
    title: '演示工作台',
    queue: {
      fetch: async () => ({ items: [] }),
      columns: [{ key: 'title', label: '标题' }],
      stageOf: () => 'review'
    },
    work: { component: WorkSurface },
    ...overrides
  }
}

afterEach(() => resetWorkbenches())

test('stageLabels 只认已知阶段且不能为空对象', () => {
  const withLabels = definition({ queue: { ...definition().queue, stageLabels: { review: '待我处理', working: '待研判' } } })
  assert.deepEqual(validateWorkbenchDefinition(withLabels), [])
  const unknown = validateWorkbenchDefinition(definition({ queue: { ...definition().queue, stageLabels: { mystery: '未知' } } }))
  assert.ok(unknown.join('').includes('queue.stageLabels.mystery 不是已知阶段'))
  const empty = validateWorkbenchDefinition(definition({ queue: { ...definition().queue, stageLabels: {} } }))
  assert.ok(empty.join('').includes('不能为空对象'))
  const badLabel = validateWorkbenchDefinition(definition({ queue: { ...definition().queue, stageLabels: { review: '  ' } } }))
  assert.ok(badLabel.join('').includes('必须是非空字符串'))
})

test('合法定义可以注册，并按 id 读取', () => {
  const demo = definition()
  assert.equal(registerWorkbench(demo), demo)
  assert.equal(getWorkbench('demo'), demo)
})

test('定义不合法时一次报全所有问题', () => {
  const problems = validateWorkbenchDefinition({
    id: '',
    title: '',
    queue: {
      fetch: null,
      overlayWidth: 0,
      first: 'yes',
      rowActions: [
        { key: '', label: '', when: 'no' },
        { key: 'detail', label: '详情', close: true }
      ],
      filters: [{ key: 'a', label: 'A', type: 'magic' }],
      columns: [{ label: '没有 key' }]
    },
    work: {},
    tabs: [{ id: 'x' }, { id: 'x', label: 'X', component: Panel }],
    afterDecide: 'no'
  })
  ;[
    'id 必须是非空字符串',
    'title 必须是非空字符串',
    'queue.fetch 必须是函数',
    'queue.stageOf 必须是函数',
    'queue.overlayWidth 必须是正数',
    'queue.first 必须是布尔值',
    'queue.rowActions[0].key 必须是非空字符串',
    'queue.rowActions[0].label 必须是非空字符串',
    'queue.rowActions[0].when 必须是函数',
    'queue.rowActions[0].run 必须是函数',
    'queue.filters[0].type 必须是 select / text / date / dateRange 之一',
    'queue.columns[0].key 必须是非空字符串',
    'work.component 必须是组件',
    'tabs[0].label 必须是非空字符串',
    'tabs[0].component 必须是组件',
    'tabs[1].id 重复：x',
    'afterDecide 必须是函数'
  ].forEach(problem => assert.ok(problems.includes(problem), `缺少问题：${problem}`))

  assert.throws(
    () => registerWorkbench(definition({ queue: { fetch: async () => ({ items: [] }) } })),
    /工作台定义不合法：queue\.stageOf 必须是函数/
  )
})

test('行内操作声明合法时通过校验，close/open 动作可以不提供 run', () => {
  assert.deepEqual(validateWorkbenchDefinition(definition({
    queue: {
      ...definition().queue,
      first: true,
      rowActions: [
        { key: 'pass', label: '通过', run: async () => {} },
        { key: 'detail', label: '详情', open: true },
        { key: 'close', label: '关闭', close: true }
      ]
    }
  })), [])
})

test('多字段表单：字段类型受限，下拉必须给选项，不能与 reason 同时声明', () => {
  const withActions = rowActions => validateWorkbenchDefinition(definition({
    queue: { ...definition().queue, rowActions }
  }))
  assert.deepEqual(withActions([{
    key: 'dispatch',
    label: '派单',
    run: async () => {},
    fields: [
      { key: 'type', type: 'select', label: '类型', options: [{ value: 'a', label: 'A' }] },
      { key: 'note', type: 'textarea', label: '说明', required: false }
    ]
  }]), [])
  assert.deepEqual(withActions([{
    key: 'bad',
    label: '不合法',
    run: async () => {},
    reason: { label: '原因' },
    fields: [
      { key: 'x', type: 'magic', label: '' },
      { type: 'select' },
      { key: 'n', type: 'text', label: '说明', options: 5, value: [] }
    ]
  }]), [
    'queue.rowActions[0].fields 与 reason 只能声明一个',
    'queue.rowActions[0].fields[0].label 必须是非空字符串',
    'queue.rowActions[0].fields[0].type 必须是 text / textarea / select 之一',
    'queue.rowActions[0].fields[1].key 必须是非空字符串',
    'queue.rowActions[0].fields[1].label 必须是非空字符串',
    'queue.rowActions[0].fields[1] 是下拉字段，必须声明 options',
    'queue.rowActions[0].fields[2].options 必须是数组、对象或返回选项的函数',
    'queue.rowActions[0].fields[2].value 必须是字符串、数字或按工作项取值的函数'
  ])
  assert.deepEqual(
    withActions([{ key: 'bad', label: '空表单', run: async () => {}, fields: [] }]),
    ['queue.rowActions[0].fields 必须是非空数组']
  )
})

test('同一 id 重复注册被拒绝，不静默覆盖', () => {
  registerWorkbench(definition())
  assert.throws(() => registerWorkbench(definition({ title: '另一个' })), /重复注册/)
  assert.equal(getWorkbench('demo').title, '演示工作台')
})

test('对话浮窗声明：agentMode 必填，title 可选但给了就必须是非空字符串', () => {
  assert.deepEqual(validateWorkbenchDefinition(definition({ conversation: { agentMode: 'ops', title: '研判智能体' } })), [])
  assert.deepEqual(validateWorkbenchDefinition(definition({ conversation: { agentMode: 'ops' } })), [])
  assert.deepEqual(validateWorkbenchDefinition(definition({ conversation: 'ops' })), ['conversation 必须是对象'])
  assert.deepEqual(
    validateWorkbenchDefinition(definition({ conversation: { agentMode: ' ', title: '' } })),
    ['conversation.agentMode 必须是非空字符串', 'conversation.title 必须是非空字符串']
  )
})

test('列表先按 order 升序，order 相同或未设置时保持注册先后', () => {
  registerWorkbench(definition({ id: 'c', title: '丙' }))
  registerWorkbench(definition({ id: 'a', title: '甲', order: 1 }))
  registerWorkbench(definition({ id: 'b', title: '乙', order: 1 }))
  assert.deepEqual(listWorkbenches().map(item => item.id), ['a', 'b', 'c'])
})

test('没有注册时列表为空，未知的 id 返回 null', () => {
  assert.deepEqual(listWorkbenches(), [])
  assert.equal(getWorkbench('missing'), null)
})
