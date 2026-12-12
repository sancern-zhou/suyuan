// 浮球共用的纯逻辑：把位置夹在视口内。不依赖 Vue，视口尺寸由调用方传入，便于 node --test 直测。
export const BALL_MARGIN = 8
export const BALL_SIZE = 62
// 拖动位移小于这个像素数时不算拖动，松手仍按点击处理。
export const DRAG_THRESHOLD = 5

export function clampBallPosition(x, y, viewport) {
  const width = viewport?.width ?? window.innerWidth
  const height = viewport?.height ?? window.innerHeight
  const ballWidth = viewport?.ballWidth || BALL_SIZE
  const ballHeight = viewport?.ballHeight || BALL_SIZE
  return {
    x: Math.max(BALL_MARGIN, Math.min(width - ballWidth - BALL_MARGIN, x)),
    y: Math.max(BALL_MARGIN, Math.min(height - ballHeight - BALL_MARGIN, y))
  }
}

// 拖动过程中按指针位移换算新的位置：浮球贴着视口右侧与底部，向右下拖动是减小偏移。
export function dragBallPosition(start, event, viewport) {
  const dx = event.clientX - start.x
  const dy = event.clientY - start.y
  if (!start.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return null
  return clampBallPosition(start.right - dx, start.bottom - dy, viewport)
}

export function isSamePosition(a, b) {
  return Boolean(a && b) && a.x === b.x && a.y === b.y
}
