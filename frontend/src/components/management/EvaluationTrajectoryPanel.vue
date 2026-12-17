<template>
  <section class="management-panel trajectory" :class="{ embedded: !showHeader }">
    <header v-if="showHeader" class="page-header">
      <div class="header-title">
        <h2>调用轨迹评测</h2>
        <span class="count-chip">全库模型调用轨迹</span>
      </div>
      <div class="header-tools">
        <button type="button" class="icon-btn" :disabled="running" title="刷新" @click="loadReport">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 11a8 8 0 1 0-2.6 6" />
            <path d="M20 5v6h-6" />
          </svg>
        </button>
        <button type="button" class="icon-btn" title="关闭" @click="$emit('close')">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="m6 6 12 12M18 6 6 18" />
          </svg>
        </button>
      </div>
    </header>

    <template v-if="showOverview">
    <div class="toolbar">
      <label class="field">
        <span>统计范围</span>
        <select v-model.number="since" class="select" :disabled="running">
          <option :value="0">全部（超体量上限会被拒绝）</option>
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
      <span v-else-if="!running" class="muted">还没有报告。扫描在独立子进程里进行，耗时随数据量增长（实测约 7MB/s、30 分钟上限），范围过大时会被拒绝并提示改用更近的统计范围。</span>
      <button v-if="report" type="button" class="ghost" :disabled="running" @click="compare">与上一版对比</button>
    </div>

    <div v-if="running" class="progress" role="status">正在扫描模型调用轨迹（{{ job && job.since ? `自 ${job.since}` : '全部' }}），完成后自动载入…</div>

    <template v-if="report">
      <div class="stat-row">
        <div class="stat">
          <span class="stat-value">{{ num(overview.model_calls) }}</span>
          <span class="stat-label">模型调用 · 会话 {{ num(overview.sessions) }}（根会话 {{ num(overview.root_sessions) }}）/ 运行 {{ num(overview.runs) }}</span>
        </div>
        <div class="stat">
          <span class="stat-value">{{ num(toolCalls.unique) }}</span>
          <span class="stat-label">工具调用（去重）</span>
        </div>
        <div class="stat" :class="{ warn: toolCalls.error_rate >= 0.1 }">
          <span class="stat-value">{{ pct(toolCalls.error_rate) }}</span>
          <span class="stat-label">工具错误标记率 · {{ num(toolCalls.errors) }} / {{ num(toolCalls.unique) }}</span>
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
          <span class="stat-value">{{ pct(usage.input_reported_share) }}</span>
          <span class="stat-label">Token 上报覆盖 · 未上报 {{ num(usage.unreported_calls) }} 次</span>
        </div>
      </div>
      <p v-if="unreadableCount" class="alert" role="alert">有 {{ num(unreadableCount) }} 条轨迹记录无法解析，未计入统计。</p>
      <p class="muted">模型调用统计只反映调用轨迹；completed 表示单次模型请求完成，不代表业务任务完成，人工抽样结论与模型调用报告分开查看。</p>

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
            <thead><tr><th>月份</th><th class="num">模型调用</th><th class="num">工具调用</th><th class="num">错误标记</th><th class="num">标记率</th></tr></thead>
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

          <template v-if="toolCalls.by_result_status">
            <h3 class="section-title">工具结果状态</h3>
            <table class="table">
              <thead><tr><th>结果声明</th><th class="num">调用</th><th class="num">带错误标记</th></tr></thead>
              <tbody>
                <tr v-for="[status, row] in Object.entries(toolCalls.by_result_status)" :key="status">
                  <td>{{ resultStatusLabels[status] || status }}</td>
                  <td class="num">{{ num(row.calls) }}</td>
                  <td class="num">{{ num(row.error_flags) }}</td>
                </tr>
              </tbody>
            </table>
          </template>

          <h3 class="section-title">工具错误标记排行</h3>
          <table class="table">
            <thead><tr><th>工具</th><th class="num">调用</th><th class="num">错误标记</th><th class="num">标记率</th><th class="num">无结果</th></tr></thead>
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

          <h3 class="section-title">重复调用<span class="hint">同一次运行里同工具同参数再次调用，仅作核查线索，不能直接判定浪费</span></h3>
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
                <td v-for="bucket in BUCKETS" :key="bucket" class="num">{{ p5090(row.by_context_bucket[bucket]) }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="Object.keys(report.failed_model_calls_by_error_type || {}).length" class="inline-list">
            模型调用失败：<span v-for="[type, count] in Object.entries(report.failed_model_calls_by_error_type)" :key="type" class="chip">{{ type }} {{ num(count) }}</span>
          </p>
        </div>

        <div>
          <h3 class="section-title">错误标记归类<span class="hint">按错误说明归并（数字归一为 N）；点一行可筛出涉及的运行</span></h3>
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
            <p v-if="!comparison.causes.length" class="empty-hint">两份报告的错误标记分类计数一致。</p>
          </div>
        </div>
      </template>
    </template>
    </template>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="datasetError && !standalone" class="inline-error">{{ datasetError }}</p>

    <template v-if="showTrajectory">
    <h3 class="section-title section-gap">按运行诊断<span class="hint">报告回答“哪类问题多”，这里回答“发生在哪次运行、是哪几次调用”</span></h3>
    <template v-if="runs.length">
      <div class="toolbar">
        <select v-model="sortKey" class="select">
          <option value="tool_errors">按工具错误标记数</option>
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
        <thead><tr><th class="pick"></th><th>时间</th><th>会话 / 运行</th><th>来源</th><th class="num">模型调用</th><th class="num">工具调用</th><th class="num">错误标记</th>
            <th class="num">重复</th><th class="num">最大上下文</th><th>主要失败原因</th><th></th></tr></thead>
        <tbody>
          <tr v-for="run in rankedRuns" :key="runKey(run)" :class="{ active: isSelected(run) }">
            <td class="pick">
              <input type="checkbox" :checked="isRunPicked(run)"
                     :disabled="saving || (!isRunPicked(run) && pickedRuns.length >= 20)"
                     :title="isRunPicked(run) ? '移出冻结选择' : '加入冻结选择'"
                     @change="toggleRunPick(run)" />
            </td>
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

      <h4 class="sub-title">冻结评测数据集<span class="hint">勾选运行后按名称预览；冻结的是诊断摘要，可重复评分</span></h4>
      <div class="toolbar">
        <span class="count-chip">已选 {{ num(pickedRuns.length) }} 条</span>
        <button type="button" class="ghost" :disabled="!pickedRuns.length || previewing || saving" @click="clearPickedRuns">清空选择</button>
        <input v-model="datasetName" type="text" maxlength="80" class="select search"
               placeholder="数据集名称（1–80 字符）" :disabled="saving" @input="invalidatePreview" />
        <button type="button" class="primary" :disabled="!canPreview" @click="previewDataset">
          {{ previewing ? '读取中…' : '预览冻结数据集' }}
        </button>
      </div>
      <p class="muted">冻结的是诊断摘要，可重复评分；重新执行用户任务还需要业务输入和数据快照。</p>
      <template v-if="preview">
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ num(preview.total) }}</span><span class="stat-label">案例</span></div>
          <div class="stat"><span class="stat-value">{{ num(preview.counts.scored) }}</span><span class="stat-label">可评分 · {{ pct(preview.scorable_ratio) }}</span></div>
          <div class="stat"><span class="stat-value">{{ num(preview.counts.unknown) }}</span><span class="stat-label">无法判定</span></div>
          <div class="stat"><span class="stat-value">{{ num(preview.counts.unsupported) }}</span><span class="stat-label">不支持评分</span></div>
          <div class="stat" :class="{ warn: preview.checks_failed }">
            <span class="stat-value">{{ num(preview.checks_failed) }}</span><span class="stat-label">检查未通过数</span>
          </div>
        </div>
        <table class="table">
          <thead><tr><th>来源</th><th>状态</th><th>证据缺口</th></tr></thead>
          <tbody>
            <tr v-for="item in preview.cases" :key="item.case_id">
              <td class="mono ids" :title="`${item.session_id}\n${item.run_id}`">
                <span class="clip-id">{{ shortSession(item.session_id) }}</span>
                <span class="muted">{{ item.run_id.slice(0, 8) }}</span>
              </td>
              <td><span :class="['tag', item.status === 'scored' ? 'soft' : 'warn']">{{ datasetStatusLabel(item.status) }}</span></td>
              <td class="muted wrap">{{ datasetCaseGaps(item) }}</td>
            </tr>
          </tbody>
        </table>
        <p class="muted">预览摘要 <span class="mono">{{ preview.preview_hash.slice(0, 12) }}…</span>；保存前会重新取证核对。</p>
        <button type="button" class="primary" :disabled="saving" @click="saveDataset">
          {{ saving ? '保存中…' : '确认保存为冻结数据集' }}
        </button>
      </template>
    </template>
    <p v-else class="empty-hint">{{ report ? '正在载入运行索引…' : '生成报告后可按运行检索。已有冻结数据集仍可按 ID 打开。' }}</p>
    <p v-if="savedDataset" class="inline-list">
      已保存：<span class="mono break">{{ savedDataset.dataset_id }}</span>
      <button type="button" class="link" @click="openSourceDataset(savedDataset.dataset_id)">查看数据集详情</button>
    </p>
    </template>

    <template v-if="standalone">
    <h4 class="sub-title">按 ID 打开冻结数据集<span class="hint">冻结内容来自已保存工件，不读取实时轨迹，也不依赖当前运行索引</span></h4>
    <p v-if="datasetError" class="inline-error">{{ datasetError }}</p>
    <p v-if="savedDataset">
      已保存：<span class="mono break">{{ savedDataset.dataset_id }}</span>
      <button type="button" class="link" @click="copyDatasetId">复制 ID</button>
      <span v-if="copiedDataset" class="muted">已复制</span>
    </p>
    <div class="toolbar">
      <input v-model.trim="openDatasetId" type="text" class="select search"
             placeholder="粘贴数据集 ID 打开冻结版本" @keyup.enter="openDatasetById" />
      <button type="button" class="ghost" :disabled="datasetLoading || !openDatasetId" @click="openDatasetById">
        {{ datasetLoading ? '读取中…' : '打开' }}
      </button>
    </div>
    <template v-if="frozenDataset">
      <h4 class="sub-title">冻结版本<span class="hint">来自已保存内容，不读取实时轨迹；与实时诊断分开查看</span></h4>
      <p class="muted break">
        <span class="mono">{{ frozenDataset.dataset_id }}</span> · {{ frozenDataset.name }} ·
        {{ num(frozenDataset.total) }} 例 · 可评分 {{ num(frozenDataset.counts.scored) }}（{{ pct(frozenDataset.scorable_ratio) }}）
      </p>
      <table class="table">
        <thead><tr><th>来源</th><th>状态</th><th>证据缺口</th></tr></thead>
        <tbody>
          <tr v-for="item in frozenDataset.cases" :key="item.case_id">
            <td class="mono ids" :title="`${item.session_id}\n${item.run_id}`">
              <span class="clip-id">{{ shortSession(item.session_id) }}</span>
              <span class="muted">{{ item.run_id.slice(0, 8) }}</span>
            </td>
            <td><span :class="['tag', item.status === 'scored' ? 'soft' : 'warn']">{{ datasetStatusLabel(item.status) }}</span></td>
            <td class="muted wrap">{{ datasetCaseGaps(item) }}</td>
          </tr>
        </tbody>
      </table>
    </template>
    </template>

    <template v-if="showDiagnosticExperiments">
    <p v-if="datasetLoading" class="muted">正在载入诊断数据集…</p>
    <p v-else-if="!frozenDataset" class="empty-hint">
      尚未选择诊断冻结数据集。请到「数据集」页选择冻结诊断数据集并点击运行，或在下方按 ID 载入。
    </p>
    <div v-if="!frozenDataset && !datasetLoading" class="toolbar">
      <input v-model.trim="openDatasetId" type="text" class="select search"
             placeholder="粘贴诊断数据集 ID" @keyup.enter="openDatasetById" />
      <button type="button" class="ghost" :disabled="datasetLoading || !openDatasetId" @click="openDatasetById">
        {{ datasetLoading ? '读取中…' : '载入诊断数据集' }}
      </button>
    </div>
    <template v-if="frozenDataset">
      <p v-if="!standalone" class="muted break">
        所选诊断数据集 <span class="mono">{{ short(frozenDataset.dataset_id, 16) }}…</span> · {{ frozenDataset.name }} ·
        {{ num(frozenDataset.total) }} 例 · 可评分 {{ num(frozenDataset.counts?.scored) }}
        <button type="button" class="link" @click="openSourceDataset(frozenDataset.dataset_id)">查看数据集详情</button>
      </p>
      <h4 class="sub-title">运行诊断复评<span class="hint">冻结诊断复评，未重新执行智能体；重新执行用户任务需要业务输入与数据快照</span></h4>
      <p class="muted break">
        数据集 <span class="mono">{{ short(frozenDataset.dataset_id, 16) }}…</span>
        <template v-if="experimentEvaluator"> · 评分器 {{ experimentEvaluator.name }} v{{ experimentEvaluator.version }} · 输出阶段 {{ experimentEvaluator.output_stage }}</template>
      </p>
      <p v-if="experimentEvaluator" class="muted">{{ experimentEvaluator.purpose }}</p>
      <p v-else class="muted">评分器信息未加载。<button type="button" class="link" @click="loadExperimentEvaluators">重试</button></p>
      <button type="button" class="primary"
              :disabled="experimentSubmitting || datasetLoading || !experimentEvaluator || !frozenDataset"
              @click="submitExperiment">
        {{ experimentSubmitting ? '提交中…' : '运行诊断复评' }}
      </button>
      <p v-if="experimentSubmitError" class="inline-error">{{ experimentSubmitError }}</p>
    </template>

    <h4 class="sub-title">实验记录<span class="hint">只轮询当前查看的排队/运行中作业；选择两个已完成作业比较，差值 = 候选 − 基线</span></h4>
    <div class="toolbar">
      <button type="button" class="ghost" :disabled="experimentListLoading" @click="refreshExperiments">刷新实验记录</button>
      <span class="muted">共 {{ num(experimentTotal) }} 条 · 每页 {{ num(experimentLimit) }} 条</span>
      <button type="button" class="ghost" :disabled="experimentOffset <= 0 || experimentListLoading" @click="experimentPage(-1)">上一页</button>
      <button type="button" class="ghost" :disabled="experimentOffset + experimentLimit >= experimentTotal || experimentListLoading" @click="experimentPage(1)">下一页</button>
    </div>
    <p v-if="experimentListError" class="inline-error">{{ experimentListError }}</p>
    <table v-if="experimentJobs.length" class="table">
      <thead><tr><th>时间</th><th>数据集</th><th>评分器</th><th class="num">进度</th><th>状态</th><th>运行</th><th></th></tr></thead>
      <tbody>
        <tr v-for="job in experimentJobs" :key="job.job_id" :class="{ active: currentExperimentJobId === job.job_id }">
          <td class="muted nowrap">{{ experimentTime(job.created_at) }}</td>
          <td class="mono">{{ short(job.dataset_id, 12) }}</td>
          <td class="muted">{{ job.evaluator.name }} v{{ job.evaluator.version }}</td>
          <td class="num">{{ num(job.progress) }}%</td>
          <td>{{ experimentStatusLabel(job.status) }}</td>
          <td class="mono muted">{{ job.evaluation_run_id ? short(job.evaluation_run_id, 10) : '—' }}</td>
          <td class="nowrap">
            <button type="button" class="link" @click="openExperiment(job.job_id)">查看</button>
            <button v-if="job.status === 'queued' || job.status === 'running'" type="button" class="link" @click="cancelExperimentJob(job.job_id)">取消</button>
            <template v-if="job.status === 'completed' && job.evaluation_run_id">
              <button type="button" class="link" @click="setCompareSide('baseline', job.job_id)">设为基线</button>
              <button type="button" class="link" @click="setCompareSide('candidate', job.job_id)">设为候选</button>
            </template>
          </td>
        </tr>
      </tbody>
    </table>
    <p v-else class="empty-hint">还没有诊断复评实验；冻结数据集后可运行一次复评。</p>

    <div v-if="compareBaselineId || compareCandidateId" class="toolbar">
      <span class="chip">基线 {{ compareSelectionText(compareBaselineId) }}</span>
      <span class="chip">候选 {{ compareSelectionText(compareCandidateId) }}</span>
      <button type="button" class="link" :disabled="comparing || !compareBaselineId || !compareCandidateId" @click="swapCompareSides">交换基线/候选</button>
      <button type="button" class="primary" :disabled="comparing || !compareBaselineId || !compareCandidateId || Boolean(compareSelectionHint)" @click="runCompare">
        {{ comparing ? '比较中…' : '比较两次运行' }}
      </button>
    </div>
    <p v-if="compareSelectionHint" class="muted">{{ compareSelectionHint }}</p>
    <p v-if="compareError" class="inline-error">{{ compareError }}</p>
    <template v-if="compareResult">
      <h4 class="sub-title">对比结果<span class="hint">冻结诊断复评，未重新执行智能体</span></h4>
      <p class="muted break">
        数据集 <span class="mono">{{ short(compareResult.dataset_id, 16) }}…</span>
        · 评分器 {{ compareResult.evaluator.name }} v{{ compareResult.evaluator.version }}
        <button type="button" class="link" @click="openSourceDataset(compareResult.dataset_id)">查看来源数据集</button>
      </p>
      <div class="stat-row">
        <div class="stat"><span class="stat-value">{{ num(compareResult.comparison.total_cases) }}</span><span class="stat-label">总案例</span></div>
        <div class="stat"><span class="stat-value">{{ num(compareResult.comparison.paired_count) }}</span><span class="stat-label">配对案例</span></div>
        <div class="stat"><span class="stat-value">{{ metricPct(compareResult.comparison.paired_coverage) }}</span><span class="stat-label">配对覆盖率</span></div>
        <div class="stat"><span class="stat-value">{{ metricPct(compareResult.comparison.baseline_coverage) }} → {{ metricPct(compareResult.comparison.candidate_coverage) }}</span><span class="stat-label">两侧评分覆盖率</span></div>
      </div>
      <table class="table">
        <thead><tr><th>侧</th><th class="num">可评分</th><th class="num">无法判定</th><th class="num">不支持评分</th><th class="num">评分失败</th></tr></thead>
        <tbody>
          <tr>
            <td>基线</td>
            <td class="num">{{ num(compareResult.comparison.baseline_counts.scored) }}</td>
            <td class="num">{{ num(compareResult.comparison.baseline_counts.unknown) }}</td>
            <td class="num">{{ num(compareResult.comparison.baseline_counts.unsupported) }}</td>
            <td class="num">{{ num(compareResult.comparison.baseline_counts.failed) }}</td>
          </tr>
          <tr>
            <td>候选</td>
            <td class="num">{{ num(compareResult.comparison.candidate_counts.scored) }}</td>
            <td class="num">{{ num(compareResult.comparison.candidate_counts.unknown) }}</td>
            <td class="num">{{ num(compareResult.comparison.candidate_counts.unsupported) }}</td>
            <td class="num">{{ num(compareResult.comparison.candidate_counts.failed) }}</td>
          </tr>
        </tbody>
      </table>
      <p v-if="compareResult.comparison.mean_comparison === 'no_paired_cases'" class="muted">无可配对案例：两侧没有同时评分的案例，不计算均值差。</p>
      <table v-else class="table">
        <thead><tr><th>指标</th><th class="num">基线</th><th class="num">候选</th><th class="num">差值</th></tr></thead>
        <tbody>
          <tr v-for="(value, name) in compareResult.comparison.baseline" :key="name">
            <td class="mono">{{ name }}</td>
            <td class="num">{{ metricValue(value) }}</td>
            <td class="num">{{ metricValue(compareResult.comparison.candidate[name]) }}</td>
            <td class="num">{{ metricValue(compareResult.comparison.deltas[name]) }}</td>
          </tr>
        </tbody>
      </table>
      <table class="table">
        <thead><tr><th>案例</th><th>基线</th><th>候选</th><th>关系</th><th>指标差值</th></tr></thead>
        <tbody>
          <tr v-for="row in compareResult.comparison.cases" :key="row.case_id">
            <td class="mono">{{ short(row.case_id, 12) }}</td>
            <td>{{ datasetStatusLabel(row.baseline_status) }}</td>
            <td>{{ datasetStatusLabel(row.candidate_status) }}</td>
            <td>{{ relationLabel(row.relation) }}</td>
            <td class="muted wrap">{{ metricDeltasText(row.metric_deltas) }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <template v-if="currentExperimentJobId">
      <h4 class="sub-title">实验详情<span class="hint">{{ experimentDetail ? experimentDetail.job_id : currentExperimentJobId }}</span>
        <button v-if="experimentDetail?.dataset_id || frozenDataset" type="button" class="link"
                @click="openSourceDataset(experimentDetail?.dataset_id || frozenDataset?.dataset_id)">查看来源数据集</button>
      </h4>
      <p class="muted">
        <template v-if="experimentDetail">
          状态 {{ experimentStatusLabel(experimentDetail.status) }} · 进度 {{ num(experimentDetail.progress) }}%
          <span v-if="experimentDetail.error"> · {{ experimentDetail.error }}</span>
        </template>
        <template v-else>状态未知（详情尚未加载）</template>
        <button type="button" class="link" :disabled="experimentDetailLoading" @click="refreshExperimentDetail">手动刷新</button>
      </p>
      <template v-if="experimentDetail?.result">
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ num(experimentDetail.result.counts.scored) }}</span><span class="stat-label">可评分 · 覆盖率 {{ metricPct(experimentDetail.result.coverage) }}</span></div>
          <div class="stat"><span class="stat-value">{{ num(experimentDetail.result.counts.unknown) }}</span><span class="stat-label">无法判定</span></div>
          <div class="stat"><span class="stat-value">{{ num(experimentDetail.result.counts.unsupported) }}</span><span class="stat-label">不支持评分</span></div>
          <div class="stat"><span class="stat-value">{{ num(experimentDetail.result.counts.failed) }}</span><span class="stat-label">评分失败</span></div>
        </div>
        <p class="muted break">
          运行 <span class="mono">{{ experimentDetail.result.evaluation_run_id }}</span>
          · 快照 <span class="mono">{{ experimentDetail.result.snapshot_id || '—' }}</span>
          · {{ versionsText(experimentDetail.result.versions) }}
        </p>
        <table class="table">
          <thead><tr><th>案例</th><th>状态</th><th>数值指标</th></tr></thead>
          <tbody>
            <tr v-for="row in experimentDetail.result.cases" :key="row.case_id">
              <td class="mono">{{ short(row.case_id, 12) }}</td>
              <td>{{ datasetStatusLabel(row.status) }}</td>
              <td class="muted wrap">{{ metricsText(row.metrics) }}</td>
            </tr>
          </tbody>
        </table>
      </template>
      <p v-else-if="experimentDetail && (experimentDetail.status === 'queued' || experimentDetail.status === 'running')" class="muted">
        作业仍在队列/执行中；页面只轮询当前查看的作业。若本环境未启动 worker 进程，作业会保持排队，可稍后手动刷新。
      </p>
    </template>
    <p v-if="experimentDetailError" class="inline-error">{{ experimentDetailError }}</p>
    </template>

    <article v-if="selected && showRunDetail" ref="detail" class="run-detail">
      <header class="detail-head">
        <div>
          <h4 v-if="entry">{{ sourceLabel(entry.source) }} · {{ entry.provider }} / {{ entry.model }}</h4>
          <h4 v-else>子运行 · 不在当前报告索引里</h4>
          <p class="mono break">{{ selected.session_id }} · {{ selected.run_id }}</p>
          <p v-if="entry" class="muted">{{ localTime(entry.first_call) }} ~ {{ localTime(entry.last_call) }}</p>
          <button v-if="returnTo" type="button" class="link" @click="openRun(returnTo)">返回 {{ returnTo.run_id }}</button>
        </div>
        <button type="button" class="ghost" @click="closeRun">关闭</button>
      </header>

      <div v-if="entry" class="stat-row">
        <div class="stat"><span class="stat-value">{{ num(entry.model_calls) }}</span><span class="stat-label">模型调用 · {{ num(entry.model_failures) }} 次失败</span></div>
        <div class="stat" :class="{ warn: entry.tool_errors }"><span class="stat-value">{{ num(entry.tool_errors) }}</span><span class="stat-label">带错误标记的工具调用 / 共 {{ num(entry.tool_calls) }}</span></div>
        <div class="stat"><span class="stat-value">{{ num(entry.redundant_calls) }}</span><span class="stat-label">重复调用</span></div>
        <div class="stat"><span class="stat-value">{{ chars(entry.max_context_chars) }}</span><span class="stat-label">最大上下文 · 非文本 {{ chars(entry.max_multimodal_chars) }}</span></div>
        <div class="stat"><span class="stat-value">{{ seconds(entry.duration_ms) }}</span><span class="stat-label">模型耗时累计</span></div>
      </div>
      <p v-else class="muted">该运行不在当前报告范围内，只显示上下文轨迹诊断。</p>

      <template v-if="entry">
        <h4 class="sub-title">带错误标记的工具调用</h4>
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
        <p v-else class="muted">没有带错误标记的工具调用。</p>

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
      <p v-else-if="assessment && assessment.reason === 'context_scan_incomplete'" class="muted">
        上下文记录扫描未完成或存在无法读取的记录，当前无法确认这次运行的步骤覆盖情况。
      </p>
      <p v-else-if="assessment && !assessment.steps_recorded" class="muted">
        在本次完整扫描范围内没有找到该运行的逐步上下文记录。
      </p>
      <template v-else-if="assessment && assessment.summary">
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ statusLabel(summary.run.status) }}</span><span class="stat-label">运行状态 · {{ seconds(summary.run.wall_ms) }}</span></div>
          <div class="stat"><span class="stat-value">{{ num(summary.coverage.session_steps) }}</span><span class="stat-label">步骤</span></div>
          <div class="stat" :class="{ warn: summary.checks.fail }">
            <span class="stat-value">{{ num(summary.checks.fail) }}</span>
            <span class="stat-label">检查未通过 · 通过 {{ num(summary.checks.pass) }} / 无法判定 {{ num(summary.checks.unknown) }}</span>
          </div>
          <div class="stat"><span class="stat-value">{{ num(summary.models.logical_calls) }}</span><span class="stat-label">模型调用 · 输入 {{ num(summary.models.reported_usage.input_tokens) }} / 输出 {{ num(summary.models.reported_usage.output_tokens) }} token</span></div>
        </div>
        <p v-if="summary.status !== 'available'" class="muted">诊断状态 {{ summary.status }}：{{ coverageGaps }}</p>

        <h4 class="sub-title">逐项检查<span class="hint">只依据已记录的事件判定；无法判定的检查不计入通过率</span></h4>
        <table class="table">
          <thead><tr><th>检查</th><th class="num">通过</th><th class="num">未通过</th><th class="num">无法判定</th></tr></thead>
          <tbody>
            <tr v-for="[name, row] in checkRows" :key="name">
              <td>{{ checkName(name) }}<span class="mono muted check-id">{{ name }}</span></td>
              <td class="num text-good">{{ num(row.pass) }}</td>
              <td class="num" :class="{ 'text-bad': row.fail }">{{ num(row.fail) }}</td>
              <td class="num muted">{{ num(row.unknown) }}</td>
            </tr>
          </tbody>
        </table>

        <h4 class="sub-title">工具调用过程<span class="hint">同一次运行内记录到的工具事件</span></h4>
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ num(summary.process.tool_calls) }}</span><span class="stat-label">工具调用</span></div>
          <div class="stat" :class="{ warn: summary.process.repeated_tool_calls }">
            <span class="stat-value">{{ num(summary.process.repeated_tool_calls) }}</span>
            <span class="stat-label">原样重复调用 · 同工具同参数</span>
          </div>
          <div class="stat" :class="{ warn: summary.process.failed_tool_calls }">
            <span class="stat-value">{{ num(summary.process.failed_tool_calls) }}</span>
            <span class="stat-label">失败的工具调用</span>
          </div>
          <div v-if="summary.process.stub_calls" class="stat" :class="{ warn: summary.process.stub_calls_without_recorded_delivery }">
            <span class="stat-value">{{ num(summary.process.stub_calls) }}</span>
            <span class="stat-label">存根工具调用 · {{ num(summary.process.stub_calls_without_recorded_delivery) }} 次调用前没有契约送达记录</span>
          </div>
        </div>

        <h4 class="sub-title">未通过与无法判定的检查<span class="hint">未通过在前</span></h4>
        <table v-if="summary.finding_examples.length" class="table">
          <thead><tr><th class="num">迭代</th><th>检查</th><th>结果</th><th>证据</th></tr></thead>
          <tbody>
            <tr v-for="(finding, index) in summary.finding_examples" :key="index">
              <td class="num">{{ stepLabel(finding.step_id) }}</td>
              <td class="nowrap">{{ checkName(finding.check) }}<span class="mono muted check-id">{{ finding.check }}</span></td>
              <td><span :class="['tag', finding.status === 'fail' ? 'warn' : 'soft']">{{ checkLabel(finding.status) }}</span></td>
              <td class="muted wrap">{{ evidenceText(finding.evidence) }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="muted">没有未通过的检查。</p>
        <p v-if="summary.finding_examples_truncated" class="muted">只显示前 {{ num(summary.finding_examples.length) }} 条。</p>

        <template v-if="summary.child_runs.length">
          <h4 class="sub-title">子运行<span class="hint">委派出去的子代理与工作流节点，各有自己的调用轨迹</span></h4>
          <table class="table">
            <thead><tr><th>运行</th><th class="num">模型调用</th><th>父运行</th><th>发起委派的调用</th><th>工作流 / 节点</th><th>关联</th><th></th></tr></thead>
            <tbody>
              <tr v-for="child in summary.child_runs" :key="runKey(child)">
                <td class="mono break">{{ child.run_id }}</td>
                <td class="num">{{ num(child.model_calls) }}</td>
                <td class="mono muted">{{ child.parent_run_id || '—' }}</td>
                <td class="mono muted">{{ child.parent_tool_call_id || '—' }}</td>
                <td class="mono muted">{{ child.workflow ? `${child.workflow.workflow_id} / ${child.workflow.task_id}` : '—' }}</td>
                <td>
                  <span :class="['tag', associationTag(child.association)]">{{ associationLabel(child.association) }}</span>
                  <span v-if="associationReason(child.association)" class="muted"> · {{ associationReason(child.association) }}</span>
                </td>
                <td><button type="button" class="link" @click="openChild(child)">诊断</button></td>
              </tr>
            </tbody>
          </table>
          <p v-if="summary.child_runs_truncated" class="muted">只列出前 {{ num(summary.child_runs.length) }} 个子运行。</p>
        </template>

        <template v-if="workflowNodes.length">
          <h4 class="sub-title">工作流节点<span class="hint">外层执行状态与内层结果声明分列；关联缺口按证据展示</span></h4>
          <table class="table">
            <thead><tr><th>工作流 / 节点</th><th>尝试</th><th>执行状态</th><th>结果声明</th><th>子运行</th><th class="num">模型调用</th><th>关联</th><th></th></tr></thead>
            <tbody>
              <tr v-for="node in workflowNodes" :key="`${node.workflow_id}|${node.task_id}`">
                <td class="mono break">
                  {{ node.workflow_id }} / {{ node.task_id }}
                  <span v-if="node.target_mode" class="muted"> · {{ node.target_mode }}</span>
                </td>
                <td class="num muted">{{ node.attempts && node.attempts.length ? node.attempts.join(', ') : '—' }}</td>
                <td><span :class="['tag', node.execution_status === 'failed' ? 'warn' : 'soft']">{{ executionLabel(node.execution_status) }}</span></td>
                <td>{{ node.result_status ? (resultStatusLabels[node.result_status] || node.result_status) : '未记录' }}</td>
                <td class="mono muted wrap">{{ nodeRunText(node) }}</td>
                <td class="num">{{ node.model_calls === null || node.model_calls === undefined ? '—' : num(node.model_calls) }}</td>
                <td>
                  <span :class="['tag', associationTag(node.association)]">{{ associationLabel(node.association) }}</span>
                  <span v-if="associationReason(node.association)" class="muted"> · {{ associationReason(node.association) }}</span>
                </td>
                <td>
                  <button v-if="nodeChildRun(node)" type="button" class="link" @click="openChild(nodeChildRun(node))">诊断</button>
                  <span v-else class="muted">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
        <p v-for="workflow in summary.workflows" :key="workflow.workflow_id" class="muted">
          工作流 {{ workflow.workflow_id }}：可归属 {{ num(workflow.model_calls.attributable) }} 次模型调用；
          无法归属 {{ num(workflow.model_calls.unresolved) }}；范围外 {{ num(workflow.model_calls.out_of_scope) }}。
        </p>
        <p v-if="workflowScanIncomplete" class="muted">
          工作流扫描不完整：读入 {{ num(summary.workflow_scan?.files_read) }} 份，不可读 {{ num(summary.workflow_scan?.unreadable_files) }}，
          超大跳过 {{ num(summary.workflow_scan?.skipped_oversized_files) }}<span v-if="summary.workflow_scan?.truncated">，列表已截断</span>。
        </p>

        <table class="table">
          <thead><tr><th class="num">迭代</th><th>时间</th><th class="num">耗时</th><th>状态</th><th class="num">模型调用</th><th>工具调用</th><th class="num">上下文估算 token</th><th>检查</th><th>交付</th></tr></thead>
          <tbody>
            <tr v-for="row in stepRows" :key="row.step_id">
              <td class="num">#{{ row.iteration }}<span v-if="row.phase !== 'iteration'" class="muted"> {{ row.phase }}</span></td>
              <td class="muted nowrap">{{ localTime(row.started_at) }}</td>
              <td class="num">{{ seconds(row.duration_ms) }}</td>
              <td>{{ statusLabel(row.status) }}</td>
              <td class="num">{{ num(row.model_calls) }}</td>
              <td class="wrap">
                <span v-for="(call, index) in row.tool_uses" :key="call.tool_call_id || index" :class="['tool-chip', { failed: toolFailed(row, call) }]">{{ call.tool }}</span>
              </td>
              <td class="num muted">{{ tokensText(row.token_estimates) }}</td>
              <td class="nowrap">
                <span v-if="row.tally" :class="['tag', row.tally.fail ? 'warn' : 'soft']" :title="row.tally.title">
                  {{ row.tally.fail }} 未通过 · {{ row.tally.unknown }} 无法判定
                </span>
                <span v-else class="muted">—</span>
              </td>
              <td class="muted">{{ row.delivery ? statusLabel(row.delivery.status) : '—' }}</td>
            </tr>
          </tbody>
        </table>
        <button v-if="stepsPaging.has_more" type="button" class="ghost" :disabled="detailLoading" @click="loadOlderSteps">载入更早的步骤</button>
      </template>
    </article>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  cancelExperiment as cancelExperimentApi,
  compareExperiments as compareExperimentsApi,
  compareReport, createTrajectoryDataset, getAssessment, getExperiment,
  getReport, getSteps, getTrajectoryDataset, listExperimentEvaluators,
  listExperiments, listRuns, previewTrajectoryDataset, startReport,
  submitExperiment as submitExperimentApi
} from '@/api/evaluationTrajectory.js'

