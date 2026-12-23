// 运行中追加消息的投递语义（对齐 ZCode requestedDelivery/admittedDelivery）。
// 纯函数便于 node --test 直测；组件层只负责渲染与事件绑定。
import { accountStateKey } from '../auth/accountSession.js'
import { projectConfig } from '../config/projectConfig.js'

// 与后端 backend/app/agent/runtime/steering.py 的共享默认保持一致：
// assistant/office 支持把输入「引导」进正在运行的一轮（steer），其余模式默认只能排队。
// 项目可在 frontend.steerable_followup_modes 声明额外场景模式（须与
// backend.steerable_modes 同步）；未声明时行为与原先完全一致。
export const STEERABLE_FOLLOWUP_MODES = Object.freeze(['assistant', 'office'])

export function steerableFollowupModes() {
  const declared = projectConfig.steerableFollowupModes || []
  return [...new Set([...STEERABLE_FOLLOWUP_MODES, ...declared])]
}

export const FOLLOWUP_DELIVERY = Object.freeze({
  GUIDE: 'guide',
  QUEUE: 'queue'
})

const PREFERENCE_PREFIX = 'followup-mode'

export function isSteerableMode(mode) {
  return steerableFollowupModes().includes(mode)
}

/** 未设置偏好时的模式默认：可 steer 的模式默认「引导」，其余默认「排队」。 */
export function defaultFollowupMode(mode) {
  return isSteerableMode(mode) ? FOLLOWUP_DELIVERY.GUIDE : FOLLOWUP_DELIVERY.QUEUE
}

function normalizePreference(value) {
  return value === FOLLOWUP_DELIVERY.GUIDE || value === FOLLOWUP_DELIVERY.QUEUE
    ? value
    : null
}

/** 读取用户对某模式「运行中发送」的偏好；未登录或未设置时返回 null。 */
export function readFollowupPreference(mode, storage = globalThis.localStorage) {
  const key = accountStateKey(projectConfig.project.id, `${PREFERENCE_PREFIX}:${mode}`)
  if (!key || !storage) return null
  try {
    return normalizePreference(storage.getItem(key))
  } catch {
    return null
  }
}

/** 写入偏好（下一轮生效）；未登录时静默跳过。 */
export function writeFollowupPreference(mode, value, storage = globalThis.localStorage) {
  const key = accountStateKey(projectConfig.project.id, `${PREFERENCE_PREFIX}:${mode}`)
  const normalized = normalizePreference(value)
  if (!key || !storage || !normalized) return false
  try {
    storage.setItem(key, normalized)
    return true
  } catch {
    return false
  }
}

/**
 * 解析本次发送的实际投递方式。
 * - preference 缺省（未登录/未设置）回落到模式默认
 * - modifierPressed（Ctrl/Cmd+Enter）临时反转默认：引导 ↔ 排队
 */
export function resolveFollowupDelivery({ mode, preference = null, modifierPressed = false } = {}) {
  const base = normalizePreference(preference) || defaultFollowupMode(mode)
  if (!modifierPressed) return base
  return base === FOLLOWUP_DELIVERY.GUIDE ? FOLLOWUP_DELIVERY.QUEUE : FOLLOWUP_DELIVERY.GUIDE
}

const DELIVERY_LABEL = Object.freeze({
  [FOLLOWUP_DELIVERY.GUIDE]: '引导',
  [FOLLOWUP_DELIVERY.QUEUE]: '排队'
})

const DELIVERY_TITLE = Object.freeze({
  [FOLLOWUP_DELIVERY.GUIDE]: '引导当前任务',
  [FOLLOWUP_DELIVERY.QUEUE]: '排队发送'
})

function alternativeDelivery(delivery) {
  return delivery === FOLLOWUP_DELIVERY.GUIDE ? FOLLOWUP_DELIVERY.QUEUE : FOLLOWUP_DELIVERY.GUIDE
}

function shortcutLabel(isApplePlatform) {
  return isApplePlatform ? '⌘ + Enter' : 'Ctrl + Enter'
}

/**
 * 发送按钮呈现：未运行时是「发送」；运行中按投递方式给「引导 / 排队」，
 * 并在 title 里提示修饰键切换为另一种方式（对齐 ZCode chat.followup.*）。
 */
export function sendButtonPresentation({
  running = false,
  mode = 'assistant',
  preference = null,
  modifierPressed = false,
  isApplePlatform = false
} = {}) {
  if (!running) {
    return { delivery: null, label: '发送', title: '发送 (Enter)', ariaLabel: '发送消息' }
  }

  // 不可 steer 的模式下，修饰键也无法产出 guide：引导一律降级为排队。
  const rawDelivery = resolveFollowupDelivery({ mode, preference, modifierPressed })
  const delivery = rawDelivery === FOLLOWUP_DELIVERY.GUIDE && !isSteerableMode(mode)
    ? FOLLOWUP_DELIVERY.QUEUE
    : rawDelivery
  const alternate = alternativeDelivery(delivery)
  const alternateLabel = isSteerableMode(mode)
    ? DELIVERY_TITLE[alternate]
    : null
  const shortcut = shortcutLabel(isApplePlatform)

  return {
    delivery,
    label: DELIVERY_LABEL[delivery],
    title: alternateLabel
      ? `${DELIVERY_TITLE[delivery]} (${shortcut} ${alternateLabel})`
      : `${DELIVERY_TITLE[delivery]} (Enter)`,
    ariaLabel: `${DELIVERY_TITLE[delivery]}`
  }
}

/** 队列暂停原因文案（对齐 ZCode chat.queue.paused.*）。 */
export function queuePausedText(reason) {
  if (reason === 'stopped') return '由于你中断了当前响应，队列已暂停'
  if (reason === 'error') return '由于当前响应出错，队列已暂停（内容未丢失）'
  return '队列已暂停'
}
