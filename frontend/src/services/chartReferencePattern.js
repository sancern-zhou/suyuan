import MarkdownIt from 'markdown-it'
import markdownItKatex from '@traptitech/markdown-it-katex'
import markdownItMultimdTable from 'markdown-it-multimd-table'

const CHART_REFERENCE = /\[\[chart:([0-9a-f]{32})\]\]/y

// The multimd-table plugin parses `[caption]` lines around tables and therefore
// swallows a chart marker that follows a table (a blank line does not stop it),
// so the marker never reaches the inline rule above and renders as literal
// caption text. Only a line that is exactly a chart marker gets repaired; real
// captions, code fences, inline code and indented blocks stay untouched.
const CHART_MARKER_LINE = /^ {0,3}\[\[chart:([0-9a-f]{32})\]\]\s*$/

// Let Markdown-It consume code fences, inline code, escapes and link destinations
// before interpreting chart references in ordinary Markdown content.
function chartReference(state, silent) {
  if (!state.env.chartReferences || state.linkLevel || state.src[state.pos] !== '[') return false
  CHART_REFERENCE.lastIndex = state.pos
  const match = CHART_REFERENCE.exec(state.src)
  if (!match || CHART_REFERENCE.lastIndex > state.posMax) return false
  if (!silent) {
    const token = state.push('chart_reference', '', 0)
    token.content = match[0]
    token.meta = { resourceId: match[1] }
  }
  state.pos += match[0].length
  return true
}

// Move a chart marker that the table parser captured as a caption back out of
// the table: after the table, or before it when the caption sat on the table's
// first line.
function rawLine(state, line) {
  // Core state has no bMarks; the default `normalize` core rule already ran, so
  // line offsets can be derived from src directly.
  const starts = state.chartLineStarts ||= (() => {
    const offsets = [0]
    for (let position = 0; position < state.src.length; position++) {
      if (state.src.charCodeAt(position) === 0x0a) offsets.push(position + 1)
    }
    return offsets
  })()
  const start = starts[line]
  if (start === undefined) return ''
  const end = line + 1 < starts.length ? starts[line + 1] - 1 : state.src.length
  return state.src.slice(start, end)
}

function repairChartCaptions(state) {
  if (!state.env.chartReferences) return
  const { tokens } = state
  for (let index = 0; index < tokens.length; index++) {
    if (tokens[index].type !== 'caption_open') continue
    const captionInline = tokens[index + 1]
    const captionClose = tokens[index + 2]
    if (!captionInline || captionInline.type !== 'inline' || !captionClose || captionClose.type !== 'caption_close') continue
    const line = captionInline.map?.[0]
    if (typeof line !== 'number') continue
    const match = rawLine(state, line).match(CHART_MARKER_LINE)
    if (!match) continue

    let tableOpen = index
    while (tableOpen >= 0 && tokens[tableOpen].type !== 'table_open') tableOpen--
    if (tableOpen < 0) continue
    let tableClose = index
    while (tableClose < tokens.length && tokens[tableClose].type !== 'table_close') tableClose++
    if (tableClose >= tokens.length) continue
    const leading = tokens[tableOpen].map?.[0] === line

    // Leave children empty: the core `inline` rule runs after this one and
    // parses content into it, producing the chart_reference token.
    const paragraph = new state.Token('inline', '', 0)
    paragraph.children = []
    paragraph.content = match[0]
    const paragraphOpen = new state.Token('paragraph_open', 'p', 1)
    const paragraphClose = new state.Token('paragraph_close', 'p', -1)

    tokens.splice(index, 3)
    const insertAt = leading ? tableOpen : tableClose - 2
    tokens.splice(insertAt, 0, paragraphOpen, paragraph, paragraphClose)
    index = insertAt + 2
  }
}

export function createChartMarkdown() {
  const md = new MarkdownIt({ html: true, linkify: true, typographer: true })
    .use(markdownItMultimdTable, { multiline: true, rowspan: true, headerless: true })
    .use(markdownItKatex, { throwOnError: false, errorColor: '#cc0000' })
  md.inline.ruler.before('link', 'chart_reference', chartReference)
  md.core.ruler.after('block', 'repair_chart_captions', repairChartCaptions)
  return md
}

const referenceParser = createChartMarkdown()

export function chartReferenceIds(content) {
  if (!content.includes('[[chart:')) return []
  const tokens = referenceParser.parse(content, { chartReferences: true })
  return tokens.flatMap(token => (token.children || [])
    .filter(child => child.type === 'chart_reference')
    .map(child => child.meta.resourceId))
}
