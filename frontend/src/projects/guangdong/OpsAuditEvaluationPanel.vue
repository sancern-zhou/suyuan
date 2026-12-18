<template>
  <div class="management-panel ops-audit-evaluation-panel" :class="{ 'embedded-mode': embedded }">
    <header class="panel-bar" :class="{ 'embedded-toolbar': embedded }">
      <div class="bar-main">
        <h2 v-if="!embedded" class="page-title">评测标注</h2>
        <template v-if="selected">
          <span class="dataset-name" :title="selected.name">{{ selected.name || '未命名' }}</span>
          <span class="dataset-meta">{{ datasetMeta }}</span>
        </template>
        <span v-else class="dataset-meta">选择评测数据集，开始标注与评测</span>
      </div>
      <div class="bar-tools">
        <select v-model="selectedDatasetId" class="select" aria-label="选择评测数据集" @change="loadDataset">
          <option value="">选择评测数据集…</option>
          <option v-for="dataset in datasets" :key="dataset.dataset_id" :value="dataset.dataset_id">
            {{ datasetLabel(dataset) }}
          </option>
        </select>
        <button type="button" class="icon-btn" :disabled="loading" title="刷新" aria-label="刷新" @click="refresh">
          <svg class="refresh-icon" :class="{ spinning: loading }" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 11a8 8 0 1 0-2.6 6" />
            <path d="M20 5v6h-6" />
          </svg>
        </button>
      </div>
    </header>

    <p v-if="error" class="alert" role="alert">
      <svg class="alert-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 8v5M12 16.5v.5M10.3 4.2 2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0z" /></svg>
      <span class="alert-text">{{ error }}</span>
      <button type="button" class="text-btn" aria-label="关闭提示" @click="error = ''">关闭</button>
    </p>

    <section v-if="!selected" class="empty-state">
      <svg class="empty-icon" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H11v16H5.5A1.5 1.5 0 0 1 4 18.5zM13 4h5.5A1.5 1.5 0 0 1 20 5.5v13a1.5 1.5 0 0 1-1.5 1.5H13z" />
        <path d="M7 8h1.5M7 11h1.5M15.5 8H17M15.5 11H17" />
      </svg>
      <template v-if="datasets.length">
        <h3 class="empty-title">选择一个评测数据集</h3>
        <p class="empty-text">在右上角选择已冻结的数据集，开始标注、诊断、评分与比较。</p>
      </template>
      <template v-else>
        <h3 class="empty-title">还没有评测数据集</h3>
        <p class="empty-text">先冻结一次已完成的工单审核执行；冻结后才能按待标注清单复核审核结果。</p>
        <form class="freeze-form" @submit.prevent="doFreeze">
          <label class="field">
            <span>审核任务</span>
            <select v-model="freezeTaskId" class="select" @change="loadExecutions">
              <option value="">选择任务…</option>
              <option v-for="task in tasks" :key="task.task_id" :value="task.task_id">{{ task.name }}</option>
            </select>
          </label>
          <label class="field">
            <span>执行</span>
            <select v-model="freezeExecutionId" class="select">
              <option value="">选择已完成的执行…</option>
              <option v-for="row in executions" :key="row.execution_id" :value="row.execution_id">
                {{ row.execution_id }}（{{ row.legacy ? '历史工件' : '原始快照' }}）
              </option>
            </select>
          </label>
          <button type="submit" class="btn btn-primary" :disabled="!freezeExecutionId || freezeSubmitting">
            {{ freezeSubmitting ? '冻结中…' : '冻结为数据集' }}
          </button>
        </form>
      </template>
    </section>

    <template v-else>
      <!-- 流程步骤条自带标注进度；没有图片阶段的数据集只给进度条。 -->
      <div v-if="progress" class="progress-strip">
        <div v-if="!showPipeline" class="progress-main">
          <span class="progress-text">已标注 {{ progress.labeled }} / {{ progress.cases }} 条案例 · {{ progress.pending_items }} 组待办</span>
          <div class="progress-track" role="progressbar" aria-label="标注进度" aria-valuemin="0" aria-valuemax="100"
               :aria-valuenow="progressPercent">
            <i :style="{ width: `${progressPercent}%` }"></i>
          </div>
        </div>
        <OpsAuditStepper v-else class="pipeline" :steps="pipeline" @select="goStep" />
      </div>

      <nav class="tabs" role="tablist">
        <button v-for="tab in TABS" :key="tab.id" type="button" role="tab"
                :aria-selected="activeTab === tab.id" :class="{ active: activeTab === tab.id }"
                @click="switchTab(tab.id)">
          {{ tab.label }}<span v-if="tab.id === 'labeling' && progress" class="tab-count"
                             :title="`待办 ${progress.pending_items} 组，共 ${progress.pending} 条案例未判定`">{{ progress.pending_items }}</span>
        </button>
      </nav>

      <section v-if="activeTab === 'labeling'" class="tab-body">
        <div class="labeling-layout">
          <aside id="oa-queue" class="queue" :class="{ 'has-active': activeItemData }" aria-label="标注队列">
            <div class="queue-head">
              <span class="queue-title">标注队列</span>
              <label class="switch">
                <input v-model="showArchived" type="checkbox" />
                <span>显示已归档（{{ doneItems.length }}）</span>
              </label>
            </div>
            <!-- 数字是该类型还未判定的案例数（条）；页签与归档计数按清单条目（组）计。 -->
            <div class="chip-row" role="group" aria-label="按类型筛选">
              <button type="button" class="chip" :class="{ active: !kindFilter }" :aria-pressed="!kindFilter" @click="filterKind('')">
                全部<span class="chip-count">{{ progress ? progress.pending : worklist.length }} 条</span>
              </button>
              <button v-for="row in kindFilters" :key="row.id" type="button"
                      :class="['chip', `tone-${row.tone}`, { active: kindFilter === row.id }]"
                      :aria-pressed="kindFilter === row.id" @click="filterKind(row.id)">
                <i class="chip-dot" aria-hidden="true"></i>{{ row.label }}<span class="chip-count">{{ row.pending }} 条</span>
              </button>
            </div>
            <ul class="queue-list" role="list">
              <li v-for="item in visibleQueueItems" :key="itemKey(item)">
                <button type="button" class="queue-item"
                        :class="{ active: activeItemKey === itemKey(item), done: item.done }"
                        :aria-current="activeItemKey === itemKey(item) ? 'true' : null" @click="openItem(item)">
                  <span class="queue-item-top">
                    <span :class="['kind-badge', item.done ? 'tone-neutral' : `tone-${kindMeta(item.kind).tone}`]">
                      <i aria-hidden="true"></i>{{ item.done ? '已完成' : kindLabel(item.kind) }}
                    </span>
                    <span class="queue-item-count" :class="{ pending: item.pending }">{{ item.labeled }}/{{ item.case_ids.length }}</span>
                  </span>
                  <span class="queue-item-title">{{ itemTitle(item) }}</span>
                  <span v-if="item.rule_id" class="queue-item-rule mono">{{ item.rule_id }}</span>
                  <span class="queue-item-reason">{{ item.done ? '全部案例已判定，归档存查' : item.reason }}</span>
                  <span class="queue-bar" aria-hidden="true">
                    <i :style="{ width: `${item.case_ids.length ? (item.labeled / item.case_ids.length) * 100 : 0}%` }"></i>
                  </span>
                </button>
              </li>
            </ul>
            <!-- 窄屏队列排在案例上方：只列前几项，其余用展开按钮收放，不用限高把文字切一半。 -->
            <button v-if="hiddenQueueCount" type="button" class="text-btn queue-more"
                    :aria-expanded="queueExpanded" @click="queueExpanded = !queueExpanded">
              {{ queueExpanded ? '收起队列' : `显示其余 ${hiddenQueueCount} 项` }}
            </button>
            <div v-if="!displayItems.length" class="queue-empty">
              <template v-if="doneItems.length">
                <p class="queue-empty-title">待办已清空</p>
                <p class="queue-empty-text">该类型下全部案例已判定；勾选「显示已归档」可回看。</p>
              </template>
              <template v-else>
                <p class="queue-empty-title">该类型下没有待标注项</p>
                <p class="queue-empty-text">换一个类型，或继续评测流程。</p>
              </template>
            </div>
            <div v-if="worklistPaging.total > worklistPaging.limit" class="pager">
              <button type="button" class="btn" :disabled="worklistPaging.offset === 0"
                      @click="loadWorklist(worklistPaging.offset - worklistPaging.limit)">上一页</button>
              <span class="pager-text">第 {{ worklistPaging.offset / worklistPaging.limit + 1 }} 页 · 共 {{ worklistPaging.total }} 项</span>
              <button type="button" class="btn" :disabled="!worklistPaging.next"
                      @click="loadWorklist(worklistPaging.offset + worklistPaging.limit)">下一页</button>
            </div>
          </aside>

          <article class="case-pane">
            <template v-if="activeItemData">
              <header class="case-head">
                <div class="case-head-top">
                  <div class="case-kinds">
                    <span :class="['kind-badge', `tone-${kindMeta(activeItemData.kind).tone}`]">
                      <i aria-hidden="true"></i>{{ kindLabel(activeItemData.kind) }}
                    </span>
                    <span v-if="activeItemData.rule_id" class="case-tag mono">{{ activeItemData.rule_id }}</span>
                  </div>
                  <div class="case-nav">
                    <span class="case-position">第 <b>{{ activeIndex + 1}}</b> / {{ members.length }} 条</span>
                    <button type="button" class="icon-btn" :disabled="activeIndex === 0" title="上一条（←）" aria-label="上一条" @click="stepItem(-1)">
                      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m14.5 6-6 6 6 6" /></svg>
                    </button>
                    <button type="button" class="icon-btn" :disabled="activeIndex >= members.length - 1" title="下一条（→）" aria-label="下一条" @click="stepItem(1)">
                      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9.5 6 6 6-6 6" /></svg>
                    </button>
                  </div>
                </div>
                <!-- 清单标题以类别名开头（"命中待判：共 2 条"），类别已由徽标给出，标题只留后半句；过长时限两行，悬停看全文。 -->
                <h3 class="case-title" :title="activeItemData.title">{{ itemTitle(activeItemData) }}</h3>
                <div class="case-head-sub">
                  <p class="case-reason" :title="activeItemData.reason">{{ activeItemData.reason }}</p>
                  <template v-if="members.length > 1">
                    <!-- 案例不多时逐个方块，可点击跳转；案例多时并成一条分段进度条，避免挤占首屏。 -->
                    <div class="case-dots" :class="{ 'is-bar': members.length > 12 }" role="group" aria-label="本项案例的判定进度">
                      <button v-for="(caseId, index) in members" :key="caseId" type="button" class="case-dot"
                              :class="[`tone-${stateTone(caseStates[caseId])}`, { active: index === activeIndex }]"
                              :title="`${index + 1}：${stateLabel(caseStates[caseId])}`"
                              :aria-label="`第 ${index + 1} 条，${stateLabel(caseStates[caseId])}`"
                              :aria-pressed="index === activeIndex" @click="jumpToCase(index)"></button>
                    </div>
                    <span class="case-strip-label">{{ activeItemData.pending }} 条未判</span>
                    <span class="case-group">
                      <template v-if="!groupMode">
                        <button type="button" class="text-btn" @click="startGroupVerdict">整组判定</button>
                      </template>
                      <template v-else>
                        将写入 {{ members.length }} 条<button type="button" class="text-btn" @click="groupMode = false">改为逐条</button>
                      </template>
                    </span>
                  </template>
                </div>
              </header>

              <p v-if="caseError" class="alert" role="alert">
                <span class="alert-text">{{ caseError }}</span>
                <button type="button" class="text-btn" @click="loadCase">重试</button>
              </p>
              <div v-if="caseLoading" class="case-skeleton" role="status" aria-label="正在读取判定依据">
                <span class="skeleton-line wide"></span>
                <span class="skeleton-line"></span>
                <span class="skeleton-block"></span>
                <span class="skeleton-line"></span>
                <span class="skeleton-line short"></span>
              </div>
              <template v-else-if="caseEvidence">
                <OpsAuditEvidence :evidence="caseEvidence" :reveal="evidenceRevealed"
                                  :kind="activeItemData.kind" :prelabel="prelabel" />
              </template>

              <!-- 只问判定，说明选填：依据条款与原因归类只在对话里要求 Agent 填。
                   判定依据没读到（读取中或失败）时不给判定控件：没看过依据不能下结论。 -->
              <form v-if="!caseError && !caseLoading" class="verdict-form" @submit.prevent="submit">
                <div class="verdict-choices" role="radiogroup" aria-label="判定">
                  <label v-for="option in LABEL_OPTIONS" :key="option.value"
                         :class="['choice', `tone-${option.tone}`, { selected: verdict.label === option.value }]">
                    <input v-model="verdict.label" type="radio" name="verdict" :value="option.value" />
                    <span class="choice-text">
                      <span class="choice-label">{{ option.label }}</span>
                      <span class="choice-hint">{{ verdictHint(activeItemData.kind, option.value) }}</span>
                    </span>
                    <kbd>{{ option.key }}</kbd>
                  </label>
                </div>
                <div class="verdict-foot">
                  <textarea v-model.trim="verdict.note" class="verdict-note" rows="1"
                            aria-label="判定说明（选填）" title="Enter 提交，Shift+Enter 换行"
                            placeholder="判定说明（选填）：一句话写判断依据"
                            @keydown="onNoteKeydown"></textarea>
                  <!-- 有待提交的改动给"判为…"，已有判定给"下一条"，两者不同时出现；未判定时"下一条"只是次要操作。 -->
                  <div class="verdict-actions">
                    <button v-if="verdictDirty" ref="submitBtn" type="submit" class="btn btn-primary"
                            title="提交判定（Enter）" :disabled="submitting">
                      {{ submitting ? '提交中…' : (groupMode ? `整组判为${labelText(verdict.label)}` : `判为${labelText(verdict.label)}`) }}
                    </button>
                    <button v-else-if="humanLabel" ref="nextBtn" type="button" class="btn btn-primary"
                            :title="`${nextLabel}（→）`" :disabled="!canGoNext" @click="goNext">{{ nextLabel }}</button>
                    <button v-else type="button" class="btn" :title="`${nextLabel}（→）`" :disabled="!canGoNext" @click="goNext">
                      {{ nextLabel }}
                    </button>
                  </div>
                  <div class="verdict-status" role="status">
                    <span v-if="isVisualItem && !evidenceRevealed">盲评中：提交判定后才显示自动审核结论与预标</span>
                    <template v-else>
                      <span v-if="outcome" :class="['outcome-chip', `tone-${outcome.tone}`]">{{ outcome.text }}</span>
                      <span v-if="prelabelText">{{ prelabelText }}</span>
                      <span v-else-if="submitMessage">{{ submitMessage }}</span>
                    </template>
                  </div>
                </div>
                <p class="sr-only">快捷键：1 / 2 / 3 选择判定，Enter 提交，左右方向键切换案例，说明框内 Shift+Enter 换行。</p>
              </form>
            </template>
            <div v-else class="case-empty">
              <svg class="empty-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M9 5.5h11M9 12h11M9 18.5h11M4 5.5h.5M4 12h.5M4 18.5h.5" />
              </svg>
              <h3 class="empty-title">从左侧队列选择一项</h3>
              <p class="empty-text">打开后先看「要判断的问题」，再核对量程比对、规则命中、表单填写值或现场照片，然后给出判定。</p>
            </div>
          </article>
        </div>
      </section>

      <section v-else-if="activeTab === 'scoring'" class="tab-body">
        <section id="oa-pipeline" class="card">
          <div class="card-head">
            <h3>图片识别评测</h3>
            <span class="card-hint">回放失败或超出调用限额时整次作废，不留部分结果</span>
          </div>
          <div class="action-groups">
            <div class="action-group">
              <div class="action-group-head"><span class="step-no">1</span><strong>准备样本</strong>
                <span class="muted">抽样只取图与枚举，不调模型；抽样会生成新的数据集版本</span>
              </div>
              <div class="action-row">
                <label class="field"><span>抽样单数</span>
                  <input v-model.number="visualForm.sampleSize" type="number" min="1" max="2000" class="input" />
                </label>
                <label class="field"><span>稀有表单保底</span>
                  <input v-model.number="visualForm.rareFloor" type="number" min="1" max="50" class="input" />
                </label>
                <button type="button" class="btn" :disabled="visualSubmitting" @click="doSample">分层抽样</button>
                <button type="button" class="btn" :disabled="visualSubmitting" @click="doSeal">封存照片</button>
              </div>
            </div>
            <div class="action-group">
              <div class="action-group-head"><span class="step-no">2</span><strong>盲评预标</strong>
                <span class="muted">模型只看照片、规则问题与表单值，不看规则结论</span>
              </div>
              <div class="action-row">
                <button type="button" class="btn" :disabled="visualSubmitting" @click="doPrelabel">盲评预标</button>
                <span class="muted">调用上限与回放共用。</span>
              </div>
            </div>
            <div class="action-group">
              <div class="action-group-head"><span class="step-no">3</span><strong>回放</strong>
                <span class="muted">在封存照片上识别 → 判定 → 附件语义复核</span>
              </div>
              <div class="action-row">
                <label class="field"><span>调用上限</span>
                  <input v-model.number="visualForm.maxVisionCalls" type="number" min="1" max="20000" class="input" />
                </label>
                <label class="field"><span>识别重复遍数</span>
                  <input v-model.number="visualForm.repeat" type="number" min="1" max="3" class="input" />
                </label>
                <button type="button" class="btn btn-primary" :disabled="visualSubmitting" @click="doVisualRun('baseline')">跑基线回放</button>
                <button type="button" class="btn" :disabled="visualSubmitting" @click="doVisualRun('candidate')">跑候选回放</button>
              </div>
            </div>
          </div>
          <p v-if="visualMessage" class="notice" role="status">{{ visualMessage }}</p>
        </section>

        <template v-if="visualResult">
          <p v-if="visualResult.rescored_from" class="notice" role="status">
            本结果按人工标签重评自回放 {{ shortId(visualResult.rescored_from) }}，未重新调用模型。
          </p>
          <div class="stat-row">
            <div class="stat">
              <span class="stat-value">{{ usage.modelCalls }}</span><span class="stat-label">识别调用</span>
              <span class="stat-sub">上限 {{ usage.callLimit }} · 成功 {{ usage.success }}</span>
            </div>
            <div class="stat">
              <span class="stat-value">{{ percent(usage.successRate) }}</span><span class="stat-label">调用成功率</span>
              <span class="stat-sub">缓存命中 {{ usage.cacheHits }} 次</span>
            </div>
            <div class="stat">
              <span class="stat-value">{{ usage.p50 }}</span><span class="stat-label">响应时间 p50</span>
              <span class="stat-sub">p95 {{ usage.p95 }}</span>
            </div>
            <div class="stat">
              <span class="stat-value">{{ usage.tokens }}</span><span class="stat-label">token 合计</span>
              <span class="stat-sub">输入 {{ usage.inputTokens }} · 输出 {{ usage.outputTokens }}</span>
            </div>
            <div class="stat">
              <span class="stat-value">{{ percent(visualResult.stability && visualResult.stability.identical_rate) }}</span>
              <span class="stat-label">重复一致率</span>
              <span class="stat-sub">{{ usage.stabilityNote }}</span>
            </div>
            <!-- 达标规则数是"能不能上线"的第一个数字；抽检不足的规则单列，不混进未达标。 -->
            <div class="stat" :class="{ ok: gateTotals.total && !gateTotals.notPassed, warn: gateTotals.failed }">
              <span class="stat-value">{{ gateTotals.passed }}</span><span class="stat-label">达标规则</span>
              <span class="stat-sub">共 {{ gateTotals.total }} 条 · 待补抽检 {{ gateTotals.pendingChecks }} · 未达标 {{ gateTotals.failed }}</span>
            </div>
          </div>
          <p class="run-facts">
            预检 {{ (visualResult.preflight || {}).status || '—' }} · 封存 {{ visualResult.sealed_image_count ?? '—' }} 张 ·
            未封存 {{ visualResult.unsealed_image_count ?? '—' }} 张 · 复核调用 {{ usage.judgeCalls }} 次
          </p>

          <OpsAuditGateCards id="oa-gates" :result="visualResult" />

          <section class="card">
            <div class="card-head">
              <h3>输出去向</h3>
              <span class="card-hint">每条规则的案例按自动审核的输出去向分布</span>
            </div>
            <div class="table-wrap">
              <table class="table">
                <thead>
                  <tr><th>规则</th><th>去向分布</th><th class="num">案例</th><th class="num">复核确认</th><th class="num">复核未定</th>
                    <th class="num">转人工</th><th class="num">复核撤销</th><th class="num">未命中</th><th class="num">失败 / 不可用</th></tr>
                </thead>
                <tbody>
                  <tr v-for="(row, rule) in visualResult.funnel" :key="rule">
                    <td class="mono wrap">{{ rule }}</td>
                    <td>
                      <span class="stack">
                        <i v-for="segment in outcomeSegments(row)" :key="segment.key" :class="`tone-${segment.tone}`"
                           :style="{ width: segment.width }" :title="`${segment.label} ${segment.count}`"></i>
                      </span>
                    </td>
                    <td class="num">{{ row.cases }}</td>
                    <td class="num">{{ row.confirmed_by_review }}</td>
                    <td class="num">{{ row.pending_review }}</td>
                    <td class="num">{{ row.manual_review + row.evidence_below_gate }}</td>
                    <td class="num">{{ row.cleared_by_review }}</td>
                    <td class="num">{{ row.no_hit }}</td>
                    <td class="num">{{ row.recognition_failed + row.image_unavailable + row.task_error }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>
        </template>

        <section id="oa-jobs" class="card">
          <div class="card-head">
            <h3>作业记录</h3>
            <span class="card-hint">后台执行；有作业在运行时自动刷新</span>
          </div>
          <div v-if="runs.length" class="table-wrap">
            <table class="table">
              <thead>
                <tr><th>作业</th><th>状态</th><th class="progress-col">进度</th><th>提交时间</th><th>耗时</th><th>结果</th></tr>
              </thead>
              <tbody>
                <tr v-for="run in runs" :key="run.job_id">
                  <td>
                    <span class="job-name">{{ jobLabel(run) }}</span>
                    <span class="mono muted">{{ shortId(run.job_id, 8) }}</span>
                  </td>
                  <td><span :class="['status-badge', `tone-${jobStatus(run.status).tone}`]">{{ jobStatus(run.status).label }}</span></td>
                  <td class="progress-col">
                    <div class="job-progress" :class="{ indeterminate: run.status === 'running' && !run.progress }">
                      <i :style="{ width: `${run.status === 'completed' ? 100 : run.progress || 0}%` }"></i>
                    </div>
                  </td>
                  <td class="muted nowrap">{{ clockText(run.created_at) }}</td>
                  <td class="muted nowrap">{{ durationText(run.created_at, run.updated_at) }}</td>
                  <td class="actions">
                    <template v-if="run.run_id">
                      <button type="button" class="link" @click="openResult(run.run_id)">查看指标</button>
                      <button v-if="run.stage === 'attachment_visual'" type="button" class="link"
                              @click="rescoreVisual(run.run_id)">按人工标签重评</button>
                    </template>
                    <span v-else-if="run.error" class="error-text">{{ run.error }}</span>
                    <span v-else class="muted">{{ run.status === 'completed' ? '无运行结果' : '执行中' }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="empty-inline">还没有提交过评测作业；先在上面的「图片识别评测」抽样与回放。</p>
        </section>

        <section class="card">
          <div class="card-head">
            <h3>历史清单评分</h3>
            <span class="card-hint">评分在后台 worker 执行；需已标注样本才会产生指标</span>
          </div>
          <div class="action-row">
            <button type="button" class="btn btn-primary" :disabled="scoring" @click="startScoring">
              {{ scoring ? '提交中…' : '提交历史清单评分' }}
            </button>
          </div>
          <template v-if="runResult">
            <div class="table-wrap">
              <table class="table">
                <thead><tr><th>规则</th><th class="num">TP</th><th class="num">FP</th><th class="num">FN</th><th class="num">查准</th><th class="num">查全</th></tr></thead>
                <tbody>
                  <tr v-for="(metrics, rule) in runResult.by_rule" :key="rule">
                    <td class="mono wrap">{{ rule }}</td>
                    <td class="num">{{ metrics.tp }}</td><td class="num">{{ metrics.fp }}</td><td class="num">{{ metrics.fn }}</td>
                    <td class="num">{{ percent(metrics.precision) }}</td><td class="num">{{ percent(metrics.recall) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="table-wrap">
              <table class="table">
                <thead><tr><th>归因</th><th class="num">可评</th><th class="num">TP</th><th class="num">FP</th><th class="num">FN</th></tr></thead>
                <tbody>
                  <tr v-for="(metrics, cause) in runResult.by_cause" :key="cause">
                    <td>{{ causeLabel(cause) }}</td>
                    <td class="num">{{ metrics.evaluable }}</td><td class="num">{{ metrics.tp }}</td>
                    <td class="num">{{ metrics.fp }}</td><td class="num">{{ metrics.fn }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>
        </section>
      </section>

      <section v-else-if="activeTab === 'diagnostics'" class="tab-body">
        <div v-if="diagnosticsLoading" class="case-skeleton" role="status" aria-label="正在计算诊断">
          <span class="skeleton-line wide"></span><span class="skeleton-line"></span><span class="skeleton-block"></span>
        </div>
        <p v-else-if="diagnosticsError" class="alert" role="alert">
          <span class="alert-text">{{ diagnosticsError }}</span>
          <button type="button" class="text-btn" @click="loadDiagnostics">重试</button>
        </p>
        <template v-else-if="diagnostics">
          <p v-if="diagnostics.unavailable_reason" class="alert" role="alert">{{ diagnostics.unavailable_reason }}</p>

          <section v-if="diagnostics.order_funnel" class="card">
            <div class="card-head"><h3>工单漏斗</h3><span class="card-hint">从批次工单到人工反馈后留存</span></div>
            <div class="funnel">
              <div class="funnel-step">
                <span class="funnel-value">{{ num(diagnostics.order_funnel.batch_orders) }}</span><span class="funnel-label">批次工单</span>
              </div>
              <div class="funnel-step">
                <span class="funnel-value">{{ num(diagnostics.order_funnel.flagged_orders) }}</span><span class="funnel-label">被标有问题</span>
              </div>
              <div class="funnel-step warn">
                <span class="funnel-value">{{ num(diagnostics.order_funnel.flagged_only_by_zero_yield_rules) }}</span>
                <span class="funnel-label">仅因零产出规则</span>
              </div>
              <div class="funnel-step">
                <span class="funnel-value">{{ num(diagnostics.order_funnel.reported_orders) }}</span><span class="funnel-label">进入最终清单</span>
              </div>
              <div class="funnel-step ok">
                <span class="funnel-value">{{ num(diagnostics.order_funnel.remaining_orders) }}</span><span class="funnel-label">人工反馈后留存</span>
              </div>
            </div>
          </section>

          <section v-if="diagnostics.rule_funnel" class="card">
            <div class="card-head">
              <h3>规则漏斗</h3>
              <span class="card-hint">
                零产出规则 {{ diagnostics.rule_funnel.totals.zero_yield_rule_count }} 条，占候选
                {{ percent(diagnostics.rule_funnel.totals.zero_yield_candidate_share) }}
              </span>
            </div>
            <div v-if="diagnostics.rule_funnel.rules.length" class="table-wrap">
              <table class="table">
                <thead>
                  <tr><th>规则</th><th class="num">候选</th><th class="num">确定</th><th class="num">技术诊断</th>
                    <th class="num">语义排除</th><th class="num">进入清单</th><th class="num">人工排除</th><th class="num">留存</th></tr>
                </thead>
                <tbody>
                  <tr v-for="rule in diagnostics.rule_funnel.rules" :key="rule.rule_id" :class="{ zero: rule.zero_yield }">
                    <td class="mono wrap">{{ rule.rule_id }}<span v-if="rule.zero_yield" class="status-badge tone-warning">零产出</span></td>
                    <td class="num">{{ rule.candidate }}</td>
                    <td class="num">{{ rule.deterministic }}</td>
                    <td class="num">{{ rule.technical }}</td>
                    <td class="num">{{ rule.semantic_excluded }}</td>
                    <td class="num">{{ rule.reported ?? '—' }}</td>
                    <td class="num">{{ rule.human_excluded ?? '—' }}</td>
                    <td class="num">{{ rule.remaining }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="empty-inline">快照里没有规则候选，无法计算规则漏斗。</p>
          </section>

          <section v-if="diagnostics.reviewer_cleared && diagnostics.reviewer_cleared.count" class="card">
            <div class="card-head"><h3>被语义复核清除</h3><span class="card-hint">{{ diagnostics.reviewer_cleared.count }} 组</span></div>
            <div class="table-wrap">
              <table class="table">
                <thead><tr><th>规则</th><th>表单 / 字段</th><th>品牌</th><th>配置量程</th><th class="num">条数</th><th>表单填写</th></tr></thead>
                <tbody>
                  <tr v-for="(group, index) in diagnostics.reviewer_cleared.groups" :key="index">
                    <td class="mono wrap">{{ group.rule_id }}</td>
                    <td class="wrap">{{ group.rf_form_name || group.rf_table }} {{ group.field_label || group.field }}</td>
                    <td>{{ group.brand || '—' }}</td>
                    <td class="mono">{{ group.expected_range || '—' }}</td>
                    <td class="num">{{ group.count }}</td>
                    <td class="muted wrap">{{ (group.field_notes[0] || {}).value || '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <section v-if="diagnostics.uncovered_profiles && diagnostics.uncovered_profiles.groups.length" class="card">
            <div class="card-head">
              <h3>量程未覆盖</h3><span class="card-hint">{{ diagnostics.uncovered_profiles.order_count }} 单没有可用的量程配置</span>
            </div>
            <div class="table-wrap">
              <table class="table">
                <thead><tr><th>表单</th><th>品牌</th><th>原因</th><th class="num">诊断</th><th class="num">工单</th><th>涉及字段</th></tr></thead>
                <tbody>
                  <tr v-for="(group, index) in diagnostics.uncovered_profiles.groups" :key="index">
                    <td class="wrap">{{ group.rf_form_name || group.rf_table }}</td>
                    <td>{{ group.brand || '—' }}</td>
                    <td>{{ reasonLabel(group.reason) }}</td>
                    <td class="num">{{ group.diagnostics }}</td>
                    <td class="num">{{ group.order_count }}</td>
                    <td class="muted wrap">{{ group.fields.map(row => row.label).join('、') }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <section v-if="diagnostics.derived_issues && diagnostics.derived_issues.count" class="card">
            <div class="card-head">
              <h3>派生候选</h3>
              <span class="card-hint">{{ diagnostics.derived_issues.count }} 条，占候选 {{ percent(diagnostics.derived_issues.share) }}</span>
            </div>
            <div class="table-wrap">
              <table class="table">
                <thead><tr><th>规则</th><th>来源规则</th><th class="num">条数</th><th class="num">备注非空</th><th class="num">来源进入清单</th></tr></thead>
                <tbody>
                  <tr v-for="(group, index) in diagnostics.derived_issues.groups" :key="index">
                    <td class="mono wrap">{{ group.rule_id }}</td>
                    <td class="mono wrap">{{ group.reason_rule_id }}</td>
                    <td class="num">{{ group.count }}</td>
                    <td class="num">{{ group.remark_present }}</td>
                    <td class="num">{{ group.source_reported ?? '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>
        </template>
        <div v-else class="case-empty">
          <h3 class="empty-title">没有可诊断的清单</h3>
          <p class="empty-text">该数据集没有规则审核的候选记录（例如只冻结了图片识别案例）。</p>
        </div>
      </section>

      <section v-else class="tab-body">
        <section class="card">
          <div class="card-head">
            <h3>比较记录</h3>
            <span class="card-hint">基准与候选的配对比较；差值 = 候选 − 基准</span>
          </div>
          <div v-if="comparisons.length" class="table-wrap">
            <table class="table">
              <thead><tr><th>比较</th><th>阶段</th><th class="num">配对</th><th class="num">查准变化</th><th>阻断项</th><th></th></tr></thead>
              <tbody>
                <tr v-for="row in comparisons" :key="row.comparison_id" :class="{ active: sharedLoading }">
                  <td class="mono">{{ shortId(row.comparison_id) }}</td>
                  <td>{{ stageLabel(row.output_stage) }}</td>
                  <td class="num">{{ row.paired_count }}</td>
                  <td class="num"><span :class="['delta', `tone-${delta(row.deltas && row.deltas.precision).tone}`]">{{ delta(row.deltas && row.deltas.precision).value }}</span></td>
                  <td class="muted wrap">{{ reasonCodesText(row.review_blockers) || '无' }}</td>
                  <td><button type="button" class="link" :disabled="sharedLoading" @click="openSharedReport(row)">变化明细</button></td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="empty-inline">还没有基准与候选的比较记录；比较由评测实验产生。</p>
          <!-- 报告缺席/请求失败提示不依赖 sharedReport 存在，否则无报告时永远不可见。 -->
          <p v-if="sharedError" class="inline-error" role="alert">{{ sharedError }}</p>

          <template v-if="sharedReport">
            <div class="card-sub-head">
              <h4>共享差异报告</h4>
              <span class="muted">基线 {{ shortId(sharedReport.experiment.baseline.run_id) }}
                → 候选 {{ shortId(sharedReport.experiment.candidate.run_id) }}</span>
            </div>
            <!-- 不可比时不给业务结论：隐藏修复/退化数字与变化筛选，显示阻断原因，
                 避免被读成"零修复"的正式结论；旧记录无 comparable 字段按可比处理。 -->
            <p v-if="!sharedComparable" class="alert" role="alert">
              该比较不可比，不给出业务结论：{{ reasonCodesText(incomparableReasons) || '原因未记录' }}
            </p>
            <div class="chip-row" v-else>
              <button v-for="option in SHARED_FILTERS" :key="option.value" type="button"
                      :class="['chip', { active: sharedFilter === option.value }]"
                      :aria-pressed="sharedFilter === option.value" @click="sharedFilter = option.value">
                {{ option.label }}<span class="chip-count">{{ sharedCount(option.value) }}</span>
              </button>
            </div>
            <div v-if="filteredSharedCases.length" class="table-wrap">
              <table class="table">
                <thead><tr><th>案例</th><th>业务变化</th><th>预期</th><th>基线实际</th><th>候选实际</th><th>证据</th></tr></thead>
                <tbody>
                  <tr v-for="row in filteredSharedCases" :key="row.case_id">
                    <td class="mono">{{ shortId(row.case_id) }}</td>
                    <td>
                      <span v-if="changeLabel(row.business_change)" :class="['status-badge', `tone-${sharedChangeTone(row.business_change)}`]">{{ changeLabel(row.business_change) }}</span>
                      <span v-else>{{ relationLabel(row.relation) }}</span>
                    </td>
                    <td class="wrap">{{ outputText(row.expected) }}</td>
                    <td class="wrap">{{ outputText(row.baseline_output) }}</td>
                    <td class="wrap">{{ outputText(row.candidate_output) }}</td>
                    <td class="muted wrap">{{ evidenceText(row.evidence) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="empty-inline">当前筛选没有案例。</p>
            <p v-if="sharedReport.experiment.notes.length" class="empty-inline">备注：{{ reasonCodesText(sharedReport.experiment.notes) }}</p>
          </template>
        </section>
      </section>
    </template>

    <p v-if="embedded" class="boundary-note">
      工单候选配置编辑与规则重放提交仍通过原项目工具/流程执行；此处只做标注、诊断、历史评分与比较复核。
    </p>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import OpsAuditEvidence from './OpsAuditEvidence.vue'
import OpsAuditGateCards from './OpsAuditGateCards.vue'
import OpsAuditStepper from './OpsAuditStepper.vue'
import {
  freezeDataset, getCase, getComparison, getDiagnostics, getProgress, getRunResult,
  getSealedImage, getVisualCase, getVisualPlan, getVisualPrelabel, getVisualResult, getWorklist,
  listAuditTasks, listComparisons, listDatasets, listExecutions, listRuns,
  sampleDataset, submitLabels, submitPrelabel, submitScore, submitSeal, submitVisualRun
} from './opsAuditEvaluation.js'
import {
  LABEL_OPTIONS, auditAgreement, causeLabel, changeLabel, clockText, datasetLabel, delta, durationText,
  evidenceText, gateSummary, isVisualKind, itemTitle, jobLabel, jobStatus, kindLabel, kindMeta, labelText,
  num, outcomeSegments, outputText, percent, pipelineSteps, reasonCodesText, reasonLabel, relationLabel,
  sharedChangeTone, shortId, stageLabel, stateLabel, stateTone, verdictHint,
} from './opsAuditEvaluationPresentation.js'

const props = defineProps({
  embedded: { type: Boolean, default: false },
  active: { type: Boolean, default: true },
})
defineEmits(['close'])
let disposed = false
let scoringPollTimer = null

const TABS = [
  { id: 'labeling', label: '待标注' },
  { id: 'diagnostics', label: '诊断' },
  { id: 'scoring', label: '评分结果' },
  { id: 'comparisons', label: '比较结果' }
]
const SHARED_FILTERS = [
  { value: 'all', label: '全部案例' },
  { value: 'changed', label: '业务变化' },
  { value: 'fixed', label: '修复' },
  { value: 'regressed', label: '退化' },
  { value: 'lost_scoring', label: '失去评分' },
  { value: 'gained_scoring', label: '新增评分' },
  { value: 'unscored_both', label: '双方未评分' }
]
// 数字键选择判定时焦点移到提交按钮，Enter 自然提交；提交后焦点移到"下一条"。
const EDITABLE_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT'])

const loading = ref(false)
const error = ref('')
const tasks = ref([])
const executions = ref([])
const datasets = ref([])
const selectedDatasetId = ref('')
const freezeTaskId = ref('')
const freezeExecutionId = ref('')
const freezeSubmitting = ref(false)
const activeTab = ref('labeling')
const progress = ref(null)
const diagnostics = ref(null)
const diagnosticsLoading = ref(false)
const diagnosticsError = ref('')
const kindFilter = ref('')
const worklist = ref([])
const worklistPaging = ref({ offset: 0, limit: 20, total: 0, next: null })
const activeItemKey = ref('')
const activeIndex = ref(0)
const caseEvidence = ref(null)
const caseLoading = ref(false)
const caseError = ref('')
const groupMode = ref(false)
const submitting = ref(false)
const submitMessage = ref('')
const scoring = ref(false)
const runs = ref([])
const runResult = ref(null)
const comparisons = ref([])
// 图片识别阶段：抽样、封存、预标与回放作业；抽检先判定后揭晓。
const visualInfo = ref(null)
const visualForm = ref({ sampleSize: 100, rareFloor: 3, repeat: 1, maxVisionCalls: 1000 })
const visualSubmitting = ref(false)
const visualMessage = ref('')
const visualResult = ref(null)
const prelabel = ref(null)
const imageUrls = ref({})
const submitBtn = ref(null)
const nextBtn = ref(null)
// 共享差异报告：变化筛选与逐例证据回查（与工单原流程并存，不外推整单结论）。
const sharedReport = ref(null)
const sharedFilter = ref('all')
const sharedLoading = ref(false)
const sharedError = ref('')
let sharedGeneration = 0
const filterSharedCases = value => {
  const cases = sharedReport.value?.cases || []
  const changed = row => row.business_change === 'fixed' || row.business_change === 'regressed'
  if (value === 'all') return cases
  if (value === 'changed') return cases.filter(changed)
  if (['fixed', 'regressed'].includes(value)) return cases.filter(row => row.business_change === value)
  return cases.filter(row => row.relation === value)
}
// 旧记录可能没有 comparable 字段：缺失按可比处理（向后兼容）。
const sharedComparable = computed(() => sharedReport.value?.experiment?.comparable !== false)
const incomparableReasons = computed(() => sharedReport.value?.experiment?.not_comparable_reasons || [])
const filteredSharedCases = computed(() => filterSharedCases(sharedFilter.value))
const sharedCount = value => filterSharedCases(value).length
const selected = computed(() => datasets.value.find(row => row.dataset_id === selectedDatasetId.value) || null)
const activeItemData = computed(() => worklist.value.find(row => itemKey(row) === activeItemKey.value) || null)
const members = computed(() => activeItemData.value?.case_ids || [])
const caseStates = computed(() => activeItemData.value?.case_states || {})
const activeCaseId = computed(() => members.value[activeIndex.value] || '')
const isVisualItem = computed(() => isVisualKind(activeItemData.value?.kind))
// 归档显示：全部案例已判定（done）的项默认收起，勾选"显示已归档"才列出；待办在前。
const showArchived = ref(false)
const doneItems = computed(() => worklist.value.filter(row => row.done))
const pendingItems = computed(() => worklist.value.filter(row => !row.done))
const displayItems = computed(() => (showArchived.value ? [...pendingItems.value, ...doneItems.value] : pendingItems.value))
// 窄屏（≤1180px）队列排在案例上方：只列前几项，其余展开，避免限高滚动把条目切一半。
const QUEUE_PREVIEW = 4
const narrowLayout = ref(false)
const queueExpanded = ref(false)
const visibleQueueItems = computed(() => (narrowLayout.value && !queueExpanded.value
  ? displayItems.value.slice(0, QUEUE_PREVIEW) : displayItems.value))
const hiddenQueueCount = computed(() => Math.max(0, displayItems.value.length - QUEUE_PREVIEW))
// 抽检模式：图片案例有明确人工判定后才揭晓自动审核结论与预标（判定来源须是人工反馈）。
const currentLabel = computed(() => caseEvidence.value?.label || null)
const humanLabel = computed(() => (currentLabel.value && currentLabel.value.source === 'human_feedback'
  ? currentLabel.value.label : ''))
const evidenceRevealed = computed(() => !isVisualItem.value || ['issue', 'no_issue'].includes(humanLabel.value))

const datasetMeta = computed(() => {
  const dataset = selected.value
  if (!dataset) return ''
  const parts = [`${num(dataset.case_count)} 条案例`]
  if (dataset.visual_case_count) parts.push(`${num(dataset.visual_case_count)} 条图片案例`)
  if (dataset.versions && dataset.versions.length > 1) parts.push(`${dataset.versions.length} 个版本`)
  if (dataset.created_at) parts.push((dataset.created_at || '').slice(0, 10))
  return parts.join(' · ')
})
const progressPercent = computed(() => (progress.value && progress.value.cases
  ? Math.round((progress.value.labeled / progress.value.cases) * 100) : 0))

// 类型筛选按进度汇总列出（含当前页之外的类型），数字是该类型还未判定的案例数。
const kindFilters = computed(() => Object.entries(progress.value?.by_kind || {})
  .map(([kind, row]) => ({ ...kindMeta(kind), pending: row.cases - row.labeled,
                           done: row.cases > 0 && row.labeled === row.cases })))

// 流程步骤条：数据集里有图片案例（或已有回放清单）时显示，状态由作业与标注进度推出。
// 抽检进度取整个待标注队列（与页签、类型筛选同一个数），不另给一个只算图片案例的口径。
const showPipeline = computed(() => Boolean(selected.value?.visual_case_count || visualInfo.value))
const pipeline = computed(() => pipelineSteps({
  dataset: selected.value, runs: runs.value, progress: progress.value, gates: gateSummary(visualResult.value),
  result: visualResult.value,
}))

const verdict = ref({ label: '', note: '' })
// 已有判定时选了不同结论，或新写了说明，才算有待提交的改动。
const verdictDirty = computed(() => Boolean(verdict.value.label)
  && (verdict.value.label !== humanLabel.value || Boolean(verdict.value.note)))
// 判定对照：自动审核的输出去向（清单类别）与人工判定的关系；只在有明确人工判定后给出。
const outcome = computed(() => (activeItemData.value && humanLabel.value
  ? auditAgreement(activeItemData.value.kind, humanLabel.value) : null))
const prelabelText = computed(() => {
  const row = prelabel.value
  if (!row || !row.prelabel) return ''
  return row.agree === null ? '预标为待定，无可比结论' : (row.agree ? '与预标一致' : '与预标不一致')
})
// 当前案例之后还有案例就翻页；已是最后一条时进入下一个待办项。
const nextPendingItem = computed(() => {
  if (activeIndex.value < members.value.length - 1) return null
  const current = displayItems.value.findIndex(row => itemKey(row) === activeItemKey.value)
  return displayItems.value.slice(current + 1).find(row => !row.done)
    || displayItems.value.slice(0, Math.max(0, current)).find(row => !row.done) || null
})
const canGoNext = computed(() => activeIndex.value < members.value.length - 1 || Boolean(nextPendingItem.value))
const nextLabel = computed(() => (activeIndex.value < members.value.length - 1 ? '下一条'
  : (nextPendingItem.value ? '下一待办项' : '全部已判定')))

const latencyMs = value => (value === null || value === undefined ? '—'
  : (value >= 1000 ? `${(value / 1000).toFixed(1)} 秒` : `${Math.round(value)} 毫秒`))
const gateTotals = computed(() => gateSummary(visualResult.value)
  || { total: 0, passed: 0, notPassed: 0, pendingChecks: 0, failed: 0 })
const usage = computed(() => {
  const source = visualResult.value?.usage || {}
  const budget = source.budget || {}
  const tokens = source.tokens || {}
  const wan = value => (value === null || value === undefined ? '—' : `${(value / 10000).toFixed(1)} 万`)
  return {
    modelCalls: num(source.model_calls), callLimit: budget.limit ?? '—', success: source.success ?? 0,
    successRate: source.calls ? (source.success || 0) / source.calls : null,
    cacheHits: source.cache_hit_count ?? 0,
    p50: latencyMs(source.latency_ms && source.latency_ms.p50), p95: latencyMs(source.latency_ms && source.latency_ms.p95),
    tokens: tokens.input_tokens !== undefined ? wan((tokens.input_tokens || 0) + (tokens.output_tokens || 0)) : '—',
    inputTokens: wan(tokens.input_tokens), outputTokens: wan(tokens.output_tokens),
    stabilityNote: visualResult.value?.stability
      ? `${num(visualResult.value.stability.requests)} 次重复输出 · 不一致 ${num(visualResult.value.stability.unstable_count)} 次` : '—',
    judgeCalls: (source.judge && source.judge.calls) ?? '—',
  }
})

const itemKey = item => `${item.kind}:${item.rule_id || ''}:${(item.case_ids || [])[0] || ''}`

function fail(exc) {
  error.value = exc && exc.message ? exc.message : String(exc)
}

// 刷新是原地重读：保持当前条目、页签与已打开的结果，不整页重置；换数据集才走 loadDataset。
async function refresh() {
  loading.value = true
  error.value = ''
  const openKey = activeItemKey.value
  const openIndex = activeIndex.value
  try {
    tasks.value = (await listAuditTasks()).tasks
    datasets.value = (await listDatasets()).datasets
    if (!selectedDatasetId.value && datasets.value.length) {
      selectedDatasetId.value = datasets.value[0].dataset_id
    }
    if (!selectedDatasetId.value) return
    if (!selected.value) {
      selectedDatasetId.value = ''
      return
    }
    progress.value = (await getProgress(selectedDatasetId.value)).progress
    await loadWorklist(worklistPaging.value.offset)
    await loadRuns()
    if (openKey && worklist.value.some(row => itemKey(row) === openKey)) {
      activeItemKey.value = openKey
      activeIndex.value = Math.min(openIndex, members.value.length - 1)
      await loadCase()
    } else if (openKey) {
      // 刷新后这条不在清单里了（例如别处已把它判定归档）：回到未选中状态，不留旧证据。
      activeItemKey.value = ''
      activeIndex.value = 0
      caseEvidence.value = null
      caseError.value = ''
    }
    if (activeTab.value === 'diagnostics') await loadDiagnostics()
    if (activeTab.value === 'comparisons') await loadComparisons()
  } catch (exc) {
    fail(exc)
  } finally {
    loading.value = false
  }
}

async function loadExecutions() {
  executions.value = []
  freezeExecutionId.value = ''
  if (!freezeTaskId.value) return
  try {
    executions.value = (await listExecutions(freezeTaskId.value)).executions
  } catch (exc) {
    fail(exc)
  }
}

async function doFreeze() {
  freezeSubmitting.value = true
  error.value = ''
  try {
    const result = await freezeDataset({ task_id: freezeTaskId.value, execution_id: freezeExecutionId.value })
    datasets.value = (await listDatasets()).datasets
    selectedDatasetId.value = result.dataset_id
    await loadDataset()
  } catch (exc) {
    fail(exc)
  } finally {
    freezeSubmitting.value = false
  }
}

async function loadDataset() {
  resetDetail()
  progress.value = null
  visualInfo.value = null
  diagnostics.value = null
  diagnosticsError.value = ''
  runs.value = []
  runResult.value = null
  clearSharedReport()
  if (!selectedDatasetId.value) return
  loading.value = true
  error.value = ''
  try {
    progress.value = (await getProgress(selectedDatasetId.value)).progress
    await loadWorklist(0)
    // 作业记录供流程步骤条判断走到哪一步，不只在评分页签加载。
    await loadRuns()
    if (activeTab.value === 'diagnostics' && !diagnostics.value) await loadDiagnostics()
    if (activeTab.value === 'comparisons') await loadComparisons()
    // 打开数据集即进入第一条待办，不必先点一次队列；没有待办时保持空态。
    const first = pendingItems.value[0]
    if (first) await openItem(first)
  } catch (exc) {
    fail(exc)
  } finally {
    loading.value = false
  }
}

async function loadDiagnostics() {
  if (!selectedDatasetId.value) return
  diagnosticsLoading.value = true
  diagnosticsError.value = ''
  try {
    diagnostics.value = await getDiagnostics(selectedDatasetId.value)
  } catch (exc) {
    // 诊断失败只影响诊断页签：提示原因并保留重试，不打断标注。
    diagnosticsError.value = exc.message || String(exc)
  } finally {
    diagnosticsLoading.value = false
  }
}

async function loadWorklist(offset = 0) {
  if (!selectedDatasetId.value) return
  try {
    const page = await getWorklist(selectedDatasetId.value, { kind: kindFilter.value || null, offset, limit: 20 })
    worklist.value = page.items
    worklistPaging.value = { offset, limit: 20, total: page.total, next: page.next_offset }
    progress.value = page.progress
    // 图片识别的四类清单来自最近一次回放；没有回放时服务端不返回 visual。
    visualInfo.value = page.visual || null
  } catch (exc) {
    fail(exc)
  }
}

async function filterKind(kind) {
  if (kindFilter.value === kind) return
  kindFilter.value = kind
  await loadWorklist(0)
}

async function loadRuns() {
  if (!selectedDatasetId.value) return
  if (scoringPollTimer) {
    clearTimeout(scoringPollTimer)
    scoringPollTimer = null
  }
  try {
    runs.value = (await listRuns(selectedDatasetId.value)).runs
    // 后台作业没有推送：仅当前页签可见时轮询，切走后服务端继续执行。
    if (!disposed && props.active !== false
        && runs.value.some(row => ['queued', 'running'].includes(row.status))) {
      scoringPollTimer = setTimeout(async () => {
        scoringPollTimer = null
        if (!disposed && props.active !== false && activeTab.value === 'scoring') await loadRuns()
      }, 3000)
    }
  } catch (exc) {
    fail(exc)
  }
}

// 流程步骤条：点哪一步就回到承载它的页签与分区。
async function goStep(step) {
  await switchTab(step.tab)
  const target = { sample: 'oa-pipeline', seal: 'oa-pipeline', prelabel: 'oa-pipeline', replay: 'oa-pipeline',
                   gates: 'oa-gates', spotcheck: 'oa-queue' }[step.id]
  // 页签内容在下一拍才渲染：等它出现再定位，否则滚动落在旧页签上。
  await nextTick()
  const element = typeof document !== 'undefined' ? document.getElementById(target) : null
  if (element) element.scrollIntoView({ block: 'start', behavior: 'smooth' })
}

// 切任务、换数据集、离开比较页或关闭面板时清理旧报告并作废在途请求；
// 迟到响应与失败都不能留下前一条详情。
function clearSharedReport() {
  sharedGeneration += 1
  sharedReport.value = null
  sharedError.value = ''
  sharedLoading.value = false
  sharedFilter.value = 'all'
}

async function openSharedReport(row) {
  const generation = ++sharedGeneration
  sharedLoading.value = true
  sharedError.value = ''
  try {
    const artifact = await getComparison(row.comparison_id)
    // 用户换比较后，迟到响应不得覆盖当前报告。
    if (generation !== sharedGeneration) return
    sharedReport.value = artifact.shared_report || null
    sharedFilter.value = 'all'
    if (!sharedReport.value) {
      sharedError.value = '该比较没有共享差异报告（共享模块合入前生成的记录）。'
    }
  } catch (exc) {
    if (generation === sharedGeneration) {
      // 请求失败时不得留下前一条报告；提示在报告条件之外可见。
      sharedReport.value = null
      sharedError.value = exc.message || String(exc)
    }
  } finally {
    if (generation === sharedGeneration) sharedLoading.value = false
  }
}

async function loadComparisons() {
  try {
    comparisons.value = (await listComparisons(selected.value?.task_id || null)).comparisons
  } catch (exc) {
    fail(exc)
  }
}

async function switchTab(tab) {
  activeTab.value = tab
  if (tab !== 'comparisons') clearSharedReport()
  if (tab === 'diagnostics' && !diagnostics.value) await loadDiagnostics()
  if (tab === 'scoring') await loadRuns()
  if (tab === 'comparisons') await loadComparisons()
}

watch(() => props.active, (active) => {
  if (active === false && scoringPollTimer) {
    clearTimeout(scoringPollTimer)
    scoringPollTimer = null
  }
})

// 快捷键只在焦点不在输入控件时生效：1/2/3 选判定，←/→ 切换案例；Ctrl/⌘+Enter 随时提交。
async function onKeydown(event) {
  if (event.defaultPrevented || event.isComposing || !activeItemData.value) return
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    event.preventDefault()
    submit()
    return
  }
  const tag = event.target && event.target.tagName
  if ((tag && EDITABLE_TAGS.has(tag)) || event.ctrlKey || event.metaKey || event.altKey) return
  const option = LABEL_OPTIONS.find(row => row.key === event.key)
  if (option) {
    verdict.value = { ...verdict.value, label: option.value }
    // 提交按钮在选择之后才渲染：等界面更新再把焦点移过去，Enter 自然提交。
    await nextTick()
    if (submitBtn.value) submitBtn.value.focus()
    return
  }
  if (event.key === 'ArrowLeft' && activeIndex.value > 0) {
    event.preventDefault()
    stepItem(-1)
  } else if (event.key === 'ArrowRight' && canGoNext.value) {
    event.preventDefault()
    goNext()
  }
}

function onNoteKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    submit()
  }
}

onBeforeUnmount(() => {
  disposed = true
  if (scoringPollTimer) {
    clearTimeout(scoringPollTimer)
    scoringPollTimer = null
  }
  clearSharedReport()
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', onKeydown)
    if (narrowQuery) narrowQuery.removeEventListener('change', updateNarrowLayout)
  }
})

function resetDetail() {
  worklist.value = []
  activeItemKey.value = ''
  activeIndex.value = 0
  caseEvidence.value = null
  caseError.value = ''
  groupMode.value = false
  submitMessage.value = ''
  runResult.value = null
  visualResult.value = null
  visualMessage.value = ''
  prelabel.value = null
  imageUrls.value = {}
}

async function openItem(item) {
  activeItemKey.value = itemKey(item)
  activeIndex.value = 0
  groupMode.value = false
  submitMessage.value = ''
  await loadCase()
}

async function stepItem(step) {
  activeIndex.value = Math.min(Math.max(activeIndex.value + step, 0), members.value.length - 1)
  submitMessage.value = ''
  await loadCase()
}

async function jumpToCase(index) {
  if (index === activeIndex.value) return
  activeIndex.value = index
  submitMessage.value = ''
  await loadCase()
}

async function goNext() {
  if (activeIndex.value < members.value.length - 1) {
    await stepItem(1)
    return
  }
  if (nextPendingItem.value) await openItem(nextPendingItem.value)
}

async function loadCase() {
  caseEvidence.value = null
  caseError.value = ''
  prelabel.value = null
  if (!selectedDatasetId.value || !activeCaseId.value) return
  caseLoading.value = true
  try {
    const evidence = isVisualItem.value
      ? await getVisualCase(selectedDatasetId.value, activeCaseId.value)
      : await getCase(selectedDatasetId.value, activeCaseId.value)
    imageUrls.value = {}
    // 照片地址表按引用挂进证据：照片取回一张显示一张，不必等全部到齐。
    caseEvidence.value = isVisualItem.value ? { ...evidence, image_urls: imageUrls.value } : evidence
    // 未判定的案例不预选结论：必须明确选择，避免直接回车把案例误判为"问题"。
    verdict.value = { label: evidence.label && evidence.label.source === 'human_feedback' ? evidence.label.label : '', note: '' }
    const photos = isVisualItem.value ? loadPhotos(evidence) : Promise.resolve()
    // 已有人工判定的案例直接揭晓预标：重看同一条时不必再判一遍才能看到对比。
    if (evidenceRevealed.value) await loadPrelabel()
    await photos
  } catch (exc) {
    caseError.value = exc.message || String(exc)
  } finally {
    caseLoading.value = false
  }
}

// 照片只按封存的内容哈希取：页面上不出现附件原始地址。
// 内容寻址意味着同一张照片跨案例、跨提交都相同，缓存后重读证据不必重新传输大图。
const photoCache = new Map()
const PHOTO_CACHE_LIMIT = 40

async function loadPhotos(evidence) {
  await Promise.all((evidence.images || []).map(async photo => {
    const cached = photoCache.get(photo.sha256)
    if (cached) {
      imageUrls.value[photo.sha256] = cached
      return
    }
    try {
      const url = (await getSealedImage(photo.sha256)).data_url
      imageUrls.value[photo.sha256] = url
      if (photoCache.size >= PHOTO_CACHE_LIMIT) photoCache.clear()
      photoCache.set(photo.sha256, url)
    } catch {
      imageUrls.value[photo.sha256] = ''
    }
  }))
}

async function loadPrelabel() {
  if (!isVisualItem.value || !activeCaseId.value) return
  try {
    prelabel.value = await getVisualPrelabel(selectedDatasetId.value, activeCaseId.value)
  } catch {
    // 没有预标或尚未判定：页面只少了揭晓区块，不影响判定。
    prelabel.value = null
  }
}

function startGroupVerdict() {
  groupMode.value = true
}

async function submit() {
  // 判定依据还在读取或读取失败时不提交：快捷键也不能绕过。
  if (!selectedDatasetId.value || !activeItemData.value || !verdict.value.label || caseLoading.value || caseError.value) return
  submitting.value = true
  submitMessage.value = ''
  error.value = ''
  try {
    const caseIds = groupMode.value ? activeItemData.value.case_ids : [activeCaseId.value]
    const result = await submitLabels(selectedDatasetId.value, {
      case_ids: caseIds,
      label: verdict.value.label,
      note: verdict.value.note
    })
    // 判定生成新的数据集版本，后续标注与评分都落在最新版本上。
    // 跳过数据集切换的全量重载（会清空当前条目、像整页刷新），只做定向刷新：
    // 数据集列表与标注清单互不依赖，并行重读；随后重读本条证据（含预标揭晓）。
    skipDatasetWatch = true
    selectedDatasetId.value = result.dataset_id
    submitMessage.value = `已记录 ${result.case_ids.length} 条判定`
    const currentKey = activeItemKey.value
    await Promise.all([
      // 列表失败只影响顶栏元数据的一次显示，不推翻已提交成功的判定。
      listDatasets().then(res => { datasets.value = res.datasets }).catch(() => {}),
      loadWorklist(worklistPaging.value.offset),
    ])
    const updated = worklist.value.find(row => itemKey(row) === currentKey)
    if (updated) {
      activeItemKey.value = currentKey
      activeIndex.value = Math.min(activeIndex.value, updated.case_ids.length - 1)
      groupMode.value = false
      await loadCase()
    } else {
      resetDetail()
    }
    await nextTick()
    if (nextBtn.value) nextBtn.value.focus()
  } catch (exc) {
    error.value = exc.message || String(exc)
  } finally {
    submitting.value = false
  }
}

async function startScoring() {
  if (!selectedDatasetId.value) return
  scoring.value = true
  error.value = ''
  try {
    await submitScore(selectedDatasetId.value)
    await loadRuns()
  } catch (exc) {
    fail(exc)
  } finally {
    scoring.value = false
  }
}

// ---- 图片识别阶段 ----

// 作业提交后由 worker 执行：这里只提交并提示，进度看「评分结果」页的作业列表。
async function runVisualJob(label, submitJob) {
  if (!selectedDatasetId.value) return
  visualSubmitting.value = true
  visualMessage.value = ''
  error.value = ''
  try {
    const job = await submitJob(selectedDatasetId.value)
    visualMessage.value = `${label}已提交（作业 ${String(job.job_id || '').slice(0, 8)}），进度见下方作业记录。`
    await loadRuns()
  } catch (exc) {
    error.value = exc.message || String(exc)
  } finally {
    visualSubmitting.value = false
  }
}

async function doSample() {
  visualSubmitting.value = true
  visualMessage.value = ''
  error.value = ''
  try {
    const plan = await getVisualPlan(selectedDatasetId.value)
    const result = await sampleDataset(selectedDatasetId.value, {
      sample_size: visualForm.value.sampleSize,
      rare_floor: visualForm.value.rareFloor
    })
    visualMessage.value = `抽样完成：候选 ${plan.candidate_orders} 单，抽中 ${result.order_codes.length} 单，`
      + `图片案例 ${result.visual_case_count} 条（已生成新数据集版本）。`
    datasets.value = (await listDatasets()).datasets
    selectedDatasetId.value = result.dataset_id
    await loadDataset()
  } catch (exc) {
    error.value = exc.message || String(exc)
  } finally {
    visualSubmitting.value = false
  }
}

const doSeal = () => runVisualJob('封存照片', datasetId => submitSeal(datasetId, {}))
const doPrelabel = () => runVisualJob('盲评预标', datasetId =>
  submitPrelabel(datasetId, { max_vision_calls: visualForm.value.maxVisionCalls }))

async function doVisualRun(variant) {
  await runVisualJob(variant === 'baseline' ? '基线回放' : '候选回放', datasetId => submitVisualRun(datasetId, {
    variant,
    repeat: visualForm.value.repeat,
    max_vision_calls: visualForm.value.maxVisionCalls
  }))
}

async function rescoreVisual(runId) {
  if (!selectedDatasetId.value) return
  visualSubmitting.value = true
  visualMessage.value = ''
  error.value = ''
  try {
    const job = await submitScore(selectedDatasetId.value, { stage: 'attachment_visual', run_id: runId })
    visualMessage.value = `重评已提交（作业 ${String(job.job_id || '').slice(0, 8)}）。`
    await loadRuns()
  } catch (exc) {
    error.value = exc.message || String(exc)
  } finally {
    visualSubmitting.value = false
  }
}

async function openResult(runId) {
  try {
    visualResult.value = null
    const detail = await getRunResult(runId)
    // 逐项评分里带有规则与归因，用它算出页面需要的两个维度。
    const byRule = {}
    const byCause = {}
    for (const item of detail.items || []) {
      const score = item.score || {}
      const details = score.details || {}
      if (score.status !== 'scored') continue
      if (details.rule_id) bump(byRule[details.rule_id] || (byRule[details.rule_id] = { tp: 0, fp: 0, fn: 0, tn: 0 }),
                                details.truth, details.prediction)
      bump(byCause[details.cause || 'unrecorded'] || (byCause[details.cause || 'unrecorded'] = { tp: 0, fp: 0, fn: 0, tn: 0 }),
           details.truth, details.prediction)
    }
    runResult.value = {
      ...((detail.metrics_by_scope || {}).order || {}),
      by_rule: decorate(byRule),
      by_cause: decorate(byCause)
    }
    // 图片识别阶段的指标在专属区块里（漏斗、用量、逐条规则门槛），不是按规则/归因的混淆矩阵。
    if (detail.manifest && detail.manifest.output_stage === 'attachment_visual') await loadVisualResult(runId)
  } catch (exc) {
    fail(exc)
  }
}

async function loadVisualResult(runId) {
  try {
    visualResult.value = await getVisualResult(runId)
  } catch (exc) {
    fail(exc)
  }
}

function bump(bucket, truth, prediction) {
  const key = { issue: { issue: 'tp', no_issue: 'fn' }, no_issue: { issue: 'fp', no_issue: 'tn' } }[truth]?.[prediction]
  if (key) bucket[key] += 1
}

function decorate(groups) {
  const out = {}
  for (const [key, counts] of Object.entries(groups)) {
    const precision = counts.tp + counts.fp ? counts.tp / (counts.tp + counts.fp) : null
    const recall = counts.tp + counts.fn ? counts.tp / (counts.tp + counts.fn) : null
    out[key] = { ...counts, evaluable: counts.tp + counts.fp + counts.fn + counts.tn, precision, recall }
  }
  return out
}

// 跟随窗口宽度切换队列形态（与 CSS 的 1180px 断点一致）。
let narrowQuery = null
const updateNarrowLayout = () => { narrowLayout.value = Boolean(narrowQuery && narrowQuery.matches) }

// 判定提交会切换到新数据集版本：置位跳过一次 watcher 的全量重载，由 submit 自己做定向刷新。
let skipDatasetWatch = false
watch(selectedDatasetId, () => {
  if (skipDatasetWatch) {
    skipDatasetWatch = false
    return
  }
  if (selectedDatasetId.value) loadDataset()
})
onMounted(() => {
  refresh()
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', onKeydown)
    if (window.matchMedia) {
      narrowQuery = window.matchMedia('(max-width: 1180px)')
      narrowQuery.addEventListener('change', updateNarrowLayout)
      updateNarrowLayout()
    }
  }
})
</script>

<style scoped>
.ops-audit-evaluation-panel {
  /* 本面板的展示变量：色调沿用全局 tokens，文字色用能在浅底上达到 4.5:1 的深色。 */
  --oa-line: var(--border-2, #e8e8e8);
  --oa-line-soft: var(--border-1, #f0f0f0);
  --oa-muted: var(--text-2, #666);
  --oa-accent: var(--color-primary, #1890ff);
  --oa-accent-hover: var(--color-primary-hover, #40a9ff);
  --oa-accent-bg: var(--color-primary-bg, #e6f7ff);
  --oa-accent-ring: var(--color-primary-ring, rgba(24, 144, 255, 0.12));
  /* 13px 以下的强调色文字用深一档的蓝：#1890ff 在白底上只有 3.3:1，#0958a9 有 5.9:1。 */
  --oa-accent-text: #0958a9;
  --oa-success: #106a49;
  --oa-success-bg: var(--color-success-bg, #f6ffed);
  --oa-warning: #8c5c08;
  --oa-warning-bg: var(--color-warning-bg, #fffbe6);
  --oa-danger: #a52e29;
  --oa-danger-bg: var(--color-danger-bg, #fff1f0);
  --oa-tabs-h: 43px;
  height: 100%;
  overflow-y: auto;
  background: var(--bg-container, #fff);
  color: var(--text-1, #333);
  font-size: 13px;
  line-height: 1.6;
}
.ops-audit-evaluation-panel.embedded-mode { height: auto; overflow: visible; }

.tone-danger { --tone: var(--oa-danger); --tone-bg: var(--oa-danger-bg); }
.tone-warning { --tone: var(--oa-warning); --tone-bg: var(--oa-warning-bg); }
.tone-success { --tone: var(--oa-success); --tone-bg: var(--oa-success-bg); }
.tone-info { --tone: #096dd9; --tone-bg: var(--oa-accent-bg); }
.tone-neutral { --tone: var(--text-1, #333); --tone-bg: var(--bg-hover, #f5f5f5); }
.tone-dark { --tone: #434343; --tone-bg: #d9d9d9; }
.tone-muted { --tone: #767676; --tone-bg: #f0f0f0; }

.mono { font-family: var(--font-mono, ui-monospace, Consolas, monospace); }
.muted { color: var(--oa-muted); }
.nowrap { white-space: nowrap; }
.wrap { overflow-wrap: anywhere; white-space: normal; }
.card-count { padding: 0 7px; border-radius: var(--radius-pill, 999px); background: var(--bg-muted, #f2f3f5); font-size: 12px; font-weight: 500; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.case-tag { display: inline-block; max-width: 100%; padding: 1px 8px; border: 1px solid var(--oa-line); border-radius: var(--radius-pill, 999px); font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }

/* ---- 顶栏：数据集与进度 ---- */
.panel-bar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; padding: 12px 18px; border-bottom: 1px solid var(--oa-line); }
.bar-main { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; min-width: 0; }
.page-title { margin: 0; font-size: 16px; font-weight: 600; }
.dataset-name { max-width: 420px; font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dataset-meta { font-size: 12px; color: var(--oa-muted); }
.bar-tools { display: flex; align-items: center; gap: 8px; }
.select { height: var(--control-h-md, 32px); max-width: 360px; padding: 0 28px 0 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; text-overflow: ellipsis; }
.select:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.icon-btn { display: inline-grid; place-items: center; width: var(--control-h-md, 32px); height: var(--control-h-md, 32px); padding: 0; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--icon-1, #595959); cursor: pointer; transition: background var(--transition-fast, 0.15s ease), color var(--transition-fast, 0.15s ease); }
.icon-btn:hover:not(:disabled) { background: var(--bg-hover, #f5f5f5); color: var(--oa-accent); }
.icon-btn:disabled { cursor: default; opacity: 0.5; }
.icon-btn:focus-visible, .btn:focus-visible, .chip:focus-visible, .text-btn:focus-visible, .link:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.icon-btn svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.refresh-icon { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.spinning { animation: oa-spin 1s linear infinite; }
@keyframes oa-spin { to { transform: rotate(360deg); } }
.boundary-note { margin: 0; padding: 10px 18px 14px; border-top: 1px solid var(--oa-line-soft); font-size: 12px; color: var(--oa-muted); }

/* 进度与流程步骤条同一行：把首屏留给要判的照片。 */
.progress-strip { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 28px; padding: 10px 18px; border-bottom: 1px solid var(--oa-line); }
.progress-main { display: flex; flex: none; align-items: center; gap: 10px; }
.progress-text { font-size: 13px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.progress-track { width: 120px; height: 6px; border-radius: var(--radius-pill, 999px); background: var(--bg-hover, #f0f0f0); overflow: hidden; }
.pipeline { flex: 1 1 auto; min-width: 0; }
.sr-only { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
.progress-track i { display: block; height: 100%; border-radius: inherit; background: var(--oa-accent); transition: width var(--transition-base, 0.2s ease); }

/* ---- 页签 ---- */
.tabs { position: sticky; top: 0; z-index: 5; display: flex; gap: 4px; height: var(--oa-tabs-h); padding: 0 12px; border-bottom: 1px solid var(--oa-line); background: var(--bg-container, #fff); }
.tabs button { display: inline-flex; align-items: center; gap: 6px; padding: 0 12px; border: none; border-bottom: 2px solid transparent; background: none; font: inherit; font-size: 13px; color: var(--oa-muted); cursor: pointer; }
.tabs button:hover { color: var(--text-1, #333); }
.tabs button.active { color: var(--oa-accent-text); border-bottom-color: var(--oa-accent); font-weight: 600; }
.tab-count { min-width: 20px; padding: 0 6px; border-radius: var(--radius-pill, 999px); background: var(--oa-accent-bg); color: var(--oa-accent-text); font-size: 12px; font-weight: 600; line-height: 18px; text-align: center; font-variant-numeric: tabular-nums; }
.tabs button:not(.active) .tab-count { background: var(--bg-hover, #f0f0f0); color: var(--oa-muted); }
.tab-body { padding: 14px 18px 28px; }

/* ---- 通用控件 ---- */
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: var(--control-h-md, 32px); padding: 0 14px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; cursor: pointer; white-space: nowrap; transition: background var(--transition-fast, 0.15s ease), border-color var(--transition-fast, 0.15s ease); }
.btn:hover:not(:disabled) { border-color: var(--oa-accent); color: var(--oa-accent); }
.btn.btn-primary { border-color: var(--oa-accent); background: var(--oa-accent); color: #fff; }
.btn.btn-primary:hover:not(:disabled) { border-color: var(--oa-accent-hover); background: var(--oa-accent-hover); color: #fff; }
.btn:disabled { opacity: 0.5; cursor: not-allowed; }
.text-btn { padding: 2px 8px; border: none; border-radius: var(--radius-sm, 4px); background: none; font: inherit; font-size: 13px; color: var(--oa-accent-text); cursor: pointer; }
.text-btn:hover { background: var(--oa-accent-bg); }
.link { padding: 2px 6px; border: none; background: none; font: inherit; font-size: 13px; color: var(--oa-accent-text); cursor: pointer; border-radius: var(--radius-sm, 4px); white-space: nowrap; }
.link:hover:not(:disabled) { background: var(--oa-accent-bg); }
.link:disabled { color: var(--text-3, #999); cursor: not-allowed; }
.input { width: 96px; height: var(--control-h-md, 32px); padding: 0 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; font-variant-numeric: tabular-nums; }
.input:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.field { display: grid; gap: 4px; font-size: 12px; color: var(--oa-muted); }
.alert { display: flex; align-items: flex-start; gap: 8px; margin: 10px 18px; padding: 9px 12px; border: 1px solid var(--color-danger-bg, #fff1f0); border-radius: var(--radius-md, 6px); background: var(--oa-danger-bg); color: var(--oa-danger); font-size: 13px; }
.alert-icon { flex: none; width: 16px; height: 16px; margin-top: 2px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.alert-text { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.alert .text-btn { color: inherit; }
.alert .text-btn:hover { background: rgba(165, 46, 41, 0.08); }
.notice { margin: 0; padding: 8px 12px; border-radius: var(--radius-md, 6px); background: var(--oa-accent-bg); color: #096dd9; font-size: 13px; overflow-wrap: anywhere; }
.inline-error { margin: 10px 0 0; color: var(--oa-danger); font-size: 13px; }
.error-text { color: var(--oa-danger); font-size: 13px; overflow-wrap: anywhere; }
.empty-icon { width: 36px; height: 36px; fill: none; stroke: var(--text-3, #999); stroke-width: 1.4; stroke-linecap: round; stroke-linejoin: round; }
.empty-title { margin: 0; font-size: 16px; font-weight: 600; color: var(--text-1, #333); }
.empty-text { margin: 0; font-size: 13px; color: var(--oa-muted); text-align: center; max-width: 52ch; }
.empty-state, .case-empty { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; padding: 56px 20px; text-align: center; }
/* 空态里的冻结表单左对齐、定宽：标签在上，控件撑满，按钮靠右。 */
.freeze-form { display: grid; gap: 14px; width: min(380px, 100%); margin-top: 10px; text-align: left; }
.freeze-form .select { width: 100%; max-width: none; }
.freeze-form .btn { justify-self: end; }
.case-empty { min-height: 320px; }
.empty-inline { margin: 0; padding: 14px 4px; font-size: 13px; color: var(--oa-muted); }

.kind-badge { display: inline-flex; align-items: center; gap: 6px; padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--tone-bg); color: var(--tone); font-size: 12px; font-weight: 600; white-space: nowrap; }
.kind-badge i { width: 6px; height: 6px; border-radius: 50%; background: var(--tone); }
.status-badge { display: inline-flex; align-items: center; padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--tone-bg); color: var(--tone); font-size: 12px; font-weight: 600; white-space: nowrap; }
.status-badge + .mono, .mono .status-badge { margin-left: 8px; }

/* ---- 标注：队列 ---- */
.labeling-layout { display: grid; grid-template-columns: minmax(260px, 300px) minmax(0, 1fr); gap: 16px; align-items: start; }
.queue { position: sticky; top: var(--oa-tabs-h); display: grid; gap: 10px; max-height: calc(100vh - 190px); padding: 12px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); }
.queue-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; }
.queue-title { display: inline-flex; align-items: center; gap: 8px; font-size: 14px; font-weight: 600; }
.switch { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--oa-muted); cursor: pointer; }
.switch input { width: 14px; height: 14px; margin: 0; accent-color: var(--oa-accent); cursor: pointer; }
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-flex; align-items: center; gap: 6px; height: var(--control-h-sm, 28px); padding: 0 10px; border: 1px solid var(--oa-line); border-radius: var(--radius-pill, 999px); background: var(--bg-container, #fff); font: inherit; font-size: 12px; color: var(--text-1, #333); cursor: pointer; transition: background var(--transition-fast, 0.15s ease), border-color var(--transition-fast, 0.15s ease); }
.chip:hover { border-color: var(--oa-accent); color: var(--oa-accent); }
.chip.active { border-color: var(--oa-accent); background: var(--oa-accent-bg); color: var(--oa-accent-text); font-weight: 600; }
.chip-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--tone); }
.chip-count { font-size: 12px; font-variant-numeric: tabular-nums; color: var(--oa-muted); }
.chip.active .chip-count { color: inherit; }
.queue-list { list-style: none; margin: 0 -4px; padding: 0 4px; display: grid; gap: 6px; overflow-y: auto; }
.queue-item { display: grid; gap: 4px; width: 100%; padding: 10px 12px; border: 1px solid transparent; border-radius: var(--radius-md, 6px); background: none; font: inherit; text-align: left; cursor: pointer; color: inherit; transition: background var(--transition-fast, 0.15s ease), border-color var(--transition-fast, 0.15s ease); }
.queue-item:hover { background: var(--bg-hover, #f5f5f5); }
.queue-item.active { border-color: var(--oa-accent-ring); background: var(--oa-accent-bg); }
.queue-item.active:hover { background: var(--color-primary-bg-hover, #bae7ff); }
.queue-item:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.queue-item.done .queue-item-title { color: var(--oa-muted); }
.queue-item-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.queue-item-count { font-size: 12px; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.queue-item-count.pending { color: var(--oa-warning); font-weight: 600; }
.queue-item-title { font-size: 13px; font-weight: 600; line-height: 1.45; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.queue-item-rule { font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.queue-item-reason { font-size: 12px; color: var(--oa-muted); line-height: 1.5; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.queue-bar { height: 3px; border-radius: var(--radius-pill, 999px); background: var(--bg-hover, #f0f0f0); overflow: hidden; }
.queue-bar i { display: block; height: 100%; border-radius: inherit; background: var(--oa-success); transition: width var(--transition-base, 0.2s ease); }
.queue-more { justify-self: start; padding-left: 2px; }
.queue-empty { padding: 18px 8px; text-align: center; }
.queue-empty-title { margin: 0; font-size: 13px; font-weight: 600; }
.queue-empty-text { margin: 2px 0 0; font-size: 12px; color: var(--oa-muted); }
.pager { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding-top: 8px; border-top: 1px solid var(--oa-line-soft); }
.pager .btn { height: var(--control-h-sm, 28px); padding: 0 10px; font-size: 12px; }
.pager-text { font-size: 12px; color: var(--oa-muted); font-variant-numeric: tabular-nums; }

/* ---- 标注：案例 ---- */
.case-pane { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; }
.case-head { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; min-width: 0; }
/* 眉题行（类别徽标、规则）与翻页同行，标题独占整行：长标题有足够宽度，最多两行，悬停看全文。 */
.case-head-top { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; }
.case-kinds { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; min-width: 0; }
.case-title { margin: 0; font-size: 16px; font-weight: 600; line-height: 1.45; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.case-nav { display: flex; align-items: center; flex: none; gap: 6px; }
.case-position { margin-right: 4px; font-size: 13px; color: var(--oa-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
.case-position b { color: var(--text-1, #333); font-size: 15px; }
.case-head-sub { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; font-size: 12px; color: var(--oa-muted); }
.case-reason { flex: 1 1 260px; min-width: 0; margin: 0; font-size: 13px; color: var(--oa-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.case-dots { display: flex; flex: none; flex-wrap: wrap; gap: 4px; }
.case-dots.is-bar { flex: 2 1 320px; flex-wrap: nowrap; gap: 0; min-width: 0; }
.case-dot { width: 16px; height: 24px; padding: 0; border: none; border-radius: var(--radius-sm, 4px); background: var(--tone-bg); box-shadow: inset 0 0 0 1px var(--tone); cursor: pointer; }
.case-dot.tone-neutral { --tone: var(--border-3, #d9d9d9); --tone-bg: var(--bg-container, #fff); }
.case-dot.tone-danger, .case-dot.tone-success { background: var(--tone); }
.case-dot:hover { box-shadow: inset 0 0 0 1px var(--oa-accent); }
.case-dot.active { outline: 2px solid var(--oa-accent); outline-offset: 1px; }
/* 分段进度条：未判定的段用灰色填充，已判的段用结论色，当前段用主色描边。 */
.case-dots.is-bar .case-dot { flex: 1 1 0; width: auto; height: 24px; border-radius: 2px; background: var(--tone-bg); background-clip: content-box; padding: 0 1px; box-shadow: none; }
.case-dots.is-bar .case-dot.tone-neutral { --tone-bg: var(--border-3, #d9d9d9); }
.case-dots.is-bar .case-dot.tone-danger { --tone-bg: #f0a9a5; }
.case-dots.is-bar .case-dot.tone-success { --tone-bg: #8fd3b4; }
.case-dots.is-bar .case-dot.active { outline-offset: -1px; outline-width: 3px; }
.case-dot:focus-visible { outline: 2px solid var(--oa-accent); outline-offset: 1px; }
.case-strip-label { font-weight: 600; color: var(--text-1, #333); white-space: nowrap; }
.case-group { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 2px; margin-left: auto; }
.case-skeleton { display: grid; gap: 10px; padding: 14px 16px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); }
.skeleton-line, .skeleton-block { display: block; border-radius: var(--radius-sm, 4px); background: var(--bg-hover, #f0f0f0); animation: skeleton-pulse 1.4s ease-in-out infinite; }
.skeleton-line { height: 12px; width: 55%; }
.skeleton-line.wide { width: 88%; height: 16px; }
.skeleton-line.short { width: 30%; }
.skeleton-block { height: 220px; }
@keyframes skeleton-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.55; } }

/* ---- 标注：判定栏（滚动时停在底部） ---- */
.verdict-form { position: sticky; bottom: 0; z-index: 3; display: grid; gap: 8px; margin: 0 0 -28px; padding: 12px 0; border-top: 1px solid var(--oa-line); background: var(--bg-container, #fff); box-shadow: 0 -2px 12px rgba(31, 42, 68, 0.06); }
.verdict-choices { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.choice { position: relative; display: flex; align-items: center; gap: 10px; min-width: 0; padding: 8px 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); cursor: pointer; transition: border-color var(--transition-fast, 0.15s ease), background var(--transition-fast, 0.15s ease); }
.choice:hover { border-color: var(--tone); }
.choice.selected { border-color: var(--tone); background: var(--tone-bg); }
.choice:has(input:focus-visible) { box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.choice input { flex: none; width: 16px; height: 16px; margin: 0; appearance: none; border: 1.5px solid var(--border-3, #d9d9d9); border-radius: 50%; cursor: pointer; }
.choice input:checked { border-color: var(--tone); background: radial-gradient(circle, var(--tone) 0 42%, transparent 50%); }
.choice:has(input:focus-visible) input { border-color: var(--oa-accent); }
.choice input:focus-visible { box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.choice-text { display: grid; min-width: 0; line-height: 1.35; }
.choice-label { font-size: 14px; font-weight: 600; }
.choice-hint { font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.choice kbd { margin-left: auto; flex: none; min-width: 20px; padding: 0 5px; border: 1px solid var(--oa-line); border-radius: var(--radius-sm, 4px); background: var(--bg-muted, #f8fafc); font: inherit; font-size: 12px; line-height: 18px; text-align: center; color: var(--oa-muted); }
.verdict-foot { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; }
.verdict-note { flex: 1 1 240px; min-width: 0; min-height: 34px; max-height: 96px; padding: 7px 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; line-height: 1.5; resize: none; }
.verdict-note:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.verdict-note::placeholder { color: #767676; }
.verdict-actions { display: inline-flex; flex: none; align-items: center; gap: 8px; }
.verdict-form .btn-primary { min-width: 112px; }
/* 状态靠右；空间不够时整块换到下一行，不挤压按钮，也不被裁切。 */
.verdict-status { display: inline-flex; flex: 0 1 auto; min-width: 0; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: 4px 8px; margin-left: auto; font-size: 12px; color: var(--oa-muted); text-align: right; }
.outcome-chip { padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--tone-bg); color: var(--tone); font-weight: 600; }

/* ---- 卡片、统计与表格 ---- */
.card { display: grid; gap: 12px; margin-bottom: 14px; padding: 14px 16px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; scroll-margin-top: calc(var(--oa-tabs-h) + 8px); }
.card-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; }
.card-head h3, .card-sub-head h4 { margin: 0; font-size: 15px; font-weight: 600; color: var(--text-1, #333); }
.card-sub-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; padding-top: 12px; border-top: 1px solid var(--oa-line-soft); }
.card-hint { margin-left: auto; font-size: 12px; color: var(--oa-muted); }
.action-groups { display: grid; gap: 0; }
.action-group { display: grid; gap: 8px; padding: 10px 0; }
.action-group + .action-group { border-top: 1px solid var(--oa-line-soft); }
.action-group-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 10px; font-size: 13px; }
.action-group-head .muted { font-size: 12px; }
.step-no { display: inline-grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; background: var(--bg-hover, #f0f0f0); font-size: 12px; font-weight: 600; color: var(--text-2, #666); }
.action-row { display: flex; align-items: flex-end; flex-wrap: wrap; gap: 10px 12px; }
.action-row .muted { font-size: 12px; padding-bottom: 6px; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 10px; }
.stat { display: grid; gap: 2px; padding: 12px 14px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; }
.stat-value { font-size: 22px; font-weight: 600; line-height: 1.2; font-variant-numeric: tabular-nums; }
.stat-label { font-size: 13px; color: var(--text-1, #333); }
.stat-sub { font-size: 12px; color: var(--oa-muted); }
.stat.warn .stat-value { color: var(--oa-warning); }
.stat.ok .stat-value { color: var(--oa-success); }
.run-facts { margin: 0 0 14px; font-size: 12px; color: var(--oa-muted); }
.funnel { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; }
.funnel-step { display: grid; gap: 2px; padding: 12px 14px; border-radius: var(--radius-md, 6px); background: var(--bg-muted, #f8fafc); }
.funnel-value { font-size: 22px; font-weight: 600; line-height: 1.2; font-variant-numeric: tabular-nums; }
.funnel-label { font-size: 12px; color: var(--oa-muted); }
.funnel-step.warn .funnel-value { color: var(--oa-warning); }
.funnel-step.ok .funnel-value { color: var(--oa-success); }
.table-wrap { overflow-x: auto; max-width: 100%; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th, .table td { padding: 8px 10px; border-bottom: 1px solid var(--oa-line-soft); text-align: left; vertical-align: top; }
.table th { background: var(--table-header-bg, #e3effc); color: var(--table-header-text, #124474); font-weight: 600; font-size: 12px; white-space: nowrap; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.table tr.zero td { background: var(--color-warning-bg, #fffbe6); }
.table .actions { white-space: nowrap; }
.stack { display: flex; min-width: 140px; height: 10px; border-radius: var(--radius-pill, 999px); background: var(--bg-hover, #f0f0f0); overflow: hidden; }
.stack i { display: block; height: 100%; background: var(--tone); }
.stack i.tone-neutral { background: #c5d5ea; }
.stack i.tone-muted { background: #bfbfbf; }
.job-name { margin-right: 8px; font-weight: 600; }
.progress-col { width: 120px; }
.job-progress { height: 6px; margin-top: 8px; border-radius: var(--radius-pill, 999px); background: var(--bg-hover, #f0f0f0); overflow: hidden; }
.job-progress i { display: block; height: 100%; border-radius: inherit; background: var(--oa-accent); }
.job-progress.indeterminate i { width: 40% !important; animation: oa-slide 1.2s ease-in-out infinite; }
@keyframes oa-slide { from { transform: translateX(-100%); } to { transform: translateX(260%); } }
.delta { font-variant-numeric: tabular-nums; color: var(--tone); font-weight: 600; }

@media (max-width: 1180px) {
  .labeling-layout { grid-template-columns: minmax(0, 1fr); }
  /* 窄屏队列排在案例上方：只列前几项（可见队列条目由脚本裁剪），不占满首屏。
     判定栏不再吸底：窄屏首屏就会被它盖住案例标题，回到文档流里排在证据之后。 */
  .queue { position: static; max-height: none; }
  .queue-list { max-height: none; }
  .verdict-form { position: static; box-shadow: none; }
  .case-empty { min-height: 220px; }
}

@media (max-width: 820px) {
  .verdict-choices { grid-template-columns: minmax(0, 1fr); }
}
</style>
