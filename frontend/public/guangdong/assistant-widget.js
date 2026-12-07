// 智能体浮球宿主加载脚本（frontend/public/guangdong/assistant-widget.js）。
// 由统一入口网关 nginx sub_filter 注入运维平台页面 </body> 前（原生 JS、无依赖，
// 不进 vite bundle）。职责：
//   1. 判断当前页面是否适合显示浮球：仅顶层窗口、非智能体平台页面（/suyuan）、
//      非运维平台登录页（/Home/LogOn）；
//   2. 创建指向 /suyuan/guangdong/widget.html 的隐藏 iframe 并等待其鉴权结果；
//   3. 按 widget 的 postMessage 显示浮球（折叠态）/ 展开面板（放大 iframe）/
//      收起 / 移除；
//   4. 协调浮球拖动：折叠态 iframe 只有 90×90，拖出边界后指针事件无法进入
//      iframe，因此拖动开始时把 iframe 临时铺满视口（完全透明），由 widget 在
//      全视口内接管拖拽，松手回传落点后缩回并把位置持久化到 localStorage。
// iframe 内部是完整 Vue 应用（frontend/guangdong/widget.html 入口），与运维平台
// 页面的样式和脚本完全隔离；两者同源，登录态与主站 /suyuan/ 共享。
// 会话过期兜底：widget 内部 401 后 authFetch 会导航 iframe 离开 widget 页面，
// load 监听发现导航即移除 iframe，绝不让运维平台页面被 iframe 内的跳转劫持。
;(function () {
  'use strict'
  if (window.top !== window) return
  var path = window.location.pathname
  if (path === '/suyuan' || path.indexOf('/suyuan/') === 0) return
  if (/\/Home\/LogOn/i.test(path)) return

  var WIDGET_PATH = '/suyuan/guangdong/widget.html'
  var COLLAPSED = { width: 90, height: 90 }
  var EXPANDED_MAX = { width: 446, height: 760 }
  var MARGIN = 8
  // 折叠 iframe 内球的固定内边距（与 AssistantWidgetHost.vue 的
  // COLLAPSED_INSET 保持一致），拖动落点换算与之一一对应。
  var BALL_INSET = { right: 12, bottom: 14 }
  var POSE_KEY = 'suyuan-guangdong:assistant-widget-pose'
  var state = 'booting' // booting -> collapsed -> expanded；drag 期间为 'dragging'
  var iframe = null
  var dragTimer = null
  var pose = { right: MARGIN, bottom: MARGIN } // 折叠态 iframe 相对视口右下角

  function clampInt(value, min, max) {
    return Math.max(min, Math.min(max, Math.round(value)))
  }

  function loadPose() {
    try {
      var saved = JSON.parse(window.localStorage.getItem(POSE_KEY) || 'null')
      if (saved && isFinite(saved.right) && isFinite(saved.bottom)) {
        pose = { right: Number(saved.right), bottom: Number(saved.bottom) }
      }
    } catch { /* 位置损坏时使用默认右下角 */ }
    clampPose()
  }

  function savePose() {
    try {
      window.localStorage.setItem(POSE_KEY, JSON.stringify(pose))
    } catch { /* 隐私模式等场景忽略 */ }
  }

  function clampPose() {
    pose.right = clampInt(pose.right, 0, Math.max(0, window.innerWidth - COLLAPSED.width))
    pose.bottom = clampInt(pose.bottom, 0, Math.max(0, window.innerHeight - COLLAPSED.height))
  }

  function expandedSize() {
    return {
      width: Math.min(EXPANDED_MAX.width, window.innerWidth - MARGIN * 3),
      height: Math.min(EXPANDED_MAX.height, window.innerHeight - MARGIN * 3)
    }
  }

  function applySize(size) {
    iframe.style.width = size.width + 'px'
    iframe.style.height = size.height + 'px'
  }

  function applyCollapsedPose() {
    clampPose()
    iframe.style.left = 'auto'
    iframe.style.top = 'auto'
    iframe.style.right = pose.right + 'px'
    iframe.style.bottom = pose.bottom + 'px'
    applySize(COLLAPSED)
  }

  function applyExpanded() {
    iframe.style.left = 'auto'
    iframe.style.top = 'auto'
    iframe.style.right = MARGIN + 'px'
    iframe.style.bottom = MARGIN + 'px'
    applySize(expandedSize())
  }

  function createIframe() {
    iframe = document.createElement('iframe')
    iframe.src = WIDGET_PATH
    iframe.title = '智能体'
    iframe.style.cssText = 'position:fixed;right:' + pose.right + 'px;bottom:' + pose.bottom + 'px;' +
      'width:' + COLLAPSED.width + 'px;height:' + COLLAPSED.height + 'px;border:0;' +
      'background:transparent;z-index:2147483000;visibility:hidden;' +
      'transition:width .18s ease,height .18s ease'
    iframe.addEventListener('load', onIframeLoad)
    document.body.appendChild(iframe)
  }

  function onIframeLoad() {
    // 首次加载与后续导航都会触发；widget 内部 401 清会话后会 assign 到 /login，
    // 此时 iframe 已不可用，整体移除（页面下一次导航会重新引导）。
    try {
      var current = iframe.contentWindow.location
      if (current.pathname.indexOf(WIDGET_PATH) !== 0) remove()
    } catch {
      // contentWindow 不可访问（理论上同源不会发生）：按移除处理
      remove()
    }
  }

  function show() {
    if (state === 'removed') return
    if (!iframe) createIframe()
    iframe.style.visibility = 'visible'
    if (state === 'booting') applyCollapsedPose()
    state = 'collapsed'
  }

  function expand() {
    if (!iframe || state === 'removed' || state === 'dragging') return
    applyExpanded()
    state = 'expanded'
  }

  function collapse() {
    if (!iframe || state === 'removed' || state === 'dragging') return
    applyCollapsedPose()
    state = 'collapsed'
  }

  // ---- 拖动协调 ----
  function beginDrag() {
    if (!iframe || state === 'removed' || state === 'dragging') return
    if (dragTimer) clearTimeout(dragTimer)
    // 兜底：widget 未按时回传落点（iframe 内异常等）时强制恢复折叠态，避免
    // 透明全屏 iframe 长时间挡住运维平台页面。
    dragTimer = setTimeout(function () { finishDrag({}) }, 20000)
    iframe.style.transition = 'none'
    iframe.style.left = '0px'
    iframe.style.top = '0px'
    iframe.style.right = 'auto'
    iframe.style.bottom = 'auto'
    iframe.style.width = window.innerWidth + 'px'
    iframe.style.height = window.innerHeight + 'px'
    state = 'dragging'
    try {
      iframe.contentWindow.postMessage({ type: 'suyuan-widget:drag-begin-ack' }, window.location.origin)
    } catch { /* 忽略 */ }
  }

  function finishDrag(data) {
    if (!iframe || state !== 'dragging') return
    if (dragTimer) { clearTimeout(dragTimer); dragTimer = null }
    if (isFinite(data.x) && isFinite(data.y)) {
      // widget 回传的是球在视口中的 right/bottom，换算成折叠 iframe 的位置。
      pose.right = Number(data.x) - BALL_INSET.right
      pose.bottom = Number(data.y) - BALL_INSET.bottom
      clampPose()
      savePose()
    }
    iframe.style.transition = 'width .18s ease,height .18s ease'
    applyCollapsedPose()
    state = 'collapsed'
  }

  function remove() {
    if (dragTimer) { clearTimeout(dragTimer); dragTimer = null }
    if (iframe) { iframe.remove(); iframe = null }
    state = 'removed'
  }

  window.addEventListener('message', function (event) {
    if (event.origin !== window.location.origin) return
    var data = event.data
    if (!data || typeof data.type !== 'string' || data.type.indexOf('suyuan-widget:') !== 0) return
    if (data.type === 'suyuan-widget:show') show()
    else if (data.type === 'suyuan-widget:hide') remove()
    else if (data.type === 'suyuan-widget:drag-begin') beginDrag()
    else if (data.type === 'suyuan-widget:drag-end') finishDrag(data)
    else if (data.type === 'suyuan-widget:expand') expand()
    else if (data.type === 'suyuan-widget:collapse') collapse()
  })

  window.addEventListener('resize', function () {
    if (!iframe) return
    if (state === 'expanded') applyExpanded()
    else if (state === 'collapsed') applyCollapsedPose()
  })

  loadPose()
  createIframe()
}())
