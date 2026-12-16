import { computed, inject, nextTick, onScopeDispose, ref, watch } from 'vue'
import { fmtDayClock } from './jiangsuWorkOrderTimeline.js'
import { WORKBENCH_CONTEXT } from '../workbench/useWorkbench.js'
import { surfaceFor } from '../workbench/workbenchSurface.js'

// Share a draft with the exact queue row only, never by a global business ID.
const drafts = new WeakMap()
// 过期通知按业务对象登记：已打开的业务表单（独立表单副本）提交前也要能查到。
const staleVersions = new Map()

export function staleVersionFor(subject) {
  const entry = staleVersions.get(String(subject ?? ''))
  return entry == null ? null : entry
}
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
  const noteVersion = ref('')
  const previous = ref('')
  const status = ref('')
  const carried = ref('')
  const carriedVersion = ref('')
  const lastDraft = ref(null)
  const stale = ref(null)
  const outcome = ref('')
  const action = computed(() => {
    const item = wb.currentItem
    if (!live.value || !item?.reviewId || stale.value) return ''
    // 事件没有人工反馈入口：AI 草稿由人带进归档的「审核意见」，提交即归档。
    if (item.row?.actions?.archive) return '归档意见'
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
    if (stale.value) {
      status.value = '页面审核版本落后，已暂停草稿带入；请刷新工作台后重新确认'
      return
    }
    if (note.value && noteVersion.value !== version.value) {
      // AI 草稿绑定生成时的完整版本：过期后移入只读“上一版草稿”，
      // 不允许把旧意见重新标成新版草稿。
      previous.value = note.value
      note.value = ''
      noteVersion.value = ''
      status.value = '旧版意见草稿已失效，仅保留在上一版区域；请等待当前版本的新意见'
      return
    }
    if (!action.value || !note.value) return
    carried.value = note.value
    carriedVersion.value = version.value
    lastDraft.value = { text: note.value, version: version.value }
    status.value = '打开顶部队列，在当前行核对并提交' + action.value
  }
  function markStale(info) {
    if (!info || info.subject !== subject || !live.value) return
    const pageVersion = Number(String(version.value).split(':')[1])
    if (Number.isFinite(info.current_version) && Number.isFinite(pageVersion)
        && pageVersion >= info.current_version) return  // 已刷新到有效版本
    stale.value = { page_version: info.page_version ?? null,
      current_version: info.current_version ?? null }
    if (info.current_version != null) {
      staleVersions.set(String(subject), Number(info.current_version))
    }
    if (note.value) {
      previous.value = note.value
      note.value = ''
      noteVersion.value = ''
    }
    carried.value = ''
    carriedVersion.value = ''
    lastDraft.value = null
    revision.value++
    status.value = '页面审核版本落后，已暂停草稿带入；请刷新工作台后重新确认'
    receipt.value = '页面审核版本落后（页面 v' + (info.page_version ?? '?') + '，服务端 v'
      + (info.current_version ?? '?') + '）：已暂停草稿带入，请刷新后继续'
  }
  function human(point, { keepDraftText = false } = {}) {
    carried.value = ''
    carriedVersion.value = ''
    if (!keepDraftText) lastDraft.value = null
    revision.value++
    highlighted.value = (point?.nodes || []).map(nodeKey)
    selection.value = point?.nodes?.length ? point.nodes.map(describe).join('; ').slice(0, 300)
      : point?.at ? String(point.at) : span(viewRange.value)
    status.value = '已改选，下一次提问将带入当前选区'
    // 用户改选放弃旧草稿；审核版本变化时保留手写文本（keepDraftText）。
    if (!keepDraftText && note.value) previous.value = note.value
    if (!keepDraftText) note.value = ''
  }
  function toggle() {
    following.value = !following.value
    revision.value++
    status.value = following.value ? '已恢复跟随，请重新发起定位' : '已接管，智能体不会切换视图'
  }
  function clear({ keepDraftText = false } = {}) {
    showEvents.value = false
    zoomChoice.value = null
    human(null, { keepDraftText })
    selection.value = ''
    if (!keepDraftText) previous.value = ''
    status.value = keepDraftText
      ? '审核版本已变化，请核对最新详情'
      : '已清除标注并恢复默认视野'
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
    if (stale.value) {
      report(command, '页面审核版本落后，未应用')
      return receiptOf(command, 'stale', '页面审核版本落后，请刷新后继续')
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
      noteVersion.value = command.note ? command.version : ''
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
  // 队列自动刷新会替换当前对象并重建协作绑定：新绑定挂载时若页面版本已达到
  // 过期通知登记的服务端版本，说明刷新已完成，恢复带入能力并提示。
  {
    const known = staleVersionFor(subject)
    const pageVersion = Number(String(version.value).split(':')[1])
    if (known != null && Number.isFinite(pageVersion) && pageVersion >= known) {
      // 保留登记：刷新会重建协作绑定，旧断点仍在，重建后继续按该版本
      // 阻断打开中的旧表单，并让新绑定展示“已刷新”提示。
      status.value = '已刷新到最新审核版本，可以继续带入草稿'
    }
  }
  const binding = { subject, snapshot, apply, markStale, tool: 'jiangsu_smart_event_workspace' }
  slot.value = binding
  watch([() => wb.currentItem, carried, live, version, lastDraft], ([item, text, active], _, cleanup) => {
    if (!active || !item) return
    const draftSnapshot = lastDraft.value
    drafts.set(item, {
      // 预填文本只反映“当前仍有效”的带入；旧版草稿清空预填，
      // 但仍记录 staleDraft 用于识别并拒绝过期提交。
      text,
      staleDraft: draftSnapshot,
      confirmed(message) {
      if (slot.value !== binding || item.subjectId !== subject) return
      // 草稿带入限制：曾带入草稿且确认时版本已变化 → 拒绝；从未带入草稿
      // （人工直接通过/反馈）只更新回执，不得误报失败。
      const staleDraft = this.staleDraft
      if (staleDraft?.text && version.value !== staleDraft.version) {
        outcome.value = '审核版本已变化，草稿未带入；请刷新工作台后重新确认'
        carried.value = ''
        revision.value++
        return
      }
      outcome.value = message
      carried.value = ''
      lastDraft.value = null
      revision.value++
    } })
    cleanup(() => drafts.delete(item))
  }, { immediate: true, flush: 'sync' })
  watch(version, () => {
    carriedVersion.value = ''
    // 版本变化：AI 草稿移入只读“上一版草稿”，清空可再次带入的内容；
    // lastDraft 保留用于识别并拒绝旧的过期提交。
    if (note.value) {
      previous.value = note.value
      note.value = ''
      noteVersion.value = ''
    }
    clear({ keepDraftText: true })
    const pageVersion = Number(String(version.value).split(':')[1])
    const recovered = stale.value && Number.isFinite(stale.value.current_version)
      && Number.isFinite(pageVersion) && pageVersion >= stale.value.current_version
    if (!stale.value && Number.isFinite(pageVersion)) {
      // 页面自身换到更高版本时，打开中的旧表单同样按该版本拦截。
      const known = staleVersions.get(String(subject))
      if (known == null || pageVersion > known) staleVersions.set(String(subject), pageVersion)
    }
    if (recovered) {
      stale.value = null
      status.value = '已刷新到最新审核版本，可以继续带入草稿'
    } else {
      receipt.value = ''
    }
  }, { flush: 'sync' })
  onScopeDispose(() => { if (slot.value === binding) slot.value = null })
  return { following, toggle, human, marked, note, previous, status, clear, selection: selectionLabel, action, carry, live, outcome }
}
