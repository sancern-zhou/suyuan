import assert from 'node:assert/strict'
import test from 'node:test'
import { BALL_MARGIN, BALL_SIZE, clampBallPosition, dragBallPosition, isSamePosition } from './floatingBall.js'

const viewport = { width: 1280, height: 720, ballWidth: 62, ballHeight: 62 }

test('浮球位置夹在视口内：左上留出边距，右下不超出', () => {
  assert.deepEqual(clampBallPosition(-40, -40, viewport), { x: BALL_MARGIN, y: BALL_MARGIN })
  assert.deepEqual(clampBallPosition(5000, 5000, viewport), {
    x: viewport.width - viewport.ballWidth - BALL_MARGIN,
    y: viewport.height - viewport.ballHeight - BALL_MARGIN
  })
  assert.deepEqual(clampBallPosition(24, 180, viewport), { x: 24, y: 180 })
})

test('没有量到浮球尺寸时按默认尺寸计算', () => {
  assert.deepEqual(clampBallPosition(5000, 5000, { width: 400, height: 300 }), {
    x: 400 - BALL_SIZE - BALL_MARGIN,
    y: 300 - BALL_SIZE - BALL_MARGIN
  })
})

test('位移小于阈值不算拖动，不产生新位置', () => {
  const start = { x: 100, y: 100, right: 24, bottom: 180, moved: false }
  assert.equal(dragBallPosition(start, { clientX: 102, clientY: 103 }, viewport), null)
  // 拖过一次之后，中途回到起点附近仍算拖动，否则松手会被当成点击把浮窗打开。
  assert.deepEqual(
    dragBallPosition({ ...start, moved: true }, { clientX: 101, clientY: 100 }, viewport),
    { x: 23, y: 180 }
  )
})

test('拖动按指针位移换算：向右下拖是减小偏移，超出视口时夹回', () => {
  const start = { x: 100, y: 100, right: 200, bottom: 300, moved: true }
  assert.deepEqual(dragBallPosition(start, { clientX: 120, clientY: 130 }, viewport), { x: 180, y: 270 })
  assert.deepEqual(dragBallPosition(start, { clientX: 80, clientY: 70 }, viewport), { x: 220, y: 330 })
  const edge = { x: 100, y: 100, right: 24, bottom: 180, moved: false }
  assert.deepEqual(dragBallPosition(edge, { clientX: 130, clientY: 60 }, viewport), { x: BALL_MARGIN, y: 220 })
})

test('位置比较只在两个偏移都相同时为真', () => {
  assert.equal(isSamePosition({ x: 24, y: 180 }, { x: 24, y: 180 }), true)
  assert.equal(isSamePosition({ x: 24, y: 180 }, { x: 24, y: 181 }), false)
  assert.equal(isSamePosition(null, { x: 24, y: 180 }), false)
})
