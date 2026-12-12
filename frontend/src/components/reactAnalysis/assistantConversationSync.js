// A SQL snapshot replaces its own window; older loaded history stays in place.
export function mergeAssistantSnapshot(state, snapshot, previousTodos = state?.todos) {
  if (!state || state.isAnalyzing || state.sessionId !== snapshot.session_id) return false
  // Message revision can stay unchanged when only the plan changes.
  if (state.todos === previousTodos && Array.isArray(snapshot.todos)) state.todos = snapshot.todos
  if (snapshot.unchanged) return false
  const incoming = snapshot.messages || []
  if (!incoming.length) return false
  const existing = new Map(state.messages.map(message => [message.id, message]))
  const older = state.messages.filter(message => Number.isInteger(message.sequence_number) &&
    message.sequence_number < snapshot.oldest_sequence)
  state.messages = [...older, ...incoming.map(message => ({
    ...message, streaming: false,
    ...(existing.get(message.id)?.expanded === undefined ? {} : { expanded: existing.get(message.id).expanded })
  }))]
  const final = [...state.messages].reverse().find(message => message.type === 'final')
  state.finalAnswer = final?.content || ''
  return true
}