const props = defineProps({
  embedded: { type: Boolean, default: false },
  // '' = 原独立面板完整视图；分区供评测中心复用同一份状态逻辑。
  section: { type: String, default: '' },
  active: { type: Boolean, default: true },
  presetDatasetId: { type: String, default: '' },
  presetDatasetNonce: { type: Number, default: 0 },
})
const emit = defineEmits(['close', 'navigate-tab', 'open-dataset'])

const standalone = computed(() => !props.section)
const showHeader = computed(() => !props.embedded && standalone.value)
const showOverview = computed(() => standalone.value || props.section === 'overview')
const showTrajectory = computed(() => standalone.value || props.section === 'trajectory')
const showDiagnosticExperiments = computed(() => standalone.value || props.section === 'diagnostic-experiments')
const showRunDetail = computed(() => standalone.value || props.section === 'trajectory')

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
const EXECUTION_LABELS = {
  succeeded: '成功', failed: '失败', cancelled: '已取消', blocked: '被阻断',
  pending: '待执行', running: '运行中', unknown: '未知'
}
const ASSOCIATION_LABELS = {
  linked: '已关联', session_only: '仅关联会话', unknown: '关联未知', conflict: '关联冲突'
}
const ASSOCIATION_REASONS = {
  workflow_parent_not_recorded: '工作流未记录父运行',
  parent_tool_call_not_recorded: '未记录发起工具调用',
  parent_tool_call_not_in_run: '父工具调用不在该运行步骤中',
  node_has_multiple_sessions: '同一节点出现多个子会话',
  node_attempt_sessions_conflict: '同一次尝试出现多个子会话',
  node_run_not_recorded: '节点未记录子运行，按唯一会话匹配',
  multiple_runs_in_session: '同一子会话有多次运行，无法归属到具体一次',
  node_child_not_recorded: '节点未记录子会话',
  run_claimed_by_multiple_nodes: '同一子运行被多个节点引用',
  run_claimed_by_multiple_workflows: '同一子运行被多个工作流引用，且证据矛盾无法裁决',
  run_claimed_by_another_workflow: '该子运行归属另一工作流',
  parent_call_evidence_conflict: '子运行记录的父调用不属于本工作流，已排除归属',
  parent_run_not_scanned: '父运行不在本次扫描范围',
  partial_parent_ids: '父运行与发起调用只记录了一部分',
  child_run_not_recorded_on_delegation: '委派记录未回写子运行，仅按会话关联',
  multiple_delegations_share_session: '多次委派共用同一子会话',
  parent_session_only: '只有父会话记录',
  parent_not_recorded: '未记录父运行',
  run_is_own_parent: '子运行指向自身为父运行',
}
const CHECK_LABELS = { pass: '通过', fail: '未通过', unknown: '无法判定' }
const CHECK_NAMES = {
  model_call_link: '模型调用关联',
  provider_payload_observed: '请求载荷留档',
  request_budget: '请求预算',
  tool_visible_at_send: '发出请求时工具可见',
  context_assembly: '上下文组装',
  tool_visible: '工具可见',
  history_reduced: '压缩后历史缩减',
  stub_call: '存根工具调用',
  tool_call_repeat: '原样重复调用',
  tool_failure_recovery: '失败后恢复'
}
// 服务端给出的无法判定原因；没有对应文案的原因码原样显示。
const REASON_LABELS = {
  compaction_result_missing: '压缩结果缺失',
  history_reset_between_calls: '两次调用之间有压缩或用户介入',
  previous_result_unknown: '上一次调用的结果缺失',
  result_unknown: '本次调用的结果缺失',
  retry_result_unknown: '重试的结果缺失',
  no_retry_in_next_iteration: '下一轮没有再调用该工具，是否绕行无法从记录判断',
  session_history_incomplete: '更早的会话历史没有扫全',
  failure_cause_unknown: '工具失败原因没有记录，无法归因到参数契约',
  same_iteration_calls: '调用来自同一迭代，无法确认先前结果已进入模型上下文',
  repeat_necessity_unknown: '参数相同，是否需要重新查询仍待复核',
  retry_relationship_unknown: '现有记录无法确认后续调用与失败调用的重试关系',
  retry_evidence_incomplete: '重试期间的事件或迭代覆盖不完整',
  identical_retry_succeeded: '下一完整迭代的同工具同参数调用成功',
  identical_retry_failed: '后续同工具同参数调用仍失败，恢复情况待复核'
}
const CAUSE_PREVIEW = 12
const RANK_LIMIT = 30
const RANK_MATCH_LIMIT = 200
// 冻结数据集的状态与证据缺口文案（缺口键来自已冻结的覆盖率摘要）。
const DATASET_STATUS_LABELS = {
  scored: '可评分', unknown: '无法判定', unsupported: '不支持评分', failed: '评分失败'
}
const EXPERIMENT_STATUS_LABELS = {
  queued: '排队中', running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消'
}
const RELATION_LABELS = {
  paired: '双方已评分', lost_scoring: '失去评分',
  gained_scoring: '新增评分', unscored_both: '双方未评分'
}
const DATASET_GAP_LABELS = {
  session_steps_truncated: '步骤列表截断',
  session_scan_truncated: '会话扫描截断',
  model_scan_truncated: '模型记录扫描截断',
  unreadable_context_records_in_scan: '上下文记录无法读取',
  unreadable_model_records_in_scan: '模型记录无法读取',
  dropped_step_events: '步骤事件丢失',
  malformed_model_references: '模型关联标识无效',
  missing_model_records: '模型记录缺失',
  unlinked_session_model_calls: '模型调用未关联步骤',
  child_runs_conflict: '子运行关联冲突',
  child_runs_unknown: '子运行关联未知',
  workflow_files_unreadable: '工作流文件不可读',
  workflow_files_truncated: '工作流文件列表截断'
}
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
// 从某个运行的诊断进入子运行时记下来路，诊断头部给出返回入口。
const returnTo = ref(null)
const assessment = ref(null)
const steps = ref([])
const stepsPaging = ref({ has_more: false, oldest_step_id: null })
const detailLoading = ref(false)
const detail = ref(null)
// 冻结数据集：勾选跨筛选保留；名称或选择变化立即让旧预览失效。
const pickedRuns = ref([])
const datasetName = ref('')
const preview = ref(null)
const previewing = ref(false)
const saving = ref(false)
const datasetError = ref('')
const savedDataset = ref(null)
const copiedDataset = ref(false)
const openDatasetId = ref('')
const frozenDataset = ref(null)
const datasetLoading = ref(false)
let previewGeneration = 0
let datasetLoadGeneration = 0
// 诊断复评实验：列表、当前作业、对比选择各自独立，切换时用代次丢弃迟到响应。
const experimentEvaluator = ref(null)
const experimentJobs = ref([])
const experimentTotal = ref(0)
const experimentOffset = ref(0)
const experimentListLoading = ref(false)
const experimentListError = ref('')
const experimentSubmitting = ref(false)
const experimentSubmitError = ref('')
const currentExperimentJobId = ref('')
const experimentDetail = ref(null)
const experimentDetailLoading = ref(false)
const experimentDetailError = ref('')
const compareBaselineId = ref('')
const compareCandidateId = ref('')
// 跨页保留两侧作业的数据集与评分器信息（列表翻页后仍可展示/校验）。
const compareJobInfo = ref({})
const compareResult = ref(null)
const compareError = ref('')
const comparing = ref(false)
const experimentLimit = 10
let experimentListGeneration = 0
let experimentDetailGeneration = 0
let compareGeneration = 0
let experimentPollTimer = null
// 记录当前在飞的轮询所属详情代次；新作业不受旧轮询影响。
let experimentPollToken = null
let timer = null
// 报告由哪次作业产出；换了一份报告就重取运行索引并清掉对比结果。
let loadedJob = null
let reportGeneration = 0
let compareReportGeneration = 0
// 运行诊断的请求代次：切换或关闭运行后，旧请求的返回不再写入。
let detailGeneration = 0
let disposed = false

