import { computed, inject, nextTick, onScopeDispose, ref, watch } from 'vue'
import { fmtDayClock } from './jiangsuWorkOrderTimeline.js'
import { WORKBENCH_CONTEXT } from '../workbench/useWorkbench.js'
import { surfaceFor } from '../workbench/workbenchSurface.js'

// Share a draft with the exact queue row only, never by a global business ID.
const drafts = new WeakMap()
export function reviewDraft(item) {
  return drafts.get(item)?.text || ''
}
export function reportReview(item, text) {
  drafts.get(item)?.confirmed(text)
  drafts.delete(item)
}

const hour = 3600000
const nodeKey = node => String(node.id)
const describe = node => [nodeKey(node), node.at, node.title].join(' | ').slice(0, 180)
const span = view => view ? [view.start, view.end].join(' – ') : ''
const instanceId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  value => value.toString(16).padStart(2, '0')).join('')

export function planView(events, range, command) {
  if (!Array.isArray(command.nodes) || command.nodes.length > 2 ||
      typeof command.note !== 'string' || command.note.length > 500) return { error: '指令无效' }
  const nodes = command.nodes.map(id => events.find(node => nodeKey(node) === id))
  if (nodes.some(node => !node)) return { error: '未找到指定节点' }
  let window = command.window
  if (!window && nodes.length && range) {
    const times = nodes.map(node => node.at)
    window = [Math.max(range.start, Math.min(...times) - hour), Math.min(range.end, Math.max(...times) + hour)]
    // 流转记录可能晚于监测窗口。保留原视野，单独标注这些节点。
    if (window[0] >= window[1]) window = null
  }
  if (window && (!range || !Array.isArray(window) || window.length !== 2 ||
      !window.every(Number.isSafeInteger) || window[0] < range.start ||
      window[1] > range.end || window[0] >= window[1])) return { error: '时间窗超出可用证据范围' }
  return { nodes, zoom: window && { start: window[0], end: window[1] } }
}

