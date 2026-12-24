import { shallowReactive } from 'vue'

// 以实际换行后的边框高度重新排层，字体加载和容器缩放也会触发更新。
export function useCalloutHeights() {
  const heights = shallowReactive(new Map())
  const observer = new ResizeObserver(entries => {
    for (const { target } of entries) {
      if (target.isConnected) heights.set(target.dataset.calloutId, target.offsetHeight)
    }
  })
  const vMeasureCallout = {
    mounted(el) {
      observer.observe(el, { box: 'border-box' })
    },
    unmounted(el) {
      observer.unobserve(el)
      heights.delete(el.dataset.calloutId)
    },
  }
  return { heights, vMeasureCallout }
}