const running = computed(() => job.value?.state === 'running')
const overview = computed(() => report.value?.overview || {})
const composition = computed(() => report.value?.context_composition || { share: {} })
const toolCalls = computed(() => report.value?.tool_calls || {})
const resultStatusLabels = {
  success: '成功', empty: '空结果', partial: '部分结果', failed: '失败', created: '已创建',
  cancelled: '已取消', missing: '未记录结果', unknown: '状态未知', conflicting: '状态冲突',
}
const repeats = computed(() => toolCalls.value.repeated_calls || {})
const usage = computed(() => report.value?.usage_reporting || {})
const causes = computed(() => toolCalls.value.failure_causes || [])
const summary = computed(() => assessment.value?.summary || null)
const workflowNodes = computed(() => (summary.value?.workflows || []).flatMap(workflow =>
  (workflow.nodes || []).map(node => ({ ...node, workflow_id: workflow.workflow_id }))))
const workflowScanIncomplete = computed(() => {
  const scan = summary.value?.workflow_scan
  return Boolean(scan && (scan.unreadable_files || scan.skipped_oversized_files || scan.truncated))
})
const entry = computed(() => runs.value.find(run => selected.value && runKey(run) === runKey(selected.value)) || null)
const pickedKeys = computed(() => new Set(pickedRuns.value.map(runKey)))
const canPreview = computed(() => !previewing.value && !saving.value
  && datasetName.value.trim().length >= 1 && pickedRuns.value.length >= 1)
