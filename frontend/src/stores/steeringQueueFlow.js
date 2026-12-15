// 出队发送的统一目标校验（真实 store 的三个出队入口共用）。
// 纯逻辑，不依赖 Vue/接口模块，node --test 直测；store 层只做状态与网络。
import { projectConfig } from '../config/projectConfig.js'
import { pickQueuedSendMode, steeringWorkItemConflict } from './reactStoreSteering.js'

export const QUEUE_TARGET_CHANGED_TEXT =
  '目标工作项或审核版本已变化，这条排队消息已暂停发送；请核对当前对象后重新确认。'

/**
 * 出队前判定：send 才允许发请求；pause 表示目标失效，必须保留队列并提示。
 * currentWorkItem 来自会话状态上的当前工作项快照（工作台浮窗每轮同步）。
 */
export function resolveDequeuedSend(
  item,
  currentWorkItem,
  fallbackMode,
  workbenchModes = projectConfig.workbenchModes || []
) {
  const mode = pickQueuedSendMode(item, fallbackMode)
  // 工作台会话必须同时有提交快照与当前目标：缺任一都暂停（断线恢复、丢失
  // input_id、页面关闭等路径同样适用）；普通助手无工作项保持兼容。
  if (workbenchModes.includes(mode) && (!item?.options?.workItem || !currentWorkItem)) {
    return { action: 'pause', reason: 'target_unverified', mode }
  }
  const reason = steeringWorkItemConflict(item?.options?.workItem, currentWorkItem)
  if (reason) return { action: 'pause', reason, mode }
  return { action: 'send', reason: null, mode }
}

/** 暂停提示消息：真实 store 与测试共用同一文案与形状。 */
export function queueTargetChangeNotice(reason, now = new Date().toISOString()) {
  return {
    id: `queue_conflict_${Date.now()}`,
    type: 'error',
    content: QUEUE_TARGET_CHANGED_TEXT,
    data: { source: 'queue_conflict', reason },
    timestamp: now
  }
}
