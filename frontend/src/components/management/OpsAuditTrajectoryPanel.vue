<template>
  <section class="trajectory">
    <div class="toolbar">
      <label class="field">
        <span>统计范围</span>
        <select v-model.number="since" class="select" :disabled="running">
          <option :value="0">全部</option>
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
          <option :value="90">近 90 天</option>
        </select>
      </label>
      <button type="button" class="primary" :disabled="running" @click="generate">
        {{ running ? `扫描中… ${elapsed}s` : report ? '重新生成' : '生成报告' }}
      </button>
      <span v-if="job && ['failed', 'interrupted'].includes(job.state)" class="inline-error">{{ job.error }}</span>
      <span v-else-if="report" class="muted">
        范围{{ report.since ? `自 ${report.since}` : '全部' }} · {{ localTime(job && job.finished_at) }}生成 ·
        扫描 {{ report.scan_seconds }}s · 数据截至 {{ localTime(overview.last_call) }}
      </span>
      <span v-else-if="!running" class="muted">还没有报告。扫描在独立子进程里进行，全库首次约 3~5 分钟（读盘），之后约 1 分钟。</span>
      <button v-if="report" type="button" class="ghost" :disabled="running" @click="compare">与上一版对比</button>
    </div>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>

    <div v-if="running" class="progress" role="status">正在扫描模型调用轨迹（{{ job && job.since ? `自 ${job.since}` : '全部' }}），完成后自动载入…</div>

    <template v-if="report">
      <div class="stat-row">
        <div class="stat">
          <span class="stat-value">{{ num(overview.model_calls) }}</span>
          <span class="stat-label">模型调用 · 根会话 {{ num(overview.root_sessions) }} / 运行 {{ num(overview.runs) }}</span>
        </div>
        <div class="stat" :class="{ warn: toolCalls.error_rate >= 0.1 }">
          <span class="stat-value">{{ pct(toolCalls.error_rate) }}</span>
          <span class="stat-label">工具失败率 · {{ num(toolCalls.errors) }} / {{ num(toolCalls.unique) }}</span>
        </div>
        <div class="stat">
          <span class="stat-value">{{ num(repeats.redundant_total) }}</span>
          <span class="stat-label">重复调用 · 同运行同工具同参数</span>
        </div>
        <div class="stat">
          <span class="stat-value">{{ pct(composition.share.tool_result) }}</span>
          <span class="stat-label">上下文中工具结果占比（字符）</span>
        </div>
        <div class="stat">
          <span class="stat-value">{{ pct(composition.tool_result_share_per_request.p50) }} / {{ pct(composition.tool_result_share_per_request.p90) }}</span>
          <span class="stat-label">单请求工具结果占比 p50 / p90（{{ num(composition.tool_result_share_per_request.count) }} 次）</span>
        </div>
        <div class="stat" :class="{ warn: usage.unreported_calls > 0 }">
          <span class="stat-value">{{ num(usage.unreported_calls) }}</span>
          <span class="stat-label">用量未上报的调用 · 占 {{ pct(1 - usage.input_reported_share) }}</span>
        </div>
      </div>
      <p v-if="unreadableCount" class="alert" role="alert">有 {{ num(unreadableCount) }} 条轨迹记录无法解析，未计入统计。</p>

      <h3 class="section-title">上下文构成<span class="hint">发给模型的全部字符按部分拆分；工具参数是模型自己写的代码、SQL 与写入内容</span></h3>
      <div class="composition-bar" role="img" aria-label="上下文构成">
        <span v-for="part in compositionParts" :key="part.key" :class="['seg', `seg-${part.key}`]"
              :style="{ width: `${part.share ? Math.max(part.share * 100, 0.8) : 0}%` }"
              :title="`${part.label} ${pct(part.share)}`" />
      </div>
      <ul class="legend">
        <li v-for="part in compositionParts" :key="part.key">
          <i :class="['swatch', `seg-${part.key}`]" />{{ part.label }}
          <b>{{ pct(part.share) }}</b><span class="muted">{{ chars(part.chars) }} 字符</span>
        </li>
      </ul>

      <div class="two-column">
        <div>
          <h3 class="section-title">逐月趋势</h3>
          <table class="table">
            <thead><tr><th>月份</th><th class="num">模型调用</th><th class="num">工具调用</th><th class="num">失败</th><th class="num">失败率</th></tr></thead>
            <tbody>
              <tr v-for="row in monthly" :key="row.month">
                <td>{{ row.month }}</td>
                <td class="num">{{ num(row.model_calls) }}</td>
                <td class="num">{{ num(row.tool_calls) }}</td>
                <td class="num">{{ num(row.tool_errors) }}</td>
                <td class="num" :class="{ 'text-warn': row.tool_error_rate >= 0.1 }">{{ pct(row.tool_error_rate) }}</td>
              </tr>
            </tbody>
          </table>

          <h3 class="section-title">工具失败排行</h3>
          <table class="table">
            <thead><tr><th>工具</th><th class="num">调用</th><th class="num">失败</th><th class="num">失败率</th><th class="num">无结果</th></tr></thead>
            <tbody>
              <tr v-for="[name, row] in topFailingTools" :key="name">
                <td class="mono">{{ name }}</td>
                <td class="num">{{ num(row.calls) }}</td>
                <td class="num">{{ num(row.errors) }}</td>
                <td class="num"><span class="rate" :style="{ width: `${Math.min(row.error_rate, 1) * 100}%` }" />{{ pct(row.error_rate) }}</td>
                <td class="num">{{ num(row.without_result) }}</td>
              </tr>
            </tbody>
          </table>

          <h3 class="section-title">重复调用<span class="hint">同一次运行里同工具同参数再次调用，多为失败后原样重试</span></h3>
          <p class="inline-list">
            <span v-for="[name, count] in Object.entries(repeats.by_tool || {})" :key="name" class="chip">
              <span class="mono">{{ name }}</span> {{ num(count) }}
            </span>
          </p>
          <table v-if="repeats.worst_groups && repeats.worst_groups.length" class="table">
            <thead><tr><th class="num">冗余次数</th><th>工具</th><th>参数片段</th><th></th></tr></thead>
            <tbody>
              <tr v-for="(group, index) in repeats.worst_groups" :key="index">
                <td class="num">{{ num(group.count) }}</td>
                <td class="mono">{{ group.tool }}</td>
                <td class="mono clip" :title="group.input_head">{{ group.input_head }}</td>
                <td><button type="button" class="link" @click="openRun({ session_id: group.session, run_id: group.run_id })">诊断</button></td>
              </tr>
            </tbody>
          </table>

          <h3 class="section-title">用量上报</h3>
          <p class="muted">input token 上报率 {{ pct(usage.input_reported_share) }}；未上报的调用无法核算占用。</p>
          <table class="table">
            <thead><tr><th>通道 / 模型</th><th class="num">调用</th><th class="num">已上报</th><th class="num">上报率</th></tr></thead>
            <tbody>
              <tr v-for="[key, row] in Object.entries(usage.by_provider || {})" :key="key">
                <td class="mono">{{ key }}</td>
                <td class="num">{{ num(row.calls) }}</td>
                <td class="num">{{ num(row.input_reported) }}</td>
                <td class="num" :class="{ 'text-warn': row.input_reported < row.calls * 0.5 }">{{ pct(row.calls ? row.input_reported / row.calls : null) }}</td>
              </tr>
            </tbody>
          </table>

          <h3 class="section-title">耗时<span class="hint">按请求正文体积分桶，p50 / p90（秒）</span></h3>
          <table class="table">
            <thead><tr><th>通道 / 模型</th><th class="num">整体</th><th class="num">&lt;50K</th><th class="num">50–150K</th><th class="num">150–400K</th><th class="num">≥400K</th></tr></thead>
            <tbody>
              <tr v-for="[key, row] in Object.entries(report.duration_ms_by_provider || {})" :key="key">
                <td class="mono">{{ key }}</td>
                <td class="num">{{ p5090(row.overall) }}</td>
                <td v-for="bucket in buckets" :key="bucket" class="num">{{ p5090(row.by_context_bucket[bucket]) }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="Object.keys(report.failed_model_calls_by_error_type || {}).length" class="inline-list">
            模型调用失败：<span v-for="[type, count] in Object.entries(report.failed_model_calls_by_error_type)" :key="type" class="chip">{{ type }} {{ num(count) }}</span>
          </p>
        </div>

        <div>
          <h3 class="section-title">失败根因<span class="hint">按错误说明归并（数字归一为 N）；点一行可筛出涉及的运行</span></h3>
          <table class="table causes">
            <thead><tr><th class="num">次数</th><th>根因</th><th>涉及工具</th><th class="num">运行</th><th>首次 ~ 最近</th><th>逐月</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="cause in visibleCauses" :key="cause.cause" :class="{ active: causeFilter === cause.cause }"
                  @click="toggleCause(cause.cause)">
                <td class="num">{{ num(cause.count) }}</td>
                <td class="wrap" :title="cause.cause">{{ cause.cause }}</td>
                <td class="muted">{{ toolSummary(cause.tools) }}</td>
                <td class="num">{{ runs.length ? num(causeRuns.get(cause.cause)?.size || 0) : '—' }}</td>
                <td class="muted nowrap">{{ day(cause.first_seen) }}<br />{{ day(cause.last_seen) }}</td>
                <td class="mono">{{ sparkline(cause.by_month) }}</td>
                <td><span :class="['tag', causeState(cause) === '活跃' ? 'warn' : 'ok']">{{ causeState(cause) }}</span></td>
              </tr>
            </tbody>
          </table>
          <button v-if="causes.length > CAUSE_PREVIEW" type="button" class="link" @click="showAllCauses = !showAllCauses">
            {{ showAllCauses ? '收起' : `展开全部 ${causes.length} 类` }}
          </button>

          <h3 class="section-title">上下文最大的请求</h3>
          <table class="table">
            <thead><tr><th>时间</th><th>来源</th><th class="num">正文</th><th class="num">工具结果</th><th class="num">非文本</th><th></th></tr></thead>
            <tbody>
              <tr v-for="(row, index) in (report.largest_contexts || []).slice(0, 8)" :key="index">
                <td class="muted nowrap">{{ localTime(row.started_at) }}</td>
                <td>{{ sourceLabel(row.source) }}</td>
                <td class="num">{{ chars(row.msgs_chars) }}</td>
                <td class="num">{{ chars(row.tool_result_chars) }}</td>
                <td class="num">{{ chars(row.multimodal_chars) }}</td>
                <td><button type="button" class="link" @click="openRun(row)">诊断</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <template v-if="comparison">
        <h3 class="section-title">
          与上一版对比
          <span class="hint">{{ localTime(comparison.previous.generated_at) }} → {{ localTime(comparison.current.generated_at) }}（范围{{ comparison.scope === 'all' ? '全部' : `自 ${comparison.scope}` }}）</span>
        </h3>
        <div class="two-column">
          <div>
            <table class="table">
              <thead><tr><th>指标</th><th class="num">上一版</th><th class="num">当前</th><th class="num">变化</th></tr></thead>
              <tbody>
                <tr v-for="row in comparison.kpis" :key="row.label">
                  <td>{{ row.label }}</td>
                  <td class="num">{{ row.format(row.before) }}</td>
                  <td class="num">{{ row.format(row.after) }}</td>
                  <td class="num" :class="tone(row)">{{ signed(row.raw, row.unit) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div>
            <table class="table">
              <thead><tr><th>根因</th><th class="num">上一版</th><th class="num">当前</th><th class="num">变化</th></tr></thead>
              <tbody>
                <tr v-for="row in comparison.causes" :key="row.cause">
                  <td class="wrap" :title="row.cause">{{ row.cause }}</td>
                  <td class="num">{{ num(row.baseline) }}</td>
                  <td class="num">{{ num(row.candidate) }}</td>
                  <td class="num" :class="row.delta > 0 ? 'text-bad' : row.delta < 0 ? 'text-good' : ''">{{ row.delta > 0 ? '+' : '' }}{{ num(row.delta) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-if="!comparison.causes.length" class="empty-hint">两份报告的失败根因次数没有变化。</p>
          </div>
        </div>
      </template>
    </template>

    <h3 class="section-title section-gap">按运行诊断<span class="hint">报告回答“哪类问题多”，这里回答“发生在哪次运行、是哪几次调用”</span></h3>
    <template v-if="runs.length">
      <div class="toolbar">
        <select v-model="sortKey" class="select">
          <option value="tool_errors">按失败工具调用</option>
          <option value="redundant_calls">按重复调用</option>
          <option value="max_context_chars">按最大上下文</option>
          <option value="last_call">按时间</option>
        </select>
        <select v-model="sourceFilter" class="select">
          <option value="">全部来源</option>
          <option value="main">主对话</option>
          <option value="subagent">子代理</option>
          <option value="compact">压缩整理</option>
        </select>
        <input v-model.trim="keyword" type="search" class="select search" placeholder="搜会话 / 运行 / 工具 / 失败原因" />
        <span v-if="causeFilter" class="chip filter">
          根因：{{ short(causeFilter, 40) }}<button type="button" class="link" @click="causeFilter = ''">清除</button>
        </span>
        <span class="muted">{{ num(rankedRuns.length) }} / {{ num(runs.length) }} 个运行 · 每个运行保留最近 10 条失败证据</span>
      </div>
      <table class="table">
        <thead><tr><th>时间</th><th>会话 / 运行</th><th>来源</th><th class="num">模型调用</th><th class="num">工具调用</th><th class="num">失败</th>
            <th class="num">重复</th><th class="num">最大上下文</th><th>主要失败原因</th><th></th></tr></thead>
        <tbody>
          <tr v-for="run in rankedRuns" :key="runKey(run)" :class="{ active: isSelected(run) }">
            <td class="muted nowrap">{{ localTime(run.last_call) }}</td>
            <td class="mono ids" :title="`${run.session_id}\n${run.run_id}`">
              <span class="clip-id">{{ shortSession(run.session_id) }}</span>
              <span class="muted">{{ run.run_id.slice(0, 8) }}</span>
            </td>
            <td>{{ sourceLabel(run.source) }}</td>
            <td class="num">{{ num(run.model_calls) }}<span v-if="run.model_failures" class="muted"> ({{ num(run.model_failures) }} 失败)</span></td>
            <td class="num">{{ num(run.tool_calls) }}</td>
            <td class="num" :class="{ 'text-bad': run.tool_errors }">{{ num(run.tool_errors) }}</td>
            <td class="num" :class="{ 'text-warn': run.redundant_calls }">{{ num(run.redundant_calls) }}</td>
            <td class="num">{{ chars(run.max_context_chars) }}<span v-if="run.max_multimodal_chars" class="muted"> · 非文本 {{ chars(run.max_multimodal_chars) }}</span></td>
            <td class="wrap" :title="run.failures[0] && run.failures[0].cause">{{ run.failures[0] ? run.failures[0].cause : '—' }}</td>
            <td><button type="button" class="link" @click="openRun(run)">{{ isSelected(run) ? '收起' : '诊断' }}</button></td>
          </tr>
        </tbody>
      </table>
      <p v-if="!rankedRuns.length" class="empty-hint">没有符合筛选条件的运行。</p>
    </template>
    <p v-else class="empty-hint">{{ report ? '正在载入运行索引…' : '生成报告后可按运行检索。' }}</p>

    <article v-if="selected" ref="detail" class="run-detail">
      <header class="detail-head">
        <div>
          <h4>{{ sourceLabel(entry && entry.source) }} · {{ entry && entry.provider }} / {{ entry && entry.model }}</h4>
          <p class="mono break">{{ selected.session_id }} · {{ selected.run_id }}</p>
          <p v-if="entry" class="muted">{{ localTime(entry.first_call) }} ~ {{ localTime(entry.last_call) }}</p>
        </div>
        <button type="button" class="ghost" @click="closeRun">关闭</button>
      </header>

      <div v-if="entry" class="stat-row">
        <div class="stat"><span class="stat-value">{{ num(entry.model_calls) }}</span><span class="stat-label">模型调用 · {{ num(entry.model_failures) }} 次失败</span></div>
        <div class="stat" :class="{ warn: entry.tool_errors }"><span class="stat-value">{{ num(entry.tool_errors) }}</span><span class="stat-label">失败的工具调用 / 共 {{ num(entry.tool_calls) }}</span></div>
        <div class="stat"><span class="stat-value">{{ num(entry.redundant_calls) }}</span><span class="stat-label">重复调用</span></div>
        <div class="stat"><span class="stat-value">{{ chars(entry.max_context_chars) }}</span><span class="stat-label">最大上下文 · 非文本 {{ chars(entry.max_multimodal_chars) }}</span></div>
        <div class="stat"><span class="stat-value">{{ seconds(entry.duration_ms) }}</span><span class="stat-label">模型耗时累计</span></div>
      </div>
      <p v-else class="muted">该运行不在当前报告范围内，只显示上下文轨迹诊断。</p>

      <template v-if="entry">
        <h4 class="sub-title">失败的工具调用</h4>
        <table v-if="entry.failures.length" class="table">
          <thead><tr><th>时间</th><th>工具</th><th>原因</th><th>参数片段</th></tr></thead>
          <tbody>
            <tr v-for="failure in entry.failures" :key="failure.call_id">
              <td class="muted nowrap">{{ localTime(failure.at) }}</td>
              <td class="mono">{{ failure.tool }}</td>
              <td class="wrap" :title="failure.cause">{{ failure.cause }}</td>
              <td class="mono clip" :title="failure.input_head">{{ failure.input_head }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">没有失败的工具调用。</p>

        <template v-if="entry.repeats.length">
          <h4 class="sub-title">重复调用</h4>
          <table class="table">
            <thead><tr><th class="num">次数</th><th>工具</th><th>参数片段</th></tr></thead>
            <tbody>
              <tr v-for="(group, index) in entry.repeats" :key="index">
                <td class="num">{{ num(group.count) }}</td>
                <td class="mono">{{ group.tool }}</td>
                <td class="mono clip" :title="group.input_head">{{ group.input_head }}</td>
              </tr>
            </tbody>
          </table>
        </template>
      </template>

      <h4 class="sub-title">上下文轨迹诊断</h4>
      <p v-if="detailLoading" class="muted">正在读取…</p>
      <p v-else-if="assessment && !assessment.steps_recorded" class="muted">
        该运行没有逐步的上下文轨迹记录（2026-12-09 起才启用），只有上面的模型调用层面统计。
      </p>
      <template v-else-if="assessment && assessment.summary">
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ statusLabel(summary.run.status) }}</span><span class="stat-label">运行状态 · {{ seconds(summary.run.wall_ms) }}</span></div>
          <div class="stat"><span class="stat-value">{{ num(summary.coverage.session_steps) }}</span><span class="stat-label">步骤</span></div>
          <div class="stat" :class="{ warn: summary.checks.fail }">
            <span class="stat-value">{{ num(summary.checks.fail) }}</span>
            <span class="stat-label">检查未通过 · 通过 {{ num(summary.checks.pass) }} / 未知 {{ num(summary.checks.unknown) }}</span>
          </div>
          <div class="stat"><span class="stat-value">{{ num(summary.models.logical_calls) }}</span><span class="stat-label">模型调用 · 输入 {{ num(summary.models.reported_usage.input_tokens) }} / 输出 {{ num(summary.models.reported_usage.output_tokens) }} token</span></div>
          <div class="stat" :class="{ warn: summary.tools.failed_calls }">
            <span class="stat-value">{{ num(summary.tools.failed_calls) }}</span><span class="stat-label">失败的工具调用 / 共 {{ num(summary.tools.calls) }}</span>
          </div>
        </div>
        <p v-if="summary.status !== 'available'" class="muted">诊断状态 {{ summary.status }}：{{ coverageGaps }}</p>

        <table v-if="summary.finding_examples.length" class="table">
          <thead><tr><th class="num">迭代</th><th>检查</th><th>结果</th><th>证据</th></tr></thead>
          <tbody>
            <tr v-for="(finding, index) in summary.finding_examples" :key="index">
              <td class="num">{{ stepLabel(finding.step_id) }}</td>
              <td class="mono">{{ finding.check }}</td>
              <td><span :class="['tag', finding.status === 'fail' ? 'warn' : 'soft']">{{ checkLabel(finding.status) }}</span></td>
              <td class="muted wrap">{{ evidenceText(finding.evidence) }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">已记录的检查全部通过。</p>
        <p v-if="summary.finding_examples_truncated" class="muted">只显示前 50 条未通过的检查。</p>

        <table class="table">
          <thead><tr><th class="num">迭代</th><th>时间</th><th class="num">耗时</th><th>状态</th><th class="num">模型调用</th><th>工具调用</th><th class="num">上下文估算 token</th><th>交付</th></tr></thead>
          <tbody>
            <tr v-for="step in steps" :key="step.step_id">
              <td class="num">#{{ step.iteration }}<span v-if="step.phase !== 'iteration'" class="muted"> {{ step.phase }}</span></td>
              <td class="muted nowrap">{{ localTime(step.started_at) }}</td>
              <td class="num">{{ seconds(step.duration_ms) }}</td>
              <td>{{ statusLabel(step.status) }}</td>
              <td class="num">{{ num(step.model_calls) }}</td>
              <td class="wrap">
                <span v-for="(call, index) in step.tool_uses" :key="call.tool_call_id || index" :class="['tool-chip', { failed: toolFailed(step, call) }]">{{ call.tool }}</span>
              </td>
              <td class="num muted">{{ tokensText(step.token_estimates) }}</td>
              <td class="muted">{{ step.delivery ? statusLabel(step.delivery.status) : '—' }}</td>
            </tr>
          </tbody>
        </table>
        <button v-if="stepsPaging.has_more" type="button" class="ghost" :disabled="detailLoading" @click="loadOlderSteps">载入更早的步骤</button>
      </template>
    </article>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import {
  compareTrajectoryReport, getTrajectoryAssessment, getTrajectoryReport, getTrajectorySteps,
  listTrajectoryRuns, startTrajectoryReport
} from '@/api/opsAuditEvaluation.js'

const props = defineProps({
  // 父面板用 v-show 切换页签：组件常驻保留状态，首次可见时才取数。
  active: { type: Boolean, default: true }
})

const COMPOSITION = [
  { key: 'system', label: '系统提示词' },
  { key: 'tool_schema', label: '工具 schema' },
  { key: 'user_text', label: '用户文本' },
  { key: 'assistant_text', label: '模型回复文本' },
  { key: 'assistant_thinking', label: '模型思考' },
  { key: 'tool_use_args', label: '工具参数' },
  { key: 'tool_result', label: '工具结果' },
  { key: 'multimodal', label: '图片等非文本' }
]
const BUCKETS = ['<50K', '50-150K', '150-400K', '≥400K']
const SOURCE_LABELS = { main: '主对话', subagent: '子代理', compact: '压缩整理' }
const STATUS_LABELS = { completed: '完成', cancelled: '已取消', failed: '失败', interrupted: '中断', running: '运行中', unknown: '未知' }
const CHECK_LABELS = { pass: '通过', fail: '未通过', unknown: '无法判定' }
const CAUSE_PREVIEW = 12
const RANK_LIMIT = 30
const RANK_MATCH_LIMIT = 200
// 距报告的数据截止时间超过这么多天没再出现，视为已消失。
const RESOLVED_AFTER_DAYS = 7
const SPARK = '▁▂▃▄▅▆▇█'
const POLL_MS = 2000

const report = ref(null)
const job = ref(null)
const since = ref(30)
const elapsed = ref(0)
const error = ref('')
const comparison = ref(null)
const runs = ref([])
const sortKey = ref('tool_errors')
const sourceFilter = ref('')
const keyword = ref('')
const causeFilter = ref('')
const showAllCauses = ref(false)
const selected = ref(null)
const assessment = ref(null)
const steps = ref([])
const stepsPaging = ref({ has_more: false, oldest_step_id: null })
const detailLoading = ref(false)
const detail = ref(null)
let timer = null
// 报告由哪次作业产出；换了一份报告就重取运行索引并清掉对比结果。
let loadedJob = null

const running = computed(() => job.value?.state === 'running')
const overview = computed(() => report.value?.overview || {})
const composition = computed(() => report.value?.context_composition || { share: {} })
const toolCalls = computed(() => report.value?.tool_calls || {})
const repeats = computed(() => toolCalls.value.repeated_calls || {})
const usage = computed(() => report.value?.usage_reporting || {})
const causes = computed(() => toolCalls.value.failure_causes || [])
const summary = computed(() => assessment.value?.summary || null)
const entry = computed(() => runs.value.find(run => selected.value && runKey(run) === runKey(selected.value)) || null)
const unreadableCount = computed(() => Object.values(overview.value.unreadable_records || {}).reduce((sum, value) => sum + value, 0))

const sinceDate = computed(() => {
  if (!since.value) return null
  const date = new Date()
  date.setHours(0, 0, 0, 0)
  date.setDate(date.getDate() - since.value + 1)
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
})
const compositionParts = computed(() => COMPOSITION.map(part => ({
  ...part, chars: composition.value[part.key] || 0, share: composition.value.share[part.key] || 0
})))
const monthly = computed(() => Object.entries(report.value?.monthly || {})
  .map(([month, row]) => ({ month, ...row }))
  .sort((a, b) => a.month.localeCompare(b.month)))
const topFailingTools = computed(() => Object.entries(toolCalls.value.by_tool || {})
  .filter(([, row]) => row.errors > 0)
  .sort((a, b) => b[1].errors - a[1].errors || b[1].calls - a[1].calls)
  .slice(0, 15))
const visibleCauses = computed(() => showAllCauses.value ? causes.value : causes.value.slice(0, CAUSE_PREVIEW))
// 运行索引里每条运行只留最近 10 条失败，这里的“运行数”是下界。
const causeRuns = computed(() => {
  const map = new Map()
  for (const run of runs.value) {
    for (const failure of run.failures || []) {
      const key = normalizeCause(failure.cause)
      if (!map.has(key)) map.set(key, new Set())
      map.get(key).add(runKey(run))
    }
  }
  return map
})
const rankedRuns = computed(() => {
  const needle = keyword.value.toLowerCase()
  const filtering = Boolean(needle || causeFilter.value || sourceFilter.value)
  const rows = runs.value.filter(run => {
    if (sourceFilter.value && run.source !== sourceFilter.value) return false
    if (causeFilter.value && !(causeRuns.value.get(causeFilter.value) || new Set()).has(runKey(run))) return false
    if (!needle) return true
    return [run.session_id, run.run_id, run.provider, run.model, ...run.failures.map(failure => `${failure.tool} ${failure.cause}`)]
      .some(text => (text || '').toLowerCase().includes(needle))
  })
  // 无筛选时按所选指标取前 N；有筛选时按时间列出全部命中（1,190 个运行里搜一个会话才有意义）。
  if (filtering || sortKey.value === 'last_call') return rows.slice(0, filtering ? RANK_MATCH_LIMIT : RANK_LIMIT)
  return rows.sort((a, b) => b[sortKey.value] - a[sortKey.value]).slice(0, RANK_LIMIT)
})
const coverageGaps = computed(() => {
  const coverage = summary.value?.coverage || {}
  return Object.entries(coverage)
    .filter(([, value]) => typeof value === 'number' && value > 0)
    .map(([key, value]) => `${key} ${value}`)
    .join('、')
})

const num = value => (value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN'))
const pct = value => (value === null || value === undefined || Number.isNaN(value) ? '—' : `${(value * 100).toFixed(1)}%`)
const chars = value => {
  if (value === null || value === undefined) return '—'
  return value >= 1e6 ? `${(value / 1e6).toFixed(2)}M` : value >= 1e3 ? `${Math.round(value / 1e3)}K` : String(value)
}
const seconds = value => {
  if (value === null || value === undefined) return '—'
  return value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${Math.round(value)}ms`
}
const localTime = value => (value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—')
const day = value => (value ? value.slice(0, 10) : '—')
const short = (value, size) => ((value || '').length > size ? `${value.slice(0, size)}…` : value || '—')
// 会话 ID 常是 <模式>_session_<时间戳>_<随机串>：显示模式前缀 + 尾段，中间时间戳用 … 省略。
const shortSession = value => {
  const text = value || ''
  const date = /_(\d{13,})_/.exec(text)
  if (!date) return short(text, 34)
  const head = text.slice(0, date.index)
  const tail = text.slice(date.index + date[0].length)
  return `${head}_…_${tail.length > 18 ? tail.slice(0, 8) + '…' + tail.slice(-8) : tail}`
}
const normalizeCause = message => String(message ?? '').replace(/\d+/g, 'N').slice(0, 160)
const runKey = run => `${run.session_id}|${run.run_id}`
const isSelected = run => selected.value && runKey(run) === runKey(selected.value)
const sourceLabel = value => SOURCE_LABELS[value] || value || '—'
const statusLabel = value => STATUS_LABELS[value] || value || '—'
const checkLabel = value => CHECK_LABELS[value] || value
const p5090 = row => (row && row.count ? `${seconds(row.p50)} / ${seconds(row.p90)}` : '—')
const toolSummary = tools => Object.entries(tools || {}).map(([name, count]) => `${name} ${count}`).join('、') || '—'
const sparkline = byMonth => {
  const counts = Object.values(byMonth || {})
  const top = Math.max(1, ...counts)
  return Object.keys(byMonth || {}).sort().map(month => SPARK[Math.min(SPARK.length - 1, Math.round(byMonth[month] / top * (SPARK.length - 1)))]).join('')
}
const causeState = cause => {
  const last = new Date(cause.last_seen).getTime()
  const until = new Date(overview.value.last_call).getTime()
  if (Number.isNaN(last) || Number.isNaN(until)) return '未知'
  const quietDays = Math.floor((until - last) / 86400000)
  return quietDays >= RESOLVED_AFTER_DAYS ? `已消失 ${quietDays} 天` : '活跃'
}
const toolFailed = (step, call) => {
  const result = (step.tool_results || []).find(item => item.tool_call_id && item.tool_call_id === call.tool_call_id)
  return result ? result.success === false : false
}
const tokensText = estimates => {
  if (!estimates || !estimates.total_with_tools_est) return '—'
  return `${num(estimates.total_with_tools_est)}（系统 ${num(estimates.system_tokens)} · 历史 ${num(estimates.history_tokens)} · schema ${num(estimates.tool_schema_tokens_est)}）`
}
const evidenceText = evidence => Object.entries(evidence || {})
  .map(([key, value]) => (value === null || value === undefined || typeof value === 'object' ? key : `${key}=${value}`))
  .join('  ') || '—'
const stepLabel = stepId => {
  if (!stepId) return '—'
  const step = steps.value.find(row => row.step_id === stepId)
  return step ? `#${step.iteration}` : stepId.slice(-6)
}

function fail(exc) {
  error.value = exc && exc.message ? exc.message : String(exc)
}

function schedule() {
  clearTimeout(timer)
  timer = setTimeout(async () => {
    timer = null
    if (!running.value) return
    elapsed.value = Math.round((Date.now() - new Date(job.value.started_at).getTime()) / 1000)
    await loadReport()
    if (running.value) schedule()
  }, POLL_MS)
}

async function loadReport() {
  try {
    const body = await getTrajectoryReport()
    report.value = body.report
    job.value = body.status
    // 作业标识：每份报告对应一次作业；状态文件缺失时退回固定标识，保证索引至少加载一次。
    const jobKey = body.status ? (body.status.archive || body.status.finished_at) : 'static'
    if (report.value && jobKey !== loadedJob) {
      loadedJob = jobKey
      comparison.value = null
      await loadRuns()
    }
  } catch (exc) {
    error.value = exc.message || String(exc)
  }
}

async function loadRuns() {
  const body = await listTrajectoryRuns()
  runs.value = body.runs || []
}

async function generate() {
  error.value = ''
  try {
    job.value = await startTrajectoryReport(sinceDate.value)
    elapsed.value = 0
    schedule()
  } catch (exc) {
    fail(exc)
  }
}

async function compare() {
  error.value = ''
  comparison.value = null
  try {
    const body = await compareTrajectoryReport()
    const { baseline, candidate, delta } = body.comparison
    comparison.value = {
      ...body,
      kpis: [
        kpi('模型调用', baseline.model_calls, candidate.model_calls, num, delta.model_calls, null, null),
        kpi('工具失败率', baseline.tool_error_rate, candidate.tool_error_rate, pct, delta.tool_error_rate * 100, 'pp', false),
        kpi('重复调用', baseline.redundant_tool_calls, candidate.redundant_tool_calls, num, delta.redundant_tool_calls, null, false),
        kpi('用量上报率', baseline.input_reported_share, candidate.input_reported_share, pct, delta.input_reported_share * 100, 'pp', true),
        ...COMPOSITION.map(part => kpi(`上下文占比 · ${part.label}`, baseline.composition_share[part.key],
          candidate.composition_share[part.key], pct, delta.composition_share[part.key] * 100, 'pp', null))
      ],
      causes: body.comparison.failure_cause_deltas.filter(row => row.delta !== 0).slice(0, 20)
    }
  } catch (exc) {
    error.value = exc.message === 'no_previous_report'
      ? '同一范围还没有更早的报告，再生成一次后即可对比。'
      : exc.message || String(exc)
  }
}

// goodWhenUp：上升算好转（true）、算变差（false），还是只是随用量波动（null）。
function kpi(label, before, after, format, raw, unit, goodWhenUp) {
  return { label, before, after, format, raw, unit, goodWhenUp }
}
const tone = row => (!row.raw || row.goodWhenUp === null ? '' : (row.raw > 0) === row.goodWhenUp ? 'text-good' : 'text-bad')
const signed = (value, unit) => {
  if (value === 0) return '0'
  const sign = value > 0 ? '+' : '-'
  return unit ? `${sign}${Math.abs(value).toFixed(1)}${unit}` : sign + num(Math.abs(value))
}

function toggleCause(cause) {
  causeFilter.value = causeFilter.value === cause ? '' : cause
}

async function openRun(run) {
  if (isSelected(run)) {
    closeRun()
    return
  }
  selected.value = { session_id: run.session_id, run_id: run.run_id }
  assessment.value = null
  steps.value = []
  stepsPaging.value = { has_more: false, oldest_step_id: null }
  error.value = ''
  await nextTick()
  if (detail.value) detail.value.scrollIntoView({ behavior: 'smooth', block: 'start' })
  detailLoading.value = true
  try {
    const [found, page] = await Promise.all([
      getTrajectoryAssessment(run.session_id, run.run_id),
      getTrajectorySteps(run.session_id, run.run_id)
    ])
    assessment.value = found
    steps.value = page.records || []
    stepsPaging.value = { has_more: page.has_more, oldest_step_id: page.oldest_step_id }
  } catch (exc) {
    fail(exc)
  } finally {
    detailLoading.value = false
  }
}

function closeRun() {
  selected.value = null
  assessment.value = null
  steps.value = []
}

// 接口从新到旧分页；页内按时间升序，所以更早的一页接在前面。
async function loadOlderSteps() {
  detailLoading.value = true
  try {
    const page = await getTrajectorySteps(selected.value.session_id, selected.value.run_id,
      { before: stepsPaging.value.oldest_step_id })
    steps.value = [...(page.records || []), ...steps.value]
    stepsPaging.value = { has_more: page.has_more, oldest_step_id: page.oldest_step_id }
  } catch (exc) {
    fail(exc)
  } finally {
    detailLoading.value = false
  }
}

watch(() => props.active, async value => {
  if (!value || report.value || running.value) return
  await loadReport()
}, { immediate: true })

onBeforeUnmount(() => clearTimeout(timer))
</script>

<style scoped>
.trajectory { display: grid; gap: 4px; }
.toolbar, .detail-head { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 8px; }
.field { display: grid; gap: 3px; font-size: 11px; color: var(--text-2, #666); }
.select { border: 1px solid var(--border-2, #e8e8e8); border-radius: 4px; background: var(--bg-container, #fff); color: inherit; font: inherit; font-size: 12px; padding: 5px 8px; }
.select.search { min-width: 260px; }
.primary, .ghost { border-radius: 4px; padding: 6px 14px; font: inherit; font-size: 12px; cursor: pointer; }
.primary { border: 1px solid var(--color-primary, #1890ff); background: var(--color-primary, #1890ff); color: #fff; }
.ghost { border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); color: inherit; }
.primary:disabled, .ghost:disabled { opacity: 0.55; cursor: not-allowed; }
.progress { padding: 8px 10px; border-radius: 4px; background: var(--bg-muted, #f2f3f5); font-size: 12px; color: var(--text-2, #666); }
.alert { margin: 0; padding: 8px 10px; border-radius: 4px; background: var(--color-danger-bg, #fff0ef); color: #a52e29; font-size: 12px; }
.inline-error { color: #a52e29; font-size: 12px; }
.section-title { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; margin: 14px 0 8px; font-size: 13px; }
.section-title.section-gap { margin-top: 26px; padding-top: 14px; border-top: 1px solid var(--border-2, #e8e8e8); }
.sub-title { margin: 14px 0 6px; font-size: 12px; color: var(--text-2, #666); }
.hint { font-size: 11px; font-weight: 400; color: var(--text-3, #999); }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 8px; margin-bottom: 10px; }
.stat { display: grid; gap: 2px; padding: 9px 10px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 5px; min-width: 0; }
.stat-value { font-size: 18px; font-weight: 600; }
.stat-label { font-size: 11px; color: var(--text-3, #999); }
.stat.warn .stat-value { color: #8c5c08; }
.composition-bar { display: flex; height: 14px; border-radius: 3px; overflow: hidden; background: var(--bg-muted, #f2f3f5); }
.seg { display: block; height: 100%; }
.legend { list-style: none; display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 4px 12px; margin: 8px 0 0; padding: 0; font-size: 11px; color: var(--text-2, #666); }
.legend li { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.legend b { color: var(--text-1, #333); }
.swatch { width: 9px; height: 9px; border-radius: 2px; display: inline-block; }
.seg-system { background: #5b7c99; }
.seg-tool_schema { background: #2f80c0; }
.seg-user_text { background: #35a37a; }
.seg-assistant_text { background: #8fd14f; }
.seg-assistant_thinking { background: #a98bd6; }
.seg-tool_use_args { background: #f2a93b; }
.seg-tool_result { background: #e2574c; }
.seg-multimodal { background: #d4559a; }
.two-column { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 22px; align-items: start; }
/* 窄表收缩到内容宽度：双栏布局里强撑 100% 会把标签和数字拉得很远。 */
.table { width: auto; min-width: min(100%, 520px); border-collapse: collapse; font-size: 12px; }
.table th, .table td { padding: 6px 8px; border-bottom: 1px solid var(--border-1, #f0f0f0); text-align: left; vertical-align: top; }
.table th { background: var(--table-header-bg, #fafafa); color: var(--text-2, #666); font-weight: 600; font-size: 11px; white-space: nowrap; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.table.causes tbody tr { cursor: pointer; }
.table tbody tr.active { background: var(--bg-hover, #f5f8ff); }
.rate { display: inline-block; height: 4px; margin-right: 6px; vertical-align: middle; border-radius: 2px; background: var(--color-danger-bg, #f6c9c4); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.muted { color: var(--text-3, #999); font-size: 11px; }
.wrap { min-width: 160px; max-width: 360px; white-space: pre-wrap; word-break: break-word; }
.clip { display: inline-block; max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; }
.ids { display: grid; gap: 1px; font-size: 11px; line-height: 1.35; }
.ids .clip-id { display: block; max-width: 210px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nowrap { white-space: nowrap; }
.break { word-break: break-all; }
.text-warn { color: #8c5c08; }
.text-bad { color: #a52e29; }
.text-good { color: var(--color-success, #16845b); }
.tag { display: inline-block; padding: 0 6px; border-radius: 3px; font-size: 10px; background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); white-space: nowrap; }
.tag.warn { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.tag.ok { background: var(--color-success-bg, #eaf8f1); color: #106a49; }
.tag.soft { background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); }
.chip { display: inline-block; margin: 0 8px 4px 0; padding: 1px 7px; border-radius: 10px; background: var(--bg-muted, #f2f3f5); font-size: 11px; color: var(--text-2, #666); }
.chip.filter { background: var(--bg-hover, #f5f8ff); color: var(--text-1, #333); }
.inline-list { margin: 0 0 8px; font-size: 12px; color: var(--text-2, #666); }
.link { border: none; background: none; padding: 0; color: var(--color-primary, #1890ff); font: inherit; font-size: 12px; cursor: pointer; }
.empty-hint { padding: 14px 4px; font-size: 12px; color: var(--text-3, #999); }
.run-detail { margin-top: 12px; padding: 12px 14px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 6px; }
.detail-head { justify-content: space-between; }
.detail-head h4 { margin: 0 0 3px; font-size: 13px; }
.detail-head p { margin: 0 0 3px; font-size: 12px; }
.tool-chip { display: inline-block; margin: 0 6px 2px 0; padding: 0 5px; border-radius: 3px; background: var(--bg-muted, #f2f3f5); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; }
.tool-chip.failed { background: var(--color-danger-bg, #fff0ef); color: #a52e29; text-decoration: line-through; }
</style>
