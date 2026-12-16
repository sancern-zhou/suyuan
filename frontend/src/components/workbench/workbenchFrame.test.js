import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'
import { PLATFORM_CELL_CHROME } from './workbenchCore.js'

const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')

test('外壳只把当前工作项交给场景组件，自身不出现任何项目判断', () => {
  const frame = read('WorkbenchFrame.vue')
  assert.match(frame, /:is="definition\.work\.component"[\s\S]*?:item="wb\.currentItem"/)
  assert.match(frame, /:is="decision\.component"[\s\S]*?:item="wb\.currentItem"[\s\S]*?@decided="handleDecided"/)
  assert.match(frame, /上一条/)
  assert.match(frame, /下一条/)
  assert.match(frame, /provide\(WORKBENCH_CONTEXT, wb\)/)

  for (const name of fs.readdirSync(import.meta.dirname)) {
    if (!/\.(vue|js)$/.test(name) || name.endsWith('.test.js')) continue
    assert.doesNotMatch(read(name), /jiangsu|guangdong|xuchang|projectConfig/, `${name} 里出现了项目标识`)
  }
})

test('页签组件只在有随带上下文时收到 payload', () => {
  const frame = read('WorkbenchFrame.vue')
  assert.match(frame, /:is="wb\.activeTab\.component"[\s\S]*?:item="wb\.currentItem"[\s\S]*?v-bind="tabPayloadProps"/)
  assert.match(frame, /wb\.tabPayload === null \? \{\} : \{ payload: wb\.tabPayload \}/)
})

test('切换工作台或从历史入口定位工作项时，宿主重建外壳', () => {
  assert.match(read('WorkbenchFrame.vue'), /:key="wb\.currentItem\.subjectId"/)
  const layout = fs.readFileSync(path.join(import.meta.dirname, '..', 'reactAnalysis', 'MainLayout.vue'), 'utf8')
  assert.match(layout, /<WorkbenchFrame[\s\S]*?:key="`\$\{workbenchDefinition\.id\}:\$\{workbenchSubjectId\}`"/)
  assert.match(layout, /:initial-subject-id="workbenchSubjectId"/)
  assert.match(layout, /@switch="\$emit\('switch-workbench', \$event\)"/)
})

test('默认队列按声明的筛选与列渲染，方向键移动选中', () => {
  const queue = read('WorkbenchQueue.vue')
  assert.match(queue, /role="listbox"/)
  assert.match(queue, /ArrowDown: \(\) => wb\.next\(\)/)
  assert.match(queue, /ArrowUp: \(\) => wb\.prev\(\)/)
  assert.match(queue, /v-for="\(filter, index\) in displayFilters"/)
  assert.match(queue, /v-for="column in columns"/)
  assert.match(queue, /@keydown="onKeydown"/)
  // 阶段筛选是骨架自带的控件：场景没有声明筛选时也必须可用，否则只有已结束项的工作台会是一座空城
  assert.doesNotMatch(queue, /v-if="filterDefs\.length"/)
  assert.match(queue, /<span>阶段<\/span>/)
})

test('平台表格的列宽常量与皮肤里的单元格内边距、列线一致', () => {
  // 固定列的下限 = 内容宽度 + PLATFORM_CELL_CHROME：内边距或列线改了而常量没跟上，固定列的内容就会被截。
  const rule = /\.wbq\.is-platform \.wbq-head span,\s*\.wbq\.is-platform \.wbq-cell \{([^}]*)\}/.exec(read('WorkbenchQueue.vue'))?.[1]
  assert.ok(rule, '没找到平台皮肤的单元格规则')
  const padding = /padding: \d+px (\d+)px;/.exec(rule)
  const line = /border-right: (\d+)px solid/.exec(rule)
  assert.equal(Number(padding[1]) * 2 + Number(line[1]), PLATFORM_CELL_CHROME)
})

test('队列优先场景先渲染全宽队列页，详情页用顶部图标下拉切换', () => {
  const frame = read('WorkbenchFrame.vue')
  assert.match(frame, /const showQueuePage = computed\(\(\) => queueFirst\.value && \(!detailOpen\.value \|\| !wb\.currentItem\)\)/)
  assert.match(frame, /:data-queue-page="showQueuePage \? '' : undefined"/)
  assert.match(frame, /class="wb-queue-topbar"/)
  assert.match(frame, /aria-label="工作项队列"[\s\S]*?Chevrons/)
  assert.match(frame, /class="wb-queue-pop is-top-dropdown"/)
  assert.match(frame, /@open="openDetail"/)
})

test('队列页离开时整页收缩进顶部的队列按钮', () => {
  const frame = read('WorkbenchFrame.vue')
  // 队列页是 Transition 的单个子元素；离开时绝对定位盖在详情页上收缩
  assert.match(frame, /<Transition name="wb-queue-page" @leave="shrinkQueuePage">\s*\n\s*<div v-if="showQueuePage" class="wb-queue-page">/)
  assert.match(frame, /<template v-if="!showQueuePage">/)
  assert.match(frame, /function shrinkQueuePage\(element, done\)/)
  // 目标点是详情页顶部的队列按钮（详情页渲染出来后才量得到），缩到按钮中心
  assert.match(frame, /bodyRef\.value\?\.querySelector\('\.wb-queue-toggle'\)/)
  assert.match(frame, /--wb-queue-shrink-x/)
  assert.match(frame, /--wb-queue-shrink-y/)
  // 显式 done：过渡结束或超时兜底都要摘掉队列页，不能卡在离开态
  assert.match(frame, /event\.propertyName === 'transform'\) finish\(\)/)
  assert.match(frame, /fallbackTimer = setTimeout\(finish, QUEUE_PAGE_SHRINK_MS \+ 160\)/)
  assert.match(frame, /\.wb-queue-page-leave-active\s*\{[^}]*position: absolute;[^}]*inset: 0;/)
  assert.match(frame, /\.wb-queue-page-leave-active\.is-shrinking\s*\{[^}]*transition: transform 280ms[^}]*transform: translate\(var\(--wb-queue-shrink-x, 0px\), var\(--wb-queue-shrink-y, 0px\)\) scale\(0\.04\)/)
  assert.match(frame, /prefers-reduced-motion: reduce/)
})

test('侧栏的工作台入口只来自注册表，声明 adminOnly 的工作台仅管理员可见', () => {
  const sidebar = fs.readFileSync(path.join(import.meta.dirname, '..', 'AssistantSidebar.vue'), 'utf8')
  assert.match(sidebar, /import \{ listWorkbenches \} from '\.\/workbench\/workbenchRegistry\.js'/)
  // 侧栏对注册表结果按 adminOnly 过滤，口径与设置菜单一致（isAdminUser）。
  // 场景包不写死项目判断：可见性由定义声明 adminOnly + 侧栏统一过滤实现。
  assert.match(sidebar, /const workbenches = computed\(\(\) => listWorkbenches\(\)\.filter\(workbench => !workbench\.adminOnly \|\| isAdmin\.value\)\)/)
  assert.match(sidebar, /v-for="workbench in workbenches"[\s\S]*?\{ type: 'workbench', workbenchId: workbench\.id \}/)
})
