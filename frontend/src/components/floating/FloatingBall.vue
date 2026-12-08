<template>
  <button
    ref="ballRef"
    type="button"
    class="floating-ball"
    :class="{ running, dragging }"
    :style="ballStyle"
    :title="title"
    :aria-label="title"
    @pointerdown="startDrag"
    @click="handleClick"
  >
    <slot name="icon"><MessageCircle :size="27" aria-hidden="true" /></slot>
    <slot name="badge" />
    <span class="ball-label">{{ label }}</span>
  </button>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { MessageCircle } from 'lucide-vue-next'
import { clampBallPosition, dragBallPosition, isSamePosition } from './floatingBall.js'

// 可拖动的浮球：按住拖动超过阈值才算拖动（松手后紧跟的 click 不触发打开），否则按点击处理。
// 位置由持有方给入并在拖动中经 update:position 回写；松手与窗口尺寸变化时发 moved，由持有方决定是否持久化。
const props = defineProps({
  label: { type: String, default: '' },
  title: { type: String, default: '' },
  running: { type: Boolean, default: false },
  // { x, y }：距视口右侧与底部的偏移。
  position: { type: Object, required: true }
})
const emit = defineEmits(['update:position', 'moved', 'activate'])

const ballRef = ref(null)
const dragging = ref(false)
let start = null
let suppressClick = false

const ballStyle = computed(() => ({ right: `${props.position.x}px`, bottom: `${props.position.y}px` }))

function handleClick() {
  if (suppressClick) { suppressClick = false; return }
  emit('activate')
}
function viewport() {
  const size = ballRef.value?.getBoundingClientRect()
  return { ballWidth: size?.width, ballHeight: size?.height }
}
function startDrag(event) {
  if (event.button !== 0) return
  start = { x: event.clientX, y: event.clientY, right: props.position.x, bottom: props.position.y, moved: false }
  dragging.value = false
  window.addEventListener('pointermove', drag)
  window.addEventListener('pointerup', stopDrag, { once: true })
}
function drag(event) {
  if (!start) return
  const next = dragBallPosition(start, event, viewport())
  if (!next) return
  if (!start.moved) {
    start.moved = true
    dragging.value = true
    ballRef.value?.setPointerCapture(event.pointerId)
  }
  emit('update:position', next)
}
function stopDrag() {
  suppressClick = start?.moved === true
  dragging.value = false
  start = null
  window.removeEventListener('pointermove', drag)
  if (suppressClick) emit('moved')
}
// 窗口变小后浮球可能落在视口外：夹回可见范围，位置确实变了才通知持有方保存。
function keepInView() {
  const next = clampBallPosition(props.position.x, props.position.y, viewport())
  if (isSamePosition(next, props.position)) return
  emit('update:position', next)
  emit('moved')
}

onMounted(() => { window.addEventListener('resize', keepInView) })
onBeforeUnmount(() => {
  window.removeEventListener('pointermove', drag)
  window.removeEventListener('resize', keepInView)
})
</script>

<style scoped>
.floating-ball { pointer-events: auto; position: fixed; width: 62px; height: 62px; border: 0; border-radius: 50%; background: linear-gradient(145deg, #347ecc, #2363a7); color: white; cursor: grab; box-shadow: 0 5px 20px #1a578d45; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 1px; touch-action: none; user-select: none; transition: box-shadow .18s; }
.floating-ball:hover { box-shadow: 0 7px 25px #1a578d66; }
.floating-ball.dragging { cursor: grabbing; transition: none; }
.floating-ball.running { background: linear-gradient(145deg, #248f9e, #236b96); }
.ball-label { font-size: 11px; line-height: 1; }
</style>