// 明显不匹配时在客户端提示；服务端仍会校验。
const compareSelectionHint = computed(() => {
  if (!compareBaselineId.value || !compareCandidateId.value) return ''
  const baseline = compareJobInfo.value[compareBaselineId.value]
  const candidate = compareJobInfo.value[compareCandidateId.value]
  if (!baseline || !candidate) return ''
  if (baseline.dataset_id !== candidate.dataset_id) return '两次实验的数据集不同，不能比较'
  if (baseline.evaluator.version !== candidate.evaluator.version) return '评分器版本不同，不能比较'
  return ''
})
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
  // 无筛选时按所选指标取前 N；有筛选时按时间列出全部命中（上千个运行里搜一个会话才有意义）。
  if (filtering || sortKey.value === 'last_call') return rows.slice(0, filtering ? RANK_MATCH_LIMIT : RANK_LIMIT)
  return rows.sort((a, b) => b[sortKey.value] - a[sortKey.value]).slice(0, RANK_LIMIT)
})
const coverageGaps = computed(() => {
  const coverage = summary.value?.coverage || {}
  const labels = {
    session_steps_truncated: '步骤列表已截断', session_scan_truncated: '会话扫描已截断',
    model_scan_truncated: '模型记录扫描已截断',
    unreadable_context_records_in_scan: '上下文记录无法读取', unreadable_model_records_in_scan: '模型记录无法读取',
    dropped_step_events: '步骤事件丢失', malformed_model_references: '模型关联标识无效',
    missing_model_records: '模型记录缺失', unlinked_session_model_calls: '模型调用未关联步骤'
  }
  return Object.entries(labels)
    .filter(([key]) => coverage[key] === true || coverage[key] > 0)
    .map(([key, label]) => typeof coverage[key] === 'boolean' ? label : `${label} ${coverage[key]}`)
    .join('、') || '运行交付状态尚无法确认'
})
const checkRows = computed(() => Object.entries(summary.value?.checks_by_name || {}))
// 步骤表每行带上落在这一步的未通过 / 无法判定检查；只覆盖诊断摘要里列出的样例。
const stepRows = computed(() => {
  const grouped = new Map()
  for (const finding of summary.value?.finding_examples || []) {
    if (!finding.step_id) continue
    if (!grouped.has(finding.step_id)) grouped.set(finding.step_id, [])
    grouped.get(finding.step_id).push(finding)
  }
  return steps.value.map(step => {
    const findings = grouped.get(step.step_id) || []
    const fail = findings.filter(finding => finding.status === 'fail').length
    return {
      ...step,
      tally: findings.length ? {
        fail, unknown: findings.length - fail,
        title: findings.map(finding => `${checkName(finding.check)}：${checkLabel(finding.status)}`).join('\n')
      } : null
    }
  })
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
const executionLabel = value => EXECUTION_LABELS[value] || value || '未知'
const associationLabel = value => ASSOCIATION_LABELS[value?.status] || '未记录'
const associationTag = value => (value?.status === 'linked' || value?.status === 'session_only' ? 'soft' : 'warn')
const associationReason = value => (value?.reason ? (ASSOCIATION_REASONS[value.reason] || value.reason) : '')
const nodeRunText = node => {
  const runs = node?.child_runs || []
  if (!runs.length) return '未记录'
  return runs.map(run => `${run.session_id} / ${run.run_id}`).join('、')
}
// 只在有明确子会话+运行对且无冲突时提供下钻；其余保持不可点。
const nodeChildRun = node => {
  if (!node?.child_runs?.length) return null
  if (['unknown', 'conflict'].includes(node.association?.status)) return null
  return node.child_runs.length === 1 ? node.child_runs[0] : null
}
const checkLabel = value => CHECK_LABELS[value] || value
const checkName = value => CHECK_NAMES[value] || value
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
  .map(([key, value]) => {
    if (value === null || value === undefined) return key
    // 指向另一次调用的引用（重复的那一次、改参的重试、契约送达）换成迭代号，便于在步骤表里对上。
    if (typeof value === 'object') return value.step_id ? `${key}=${stepLabel(value.step_id)}` : key
    if (key === 'reason') return `${key}=${REASON_LABELS[value] || value}`
    return `${key}=${value}`
  })
  .join('  ') || '—'
const stepLabel = stepId => {
  if (!stepId) return '—'
  const step = steps.value.find(row => row.step_id === stepId)
  return step ? `#${step.iteration}` : stepId.slice(-6)
}

function fail(exc) {
  error.value = exc && exc.message ? exc.message : String(exc)
}

function reportVisible() {
  return props.active !== false && (!props.section || props.section === 'overview')
}

function experimentVisible() {
  return props.active !== false && (!props.section || props.section === 'diagnostic-experiments')
}

function schedule() {
  clearTimeout(timer)
  if (disposed || !reportVisible()) return
  timer = setTimeout(async () => {
    timer = null
    if (disposed || !reportVisible() || !running.value) return
    elapsed.value = Math.round((Date.now() - new Date(job.value.started_at).getTime()) / 1000)
    await loadReport()
  }, POLL_MS)
}

async function loadReport() {
  const generation = ++reportGeneration
  try {
    const body = await getReport()
    if (disposed || generation !== reportGeneration) return
    report.value = body.report
    job.value = body.status
    // 作业标识：每份报告对应一次作业；状态文件缺失时退回固定标识，保证索引至少加载一次。
    const jobKey = body.status ? (body.status.archive || body.status.finished_at) : 'static'
    if (report.value && jobKey !== loadedJob) {
      comparison.value = null
      await loadRuns()
      if (generation !== reportGeneration) return
      loadedJob = jobKey
    }
  } catch (exc) {
    if (!disposed && generation === reportGeneration) error.value = exc.message || String(exc)
  } finally {
    if (!disposed && generation === reportGeneration && reportVisible() && running.value) schedule()
  }
}

async function loadRuns() {
  const body = await listRuns()
  if (disposed) return
  runs.value = body.runs || []
  // 刷新运行索引后，清掉已不在索引里的过期选择（仍有效的选择保留）。
  const known = new Set(runs.value.map(runKey))
  const kept = pickedRuns.value.filter(run => known.has(runKey(run)))
  if (kept.length !== pickedRuns.value.length) {
    pickedRuns.value = kept
    invalidatePreview()
  }
}

async function generate() {
  error.value = ''
  try {
    job.value = await startReport(sinceDate.value)
    elapsed.value = 0
    schedule()
  } catch (exc) {
    fail(exc)
  }
}

async function compare() {
  const generation = ++compareReportGeneration
  error.value = ''
  comparison.value = null
  try {
    const body = await compareReport()
    if (disposed || generation !== compareReportGeneration) return
    const { baseline, candidate, delta } = body.comparison
    comparison.value = {
      ...body,
      kpis: [
        kpi('模型调用', baseline.model_calls, candidate.model_calls, num, delta.model_calls, null, null),
        kpi('工具错误标记率', baseline.tool_error_rate, candidate.tool_error_rate, pct, delta.tool_error_rate * 100, 'pp', false),
        kpi('重复调用', baseline.redundant_tool_calls, candidate.redundant_tool_calls, num, delta.redundant_tool_calls, null, false),
        kpi('用量上报率', baseline.input_reported_share, candidate.input_reported_share, pct, delta.input_reported_share * 100, 'pp', true),
        ...COMPOSITION.map(part => kpi(`上下文占比 · ${part.label}`, baseline.composition_share[part.key],
          candidate.composition_share[part.key], pct, delta.composition_share[part.key] * 100, 'pp', null))
      ],
      causes: body.comparison.failure_cause_deltas.filter(row => row.delta !== 0).slice(0, 20)
    }
  } catch (exc) {
    if (!disposed && generation === compareReportGeneration) {
      error.value = exc.message === 'no_previous_report'
        ? '同一范围还没有更早的报告，再生成一次后即可对比。'
        : exc.message || String(exc)
    }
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
  if (props.section === 'overview') emit('navigate-tab', 'trajectory')
}

function openSourceDataset(datasetId) {
  if (datasetId) emit('open-dataset', datasetId)
}

async function openRun(run) {
  if (isSelected(run)) {
    closeRun()
    return
  }
  returnTo.value = null
  const fromOverview = props.section === 'overview'
  await showRun(run)
  if (fromOverview && selected.value) emit('navigate-tab', 'trajectory')
}

async function openChild(child) {
  returnTo.value = selected.value
  await showRun(child)
}

async function showRun(run) {
  // 连续切换运行时先发出的请求可能后返回：只接收仍是当前运行的结果。
  const generation = ++detailGeneration
  selected.value = { session_id: run.session_id, run_id: run.run_id }
  assessment.value = null
  steps.value = []
  stepsPaging.value = { has_more: false, oldest_step_id: null }
  error.value = ''
  await nextTick()
  if (generation !== detailGeneration || disposed) return
  if (detail.value) detail.value.scrollIntoView({ behavior: 'smooth', block: 'start' })
  detailLoading.value = true
  try {
    const [found, page] = await Promise.all([
      getAssessment(run.session_id, run.run_id),
      getSteps(run.session_id, run.run_id)
    ])
    if (generation !== detailGeneration) return
    assessment.value = found
    steps.value = page.records || []
    stepsPaging.value = { has_more: page.has_more, oldest_step_id: page.oldest_step_id }
  } catch (exc) {
    if (generation === detailGeneration) fail(exc)
  } finally {
    if (generation === detailGeneration) detailLoading.value = false
  }
}

function closeRun() {
  detailGeneration++
  selected.value = null
  returnTo.value = null
  assessment.value = null
  steps.value = []
}

const isRunPicked = run => pickedKeys.value.has(runKey(run))
const datasetStatusLabel = value => DATASET_STATUS_LABELS[value] || value || '—'
const datasetCaseGaps = caseRow => {
  if (!caseRow) return '—'
  if (caseRow.status !== 'scored') {
    if (caseRow.reason === 'context_scan_incomplete') return '上下文扫描不完整或存在不可读记录'
    if (caseRow.reason === 'no_context_steps') return '无上下文步骤记录'
    return '无评分依据'
  }
  const coverage = caseRow.coverage || {}
  const gaps = Object.keys(DATASET_GAP_LABELS)
    .filter(key => coverage[key] === true || coverage[key] > 0)
    .map(key => DATASET_GAP_LABELS[key])
  const checks = caseRow.checks || {}
  const failed = checks.fail ? [`未通过检查 ${checks.fail} 项`] : []
  return [...failed, ...gaps].join('、') || '未记录缺口'
}

function invalidatePreview() {
  previewGeneration++
  preview.value = null
  previewing.value = false
  datasetError.value = ''
}

function toggleRunPick(run) {
  if (isRunPicked(run)) {
    pickedRuns.value = pickedRuns.value.filter(item => runKey(item) !== runKey(run))
  } else {
    if (pickedRuns.value.length >= 20) {
      datasetError.value = '一次最多选择 20 条运行'
      return
    }
    pickedRuns.value = [...pickedRuns.value, { session_id: run.session_id, run_id: run.run_id }]
  }
  invalidatePreview()
}

function clearPickedRuns() {
  pickedRuns.value = []
  invalidatePreview()
}

async function previewDataset() {
  if (!canPreview.value || disposed) return
  const generation = ++previewGeneration
  previewing.value = true
  preview.value = null
  datasetError.value = ''
  try {
    const body = await previewTrajectoryDataset(datasetName.value.trim(), pickedRuns.value)
    if (generation !== previewGeneration || disposed) return
    preview.value = body
  } catch (exc) {
    if (generation === previewGeneration) datasetError.value = exc.message || String(exc)
  } finally {
    if (generation === previewGeneration) previewing.value = false
  }
}

async function saveDataset() {
  if (!preview.value || saving.value || disposed) return
  // 请求参数在点击时快照；保存期间输入已禁用，刷新索引/预览失效也不能丢掉成功回执。
  const name = datasetName.value.trim()
  const runs = pickedRuns.value.map(run => ({ session_id: run.session_id, run_id: run.run_id }))
  const previewHash = preview.value.preview_hash
  saving.value = true
  datasetError.value = ''
  try {
    const body = await createTrajectoryDataset(name, runs, previewHash)
    if (disposed) return
    preview.value = null
    savedDataset.value = body
    frozenDataset.value = body
    copiedDataset.value = false
    resetExperimentView()
    if (props.section) emit('open-dataset', body.dataset_id)
  } catch (exc) {
    if (disposed) return
    // 409 = 证据或选择已变化：停止使用旧预览，提示重新预览。
    preview.value = null
    datasetError.value = `${exc.message || exc}（请重新预览后再保存）`
  } finally {
    saving.value = false
  }
}

async function loadFrozenDatasetById(datasetId) {
  const requestedId = String(datasetId || '').trim().toLowerCase()
  const generation = ++datasetLoadGeneration
  // 切换数据集时立即清除旧选择，读取中或失败后都不能继续提交旧数据集。
  frozenDataset.value = null
  resetExperimentView()
  datasetError.value = ''
  if (!/^[0-9a-f]{64}$/.test(requestedId)) {
    datasetLoading.value = false
    datasetError.value = '数据集 ID 应为 64 位十六进制摘要'
    return
  }
  datasetLoading.value = true
  try {
    const body = await getTrajectoryDataset(requestedId)
    if (generation !== datasetLoadGeneration || disposed) return
    if (!body || body.dataset_id !== requestedId) {
      datasetError.value = '返回的数据集 ID 与请求不一致，已拒绝使用'
      return
    }
    frozenDataset.value = body
  } catch (exc) {
    if (generation === datasetLoadGeneration) datasetError.value = exc.message || String(exc)
  } finally {
    if (generation === datasetLoadGeneration) datasetLoading.value = false
  }
}

async function openDatasetById() {
  await loadFrozenDatasetById(openDatasetId.value)
}

async function copyDatasetId() {
  if (!savedDataset.value?.dataset_id) return
  try {
    await navigator.clipboard.writeText(savedDataset.value.dataset_id)
    copiedDataset.value = true
  } catch {
    datasetError.value = '复制失败，请手动选择 ID'
  }
}

const experimentStatusLabel = value => EXPERIMENT_STATUS_LABELS[value] || value || '—'
// jobs.py 的时间是 time.time() 秒值；只在实验入口换算为毫秒，ISO 字符串保持原样。
const experimentTime = value => (typeof value === 'number' ? localTime(value * 1000) : localTime(value))
const compareSelectionText = jobId => {
  if (!jobId) return '未选'
  const meta = compareJobInfo.value[jobId]
  return meta
    ? `${short(meta.dataset_id, 10)} · ${meta.evaluator.name} v${meta.evaluator.version}`
    : short(jobId, 12)
}
const relationLabel = value => RELATION_LABELS[value] || value || '—'
const metricPct = value => (value === null || value === undefined ? '—' : `${(value * 100).toFixed(1)}%`)
const metricValue = value => (value === null || value === undefined || Number.isNaN(value)
  ? '—' : Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 4 }))
const metricsText = metrics => Object.entries(metrics || {})
  .map(([name, value]) => `${name}=${metricValue(value)}`).join('、') || '—'
const metricDeltasText = deltas => Object.entries(deltas || {})
  .map(([name, value]) => `${name}=${value > 0 ? '+' : ''}${metricValue(value)}`).join('、') || '—'
const versionsText = versions => {
  if (!versions) return '—'
  const parts = []
  if (versions.frozen_dataset_schema !== undefined) parts.push(`数据集结构 v${versions.frozen_dataset_schema}`)
  if (versions.score_evaluator) parts.push(`评分器 v${versions.score_evaluator}`)
  if (versions.context_assessment) parts.push(`诊断生成 v${versions.context_assessment}`)
  return parts.join(' · ') || '—'
}

async function loadExperimentEvaluators() {
  try {
    const body = await listExperimentEvaluators()
    experimentEvaluator.value = (body.evaluators || [])[0] || null
  } catch {
    experimentEvaluator.value = null
  }
}

async function loadExperiments() {
  const generation = ++experimentListGeneration
  experimentListLoading.value = true
  experimentListError.value = ''
  try {
    const body = await listExperiments({ offset: experimentOffset.value, limit: experimentLimit })
    if (generation !== experimentListGeneration || disposed) return
    experimentJobs.value = body.jobs || []
    experimentTotal.value = body.total || 0
    experimentOffset.value = body.offset || 0
  } catch (exc) {
    if (generation === experimentListGeneration) experimentListError.value = exc.message || String(exc)
  } finally {
    if (generation === experimentListGeneration) experimentListLoading.value = false
  }
}

function experimentPage(direction) {
  const next = experimentOffset.value + direction * experimentLimit
  if (next < 0) return
  experimentOffset.value = next
  loadExperiments()
}

function refreshExperiments() {
  loadExperiments()
}

async function submitExperiment() {
  if (!frozenDataset.value || !experimentEvaluator.value || experimentSubmitting.value
      || datasetLoading.value || disposed) return
  experimentSubmitting.value = true
  experimentSubmitError.value = ''
  const datasetId = frozenDataset.value.dataset_id
  const startedJobId = currentExperimentJobId.value
  try {
    const evaluator = experimentEvaluator.value
    const body = await submitExperimentApi(datasetId, { name: evaluator.name, version: evaluator.version })
    if (disposed) return
    await loadExperiments()
    if (disposed) return
    // 提交期间切换了数据集或打开了别的作业：不再自动打开旧提交，作业仍可在历史中找回。
    if (frozenDataset.value?.dataset_id !== datasetId || currentExperimentJobId.value !== startedJobId) {
      return
    }
    await openExperiment(body.job_id)
  } catch (exc) {
    if (!disposed && frozenDataset.value?.dataset_id === datasetId) {
      experimentSubmitError.value = exc.message || String(exc)
    }
  } finally {
    experimentSubmitting.value = false
  }
}

async function openExperiment(jobId) {
  currentExperimentJobId.value = jobId
  const generation = ++experimentDetailGeneration
  // 切换/刷新详情时作废在飞的轮询并释放其忙状态，新作业可独立继续。
  stopExperimentPoll()
  experimentPollToken = null
  experimentDetail.value = null
  experimentDetailError.value = ''
  experimentDetailLoading.value = true
  try {
    const body = await getExperiment(jobId)
    if (generation !== experimentDetailGeneration || disposed) return
    experimentDetail.value = body
    if (body.status === 'queued' || body.status === 'running') scheduleExperimentPoll()
  } catch (exc) {
    if (generation === experimentDetailGeneration) {
      experimentDetailError.value = `${exc.message || exc}（作业 ID 已保留，可手动刷新）`
    }
  } finally {
    if (generation === experimentDetailGeneration) experimentDetailLoading.value = false
  }
}

function stopExperimentPoll() {
  if (experimentPollTimer) {
    clearTimeout(experimentPollTimer)
    experimentPollTimer = null
  }
}

function scheduleExperimentPoll() {
  if (experimentPollTimer || disposed || !experimentVisible()) return
  experimentPollTimer = setTimeout(pollExperimentDetail, 2000)
}

async function pollExperimentDetail() {
  experimentPollTimer = null
  if (disposed || !experimentVisible() || !currentExperimentJobId.value) return
  const generation = experimentDetailGeneration
  if (experimentPollToken === generation) return  // 同一代次已有轮询在飞，避免重叠
  experimentPollToken = generation
  const jobId = currentExperimentJobId.value
  try {
    const body = await getExperiment(jobId)
    // 手动刷新、切换作业或再看详情都会推进代次；旧 running 响应不得覆盖新状态。
    if (disposed || !experimentVisible() || generation !== experimentDetailGeneration
        || jobId !== currentExperimentJobId.value) return
    experimentDetail.value = body
    experimentDetailError.value = ''
    if (body.status === 'queued' || body.status === 'running') scheduleExperimentPoll()
    else await loadExperiments()
  } catch (exc) {
    if (generation === experimentDetailGeneration && jobId === currentExperimentJobId.value) {
      experimentDetailError.value = `${exc.message || exc}（作业 ID 已保留，可手动刷新）`
    }
  } finally {
    if (experimentPollToken === generation) experimentPollToken = null
  }
}

function refreshExperimentDetail() {
  if (currentExperimentJobId.value) openExperiment(currentExperimentJobId.value)
}

async function cancelExperimentJob(jobId) {
  try {
    await cancelExperimentApi(jobId)
    await loadExperiments()
    if (currentExperimentJobId.value === jobId) await openExperiment(jobId)
  } catch (exc) {
    experimentListError.value = exc.message || String(exc)
  }
}

function setCompareSide(side, jobId) {
  const job = experimentJobs.value.find(item => item.job_id === jobId)
  if (job) {
    compareJobInfo.value = {
      ...compareJobInfo.value,
      [jobId]: { dataset_id: job.dataset_id, evaluator: { ...job.evaluator } },
    }
  }
  if (side === 'baseline') {
    compareBaselineId.value = jobId
    if (compareCandidateId.value === jobId) compareCandidateId.value = ''
  } else {
    compareCandidateId.value = jobId
    if (compareBaselineId.value === jobId) compareBaselineId.value = ''
  }
  compareGeneration++
  // 失效旧比较：忙状态由被作废的请求同步释放，旧响应/旧 finally 不得再改新请求。
  comparing.value = false
  compareResult.value = null
  compareError.value = ''
}

function swapCompareSides() {
  [compareBaselineId.value, compareCandidateId.value] =
    [compareCandidateId.value, compareBaselineId.value]
  compareGeneration++
  comparing.value = false
  compareResult.value = null
  compareError.value = ''
  // 跨页不匹配（数据集/评分器不同）不得自动重算。
  if (compareBaselineId.value && compareCandidateId.value && !compareSelectionHint.value) {
    runCompare()
  }
}

async function runCompare() {
  if (!compareBaselineId.value || !compareCandidateId.value || comparing.value || disposed) return
  if (compareSelectionHint.value) {
    compareError.value = compareSelectionHint.value
    return
  }
  const generation = ++compareGeneration
  comparing.value = true
  compareError.value = ''
  compareResult.value = null
  try {
    const body = await compareExperimentsApi(compareBaselineId.value, compareCandidateId.value)
    if (generation !== compareGeneration || disposed) return
    compareResult.value = body
  } catch (exc) {
    if (generation === compareGeneration) compareError.value = exc.message || String(exc)
  } finally {
    if (generation === compareGeneration) comparing.value = false
  }
}

// 切换数据集时清掉与旧数据集绑定的作业详情和对比结果。
function resetExperimentView() {
  experimentDetailGeneration++
  stopExperimentPoll()
  experimentPollToken = null
  currentExperimentJobId.value = ''
  experimentDetail.value = null
  experimentDetailError.value = ''
  compareGeneration++
  comparing.value = false
  compareBaselineId.value = ''
  compareCandidateId.value = ''
  compareJobInfo.value = {}
  compareResult.value = null
  compareError.value = ''
}

// 接口从新到旧分页；页内按时间升序，所以更早的一页接在前面。
async function loadOlderSteps() {
  const generation = detailGeneration
  detailLoading.value = true
  try {
    const page = await getSteps(selected.value.session_id, selected.value.run_id,
      { before: stepsPaging.value.oldest_step_id })
    if (generation !== detailGeneration) return
    steps.value = [...(page.records || []), ...steps.value]
    stepsPaging.value = { has_more: page.has_more, oldest_step_id: page.oldest_step_id }
  } catch (exc) {
    if (generation === detailGeneration) fail(exc)
  } finally {
    if (generation === detailGeneration) detailLoading.value = false
  }
}

watch(() => [props.active, props.section], () => {
  if (!reportVisible()) {
    clearTimeout(timer)
    timer = null
  } else if (running.value) {
    schedule()
  }
  if (!experimentVisible()) {
    stopExperimentPoll()
  } else if (experimentDetail.value && ['queued', 'running'].includes(experimentDetail.value.status)) {
    scheduleExperimentPoll()
  }
})

watch(() => [props.presetDatasetId, props.presetDatasetNonce], async ([datasetId]) => {
  if (!datasetId) return
  openDatasetId.value = String(datasetId)
  await loadFrozenDatasetById(String(datasetId).toLowerCase())
})

onMounted(async () => {
  const tasks = [loadReport(), loadExperimentEvaluators(), loadExperiments()]
  if (props.presetDatasetId) {
    openDatasetId.value = props.presetDatasetId
    tasks.push(loadFrozenDatasetById(props.presetDatasetId.toLowerCase()))
  }
  await Promise.all(tasks)
})

onBeforeUnmount(() => {
  disposed = true
  reportGeneration++
  compareReportGeneration++
  detailGeneration++
  experimentDetailGeneration++
  compareGeneration++
  stopExperimentPoll()
  clearTimeout(timer)
})
</script>

<style scoped>
.management-panel { height: 100%; overflow-y: auto; background: var(--bg-container, #fff); }
.management-panel.embedded { height: auto; overflow: visible; }
.management-panel.embedded .table-wrap { overflow-x: auto; }
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 18px; border-bottom: 1px solid var(--border-2, #e8e8e8); position: sticky; top: 0; background: inherit; z-index: 2; }
.header-title { display: flex; align-items: center; gap: 8px; }
.header-title h2 { margin: 0; font-size: 15px; }
.header-tools { display: flex; align-items: center; gap: 8px; }
.count-chip { padding: 1px 8px; border-radius: 10px; background: var(--bg-muted, #f2f3f5); font-size: 11px; color: var(--text-2, #666); }
.icon-btn { border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); border-radius: 4px; width: 28px; height: 28px; cursor: pointer; color: inherit; }
.icon-btn:disabled { opacity: 0.55; cursor: not-allowed; }
.icon-btn svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.8; }
.trajectory { display: grid; gap: 4px; padding: 14px 18px 18px; }
.check-id { margin-left: 6px; font-size: 10px; }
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
/* 冻结选择列：只放复选框，别把 ID 列挤远。 */
.table .pick { width: 26px; padding-right: 0; text-align: center; }
.table .pick input { cursor: pointer; margin: 0; }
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