export function useTimelineCollaboration(timeline, wb = inject(WORKBENCH_CONTEXT, null)) {
  if (!wb) return null
  const { events, range, viewRange, zoomChoice, showEvents } = timeline
  const slot = surfaceFor(wb)
  const instance = instanceId()
  const subject = wb.currentItem.subjectId
  const live = computed(() => !wb.error && wb.position > 0 && wb.currentItem?.subjectId === subject)
  const version = computed(() => {
    const item = wb.currentItem
    const record = item?.row || item?.review
    return [item?.reviewId, record?.review_version, record?.review_state].join(':').slice(0, 100)
  })
  const revision = ref(0)
  const following = ref(true)
  const receipt = ref('')
  const selection = ref('')
  const highlighted = ref([])
  const selectionLabel = computed(() => {
    const labels = highlighted.value.map(id => events.value.find(node => nodeKey(node) === id))
      .filter(Boolean).map(node => fmtDayClock(node.at) + ' ' + node.title)
    if (labels.length) return labels.join(' · ')
    if (selection.value && Number.isFinite(Number(selection.value))) return fmtDayClock(Number(selection.value))
    return selection.value && viewRange.value
      ? fmtDayClock(viewRange.value.start) + ' 至 ' + fmtDayClock(viewRange.value.end) : ''
  })
  const note = ref('')
  const previous = ref('')
  const status = ref('')
  const carried = ref('')
  const carriedVersion = ref('')
  const outcome = ref('')
  const action = computed(() => {
    const item = wb.currentItem
    if (!live.value || !item?.reviewId) return ''
    if (item.row?.actions?.feedback) return '事件反馈'
    if (item.review?.review_state === 'awaiting_review' && item.review.review_version) return '不通过原因'
    return ''
  })
  const seen = new Set()
  const marked = nodes => nodes.some(node => highlighted.value.includes(nodeKey(node)))
  const snapshot = () => ({
    instance, revision: revision.value, version: version.value, following: following.value && live.value,
    window: span(viewRange.value), selection: selection.value, receipt: [outcome.value, receipt.value].filter(Boolean).join(' | ').slice(0, 600),
    nodes: events.value.filter(node => node.id && Number.isFinite(node.at))
      .sort((a, b) => Number(marked([b])) - Number(marked([a])) || Number(b.core) - Number(a.core))
      .slice(0, 24).map(describe)
  })
  function carry() {
    if (!action.value || !note.value) return
    carried.value = note.value
    carriedVersion.value = version.value
    status.value = '打开顶部队列，在当前行核对并提交' + action.value
  }
  function human(point) {
    carried.value = ''
    carriedVersion.value = ''
    revision.value++
    highlighted.value = (point?.nodes || []).map(nodeKey)
    selection.value = point?.nodes?.length ? point.nodes.map(describe).join('; ').slice(0, 300)
      : point?.at ? String(point.at) : span(viewRange.value)
    status.value = '已改选，下一次提问将带入当前选区'
    if (note.value) previous.value = note.value
    note.value = ''
  }
  function toggle() {
    following.value = !following.value
    revision.value++
    status.value = following.value ? '已恢复跟随，请重新发起定位' : '已接管，智能体不会切换视图'
  }
  function clear() {
    showEvents.value = false
    zoomChoice.value = null
    human(null)
    selection.value = ''
    previous.value = ''
    status.value = '已清除标注并恢复默认视野'
  }
  function report(command, text) {
    status.value = text
    receipt.value = [command.request, text, selection.value, span(viewRange.value)].join(' | ').slice(0, 600)
  }
  function receiptOf(command, status, reason, extra = {}) {
    return {
      status,
      reason,
      nodes: extra.nodes || [],
      window: extra.window || null,
      note_shown: extra.note_shown === true,
      instance: command.instance,
      revision: command.revision,
      version: command.version
    }
  }
  async function apply(command) {
    if (command.instance !== instance || command.subject !== subject || !command.request ||
        seen.has(command.request) || slot.value !== binding) return null
    seen.add(command.request)
    if (seen.size > 128) seen.delete(seen.values().next().value)
    if (!live.value) {
      report(command, '当前项不在有效队列，未应用')
      return receiptOf(command, 'stale', '当前工作项不在有效队列')
    }
    if (!following.value) {
      report(command, '用户已接管，未应用')
      return receiptOf(command, 'rejected', '用户已接管视图')
    }
    if (command.revision !== revision.value || command.version !== version.value ||
        wb.currentItem?.subjectId !== subject) {
      report(command, '选区或审核版本已变更，未应用')
      return receiptOf(command, 'stale', '选区或审核版本已变更')
    }
    const plan = planView(events.value, range.value, command)
    if (plan.error) {
      report(command, plan.error)
      return receiptOf(command, 'not_found', plan.error)
    }
    if (plan.zoom) {
      zoomChoice.value = plan.zoom
      if (!plan.nodes.length) {
        selection.value = span(plan.zoom)
        highlighted.value = []
      }
    }
    if (plan.nodes.length) {
      showEvents.value = true
      highlighted.value = plan.nodes.map(nodeKey)
      selection.value = plan.nodes.map(describe).join('; ').slice(0, 300)
    }
    if (plan.nodes.length || plan.zoom || command.note) {
      carried.value = ''
      if (note.value) previous.value = note.value
      note.value = command.note
    }
    await nextTick()
    if (slot.value !== binding || revision.value !== command.revision) {
      return receiptOf(command, 'stale', '应用过程中选区已变更')
    }
    report(command, '视图已更新，未提交业务操作')
    return receiptOf(command, 'applied', '视图已更新，未提交业务操作', {
      nodes: plan.nodes.map(node => nodeKey(node)),
      window: plan.zoom ? [plan.zoom.start, plan.zoom.end] : null,
      note_shown: Boolean(command.note)
    })
  }
  const binding = { subject, snapshot, apply, tool: 'jiangsu_smart_event_workspace' }
  slot.value = binding
  watch([() => wb.currentItem, carried, live, version], ([item, text, active], _, cleanup) => {
    if (!active || !item) return
    drafts.set(item, { text, version: carriedVersion, confirmed(message) {
      if (slot.value !== binding || item.subjectId !== subject) return
      // 草稿带入限制：确认时的审核版本必须仍是带入时的那一版；
      // 页面停留在旧版本（或草稿已失效）时不得带入业务表单。
      if (!this.version.value || version.value !== this.version.value) {
        outcome.value = '审核版本已变化，草稿未带入；请刷新工作台后重新确认'
        carried.value = ''
        revision.value++
        return
      }
      outcome.value = message
      carried.value = ''
      revision.value++
    } })
    cleanup(() => drafts.delete(item))
  }, { immediate: true, flush: 'sync' })
  watch(version, () => {
    carriedVersion.value = ''
    clear()
    receipt.value = ''
    status.value = '审核版本已变化，请核对最新详情'
  }, { flush: 'sync' })
  onScopeDispose(() => { if (slot.value === binding) slot.value = null })
  return { following, toggle, human, marked, note, previous, status, clear, selection: selectionLabel, action, carry, live, outcome }
}
