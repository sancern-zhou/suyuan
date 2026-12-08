import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const readComponent = name => readFile(new URL(`./${name}`, import.meta.url), 'utf8')

test('agent platform renders accessible cards and emits mode selection', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.match(source, /v-for="agent in platformAgents"/)
  assert.match(source, /class="agent-grid"/)
  assert.match(source, /<button/)
  assert.match(source, /emit\('select', agent\.id\)/)
  assert.match(source, /运行中/)
  assert.match(source, /focus-visible/)
})

test('agent platform presents the real agent catalog as a portal grid', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.match(source, /class="terrain-lines"/)
  assert.match(source, /平台运行中/)
  assert.match(source, /\{\{ platformAgents\.length \}\}/)
  assert.match(source, /grid-template-columns: repeat\(3, minmax\(0, 1fr\)\)/)
  assert.match(source, /--lake-900: #07293b/)
  assert.match(source, /--teal-500: #14a0ae/)
  assert.match(source, /@media \(max-width: 820px\)/)
})

test('agent platform renders visible scheduled task entries and emits selection', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.match(source, /scheduledTasks:/)
  assert.match(source, /class="scheduled-task-grid"/)
  assert.match(source, /v-for="task in scheduledTasks"/)
  assert.match(source, /task\.workspace_entry\?\.title \|\| task\.name/)
  assert.match(source, /emit\('select-task', task\)/)
  assert.match(source, /暂无显示在工作区的定时任务/)
})

test('agent cards use clean surfaces without decorative side bars', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.doesNotMatch(source, /&::before/)
  assert.doesNotMatch(source, /inset: 0 auto 0 0/)
  assert.match(source, /class="agent-icon"/)
  assert.match(source, /agent\.iconPaths/)
})

test('scheduled tasks use a distinct two-column featured-card treatment', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.match(source, /\.scheduled-task-grid \{[\s\S]*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/)
  assert.match(source, /\.scheduled-task-card \{[\s\S]*linear-gradient\(120deg, var\(--lake-900\)/)
  assert.match(source, /class="task-ambient"/)
  assert.match(source, /class="task-badge"/)
})

test('scheduled tasks appear below the agent catalog', async () => {
  const source = await readComponent('AgentPlatform.vue')
  const taskPortalIndex = source.indexOf('class="portal-section task-portal"')
  const agentPortalIndex = source.indexOf('class="agent-groups"')

  assert.ok(taskPortalIndex >= 0)
  assert.ok(agentPortalIndex >= 0)
  assert.ok(agentPortalIndex < taskPortalIndex)
})

test('scene headings are primary sections without a nested container surface', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.doesNotMatch(source, /智能体入口/)
  assert.doesNotMatch(source, /基于当前项目配置提供的真实专业能力/)
  assert.match(source, /<h2 :id="`scene-\$\{scene\.id\}`">\{\{ scene\.name \}\}<\/h2>/)
  assert.doesNotMatch(source, /\.scene-section \{[^}]*border/)
  assert.doesNotMatch(source, /\.scene-section \{[^}]*background/)
  assert.doesNotMatch(source, /\.scene-section \{[^}]*padding/)
})

test('scene catalog follows the project scene order, not the shared catalog order', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.match(source, /projectConfig\.agentScenes/)
  // 项目声明顺序即展示顺序：按 sceneIds 逐个取场景；filter 只能做白名单、会丢项目排序。
  assert.match(source, /sceneIds\.map\(id => AGENT_SCENES\.find\(scene => scene\.id === id\)\)\.filter\(Boolean\)/)
  assert.doesNotMatch(source, /AGENT_SCENES\.filter\(scene => sceneIds\.includes/)
})

test('scene catalog applies project scene card overrides on top of the shared scenes', async () => {
  const source = await readComponent('AgentPlatform.vue')

  assert.match(source, /projectConfig\.agentSceneOverrides\?\.\[scene\.id\]/)
  // 场景名/简介/模式清单均可按项目覆盖，未覆盖字段回落共享场景目录。
  assert.match(source, /override\.name \? \{ name: override\.name \} : \{\}/)
  assert.match(source, /override\.description \? \{ description: override\.description \} : \{\}/)
  assert.match(source, /override\.modeIds\?\.length \? \{ modeIds: override\.modeIds \} : \{\}/)
})

test('empty chat resolves complete welcome copy from the selected agent catalog entry', async () => {
  const source = await readComponent('../ReActMessageList.vue')

  assert.match(source, /getAgentMode/)
  assert.match(source, /agentMode/)
  assert.match(source, /agent\.welcome/)
  assert.doesNotMatch(source, /大气环境智能分析与决策支持平台/)
})

test('welcome capabilities render as centered plain text instead of styled buttons', async () => {
  const source = await readComponent('../ReActMessageList.vue')

  assert.match(source, /<ul class="welcome-capabilities">/)
  assert.match(source, /<li[\s\S]*class="welcome-capability"/)
  assert.doesNotMatch(source, /<button[\s\S]*class="welcome-capability"/)
  assert.match(source, /\.welcome-capabilities[\s\S]*align-items: center/)
  assert.match(source, /\.welcome-capability[\s\S]*text-align: center/)
})

test('chat shows live task status and keeps final duration for the terminal state', async () => {
  const source = await readComponent('../ReActMessageList.vue')

  assert.match(source, /v-if="[^"]*getFinalDurationText\(message\)/)
  assert.match(source, /first_response_ms/)
  assert.match(source, /后开始回答/)
  assert.match(source, /class="task-progress-status"/)
  assert.match(source, /currentProgressStatus/)
  assert.match(source, /runningElapsedText/)
  assert.match(source, /currentProgressTip/)
  assert.doesNotMatch(source, /任务执行中，完成后显示总用时/)
})
