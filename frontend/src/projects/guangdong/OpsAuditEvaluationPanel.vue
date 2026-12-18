<template>
  <div class="management-panel ops-audit-evaluation-panel" :class="{ 'embedded-mode': embedded }">
    <header v-if="!embedded" class="page-header">
      <div class="header-title">
        <h2>评测标注</h2>
        <span v-if="selected" class="count-chip">{{ selected.name }}</span>
        <span v-if="progress" class="count-chip" :class="{ 'count-chip-warn': progress.pending }">
          已标注 {{ progress.labeled }} / {{ progress.cases }} 条案例 · {{ progress.pending_items }} 项待办
        </span>
      </div>
      <div class="header-tools">
        <select v-model="selectedDatasetId" class="select" @change="loadDataset">
          <option value="">选择评测数据集…</option>
          <option v-for="dataset in datasets" :key="dataset.dataset_id" :value="dataset.dataset_id">
            {{ datasetLabel(dataset) }}
          </option>
        </select>
        <button type="button" class="icon-btn" :disabled="loading" title="刷新" @click="refresh">
          <svg class="refresh-icon" :class="{ spinning: loading }" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 11a8 8 0 1 0-2.6 6" />
            <path d="M20 5v6h-6" />
          </svg>
        </button>
      </div>
    </header>

    <div v-if="embedded" class="embedded-toolbar">
      <div class="embedded-meta">
        <span v-if="selected" class="count-chip">{{ selected.name }}</span>
        <span v-if="progress" class="count-chip" :class="{ 'count-chip-warn': progress.pending }">
          已标注 {{ progress.labeled }} / {{ progress.cases }} 条案例 · {{ progress.pending_items }} 项待办
        </span>
      </div>
      <div class="header-tools">
        <select v-model="selectedDatasetId" class="select" aria-label="选择评测数据集" @change="loadDataset">
          <option value="">选择评测数据集…</option>
          <option v-for="dataset in datasets" :key="dataset.dataset_id" :value="dataset.dataset_id">
            {{ datasetLabel(dataset) }}
          </option>
        </select>
        <button type="button" class="icon-btn" :disabled="loading" title="刷新" @click="refresh">
          <svg class="refresh-icon" :class="{ spinning: loading }" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 11a8 8 0 1 0-2.6 6" />
            <path d="M20 5v6h-6" />
          </svg>
        </button>
      </div>
    </div>

    <p v-if="embedded" class="muted boundary-note">
      工单候选配置编辑与规则重放提交仍通过原项目工具/流程执行；此处只做标注、诊断、历史评分与比较复核。
    </p>

    <p v-if="error" class="alert" role="alert">{{ error }}</p>

    <section v-if="!selected" class="empty-state">
      <template v-if="datasets.length">
        <p>选择一个评测数据集开始标注。</p>
      </template>
      <template v-else>
        <p>还没有评测数据集。先冻结一次已完成的工单审核执行：</p>
        <div class="freeze-form">
          <label>
            <span>审核任务</span>
            <select v-model="freezeTaskId" class="select" @change="loadExecutions">
              <option value="">选择任务…</option>
              <option v-for="task in tasks" :key="task.task_id" :value="task.task_id">{{ task.name }}</option>
            </select>
          </label>
          <label>
            <span>执行</span>
            <select v-model="freezeExecutionId" class="select">
              <option value="">选择已完成的执行…</option>
              <option v-for="row in executions" :key="row.execution_id" :value="row.execution_id">
                {{ row.execution_id }}（{{ row.legacy ? '历史工件' : '原始快照' }}）
              </option>
            </select>
          </label>
          <button type="button" class="primary" :disabled="!freezeExecutionId || freezeSubmitting" @click="doFreeze">
            {{ freezeSubmitting ? '冻结中…' : '冻结为数据集' }}
          </button>
        </div>
      </template>
    </section>

    <template v-else>
      <nav class="tabs" role="tablist">
        <button v-for="tab in TABS" :key="tab.id" type="button" role="tab"
                :aria-selected="activeTab === tab.id" :class="{ active: activeTab === tab.id }"
                @click="switchTab(tab.id)">
          {{ tab.label }}<span v-if="tab.id === 'labeling' && progress" class="tab-count"
                             :title="`待办 ${progress.pending_items} 项，共 ${progress.pending} 条案例未判定`">{{ progress.pending_items }}</span>
        </button>
      </nav>

      <section v-if="activeTab === 'labeling'" class="tab-body">
        <div class="labeling-layout">
          <aside class="worklist">
            <div class="worklist-toolbar">
              <select v-model="kindFilter" class="select" @change="loadWorklist(0)">
                <option value="">全部类型</option>
                <option v-for="kind in KIND_LABELS" :key="kind.id" :value="kind.id">{{ kind.label }}</option>
              </select>
              <label class="archived-toggle">
                <input v-model="showArchived" type="checkbox" />
                <span>显示已归档（{{ doneItems.length }}）</span>
              </label>
            </div>
            <ul class="worklist-list" role="list">
              <li v-for="item in displayItems" :key="itemKey(item)"
                  :class="{ active: activeItem === itemKey(item), done: item.done }">
                <button type="button" class="worklist-item" @click="openItem(item)">
                  <span class="item-head">
                    <span :class="['tag', item.done ? 'ok' : `kind-${item.kind}`]">
                      {{ item.done ? '已完成' : kindLabel(item.kind) }}
                    </span>
                    <span class="item-progress">{{ item.labeled }}/{{ item.case_ids.length }}</span>
                  </span>
                  <span class="item-title">{{ item.title }}</span>
                  <span class="item-reason">{{ item.done ? '全部案例已判定，归档存查' : item.reason }}</span>
                </button>
              </li>
            </ul>
            <div v-if="!displayItems.length" class="empty-hint">
              {{ doneItems.length ? '待办已清空；勾选“显示已归档”查看已判定项。' : '该类型下没有待标注项。' }}
            </div>
            <div v-if="worklistPaging.total > worklistPaging.limit" class="pager">
              <button type="button" :disabled="worklistPaging.offset === 0" @click="loadWorklist(worklistPaging.offset - worklistPaging.limit)">上一页</button>
              <span>第 {{ worklistPaging.offset / worklistPaging.limit + 1 }} 页 · 共 {{ worklistPaging.total }} 项</span>
              <button type="button" :disabled="!worklistPaging.next" @click="loadWorklist(worklistPaging.offset + worklistPaging.limit)">下一页</button>
            </div>
          </aside>

          <article class="detail">
            <template v-if="activeItemData">
              <header class="detail-head">
                <h3>{{ activeItemData.title }}</h3>
                <p class="muted">{{ activeItemData.reason }}</p>
                <div class="detail-actions">
                  <button type="button" class="link" :disabled="activeIndex === 0" @click="stepItem(-1)">上一条</button>
                  <span class="muted">{{ activeIndex + 1 }} / {{ members.length }}</span>
                  <button type="button" class="link" :disabled="activeIndex >= members.length - 1" @click="stepItem(1)">下一条</button>
                </div>
              </header>

              <div v-if="activeItemData.case_ids.length > 1 && !groupMode" class="group-hint">
                该项含 {{ activeItemData.case_ids.length }} 个案例，逐条判定；同口径可整组判定。
                <button type="button" class="link" @click="startGroupVerdict">整组判定</button>
              </div>
              <div v-if="groupMode" class="group-hint">
                整组判定会同时写入 {{ activeItemData.case_ids.length }} 个案例。
                <button type="button" class="link" @click="groupMode = false">改为逐条</button>
              </div>

              <p v-if="caseError" class="alert" role="alert">{{ caseError }}</p>
              <div v-if="caseLoading" class="empty-hint">正在读取判定依据…</div>
              <OpsAuditEvidence v-else-if="caseEvidence" :evidence="caseEvidence" :reveal="evidenceRevealed" />

              <div v-if="isVisualItem" class="group-hint">
                抽检模式：先按照片与规则问题判定，提交后才显示自动审核结论与预标。
                <span v-if="prelabel" class="muted">
                  预标：{{ labelText(prelabel.prelabel && prelabel.prelabel.label) }}
                  <template v-if="prelabel.prelabel && prelabel.prelabel.reason">（{{ prelabel.prelabel.reason }}）</template>
                  · <strong>{{ prelabel.agree === null ? '无可比结论' : (prelabel.agree ? '与你的判定一致' : '与你的判定不一致') }}</strong>
                </span>
              </div>

              <form class="verdict-form" @submit.prevent="submit">
                <fieldset>
                  <legend>判定</legend>
                  <label v-for="option in LABEL_OPTIONS" :key="option.value" class="radio">
                    <input v-model="verdict.label" type="radio" :value="option.value" />
                    <span>{{ option.label }}</span>
                  </label>
                </fieldset>
                <!-- 只问判定，说明选填：依据条款与原因归类只在对话里要求 Agent 填。 -->
                <label class="field">
                  <span>判定说明（选填）</span>
                  <textarea v-model.trim="verdict.note" rows="3" placeholder="写一句你的判断依据，例如：实测 48℃，该型号正常范围是 8–47℃" />
                </label>
                <div class="form-actions">
                  <button type="submit" class="primary" :disabled="submitting">
                    {{ submitting ? '提交中…' : (groupMode ? `整组判为${labelText(verdict.label)}` : `判为${labelText(verdict.label)}`) }}
                  </button>
                  <span v-if="submitMessage" class="muted">{{ submitMessage }}</span>
                </div>
              </form>
            </template>
            <div v-else class="empty-hint">从左侧清单选择一项开始标注。</div>
          </article>
        </div>
      </section>

      <section v-else-if="activeTab === 'diagnostics'" class="tab-body">
        <div v-if="!diagnostics" class="empty-hint">正在计算诊断…</div>
        <template v-else>
          <p v-if="diagnostics.unavailable_reason" class="alert">{{ diagnostics.unavailable_reason }}</p>
          <div v-if="diagnostics.order_funnel" class="stat-row">
            <div class="stat"><span class="stat-value">{{ diagnostics.order_funnel.batch_orders }}</span><span class="stat-label">工单</span></div>
            <div class="stat"><span class="stat-value">{{ diagnostics.order_funnel.flagged_orders }}</span><span class="stat-label">被标有问题</span></div>
            <div class="stat warn"><span class="stat-value">{{ diagnostics.order_funnel.flagged_only_by_zero_yield_rules }}</span><span class="stat-label">仅因零产出规则</span></div>
            <div class="stat"><span class="stat-value">{{ diagnostics.order_funnel.reported_orders }}</span><span class="stat-label">进入最终清单</span></div>
            <div class="stat ok"><span class="stat-value">{{ diagnostics.order_funnel.remaining_orders }}</span><span class="stat-label">人工反馈后留存</span></div>
          </div>

          <h3 class="section-title">规则漏斗</h3>
          <p class="muted">
            零产出规则 {{ diagnostics.rule_funnel.totals.zero_yield_rule_count }} 条，占候选
            {{ percent(diagnostics.rule_funnel.totals.zero_yield_candidate_share) }}。
          </p>
          <table class="table">
            <thead>
              <tr><th>规则</th><th class="num">候选</th><th class="num">确定</th><th class="num">技术诊断</th>
                  <th class="num">语义排除</th><th class="num">进入清单</th><th class="num">人工排除</th><th class="num">留存</th></tr>
            </thead>
            <tbody>
              <tr v-for="rule in diagnostics.rule_funnel.rules" :key="rule.rule_id" :class="{ zero: rule.zero_yield }">
                <td class="mono">{{ rule.rule_id }}<span v-if="rule.zero_yield" class="tag warn">零产出</span></td>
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

          <template v-if="diagnostics.reviewer_cleared">
            <h3 class="section-title">被语义复核清除（{{ diagnostics.reviewer_cleared.count }}）</h3>
            <table class="table">
              <thead>
                <tr><th>规则</th><th>表单 / 字段</th><th>品牌</th><th>配置量程</th><th class="num">条数</th><th>表单填写</th></tr>
              </thead>
              <tbody>
                <tr v-for="(group, index) in diagnostics.reviewer_cleared.groups" :key="index">
                  <td class="mono">{{ group.rule_id }}</td>
                  <td>{{ group.rf_form_name || group.rf_table }} {{ group.field_label || group.field }}</td>
                  <td>{{ group.brand || '—' }}</td>
                  <td class="mono">{{ group.expected_range || '—' }}</td>
                  <td class="num">{{ group.count }}</td>
                  <td class="muted">{{ (group.field_notes[0] || {}).value || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </template>

          <template v-if="diagnostics.uncovered_profiles && diagnostics.uncovered_profiles.groups.length">
            <h3 class="section-title">量程未覆盖（{{ diagnostics.uncovered_profiles.order_count }} 单）</h3>
            <table class="table">
              <thead>
                <tr><th>表单</th><th>品牌</th><th>原因</th><th class="num">诊断</th><th class="num">工单</th><th>涉及字段</th></tr>
              </thead>
              <tbody>
                <tr v-for="(group, index) in diagnostics.uncovered_profiles.groups" :key="index">
                  <td>{{ group.rf_form_name || group.rf_table }}</td>
                  <td>{{ group.brand || '—' }}</td>
                  <td class="muted">{{ reasonLabel(group.reason) }}</td>
                  <td class="num">{{ group.diagnostics }}</td>
                  <td class="num">{{ group.order_count }}</td>
                  <td class="muted">{{ group.fields.map(row => row.label).join('、') }}</td>
                </tr>
              </tbody>
            </table>
          </template>

          <template v-if="diagnostics.derived_issues && diagnostics.derived_issues.count">
            <h3 class="section-title">派生候选（{{ diagnostics.derived_issues.count }}，占候选 {{ percent(diagnostics.derived_issues.share) }}）</h3>
            <table class="table">
              <thead><tr><th>规则</th><th>来源规则</th><th class="num">条数</th><th class="num">备注非空</th><th class="num">来源进入清单</th></tr></thead>
              <tbody>
                <tr v-for="(group, index) in diagnostics.derived_issues.groups" :key="index">
                  <td class="mono">{{ group.rule_id }}</td>
                  <td class="mono">{{ group.reason_rule_id }}</td>
                  <td class="num">{{ group.count }}</td>
                  <td class="num">{{ group.remark_present }}</td>
                  <td class="num">{{ group.source_reported ?? '—' }}</td>
                </tr>
              </tbody>
            </table>
          </template>
        </template>
      </section>

      <section v-else-if="activeTab === 'scoring'" class="tab-body">
        <div class="score-actions">
          <button type="button" class="primary" :disabled="scoring" @click="startScoring">
            {{ scoring ? '提交中…' : '提交历史清单评分' }}
          </button>
          <span class="muted">评分在后台 worker 执行；需已标注样本才会产生指标。</span>
        </div>

        <!-- 图片识别阶段：抽样、封存、预标与回放都提交后台作业；真实调用量受限额约束。 -->
        <h3 class="section-title">图片识别评测</h3>
        <p class="muted">
          先封存抽样工单的现场照片，再跑回放；回放失败或超出调用限额时整次作废，不留部分结果。
          <span v-if="visualInfo">当前清单基于回放 {{ shortId(visualInfo.run_id) }}。</span>
        </p>
        <div class="score-actions">
          <label class="field">
            <span>抽样单数</span>
            <input v-model.number="visualForm.sampleSize" type="number" min="1" max="2000" class="select" />
          </label>
          <label class="field">
            <span>稀有表单保底</span>
            <input v-model.number="visualForm.rareFloor" type="number" min="1" max="50" class="select" />
          </label>
          <button type="button" class="link" :disabled="visualSubmitting" @click="doSample">分层抽样</button>
          <button type="button" class="link" :disabled="visualSubmitting" @click="doSeal">封存照片</button>
          <button type="button" class="link" :disabled="visualSubmitting" @click="doPrelabel">盲评预标</button>
        </div>
        <div class="score-actions">
          <label class="field">
            <span>识别重复遍数</span>
            <input v-model.number="visualForm.repeat" type="number" min="1" max="3" class="select" />
          </label>
          <label class="field">
            <span>调用上限</span>
            <input v-model.number="visualForm.maxVisionCalls" type="number" min="1" max="20000" class="select" />
          </label>
          <button type="button" class="primary" :disabled="visualSubmitting" @click="doVisualRun('baseline')">跑基线回放</button>
          <button type="button" class="link" :disabled="visualSubmitting" @click="doVisualRun('candidate')">跑候选回放</button>
          <span v-if="visualMessage" class="muted">{{ visualMessage }}</span>
        </div>

        <template v-if="visualResult">
          <div class="stat-row">
            <div class="stat"><span class="stat-value">{{ visualResult.usage ? visualResult.usage.model_calls : '—' }}</span><span class="stat-label">识别调用</span></div>
            <div class="stat"><span class="stat-value">{{ percent(visualResult.stability && visualResult.stability.identical_rate) }}</span><span class="stat-label">重复一致率</span></div>
            <div class="stat"><span class="stat-value">{{ visualResult.usage && visualResult.usage.judge ? visualResult.usage.judge.calls : '—' }}</span><span class="stat-label">复核调用</span></div>
            <div class="stat warn"><span class="stat-value">{{ visualNotPassedCount }}</span><span class="stat-label">未达标规则</span></div>
          </div>
          <p class="muted">
            预检 {{ (visualResult.preflight || {}).status || '—' }} · 封存 {{ visualResult.sealed_image_count ?? '—' }} 张 ·
            未封存 {{ visualResult.unsealed_image_count ?? '—' }} 张
            <span v-if="visualResult.rescored_from"> · 按人工标签重评自 {{ shortId(visualResult.rescored_from) }}</span>
          </p>
          <table class="table">
            <thead><tr><th>规则</th><th class="num">案例</th><th class="num">命中(复核确认)</th><th class="num">未命中</th>
                       <th class="num">待人工</th><th class="num">不适用/失败</th><th class="num">人工已判</th><th class="num">查准</th>
                       <th class="num">不确定率</th><th>达标</th></tr></thead>
            <tbody>
              <tr v-for="(row, rule) in visualResult.funnel" :key="rule">
                <td class="mono">{{ rule }}</td>
                <td class="num">{{ row.cases }}</td>
                <td class="num">{{ row.confirmed_by_review }}</td>
                <td class="num">{{ row.no_hit }}</td>
                <td class="num">{{ row.pending_review + row.manual_review }}</td>
                <td class="num">{{ row.not_applicable + row.image_unavailable + row.recognition_failed + row.task_error + row.rule_disabled }}</td>
                <td class="num">{{ gateOf(rule).human_labeled ?? 0 }}</td>
                <td class="num">{{ ratio(gateOf(rule).precision) }}</td>
                <td class="num">{{ percent(gateOf(rule).uncertain_rate) }}</td>
                <td>
                  <span v-if="gateOf(rule).passed" class="tag ok">达标</span>
                  <span v-else class="tag warn">{{ gateReasons(rule) }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
        <table class="table">
          <thead><tr><th>作业</th><th>状态</th><th class="num">进度</th><th>提交时间</th><th>运行结果</th></tr></thead>
          <tbody>
            <tr v-for="run in runs" :key="run.job_id">
              <td class="mono">{{ run.job_id.slice(0, 10) }}</td>
              <td><span :class="['tag', statusClass(run.status)]">{{ statusLabel(run.status) }}</span></td>
              <td class="num">{{ run.progress }}%</td>
              <td class="muted">{{ run.created_at }}</td>
              <td>
                <button v-if="run.run_id" type="button" class="link" @click="openResult(run.run_id)">查看指标</button>
                <span v-else-if="run.error" class="muted">{{ run.error }}</span>
                <span v-else class="muted">执行中</span>
                <button v-if="run.run_id && run.stage === 'attachment_visual'" type="button" class="link"
                        @click="rescoreVisual(run.run_id)">按人工标签重评</button>
              </td>
            </tr>
          </tbody>
        </table>

        <template v-if="runResult">
          <h3 class="section-title">按规则</h3>
          <table class="table">
            <thead><tr><th>规则</th><th class="num">TP</th><th class="num">FP</th><th class="num">FN</th><th class="num">查准</th><th class="num">查全</th></tr></thead>
            <tbody>
              <tr v-for="(metrics, rule) in runResult.by_rule" :key="rule">
                <td class="mono">{{ rule }}</td>
                <td class="num">{{ metrics.tp }}</td><td class="num">{{ metrics.fp }}</td><td class="num">{{ metrics.fn }}</td>
                <td class="num">{{ ratio(metrics.precision) }}</td><td class="num">{{ ratio(metrics.recall) }}</td>
              </tr>
            </tbody>
          </table>
          <h3 class="section-title">按归因</h3>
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
        </template>
      </section>

      <section v-else class="tab-body">
        <table class="table">
          <thead><tr><th>比较</th><th>阶段</th><th class="num">配对</th><th class="num">查准变化</th><th>阻断项</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in comparisons" :key="row.comparison_id">
              <td class="mono">{{ row.comparison_id.slice(0, 10) }}</td>
              <td>{{ row.output_stage || '—' }}</td>
              <td class="num">{{ row.paired_count }}</td>
              <td class="num">{{ delta(row.deltas && row.deltas.precision) }}</td>
              <td class="muted">{{ (row.review_blockers || []).join('、') || '无' }}</td>
              <td><button type="button" class="link" :disabled="sharedLoading" @click="openSharedReport(row)">变化明细</button></td>
            </tr>
          </tbody>
        </table>
        <p v-if="!comparisons.length" class="empty-hint">还没有基准与候选的比较记录。</p>
        <!-- 报告缺席/请求失败提示不依赖 sharedReport 存在，否则无报告时永远不可见。 -->
        <p v-if="sharedError" class="inline-error">{{ sharedError }}</p>

        <template v-if="sharedReport">
          <h3 class="section-title">共享差异报告
            <span class="hint">基线 {{ shortId(sharedReport.experiment.baseline.run_id) }}
              → 候选 {{ shortId(sharedReport.experiment.candidate.run_id) }}（差值 = 候选 − 基线）</span>
          </h3>
          <!-- 不可比时不给业务结论：隐藏修复/退化数字与变化筛选，显示阻断原因，
               避免被读成"零修复"的正式结论；旧记录无 comparable 字段按可比处理。 -->
          <p v-if="!sharedComparable" class="inline-error">
            该比较不可比，不给出业务结论：{{ incomparableReasons.join('、') || '原因未记录' }}
          </p>
          <div class="toolbar" v-else>
            <select v-model="sharedFilter" class="select">
              <option value="all">全部案例</option>
              <option value="changed">业务变化（修复/退化）</option>
              <option value="fixed">修复</option>
              <option value="regressed">退化</option>
              <option value="lost_scoring">失去评分</option>
              <option value="gained_scoring">新增评分</option>
              <option value="unscored_both">双方未评分</option>
            </select>
            <span class="muted">修复 {{ sharedReport.business_changes.fixed.length }} ·
              退化 {{ sharedReport.business_changes.regressed.length }}</span>
          </div>
          <p v-if="sharedError" class="inline-error">{{ sharedError }}</p>
          <table v-if="filteredSharedCases.length" class="table">
            <thead><tr><th>案例</th><th>业务变化</th><th>预期</th><th>基线实际</th><th>候选实际</th><th>证据</th></tr></thead>
            <tbody>
              <tr v-for="row in filteredSharedCases" :key="row.case_id">
                <td class="mono">{{ shortId(row.case_id) }}</td>
                <td>{{ changeLabel(row.business_change) || relationLabel(row.relation) }}</td>
                <td class="wrap">{{ evidenceOf(row.expected) }}</td>
                <td class="wrap">{{ summaryOf(row.baseline_output) }}</td>
                <td class="wrap">{{ summaryOf(row.candidate_output) }}</td>
                <td class="muted wrap">{{ evidenceOf(row.evidence) }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else class="empty-hint">当前筛选没有案例。</p>
          <p v-if="sharedReport.experiment.notes.length" class="muted">
            {{ sharedReport.experiment.notes.join('、') }}
          </p>
        </template>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import OpsAuditEvidence from './OpsAuditEvidence.vue'
import {
  freezeDataset, getCase, getComparison, getDiagnostics, getProgress, getRunResult,
  getSealedImage, getVisualCase, getVisualPlan, getVisualPrelabel, getVisualResult, getWorklist,
  listAuditTasks, listComparisons, listDatasets, listExecutions, listRuns,
  sampleDataset, submitLabels, submitPrelabel, submitScore, submitSeal, submitVisualRun
} from './opsAuditEvaluation.js'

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
const KIND_LABELS = [
  { id: 'range_kept', label: '留存超量程' },
  { id: 'range_cleared', label: '清除超量程' },
  { id: 'other_cleared', label: '其他清除' },
  { id: 'deterministic_final', label: '确定性问题' },
  { id: 'zero_yield_sample', label: '零产出抽样' },
  { id: 'negative_control', label: '对照样本' },
  { id: 'visual_hit_pending', label: '图片命中待判' },
  { id: 'visual_cleared_sample', label: '图片复核撤销' },
  { id: 'visual_manual_review', label: '图片转人工' },
  { id: 'visual_miss_sample', label: '图片未命中抽样' }
]
// 图片识别的四类清单：抽检先判定后揭晓，证据走图片接口。
const VISUAL_KINDS = new Set(['visual_hit_pending', 'visual_cleared_sample', 'visual_manual_review', 'visual_miss_sample'])
const LABEL_OPTIONS = [
  { value: 'issue', label: '问题' },
  { value: 'no_issue', label: '非问题' },
  { value: 'unknown', label: '待定（证据不足）' }
]
const CAUSES = [
  { value: 'none', label: '无偏差（判定正确）' },
  { value: 'rule_scope', label: '规则口径问题' },
  { value: 'rule_implementation', label: '规则实现问题' },
  { value: 'semantic_decision', label: '语义复核误判' },
  { value: 'data_missing', label: '数据缺失' },
  { value: 'data_drift', label: '数据漂移' },
  { value: 'output_delivery', label: '交付遗漏' },
  { value: 'new_rule', label: '缺规则' },
  { value: 'evidence_missing', label: '证据不足' },
  { value: 'undetermined', label: '暂无法归因' }
]
const STATUS_LABELS = { queued: '排队中', running: '执行中', completed: '已完成', failed: '失败', cancelled: '已取消' }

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
// 共享差异报告：变化筛选与逐例证据回查（与工单原流程并存，不外推整单结论）。
const sharedReport = ref(null)
const sharedFilter = ref('all')
const sharedLoading = ref(false)
const sharedError = ref('')
let sharedGeneration = 0
const SHARED_CHANGE_LABELS = {
  fixed: '修复', regressed: '退化', same_correct: '持续正确', same_error: '持续判错',
}
const SHARED_RELATION_LABELS = {
  paired: '双方已评分', lost_scoring: '失去评分',
  gained_scoring: '新增评分', unscored_both: '双方未评分',
}
// 旧记录可能没有 comparable 字段：缺失按可比处理（向后兼容）。
const sharedComparable = computed(() => sharedReport.value?.experiment?.comparable !== false)
const incomparableReasons = computed(() => sharedReport.value?.experiment?.not_comparable_reasons || [])
const filteredSharedCases = computed(() => {
  const cases = sharedReport.value?.cases || []
  if (sharedFilter.value === 'all') return cases
  if (sharedFilter.value === 'changed') {
    return cases.filter(row => row.business_change === 'fixed' || row.business_change === 'regressed')
  }
  if (Object.hasOwn(SHARED_CHANGE_LABELS, sharedFilter.value)) {
    return cases.filter(row => row.business_change === sharedFilter.value)
  }
  return cases.filter(row => row.relation === sharedFilter.value)
})
const changeLabel = value => SHARED_CHANGE_LABELS[value] || ''
const relationLabel = value => SHARED_RELATION_LABELS[value] || value || '—'
const shortId = value => (value ? String(value).slice(0, 10) + '…' : '—')
const evidenceOf = value => (typeof value === 'string' ? value : JSON.stringify(value) || '—')
const summaryOf = value => {
  if (!value) return '—'
  if (typeof value === 'string') return value.slice(0, 200)
  const parts = []
  for (const key of ('status,prediction,summary'.split(','))) {
    if (value[key] !== undefined && value[key] !== null) parts.push(`${key}=${value[key]}`)
  }
  return parts.join('、') || JSON.stringify(value).slice(0, 200)
}

const selected = computed(() => datasets.value.find(row => row.dataset_id === selectedDatasetId.value) || null)
const activeItemData = computed(() => worklist.value.find(row => itemKey(row) === activeItemKey.value) || null)
const members = computed(() => activeItemData.value?.case_ids || [])
const activeCaseId = computed(() => members.value[activeIndex.value] || '')
const isVisualItem = computed(() => VISUAL_KINDS.has(activeItemData.value?.kind))
// 归档显示：全部案例已判定（done）的项默认收起，勾选"显示已归档"才列出；待办在前。
const showArchived = ref(false)
const doneItems = computed(() => worklist.value.filter(row => row.done))
const pendingItems = computed(() => worklist.value.filter(row => !row.done))
const displayItems = computed(() => (showArchived.value ? [...pendingItems.value, ...doneItems.value] : pendingItems.value))
// 抽检模式：图片案例有明确人工判定后才揭晓自动审核结论与预标（判定来源须是人工反馈）。
const currentLabel = computed(() => caseEvidence.value?.label || null)
const evidenceRevealed = computed(() => !isVisualItem.value || Boolean(
  currentLabel.value && currentLabel.value.source === 'human_feedback'
  && ['issue', 'no_issue'].includes(currentLabel.value.label)
))

const verdict = ref({ label: 'issue', note: '' })

const itemKey = item => `${item.kind}:${item.rule_id || ''}:${(item.case_ids || [])[0] || ''}`
const kindLabel = kind => (KIND_LABELS.find(row => row.id === kind) || {}).label || kind
const labelText = value => ({ issue: '问题', no_issue: '非问题', unknown: '待定' }[value] || '未标注')
const causeLabel = value => (CAUSES.find(row => row.value === value) || {}).label || value
const statusLabel = value => STATUS_LABELS[value] || value
const statusClass = value => ({ completed: 'ok', failed: 'warn', cancelled: 'warn' }[value] || 'soft')
const percent = value => (value === null || value === undefined ? '—' : `${(value * 100).toFixed(1)}%`)
const ratio = value => (value === null || value === undefined ? '—' : `${(value * 100).toFixed(1)}%`)
const delta = value => (value === null || value === undefined ? '—' : `${value >= 0 ? '+' : ''}${(value * 100).toFixed(2)}pp`)
const reasonLabel = reason => ({
  brand_range_not_configured: '品牌量程未配置',
  model_range_not_configured: '型号量程未配置',
  brand_model_conflict: '品牌与型号冲突'
}[reason] || reason || '—')
const datasetLabel = dataset => `${dataset.name || '未命名'}（${dataset.case_count} 案例 · ${(dataset.created_at || '').slice(0, 10)}）`

function fail(exc) {
  error.value = exc && exc.message ? exc.message : String(exc)
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    tasks.value = (await listAuditTasks()).tasks
    datasets.value = (await listDatasets()).datasets
    if (!selectedDatasetId.value && datasets.value.length) {
      selectedDatasetId.value = datasets.value[0].dataset_id
    }
    if (selectedDatasetId.value) await loadDataset()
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
  diagnostics.value = null
  runs.value = []
  runResult.value = null
  clearSharedReport()
  if (!selectedDatasetId.value) return
  loading.value = true
  error.value = ''
  try {
    progress.value = (await getProgress(selectedDatasetId.value)).progress
    await loadWorklist(0)
    if (activeTab.value === 'diagnostics') await loadDiagnostics()
    if (activeTab.value === 'scoring') await loadRuns()
    if (activeTab.value === 'comparisons') await loadComparisons()
  } catch (exc) {
    fail(exc)
  } finally {
    loading.value = false
  }
}

async function loadDiagnostics() {
  if (!selectedDatasetId.value) return
  try {
    diagnostics.value = await getDiagnostics(selectedDatasetId.value)
  } catch (exc) {
    fail(exc)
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

onBeforeUnmount(() => {
  disposed = true
  if (scoringPollTimer) {
    clearTimeout(scoringPollTimer)
    scoringPollTimer = null
  }
  clearSharedReport()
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

async function loadCase() {
  caseEvidence.value = null
  caseError.value = ''
  prelabel.value = null
  imageUrls.value = {}
  if (!selectedDatasetId.value || !activeCaseId.value) return
  caseLoading.value = true
  try {
    const evidence = isVisualItem.value
      ? await getVisualCase(selectedDatasetId.value, activeCaseId.value)
      : await getCase(selectedDatasetId.value, activeCaseId.value)
    caseEvidence.value = evidence
    if (isVisualItem.value) await loadPhotos(evidence)
    verdict.value = { label: 'issue', note: '' }
    // 已有人工判定的案例直接揭晓预标：重看同一条时不必再判一遍才能看到对比。
    if (evidenceRevealed.value) await loadPrelabel()
  } catch (exc) {
    caseError.value = exc.message || String(exc)
  } finally {
    caseLoading.value = false
  }
}

// 照片只按封存的内容哈希取：页面上不出现附件原始地址。
async function loadPhotos(evidence) {
  const urls = {}
  for (const photo of evidence.images || []) {
    try {
      urls[photo.sha256] = (await getSealedImage(photo.sha256)).data_url
    } catch {
      urls[photo.sha256] = ''
    }
  }
  imageUrls.value = urls
  caseEvidence.value = { ...evidence, image_urls: urls }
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
  if (!selectedDatasetId.value || !activeItemData.value) return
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
    // 刷新清单与进度、保持当前位置，并重读本条证据（含预标揭晓）。
    skipDatasetWatch = true
    selectedDatasetId.value = result.dataset_id
    datasets.value = (await listDatasets()).datasets
    submitMessage.value = `已记录 ${result.case_ids.length} 条判定`
    const currentKey = activeItemKey.value
    await loadWorklist(worklistPaging.value.offset)
    const updated = worklist.value.find(row => itemKey(row) === currentKey)
    if (updated) {
      activeItemKey.value = currentKey
      activeIndex.value = Math.min(activeIndex.value, updated.case_ids.length - 1)
      groupMode.value = false
      await loadCase()
    } else {
      resetDetail()
    }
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

function gateOf(rule) {
  return (visualResult.value?.gates?.by_rule || {})[rule] || {}
}

// 没过门槛的规则数：页面上"要不要继续迭代"的第一个数字。
const visualNotPassedCount = computed(() =>
  Object.keys(visualResult.value?.gates?.not_passed || {}).length)

const GATE_LABELS = {
  human_checks: '人工抽检不足',
  prelabel_agreement: '预标一致率未达',
  precision: '查准率未达',
  uncertain_rate: '不确定率过高',
  call_success_rate: '调用成功率不足'
}

function gateReasons(rule) {
  const reasons = gateOf(rule).not_passed || (visualResult.value?.gates?.not_passed || {})[rule] || []
  if (!reasons.length) return '未达标'
  return reasons.map(name => GATE_LABELS[name] || name).join('、')
}

// 作业提交后由 worker 执行：这里只提交并提示，进度看「评分结果」页的作业列表。
async function runVisualJob(label, submit) {
  if (!selectedDatasetId.value) return
  visualSubmitting.value = true
  visualMessage.value = ''
  error.value = ''
  try {
    const job = await submit(selectedDatasetId.value)
    visualMessage.value = `${label}已提交（作业 ${String(job.job_id || '').slice(0, 8)}），进度见下方作业列表。`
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

async function loadVisualResult(runId) {
  try {
    visualResult.value = await getVisualResult(runId)
  } catch (exc) {
    fail(exc)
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

// 判定提交会切换到新数据集版本：置位跳过一次 watcher 的全量重载，由 submit 自己做定向刷新。
let skipDatasetWatch = false
watch(selectedDatasetId, () => {
  if (skipDatasetWatch) {
    skipDatasetWatch = false
    return
  }
  if (selectedDatasetId.value) loadDataset()
})
onMounted(refresh)
</script>

<style scoped>
.management-panel { height: 100%; overflow-y: auto; background: var(--bg-container, #fff); }
.management-panel.embedded-mode { height: auto; overflow: visible; }
.embedded-toolbar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; padding: 10px 18px; border-bottom: 1px solid var(--border-2, #e8e8e8); }
.embedded-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; min-width: 0; }
.boundary-note { margin: 8px 18px 0; }
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 18px; border-bottom: 1px solid var(--border-2, #e8e8e8); position: sticky; top: 0; background: inherit; z-index: 2; }
.header-title { display: flex; align-items: center; gap: 8px; }
.header-title h2 { margin: 0; font-size: 15px; }
.header-tools { display: flex; align-items: center; gap: 8px; }
.count-chip { padding: 1px 8px; border-radius: 10px; background: var(--bg-muted, #f2f3f5); font-size: 11px; color: var(--text-2, #666); }
.count-chip-warn { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.select, input[type='text'], textarea { border: 1px solid var(--border-2, #e8e8e8); border-radius: 4px; background: var(--bg-container, #fff); color: inherit; font: inherit; font-size: 12px; padding: 5px 8px; }
.icon-btn { border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); border-radius: 4px; width: 28px; height: 28px; cursor: pointer; color: inherit; }
.refresh-icon { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.8; }
.spinning { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.alert { margin: 10px 18px; padding: 8px 10px; border-radius: 4px; background: var(--color-danger-bg, #fff0ef); color: #a52e29; font-size: 12px; }
.empty-state { padding: 28px 18px; font-size: 13px; }
.freeze-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; margin-top: 12px; }
.freeze-form label { display: grid; gap: 4px; font-size: 12px; color: var(--text-2, #666); }
.tabs { display: flex; gap: 4px; padding: 10px 18px 0; border-bottom: 1px solid var(--border-2, #e8e8e8); }
.tabs button { border: none; background: none; padding: 7px 12px; font: inherit; font-size: 12px; color: var(--text-2, #666); cursor: pointer; border-bottom: 2px solid transparent; }
.tabs button.active { color: var(--color-primary, #1890ff); border-bottom-color: var(--color-primary, #1890ff); font-weight: 600; }
.tab-count { margin-left: 5px; padding: 0 5px; border-radius: 8px; background: var(--bg-muted, #f2f3f5); font-size: 10px; }
.tab-body { padding: 14px 18px 28px; }
.labeling-layout { display: grid; grid-template-columns: minmax(280px, 340px) 1fr; gap: 16px; align-items: start; }
.worklist { border: 1px solid var(--border-2, #e8e8e8); border-radius: 6px; overflow: hidden; }
.worklist-toolbar { padding: 8px; border-bottom: 1px solid var(--border-2, #e8e8e8); display: grid; gap: 6px; }
.worklist-toolbar .select { width: 100%; }
.archived-toggle { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--text-2, #666); cursor: pointer; }
.worklist-list li.done { background: var(--bg-muted, #fafafa); }
.worklist-list li.done .item-title { color: var(--text-3, #999); }
.worklist-list { list-style: none; margin: 0; padding: 0; max-height: 60vh; overflow-y: auto; }
.worklist-list li + li { border-top: 1px solid var(--border-1, #f0f0f0); }
.worklist-list li.active { background: var(--bg-hover, #f5f8ff); }
.worklist-item { display: grid; gap: 3px; width: 100%; text-align: left; border: none; background: none; padding: 9px 10px; font: inherit; cursor: pointer; }
.item-head { display: flex; justify-content: space-between; align-items: center; }
.item-progress { font-size: 11px; color: var(--text-3, #999); }
.item-title { font-size: 12px; line-height: 1.45; }
.item-reason { font-size: 11px; color: var(--text-3, #999); }
.pager { display: flex; justify-content: space-between; align-items: center; gap: 6px; padding: 8px; border-top: 1px solid var(--border-2, #e8e8e8); font-size: 11px; color: var(--text-2, #666); }
.pager button { border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); border-radius: 3px; padding: 3px 8px; font: inherit; font-size: 11px; cursor: pointer; }
.detail { min-width: 0; }
.detail-head h3 { margin: 0 0 4px; font-size: 13px; }
.detail-head p { margin: 0 0 6px; font-size: 12px; }
.detail-actions { display: flex; align-items: center; gap: 10px; font-size: 12px; margin-bottom: 10px; }
.group-hint { margin-bottom: 10px; padding: 7px 9px; border-radius: 4px; background: var(--color-warning-bg, #fff7e5); font-size: 12px; color: #8c5c08; }
.verdict-form { margin-top: 14px; display: grid; gap: 10px; padding-top: 12px; border-top: 1px solid var(--border-2, #e8e8e8); }
.verdict-form fieldset { border: none; margin: 0; padding: 0; display: flex; gap: 14px; align-items: center; }
.verdict-form legend { float: left; margin-right: 10px; font-size: 12px; color: var(--text-2, #666); }
.radio { display: inline-flex; gap: 5px; align-items: center; font-size: 12px; }
.field { display: grid; gap: 4px; font-size: 12px; color: var(--text-2, #666); }
.field textarea { resize: vertical; }
.form-actions { display: flex; align-items: center; gap: 10px; }
.primary { border: 1px solid var(--color-primary, #1890ff); background: var(--color-primary, #1890ff); color: #fff; border-radius: 4px; padding: 6px 14px; font: inherit; font-size: 12px; cursor: pointer; }
.primary:disabled { opacity: 0.55; cursor: not-allowed; }
.link { border: none; background: none; padding: 0; color: var(--color-primary, #1890ff); font: inherit; font-size: 12px; cursor: pointer; }
.link:disabled { color: var(--text-3, #999); cursor: not-allowed; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; margin-bottom: 14px; }
.stat { display: grid; gap: 2px; padding: 9px 10px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 5px; }
.stat-value { font-size: 18px; font-weight: 600; }
.stat-label { font-size: 11px; color: var(--text-3, #999); }
.stat.warn .stat-value { color: #8c5c08; }
.stat.ok .stat-value { color: var(--color-success, #16845b); }
.section-title { margin: 18px 0 8px; font-size: 13px; }
.table { width: 100%; border-collapse: collapse; font-size: 12px; }
.table th, .table td { padding: 6px 8px; border-bottom: 1px solid var(--border-1, #f0f0f0); text-align: left; vertical-align: top; }
.table th { background: var(--table-header-bg, #fafafa); color: var(--text-2, #666); font-weight: 600; font-size: 11px; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; }
.table tr.zero td { background: var(--color-warning-bg, #fff7e5); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.muted { color: var(--text-3, #999); font-size: 11px; }
.tag { display: inline-block; padding: 0 6px; margin-left: 4px; border-radius: 3px; font-size: 10px; background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); }
.tag.kind-range_kept { background: var(--color-danger-bg, #fff0ef); color: #a52e29; }
.tag.kind-range_cleared { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.tag.kind-negative_control { background: var(--color-success-bg, #eaf8f1); color: #106a49; }
.tag.ok { background: var(--color-success-bg, #eaf8f1); color: #106a49; }
.tag.warn { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.empty-hint { padding: 18px 4px; font-size: 12px; color: var(--text-3, #999); }
.score-actions { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; }
@media (max-width: 900px) { .labeling-layout { grid-template-columns: 1fr; } }
</style>
