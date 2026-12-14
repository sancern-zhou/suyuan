// Agent 交互（structured question）解析的纯逻辑，从 reactStore 抽出以便
// node --test 直测；浮窗与全页工作区共用同一套续跑参数。

export function sameRunQuestionMatchesTarget(interaction, workItem) {
  const expected = interaction?.work_item
  if (!expected?.subject_id || !workItem?.subject_id) return false
  const keys = ['workbench_id', 'kind', 'subject_id', 'review_id']
  if (!keys.every(key => (expected[key] ?? null) === (workItem[key] ?? null))) return false
  if (workItem.review_version != null && expected.review_version !== workItem.review_version) return false
  if (!expected.view) return true
  return expected.view.instance === workItem.view?.instance &&
    expected.view.version === workItem.view?.version &&
    Number.isInteger(workItem.view?.revision) && workItem.view.revision >= expected.view.revision
}

export function sameRunQuestionMatchesEvent(interaction, data) {
  return interaction?.continuation === 'same_run' && Boolean(interaction.interaction_id) &&
    interaction.interaction_id === data?.interaction_id && interaction.run_id === data?.run_id
}

// structured question 回答后的续跑参数：agentMode 依次取解析结果、交互、
// 交互所在会话状态记录的模式；externalTarget（浮窗传入 targetState）时必须
// 原地续跑 assistant 会话（preserveCurrentMode），不抢全局当前模式。
export function buildQuestionResumeOptions({ resolution, interaction, interactionState, currentMode, externalTarget = false }) {
  return {
    agentMode: resolution?.mode || interaction?.mode || interactionState?.mode || currentMode,
    synthetic: true,
    syntheticMeta: { source: 'structured_question_resume', interaction_id: interaction?.interaction_id },
    ...(resolution?.publish_interaction_id ? { publishInteractionId: resolution.publish_interaction_id } : {}),
    queuedAlreadyShown: true,
    preserveCurrentMode: Boolean(externalTarget)
  }
}
