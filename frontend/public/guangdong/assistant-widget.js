// 智能体浮球宿主加载脚本（frontend/public/guangdong/assistant-widget.js）。
// 由统一入口网关 nginx sub_filter 注入运维平台页面 </body> 前（原生 JS、无依赖，
// 不进 vite bundle）。职责：
//   1. 判断当前页面是否适合显示浮球：仅顶层窗口、非智能体平台页面（/suyuan）、
//      非运维平台登录页（/Home/LogOn）；
//   2. 创建指向 /suyuan/guangdong/widget.html 的隐藏 iframe 并等待其鉴权结果；
//   3. 按 widget 的 postMessage 显示浮球（折叠态）/ 展开面板（放大 iframe）/
//      收起 / 移除。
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
  var state = 'booting' // booting -> collapsed -> expanded；hide/导航兜底 -> removed
  var iframe = null
  var onHostResize = null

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

  function createIframe() {
    iframe = document.createElement('iframe')
    iframe.src = WIDGET_PATH
    iframe.title = '智能体'
    iframe.style.cssText = 'position:fixed;right:' + MARGIN + 'px;bottom:' + MARGIN + 'px;' +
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
    if (!iframe) createIframe()
    if (state === 'removed') return
    iframe.style.visibility = 'visible'
    if (state === 'booting') applySize(COLLAPSED)
    state = 'collapsed'
  }

  function expand() {
    if (!iframe || state === 'removed') return
    applySize(expandedSize())
    onHostResize = function () { if (state === 'expanded') applySize(expandedSize()) }
    window.addEventListener('resize', onHostResize)
    state = 'expanded'
  }

  function collapse() {
    if (!iframe || state === 'removed') return
    if (onHostResize) { window.removeEventListener('resize', onHostResize); onHostResize = null }
    applySize(COLLAPSED)
    state = 'collapsed'
  }

  function remove() {
    if (onHostResize) { window.removeEventListener('resize', onHostResize); onHostResize = null }
    if (iframe) { iframe.remove(); iframe = null }
    state = 'removed'
  }

  window.addEventListener('message', function (event) {
    if (event.origin !== window.location.origin) return
    var data = event.data
    if (!data || typeof data.type !== 'string' || data.type.indexOf('suyuan-widget:') !== 0) return
    if (data.type === 'suyuan-widget:show') show()
    else if (data.type === 'suyuan-widget:hide') remove()
    else if (data.type === 'suyuan-widget:expand') expand()
    else if (data.type === 'suyuan-widget:collapse') collapse()
  })

  createIframe()
}())
