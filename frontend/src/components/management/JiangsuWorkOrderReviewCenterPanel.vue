<template>
  <section class="wor-panel" aria-label="故障工单审核工作台">
    <header v-if="!hosted" class="wor-header">
      <div class="wor-title">
        <h3>故障工单审核</h3>
        <p>按故障日期查看工单、AI 研判与证据</p>
      </div>
      <div class="wor-header-actions">
        <button v-if="showListActions" type="button" class="btn btn--secondary" :disabled="listLoading || detailLoading" @click="refreshView">
          <span v-if="listLoading || detailLoading" class="spinner spinner--sm" aria-hidden="true"></span>
          {{ listLoading ? '刷新中…' : '刷新' }}
        </button>
        <button v-if="showListActions && selectedCode" type="button" class="btn btn--secondary" @click="backToList">返回列表</button>
        <button type="button" class="btn btn--text close-btn" aria-label="关闭" @click="$emit('close')">
          <svg class="icon" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M6 6l12 12" />
            <path d="M18 6L6 18" />
          </svg>
        </button>
      </div>
    </header>

    <div v-if="actionError" class="wor-banners">
      <p class="action-error" role="alert">{{ actionError }}</p>
    </div>

    <!-- 列表视图 -->
    <section v-if="!selectedCode" class="wor-list-view">
      <div class="wor-toolbar">
        <input
          v-model="keyword"
          class="wor-search"
          type="search"
          placeholder="搜索工单号 / 站点 / 标题 / 污染物"
          aria-label="搜索工单"
          @keyup.enter="applyFilters"
        />
        <input v-model="startDate" class="wor-date" type="date" aria-label="故障开始日期" @change="applyFilters" />
        <span class="wor-date-sep" aria-hidden="true">~</span>
        <input v-model="endDate" class="wor-date" type="date" aria-label="故障结束日期" @change="applyFilters" />
        <select v-model="statusFilter" class="wor-status-select" aria-label="按状态筛选" @change="applyFilters">
          <option value="">全部状态</option>
          <option v-for="item in statuses" :key="item" :value="item">{{ item }}</option>
        </select>
        <button type="button" class="btn btn--secondary" :disabled="listLoading" @click="applyFilters">查询</button>
        <button type="button" class="btn btn--text" @click="resetFilters">重置</button>
      </div>

      <div v-if="listLoading && !orders.length" class="wor-state">
        <span class="spinner" aria-hidden="true"></span>
        <span>正在加载审核工单…</span>
      </div>

      <div v-else-if="!orders.length" class="empty-state">
        <svg class="empty-icon" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M9 4.5h6v3H9v-3Z" />
          <path d="M9 6H6.5A1.5 1.5 0 0 0 5 7.5v12A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5v-12A1.5 1.5 0 0 0 17.5 6H15" />
        </svg>
        <p class="empty-title">暂无审核工单</p>
        <p class="empty-hint">在对话中对工单执行取证审核后，证据会自动归档到这里。</p>
      </div>

      <template v-else>
        <div class="table-scroll">
          <table class="evidence-table wor-order-table">
            <thead>
              <tr>
                <th>工单号</th>
                <th>标题</th>
                <th>站点</th>
                <th>污染物</th>
                <th>故障时段</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="order in orders"
                :key="order.working_order_code"
                class="wor-order-row"
                @click="openDetail(order.working_order_code)"
              >
                <td class="order-code">{{ order.working_order_code }}</td>
                <td class="order-title-cell" :title="order.title">{{ order.title || '未命名工单' }}</td>
                <td>{{ order.site_name || order.site_id || '未设置站点' }}</td>
                <td>{{ order.pollutant || '—' }}</td>
                <td>{{ order.window_start ? `${shortTime(order.window_start)} ~ ${shortTime(order.window_end)}` : '—' }}</td>
                <td><span class="status-badge" :class="statusClass(workOrderReviewStatus(order))">{{ workOrderReviewStatus(order) }}</span></td>
                <td>
                  <button type="button" class="link-btn" @click.stop="openDetail(order.working_order_code)">详情</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <nav v-if="total > 0" class="wor-pagination" aria-label="工单分页">
          <button type="button" :disabled="listLoading || page <= 1" @click="changePage(page - 1)">上一页</button>
          <span>第 {{ page }} / {{ totalPages }} 页，共 {{ total }} 条</span>
          <button type="button" :disabled="listLoading || page >= totalPages" @click="changePage(page + 1)">下一页</button>
        </nav>
      </template>
    </section>

    <!-- 详情视图 -->
    <section v-else class="wor-detail-view" :class="{ 'is-workbench': hosted, 'is-pane-dragging': orderPaneDragging }">
      <div v-if="detailLoading" class="wor-state">
        <span class="spinner" aria-hidden="true"></span>
        <span>正在加载审核包…</span>
      </div>

      <div v-else-if="!detail" class="empty-state">
        <p class="empty-title">暂时无法查看工单审核详情</p>
        <button v-if="hosted" type="button" class="link-btn" @click="refreshView">重试</button>
        <p v-else class="empty-hint">请返回列表后重新选择工单。</p>
      </div>

      <template v-else>
        <!-- 工作台两栏：左侧原始工单（与运维平台详单同源），右侧事件脉络等工作区。
             工单标题在左栏顶部（只出现一次）；队列浮层触发器落在标题左端，不与功能按钮重叠。
             非 hosted（调度中心/对话工作区）时两层容器 display:contents，独立详情布局不变。
             内部不重排缩进：包裹层只承担布局，内容保持原样 -->
        <div :class="['wor-panes', { 'is-hosted': hosted }]">
        <aside v-if="hosted" class="wor-order-pane" aria-label="原始工单" :data-order-code="entry.working_order_code" :style="orderPaneStyle">
          <div class="wor-order-scroll">
            <!-- 工单标题只在左栏顶部出现一次（详单里的"标题"字段已过滤）；
                 左缩进留给骨架的队列浮层触发器，二者同行不重叠 -->
            <h4 class="wor-order-title" :title="entry.title">{{ workOrderData.order?.orderTitle || workOrderData.wo?.orderTitle || entry.title }}</h4>
            <!-- 版式复制运维平台故障工单详情页（FaultOrder.vue）：步骤条 → 工单类型 → 工单信息 →
                 故障设备 → 步骤处理（故障处理/运维单位复核）→ 日志表 → 附件；
                 平台详情未展示的其余登记字段收进"其他信息"，不丢审核可用信息 -->
            <ol v-if="woSteps.length" class="wor-wo-step" aria-label="工单步骤">
              <li v-for="(step, index) in woSteps" :key="index" class="wor-wo-step-item" :class="{ 'is-done': step.statusKey !== 'pending' }">
                <div class="wor-wo-step-inner">
                  <span class="wor-wo-step-icon" :class="`is-icon${step.icon}`" aria-hidden="true"></span>
                  <span class="wor-wo-step-title">{{ step.name }}</span>
                  <span v-if="step.user" class="wor-wo-step-sub">{{ step.user }}</span>
                  <span v-if="step.time" class="wor-wo-step-sub is-date">{{ shortStepDate(step.time) }}</span>
                  <span v-else-if="step.statusText === '进行中'" class="wor-wo-step-sub is-doing">{{ step.statusText }}</span>
                </div>
              </li>
            </ol>
            <p v-if="woInfoType" class="wor-wo-maintitle">{{ woInfoType }}</p>
            <template v-if="woInfoFacts.length">
              <h5 class="wor-wo-heading">工单信息</h5>
              <dl class="wor-order-facts is-rows">
                <div v-for="field in woInfoFacts" :key="field.key" class="wor-order-fact">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </div>
              </dl>
            </template>
            <template v-for="section in deviceSections" :key="section.key">
              <h5 class="wor-wo-heading">{{ section.label }}</h5>
              <dl class="wor-order-facts is-rows">
                <div v-for="field in section.entries" :key="field.key" class="wor-order-fact">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </div>
                <div v-if="section.key === 'faultDevice' && woSymptomFact" class="wor-order-fact">
                  <dt>{{ woSymptomFact.label }}</dt>
                  <dd>{{ woSymptomFact.value }}</dd>
                </div>
              </dl>
            </template>
            <!-- 步骤处理：平台 FaultStepList 的只读版——故障处理看 是否作废/远程处理/处理方式/处理说明，
                 运维单位审核/审批看 是否通过/审核说明，处理人/时间在提交后展示，附件按步骤挂 -->
            <template v-for="section in woStepSections" :key="section.key">
              <h5 class="wor-wo-heading">{{ section.title }}</h5>
              <dl v-if="section.rows.length" class="wor-order-facts is-rows">
                <div v-for="field in section.rows" :key="field.key" class="wor-order-fact">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </div>
              </dl>
              <JiangsuWorkOrderAttachments v-if="section.attachments.length" :attachments="section.attachments" @preview="previewUrl = $event" />
            </template>
            <!-- 日志表：平台 OrderLogs 的 8 列只读表格；窄栏放不下时横向滑动 -->
            <template v-if="woLogs.length">
              <h5 class="wor-wo-heading">日志表</h5>
              <div class="wor-wo-table-wrap">
                <table class="wor-wo-table">
                  <thead>
                    <tr>
                      <th>序号</th>
                      <th>步骤</th>
                      <th>处理人</th>
                      <th>开始时间</th>
                      <th>结束时间</th>
                      <th>说明</th>
                      <th>处理状态</th>
                      <th>超时信息</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="log in woLogs" :key="log.index">
                      <td>{{ log.index }}</td>
                      <td>{{ log.step }}</td>
                      <td>{{ log.user }}</td>
                      <td>{{ log.start ? factValue(log.start) : '' }}</td>
                      <td>{{ log.end ? factValue(log.end) : '' }}</td>
                      <td class="is-text">{{ log.remark }}</td>
                      <td>{{ log.status }}</td>
                      <td>{{ log.over }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
            <section v-if="orphanAttachments.length" class="wor-order-section">
              <h5 class="wor-wo-heading">附件（{{ orphanAttachments.length }}）</h5>
              <JiangsuWorkOrderAttachments :attachments="orphanAttachments" @preview="previewUrl = $event" />
            </section>
            <template v-if="extraOrderFacts.length">
              <h5 class="wor-wo-heading">其他信息</h5>
              <dl class="wor-order-facts">
                <template v-for="field in extraOrderFacts" :key="field.key">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </template>
              </dl>
            </template>
            <p v-if="sourceCache.work_order?.status === 'failed' || sourceCache.work_order?.meta?.status === 'failed'" class="source-empty">原始工单获取失败，请重试。</p>
          </div>
        </aside>
        <!-- 左栏与右侧工作区之间的分割线：拖拽调宽、双击恢复默认 500（与骨架队列/侧栏的调整柄同款）；
             独立详情（非 hosted）没有两栏，不渲染 -->
        <WidthResizer v-if="hosted" :is-dragging="orderPaneDragging" @start-drag="startOrderPaneDrag" @reset="resetOrderPaneWidth" />
        <div class="wor-main-pane">
        <!-- 独立详情（调度中心/对话工作区）保留原标题行；工作台的标题在通栏 -->
        <header v-if="!hosted" class="detail-header">
          <div class="detail-heading">
            <strong class="order-code">{{ entry.working_order_code }}</strong>
            <h3>{{ entry.title || '故障工单审核' }}</h3>
            <p>{{ entry.site_name || entry.site_id || '未设置站点' }} · {{ entry.pollutant || '未设置污染物' }} · {{ shortTime(entry.window_start) }} ~ {{ shortTime(entry.window_end) }}</p>
          </div>
          <span class="status-badge" :class="statusClass(workOrderReviewStatus(entry))">{{ workOrderReviewStatus(entry) }}</span>
        </header>

        <!-- 工作台不显示 AI 研判结论摘要条：结论统一在时间线的节点解读里展示（2026-12-09 用户定） -->
        <div v-if="!hosted" id="wor-section-judgment" class="tl-summary">
          <JiangsuReviewDecisionSummary
            variant="strip"
            kind="work-order"
            :decision="judgment?.decision"
            :comment="judgment?.comment"
            :impacts="judgment?.data_impact || []"
            :basis-count="judgment?.review_basis?.length || 0"
          />
        </div>

        <p v-if="!hosted" class="action-hint">
          本页仅查看证据与研判结果。
          <button v-if="canOpenWorkbench" type="button" class="link-btn" @click="faultWorkbench.open(selectedCode)">前往故障工单审核工作台</button>
        </p>

        <div class="tl-tabbar">
          <nav class="tl-tabs" role="tablist" aria-label="审核内容">
            <button
              v-for="tab in tabs"
              :key="tab.key"
              type="button"
              role="tab"
              class="tl-tab"
              :class="{ 'is-active': activeTab === tab.key }"
              :aria-selected="activeTab === tab.key"
              @click="activeTab = tab.key"
            >
              {{ tab.label }}
              <em v-if="tab.badge" :class="{ 'is-alert': tab.alert }">{{ tab.badge }}</em>
            </button>
          </nav>
          <!-- 时间线带里颜色与形状的含义：只在"事件脉络"页签下出现，不占时间线带自己的高度 -->
          <span v-if="!hosted && activeTab === 'evidence'" class="tl-legend" aria-hidden="true">
            <i class="tl-legend-dot tone-pass"></i>合格
            <i class="tl-legend-dot tone-fail"></i>不合格
            <i class="tl-legend-dot tone-process"></i>工单节点
            <i class="tl-legend-bar tone-exclude"></i>剔除
            <i class="tl-legend-bar tone-uncertain"></i>待补证
            <i class="tl-legend-bar tone-keep"></i>保留
          </span>
          <div v-if="hosted" class="wor-tab-meta">
            <span class="fault-review-suggestion" :class="`is-${judgment?.decision || 'pending'}`">AI · {{ reviewSuggestion }}</span>
            <span class="status-badge" :class="statusClass(workOrderReviewStatus(entry))" role="status">{{ workOrderReviewStatus(entry) }}</span>
            <JiangsuWorkOrderReviewFeedback
              v-if="feedbackEnabled"
              :entry="entry"
              :judgment-reason="judgmentReason"
              :judgment-version="judgment?.version"
              :target="feedbackTarget"
              :busy="feedbackBusy || awaitingFreshDetail"
              @submit="submitFeedback"
            />
          </div>
        </div>
        <p v-if="hosted && feedbackError" class="action-error" role="alert">{{ feedbackError }}</p>
        <p v-if="hosted && refreshError" class="action-error" role="alert">
          {{ refreshError }} <button type="button" class="link-btn" @click="refreshCurrentDetail">重试</button>
        </p>
        <p v-if="hosted && entry.rerun_error" class="action-error" role="alert">{{ entry.rerun_error }}</p>

        <JiangsuFaultReviewTimeline
          v-if="hosted && activeTab === 'evidence'"
          :entry="entry"
          :index="index"
          :work-order="workOrderData"
          :station-hour="stationHourData"
          :hour-status="sourceCache.station_hour?.status || sourceCache.station_hour?.meta?.status || index.sources?.station_hour?.status"
          :minute-data="fiveMinuteData"
          :qc-tasks="qcTasks"
          :alarms="sourceCache.alarms?.data?.alarm_logs"
          :band-data="sourceCache.band?.data"
          :weather="sourceCache.weather?.data"
          :human-decision="humanDecision"
          :narrative="faultNarrative.byNode"
          :chain-nodes="faultNarrative.nodes"
          @open-qc="openTimelineQc"
        />
        <!-- 运维填报弹窗已下线：申报/处置记录/附件固定在左栏原始工单里展示 -->

        <!-- 调度中心与对话工作区继续使用独立详情布局。 -->
        <div v-if="!hosted" v-show="activeTab === 'evidence'" ref="evidenceRef" class="tl-evidence">
          <div class="tl-time">
            <JiangsuTimelineBand
              class="tl-band"
              :nodes="timelineNodes"
              :range="timelineScale"
              :selected-id="selectedNodeId"
              :hover-at="hoverTime"
              :mark-at="sliceTime"
              :card-width="160"
              :inset="TIMELINE_INSET"
              @select="selectNode"
            />
            <JiangsuTimelineHourChart
              :title="`${focusChart?.pollutant || entry.pollutant || ''} 小时时序`"
              :series="focusChart?.series || []"
              :unit="focusChart?.unit || ''"
              :range="timelineScale"
              :inset="TIMELINE_INSET"
              :intervals="timelineIntervals"
              :nodes="timelineNodes"
              :focus="selectedNode"
              :mark-at="sliceTime"
              :tools-width="pollutantCharts.length > 1 ? pollutantSwitchWidth : 0"
              @pick="sliceTime = $event"
              @hover="hoverTime = $event"
            >
              <template v-if="pollutantCharts.length > 1" #tools>
                <div class="pollutant-switch" role="group" aria-label="小时曲线污染物切换">
                  <button
                    v-for="chart in pollutantCharts"
                    :key="chart.pollutant"
                    type="button"
                    :class="{ active: focusChart?.pollutant === chart.pollutant }"
                    :aria-pressed="focusChart?.pollutant === chart.pollutant"
                    @click="activeChart = chart.pollutant"
                  >
                    <i class="switch-swatch" :style="{ background: chart.series[0]?.color }"></i>{{ chart.pollutant }}
                  </button>
                </div>
              </template>
            </JiangsuTimelineHourChart>

            <!-- 时刻切片：选中节点（或点曲线）所在小时，各路数据各一行值。
                 证据区较矮时只留主数据一行，气象、动环这类背景数据收进右侧的"展开" -->
            <dl
              v-if="timeSlice.length"
              class="tl-slice"
              :class="{ 'is-collapsed': sliceCollapsed, 'is-popover': compactEvidence && sliceExpanded }"
              aria-label="时刻切片"
            >
              <div class="tl-slice-at">
                <dt>时刻</dt>
                <dd>{{ sliceLabel }}</dd>
              </div>
              <div
                v-for="item in timeSlice"
                :key="item.key"
                :class="['is-' + item.key, { 'is-missing': item.missing, 'is-secondary': item.secondary }]"
              >
                <dt>{{ item.label }}</dt>
                <dd>{{ item.value }}</dd>
              </div>
              <span class="tl-slice-actions">
                <button
                  v-if="compactEvidence && timeSlice.some(item => item.secondary)"
                  type="button"
                  class="tl-slice-reset"
                  :aria-expanded="sliceExpanded"
                  @click="sliceExpanded = !sliceExpanded"
                >{{ sliceExpanded ? '收起 ▴' : '气象·动环 ▾' }}</button>
                <button v-if="sliceTime !== null" type="button" class="tl-slice-reset" @click="sliceTime = null">回到节点时刻</button>
              </span>
            </dl>
            <p v-else-if="sliceHour !== null" class="tl-slice is-empty">
              {{ sliceLabel }}：这一小时没有数据
              <button v-if="sliceTime !== null" type="button" class="tl-slice-reset" @click="sliceTime = null">回到节点时刻</button>
            </p>
          </div>

          <aside class="tl-node" aria-label="节点证据">
            <!-- 未选中节点：这张单的概况 -->
            <template v-if="!selectedNode">
              <header class="tl-node-head">
                <strong>概况</strong>
                <span class="muted">点选时间线上的节点，这里切换对应证据</span>
              </header>
              <dl class="tl-kv">
                <dt>取证窗口</dt>
                <dd>{{ rangeText }}</dd>
                <template v-if="windowFacts.peak">
                  <dt>小时值</dt>
                  <dd>{{ factsText(windowFacts) }}</dd>
                </template>
              </dl>
              <section class="tl-node-block">
                <h5>证据来源</h5>
                <ul class="tl-source-list">
                  <li v-for="source in evidenceSections" :key="source.key">
                    <i class="tl-source-dot" :class="`st-${sourceState(source.status)}`"></i>
                    <span>{{ source.label }}</span>
                    <em>{{ sourceStatusLabel(source.status) }}<template v-if="source.recordCount != null"> · {{ source.recordCount }} 条</template></em>
                  </li>
                </ul>
              </section>
            </template>

            <template v-else>
              <header class="tl-node-head" :class="`tone-${selectedNode.tone}`">
                <div class="tl-node-meta">
                  <span class="tl-node-kind">{{ kindLabel(selectedNode) }} · {{ originLabel(selectedNode) }}</span>
                  <time>{{ nodeTimeText }}</time>
                </div>
                <strong>{{ selectedNode.title }}</strong>
              </header>

              <!-- 数据处置：核定区间、依据、边界与合理性 -->
              <template v-if="selectedNode.kind === 'disposition' && selectedNode.impact">
                <dl class="tl-kv">
                  <dt>判定依据</dt>
                  <dd class="tl-pre">{{ selectedNode.impact.basis }}</dd>
                  <template v-if="selectedNode.impact.boundary_sources?.length">
                    <dt>边界来源</dt>
                    <dd>
                      <ol class="tl-list">
                        <li v-for="(item, n) in selectedNode.impact.boundary_sources" :key="n">{{ item }}</li>
                      </ol>
                    </dd>
                  </template>
                  <template v-if="selectedNode.impact.reasonableness_status">
                    <dt>区间合理性</dt>
                    <dd>
                      <span class="chip" :class="reasonablenessClass(selectedNode.impact.reasonableness_status)">{{ reasonablenessLabel(selectedNode.impact.reasonableness_status) }}</span>
                      {{ selectedNode.impact.reasonableness_basis }}
                    </dd>
                  </template>
                </dl>
                <section v-if="nodeFacts.count" class="tl-node-block">
                  <h5>区间内小时值</h5>
                  <p>{{ factsText(nodeFacts) }}</p>
                </section>
              </template>

              <!-- 工单节点：谁在什么时候做了什么 -->
              <template v-else-if="selectedNode.kind === 'process'">
                <dl class="tl-kv">
                  <dt>处理人</dt>
                  <dd>{{ selectedNode.who || '平台记录' }}</dd>
                  <template v-if="nodeDuration">
                    <dt>用时</dt>
                    <dd>{{ nodeDuration }}</dd>
                  </template>
                </dl>
                <section v-if="selectedNode.remark" class="tl-node-block">
                  <h5>处置说明</h5>
                  <p class="tl-pre">{{ selectedNode.remark }}</p>
                </section>
                <section v-if="woSteps.length" class="tl-node-block">
                  <h5>流程节点</h5>
                  <ol class="step-list">
                    <li v-for="(step, index) in woSteps" :key="index" :class="{ 'is-current': step.name === selectedNode.title }">
                      <span class="step-dot" :class="`st-${step.statusKey}`"></span>
                      <strong>{{ step.name }}</strong>
                      <em>{{ step.statusText }}</em>
                      <small v-if="step.time">{{ shortTime(step.time) }}</small>
                    </li>
                  </ol>
                </section>
                <section v-if="woAttachments.length" class="tl-node-block">
                  <h5>附件（{{ woAttachments.length }}）</h5>
                  <JiangsuWorkOrderAttachments :attachments="woAttachments" @preview="previewUrl = $event" />
                </section>
              </template>

              <!-- 质控任务：结果与关键指标。步骤、曲线、日志体量大（单任务十余步、日志两三百行），
                   完整的质控详情在「其他证据」里按 720px 版面展开，这里只留入口。 -->
              <template v-else-if="selectedNode.kind === 'qc'">
                <dl class="tl-kv">
                  <dt>结果</dt>
                  <dd>
                    <span class="chip" :class="selectedNode.tone === 'pass' ? 'ok' : (selectedNode.tone === 'fail' ? 'bad' : 'neutral')">{{ selectedNode.resultText }}</span>
                    <span v-if="qcStepSummary" class="tl-inline-muted">{{ qcStepSummary }}</span>
                  </dd>
                  <dt>污染物</dt>
                  <dd>{{ selectedNode.pollutant || entry.pollutant || '—' }}</dd>
                  <template v-for="item in qcValues" :key="item.name">
                    <dt>{{ item.name }}</dt>
                    <dd>{{ item.value }}</dd>
                  </template>
                </dl>
                <section class="tl-node-block">
                  <button type="button" class="link-btn" @click="openQcDetail">查看完整质控详情（步骤、曲线、日志）</button>
                </section>
                <p v-if="!selectedNode.task?.detail" class="tl-node-empty">该任务没有取到步骤与曲线。</p>
              </template>

              <!-- 节点前后的 5 分钟原始曲线：只用于定位异常、核验处置与恢复 -->
              <section v-if="nodeMinute" class="tl-node-block">
                <h5>5 分钟原始曲线（{{ minuteWindowText }}）</h5>
                <ReviewTimeSeriesChart
                  v-if="nodeMinute.series.some(item => item.points.length)"
                  :series="nodeMinute.series"
                  :initial-window="[nodeMinute.focus.start, nodeMinute.focus.end]"
                  :unit="fiveMinuteUnit"
                  :source-label="fiveMinuteCoverage.data_type_label || '原始监测'"
                  granularity="5min"
                  :height="180"
                />
                <p v-else class="source-empty">
                  该时段没有 5 分钟数据{{ isPm25Order && !fiveMinuteActiveGroup ? '（PM2.5 不提供 5 分钟数据，可在「其他证据」里切换本站其他污染物）' : '' }}。
                </p>
              </section>
            </template>
          </aside>
        </div>

        <!-- 核验项：不通过、待补证在前并展开，通过的默认折叠。
             其余三个页签都用 v-if：只在切到时才挂载（「其他证据」里有好几张曲线图），进出工单时不白渲染 -->
        <section v-if="activeTab === 'checks'" class="tl-page" aria-label="核验项">
          <p v-if="!judgment" class="source-empty">尚未提交 AI 研判。在对话中要求审核该工单并提交结论后，这里会展示核验项。</p>
          <template v-else>
            <p class="tl-page-lead">审核依据：{{ reviewBasisText }} · 研判于 {{ formatTime(judgment.judged_at) }}</p>
            <details
              v-for="group in checkGroups"
              :key="group.key"
              class="tl-check-group"
              :class="`is-${group.key}`"
              :open="group.key !== 'pass'"
            >
              <summary>
                <h4>{{ group.label }}</h4>
                <span>{{ group.items.length }} 项</span>
              </summary>
              <article v-for="(check, index) in group.items" :key="`${group.key}-${index}`" class="tl-check">
                <!-- 一行读完"什么结论、哪一项、是不是核心项"，依据另起一段 -->
                <header>
                  <span class="chip" :class="checkChipClass(check.status)">{{ checkStatusLabel(check.status) }}</span>
                  <strong>{{ check.name }}</strong>
                  <span class="tl-check-scope">{{ checkScopeLabel(check.scope) }}</span>
                </header>
                <p>{{ check.basis }}</p>
                <p v-if="check.missing_evidence?.length" class="tl-check-missing">
                  <b>缺少证据</b>{{ check.missing_evidence.join('、') }}
                </p>
              </article>
            </details>
          </template>
        </section>

        <!-- AI 梳理：审核意见全文与分节整理的事实 -->
        <section v-if="activeTab === 'narrative'" class="tl-page" aria-label="AI 梳理">
          <p v-if="!judgment" class="source-empty">尚未提交 AI 研判。在对话中要求审核该工单并提交结论后，这里会展示审核意见与梳理结果。</p>
          <template v-else>
            <article class="section-card judgment">
              <header class="section-head">
                <h4>审核意见</h4>
                <span class="muted">{{ formatTime(judgment.judged_at) }}</span>
              </header>
              <MarkdownRenderer v-if="judgment.comment" :content="judgment.comment" :streaming="false" />
              <p v-else class="source-empty">本次研判没有填写审核意见。</p>
            </article>
            <!-- AI 分节整理的事实：核验结论所依据的背景，按节列出 -->
            <article v-for="(section, index) in narrativeSections" :key="index" class="section-card narrative">
              <header class="section-head">
                <h4><span class="narrative-index">{{ index + 1 }}</span>{{ section.title }}</h4>
              </header>
              <dl class="narrative-fields">
                <template v-for="(field, n) in section.fields" :key="n">
                  <dt>{{ field.label }}</dt>
                  <dd>{{ field.value }}</dd>
                </template>
              </dl>
            </article>
          </template>
        </section>

        <!-- 其他证据：各来源的完整数据；来源导航吸顶，点一下滚到对应来源 -->
        <section v-if="activeTab === 'sources'" ref="sourcesPageRef" class="tl-page tl-sources" aria-label="其他证据">
          <nav class="tl-source-nav" aria-label="证据来源">
            <button
              v-for="anchor in sourceAnchors"
              :key="anchor.key"
              type="button"
              :class="`st-${anchor.state}`"
              @click="scrollToSource(anchor.key)"
            ><i></i>{{ anchor.label }}</button>
          </nav>
            <!-- 证据数据 -->
            <article
              v-for="source in evidenceSections"
              :id="`wor-section-${source.key}`"
              :key="source.key"
              class="section-card"
              aria-label="证据数据"
            >
              <header class="section-head">
                <h4>{{ source.label }}</h4>
                <span class="source-meta" :class="`st-${source.status}`">
                  {{ sourceStatusLabel(source.status) }}<template v-if="source.recordCount != null"> · {{ source.recordCount }} 条</template>
                </span>
                <button
                  v-if="source.status === 'failed'"
                  type="button"
                  class="source-retry"
                  :disabled="retryingSourceKeys.includes(source.key)"
                  @click="retrySource(source.key)"
                >{{ retryingSourceKeys.includes(source.key) ? '重新获取中…' : '重新获取' }}</button>
              </header>
              <p v-if="source.summary" class="source-summary">{{ source.summary }}</p>

              <template v-if="source.key === 'work_order'">
                <div v-if="woFacts.length" class="fact-list">
                  <div v-for="fact in woFacts" :key="fact.label" class="fact-row" :class="{ wide: fact.value.length > 40 }">
                    <span>{{ fact.label }}</span>
                    <strong>{{ fact.value }}</strong>
                  </div>
                </div>
                <p v-else class="source-empty">未获取到工单信息（未提供工单号）。</p>

                <div v-for="device in deviceSections" :key="device.key" class="fact-block">
                  <h5>{{ device.label }}</h5>
                  <div class="fact-list">
                    <div v-for="fact in device.entries" :key="fact.label" class="fact-row" :class="{ wide: fact.value.length > 40 }">
                      <span>{{ fact.label }}</span>
                      <strong>{{ fact.value }}</strong>
                    </div>
                  </div>
                </div>

                <div v-if="woSteps.length" class="fact-block">
                  <h5>流程节点</h5>
                  <ol class="step-list">
                    <li v-for="(step, index) in woSteps" :key="index">
                      <span class="step-dot" :class="`st-${step.statusKey}`"></span>
                      <strong>{{ step.name }}</strong>
                      <em>{{ step.statusText }}</em>
                      <small v-if="step.time">{{ shortTime(step.time) }}</small>
                    </li>
                  </ol>
                </div>

                <div v-if="woDetails.length" class="fact-block">
                  <h5>处置过程（{{ woDetails.length }} 条）</h5>
                  <ol class="history-list">
                    <li v-for="(item, index) in woDetails" :key="index">
                      <strong>{{ item.step ? `${item.step} · ${item.user || '平台记录'}` : (item.user || '平台记录') }}</strong>
                      <span v-if="item.content">{{ item.content }}</span>
                      <small v-if="item.time">{{ formatTime(item.time) }}</small>
                    </li>
                  </ol>
                </div>

                <div v-if="woAttachments.length" class="fact-block">
                  <h5>附件（{{ woAttachments.length }}）</h5>
                  <JiangsuWorkOrderAttachments :attachments="woAttachments" @preview="previewUrl = $event" />
                </div>
              </template>

              <template v-else-if="source.key === 'station_hour'">
                <!-- 多目标污染物拆成多张时序图：每张图只画该污染物的本站曲线、配对同站互证曲线
                     与它自己的剔除区间，避免同图叠加时互相遮挡；互为配对的污染物（NO↔NO2、
                     PM10↔PM2.5）合并为一张图，避免两张图曲线完全相同的重复。 -->
                <ReviewTimeSeriesChart
                  v-for="chart in pollutantCharts"
                  :key="chart.pollutant"
                  :title="pollutantCharts.length > 1 ? chart.title : ''"
                  :series="chart.series"
                  :mark-areas="chart.markAreas"
                  :unit="chart.unit"
                  :height="300"
                />
                <p v-if="!pollutantCharts.length" class="source-empty">该来源暂无小时数据。</p>
              </template>

              <template v-else-if="source.key === 'station_5minute'">
                <p class="five-minute-note">仅用于异常、处置和恢复核验，不作为分钟级剔除依据；小时有效性及区间请对照「事件脉络」页的小时曲线。</p>
                <p v-if="isPm25Order" class="source-empty">PM2.5 没有5分钟数据，请查看「事件脉络」页的小时曲线；可切换查看本站其他污染物的5分钟证据。</p>
                <template v-if="fiveMinuteCoverage.query_start || fiveMinuteData.rows?.length || fiveMinuteCoverage.warning">
                  <div class="five-minute-coverage" :class="{ warning: fiveMinuteCoverage.warning }">
                    <strong>实际入包 {{ fiveMinuteCoverage.saved_record_count || 0 }}/{{ fiveMinuteCoverage.platform_record_count || 0 }} 条</strong>
                    <span>覆盖 {{ formatTime(fiveMinuteCoverage.actual_start) }} — {{ formatTime(fiveMinuteCoverage.actual_end) }}</span>
                    <small>查询窗口 {{ formatTime(fiveMinuteCoverage.query_start) }} — {{ formatTime(fiveMinuteCoverage.query_end) }} · {{ fiveMinuteCoverage.data_type_label || '原始监测' }}</small>
                    <p v-if="fiveMinuteCoverage.warning" role="alert">{{ fiveMinuteCoverage.warning }}</p>
                  </div>
                  <div class="five-minute-controls">
                    <div class="five-minute-window-options" role="group" aria-label="分钟图时间窗口">
                      <button v-for="option in fiveMinuteWindowOptions" :key="option.key" type="button"
                        :class="{ active: fiveMinuteMode === option.key }" :aria-pressed="fiveMinuteMode === option.key"
                        @click="fiveMinuteMode = option.key">{{ option.label }}</button>
                    </div>
                    <label class="five-minute-flag-filter"><input v-model="fiveMinuteFlaggedOnly" type="checkbox" />仅看质控标识</label>
                  </div>
                  <div v-if="fiveMinuteOptions.length > 1 || (isPm25Order && fiveMinuteOptions.length)" class="pollutant-switch" role="group" aria-label="分钟图污染物切换">
                    <button v-for="option in fiveMinuteOptions" :key="option.code" type="button"
                      :class="{ active: fiveMinuteActiveGroup === option.code }" :aria-pressed="fiveMinuteActiveGroup === option.code"
                      @click="fiveMinutePollutant = option.code"><i class="switch-swatch" :style="{ background: option.color }"></i>{{ option.code }}</button>
                  </div>
                  <p v-if="!fiveMinuteHasData" class="source-empty">已保存的原始记录无可绘制数值；可展开原始数据表核对缺失值和标识。</p>
                  <ReviewTimeSeriesChart
                    v-if="!isPm25Order || fiveMinutePollutant"
                    title="5分钟原始监测曲线"
                    :series="fiveMinuteSeries"
                    :initial-window="fiveMinuteVisibleWindow"
                    :unit="fiveMinuteUnit"
                    :source-label="fiveMinuteCoverage.data_type_label || '原始监测'"
                    granularity="5min"
                    :height="320"
                  />
                  <div class="five-minute-actions">
                    <button type="button" class="link-btn" @click="scrollToSource('station_hour')">查看对应小时曲线</button>
                    <button v-if="fiveMinuteActiveMembers.length" type="button" class="link-btn" @click="toggleSourceRows('station_5minute')">
                      {{ expandedSourceKeys.includes('station_5minute') ? '收起原始数据表' : '展开原始数据表' }}
                    </button>
                  </div>
                  <p v-if="fiveMinuteFlaggedOnly && !fiveMinuteSeries.some(series => series.points.some(point => point.flag))" class="source-empty">当前污染物未记录质控标识，可取消筛选查看全部原始值。</p>
                  <div v-if="expandedSourceKeys.includes('station_5minute')" class="table-scroll five-minute-table">
                    <table class="evidence-table">
                      <thead><tr><th>时间</th><th v-for="code in fiveMinuteActiveMembers" :key="code">{{ code }} 原始值（标识）</th></tr></thead>
                      <tbody><tr v-for="row in fiveMinuteRows" :key="row.time"><td>{{ formatTime(row.time) }}</td><td v-for="code in fiveMinuteActiveMembers" :key="code">{{ row.values[code] ?? '—' }}</td></tr></tbody>
                    </table>
                  </div>
                </template>
                <p v-else class="source-empty">该审核包暂无可展示的5分钟原始监测数据。</p>
              </template>

              <template v-else-if="source.key === 'band'">
                <!-- 同城对比曲线（最低/中位/最高）已叠加在「事件脉络」页的小时曲线上与站内序列同图对照，
                     本区块不再重复画图，只保留范围说明与数据表入口。 -->
                <p v-if="bandRows.length" class="band-scope-note">
                  {{ bandSubtitle }}；对比曲线已叠加在「事件脉络」页的小时曲线上
                </p>
                <p v-else class="source-empty">该来源暂无同城对比数据。</p>
                <template v-if="source.rows.length">
                  <button type="button" class="link-btn" @click="toggleSourceRows(source.key)">
                    {{ expandedSourceKeys.includes(source.key) ? '收起数据表' : `查看数据表（${source.rows.length} 条）` }}
                  </button>
                  <div v-if="expandedSourceKeys.includes(source.key)" class="table-scroll">
                    <table class="evidence-table">
                      <thead><tr><th v-for="col in source.columns" :key="col.key">{{ col.label }}</th></tr></thead>
                      <tbody>
                        <tr v-for="(row, rowIndex) in source.rows" :key="rowIndex">
                          <td v-for="col in source.columns" :key="col.key">{{ row[col.key] }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </template>
              </template>

              <template v-else-if="source.key === 'weather'">
                <template v-if="weatherRows.length">
                  <!-- 污染物切换器（参照智能事件对比图）：一次只画选中组的本站/同站互证曲线 -->
                  <div v-if="weatherPollutantOptions.length > 1" class="pollutant-switch" role="group" aria-label="气象图污染物切换">
                    <button
                      v-for="option in weatherPollutantOptions"
                      :key="option.code"
                      type="button"
                      :class="{ active: weatherActiveGroup?.label === option.code }"
                      :aria-pressed="weatherActiveGroup?.label === option.code"
                      @click="weatherPollutant = option.code"
                    ><i class="switch-swatch" :style="{ background: option.color }"></i>{{ option.label }}</button>
                  </div>
                  <JiangsuWeatherReviewChart :entry="weatherEntry" :weather="weatherPayload" :mark-areas="weatherSelectedAreas" />
                </template>
                <p v-else class="source-empty">未获取到城市气象数据。</p>
              </template>

              <template v-else-if="source.key === 'qc'">
                <div v-if="qcTasks.length" class="qc-task-list">
                  <article
                    v-for="(task, index) in qcTasks"
                    :id="`wor-qc-${task.rId || index}`"
                    :key="task.rId || index"
                    class="qc-task-card"
                  >
                    <header class="qc-task-head">
                      <div class="qc-task-title">
                        <strong>{{ task.qcType || task.task_type_name || '质控任务' }}</strong>
                        <span class="muted">{{ task.poll || entry.pollutant }} · {{ task.sStart || task.rStart || '—' }}</span>
                      </div>
                      <span class="chip" :class="qcResultClass(task)" :title="task.qc_result">{{ qcResultText(task) }}</span>
                    </header>
                    <div class="qc-task-actions">
                      <button
                        v-if="task.detail"
                        type="button"
                        class="link-btn"
                        @click="toggleQcDetail(task.rId || index)"
                      >
                        {{ expandedQcKeys.includes(task.rId || index) ? '收起详情' : '展开详情 / 质控曲线' }}
                      </button>
                      <span v-else-if="task.detail_status === 'failed'" class="muted">详情获取失败{{ task.detail_error ? `：${task.detail_error}` : '' }}</span>
                    </div>
                    <div v-if="task.detail && expandedQcKeys.includes(task.rId || index)" class="qc-task-detail">
                      <QcTaskDetailPanel :data="{ data: { qc_task_detail: task.detail } }" />
                    </div>
                  </article>
                </div>
                <p v-else class="source-empty">该时间窗内无{{ entry.pollutant || '目标污染物' }}质控任务。</p>
              </template>

              <template v-else-if="source.key === 'env_power'">
                <div v-if="source.rows.length" class="table-scroll">
                  <table class="evidence-table">
                    <thead><tr><th v-for="col in source.columns" :key="col.key">{{ col.label }}</th></tr></thead>
                    <tbody>
                      <tr v-for="(row, rowIndex) in source.rows" :key="rowIndex">
                        <td v-for="col in source.columns" :key="col.key">{{ row[col.key] }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <p v-else class="source-empty">{{ envEmptyHint }}</p>
              </template>

              <template v-else-if="source.columns.length">
                <div class="table-scroll">
                  <table class="evidence-table">
                    <thead><tr><th v-for="col in source.columns" :key="col.key">{{ col.label }}</th></tr></thead>
                    <tbody>
                      <tr v-for="(row, rowIndex) in visibleRows(source)" :key="rowIndex">
                        <td v-for="col in source.columns" :key="col.key">{{ row[col.key] }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <button
                  v-if="source.rows.length > TABLE_ROW_LIMIT"
                  type="button"
                  class="link-btn"
                  @click="toggleSourceRows(source.key)"
                >
                  {{ expandedSourceKeys.includes(source.key) ? '收起' : `展开全部 ${source.rows.length} 条` }}
                </button>
                <p v-if="source.truncatedNote" class="truncated-note">{{ source.truncatedNote }}</p>
              </template>

              <p v-else-if="source.rows.length" class="source-empty">该来源数据暂不支持在此预览，请在对话中查看完整证据。</p>
              <p v-else class="source-empty">该来源暂无数据。</p>
            </article>

            <!-- 操作记录 -->
            <article id="wor-section-operations" class="section-card" aria-label="操作记录">
              <header class="section-head">
                <h4>操作记录</h4>
                <span v-if="operations.length" class="muted">{{ operations.length }} 条</span>
              </header>
              <div v-if="!operations.length" class="source-empty">暂无操作记录。</div>
              <ol v-else class="history-list">
                <li v-for="(op, index) in operations" :key="index">
                  <strong>{{ operationActionLabel(op.action, op.label) }}</strong>
                  <span>{{ op.comment || '无意见' }}</span>
                  <small>{{ op.actor?.username || '系统' }} · {{ formatTime(op.at) }}</small>
                </li>
              </ol>
            </article>
        </section>
        </div>
        </div>
      </template>
    </section>

    <!-- 附件图片放大预览 -->
    <div v-if="previewUrl" class="dialog-mask image-mask" @click.self="previewUrl = null">
      <div class="preview-scroll" :class="{ 'is-tall': previewTall }" @click.self="previewUrl = null">
        <img
          :ref="measurePreview"
          class="preview-image"
          :src="previewUrl"
          alt="附件预览"
          @load="measurePreview($event.currentTarget)"
          @click="previewUrl = null"
        />
      </div>
      <button type="button" class="ghost-btn close-btn preview-close" aria-label="关闭预览" @click="previewUrl = null">✕</button>
    </div>
  </section>
</template>

<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import WidthResizer from '@/components/reactAnalysis/WidthResizer.vue'
import { clampOrderPaneWidth, ORDER_PANE_DEFAULT_WIDTH, readOrderPaneWidth, writeOrderPaneWidth } from './jiangsuWorkOrderReviewPaneWidth.js'
import JiangsuReviewDecisionSummary from './JiangsuReviewDecisionSummary.vue'
import JiangsuFaultReviewTimeline from './JiangsuFaultReviewTimeline.vue'
import JiangsuTimelineHourChart from './JiangsuTimelineHourChart.vue'
import JiangsuWorkOrderReviewFeedback from './JiangsuWorkOrderReviewFeedback.vue'
import { REVIEW_DECISION_LABELS } from './jiangsuReviewWorkbenchQueue.js'
import JiangsuWeatherReviewChart from '@/components/visualization/JiangsuWeatherReviewChart.vue'
import JiangsuWorkOrderAttachments from './JiangsuWorkOrderAttachments.vue'
import JiangsuTimelineBand from './JiangsuTimelineBand.vue'
import QcTaskDetailPanel from '@/components/visualization/QcTaskDetailPanel.vue'
import ReviewTimeSeriesChart from '@/components/visualization/ReviewTimeSeriesChart.vue'
import {
  NODE_KIND_LABELS,
  NODE_ORIGIN_LABELS,
  buildTimeSlice,
  buildTimelineNodes,
  fmtClock,
  fmtDay,
  fmtDuration,
  fmtSpanFull,
  hourlyFacts,
  nodeFocus,
  pickDefaultNode,
  timelineRange,
  toTime,
} from './jiangsuWorkOrderTimeline.js'
import { faultNarrativeByNode, faultReviewEvents } from './jiangsuFaultReviewTimeline.js'
import {
  areaPollutant,
  buildPollutantCharts,
  CHART_COMPARISON_PAIRS,
  EXTRA_POLLUTANT_COLORS,
  POLLUTANT_UNIT_OVERRIDES,
  switcherPollutantGroups,
} from '@/components/visualization/reviewTimeSeriesData.js'
import {
  buildFiveMinuteSeries,
  fiveMinuteColors,
  fiveMinutePollutants,
  fiveMinuteTableRows,
  fiveMinuteWindow,
  supportsFiveMinutePollutant,
} from '@/components/visualization/reviewFiveMinuteData.js'
import {
  getWorkOrderReview,
  getWorkOrderReviewSource,
  fetchWorkOrderReviewAttachmentUrl,
  listWorkOrderReviews,
  submitWorkOrderReviewFeedback,
  waitForWorkOrderFeedback,
  workOrderFeedbackPending,
} from '@/services/jiangsuWorkOrderReviewApi.js'
import {
  OPEN_FAULT_WORK_ORDER_WORKBENCH,
  workOrderFeedbackBody,
  workOrderFeedbackTarget,
  workOrderJudgmentReason,
  workOrderReviewStatus,
} from '@/services/jiangsuWorkOrderReviewWorkspace.js'
import {
  TABLE_PREFERRED_COLUMNS,
  checkScopeLabel,
  checkStatusLabel,
  columnLabel,
  operationActionLabel,
  sourceStatusLabel,
  woDetailLabel,
  WO_FIELD_ORDER,
  WO_RAW_ENUM_KEYS,
  woValueLabel,
  DEVICE_SECTION_LABELS,
  DETAIL_TIME_KEYS,
  DETAIL_USER_KEYS,
  DETAIL_CONTENT_KEYS,
  DETAIL_STEP_KEYS,
} from '@/services/jiangsuWorkOrderReviewLabels.js'
import { WORKBENCH_CONTEXT } from '@/components/workbench/useWorkbench.js'

const props = defineProps({
  workspaceCommand: { type: Object, default: null },
  // 对话右侧 tab 模式置 false：定位是当前工单的分析与展示，不提供列表操作（刷新/返回列表）
  showListActions: { type: Boolean, default: true },
  // 独立详情宿主可让「返回列表」交给调用方处理。
  listReturnCloses: { type: Boolean, default: false },
  feedbackEnabled: Boolean,
})
const emit = defineEmits(['close', 'feedback-saved'])

const hosted = Boolean(inject(WORKBENCH_CONTEXT, null))
const faultWorkbench = inject(OPEN_FAULT_WORK_ORDER_WORKBENCH, null)
const canOpenWorkbench = computed(() => faultWorkbench?.available.value)

// 工作台左栏（原始工单）宽度：拖分割线调整、双击恢复默认；偏好记在本地存储，
// 存储被禁用时访问 localStorage 本身就会抛错，退回默认宽度（与 useWorkbench 的布局读写同思路）。
const paneWidthStorage = (() => { try { return window.localStorage ?? null } catch { return null } })()
const orderPaneWidth = ref(readOrderPaneWidth(paneWidthStorage))
const orderPaneDragging = ref(false)
const orderPaneStyle = computed(() => ({ flexBasis: `${orderPaneWidth.value}px` }))

function startOrderPaneDrag(event) {
  event.preventDefault()
  const startX = event.clientX
  const startWidth = orderPaneWidth.value
  orderPaneDragging.value = true
  const onMove = moveEvent => {
    orderPaneWidth.value = clampOrderPaneWidth(startWidth + (moveEvent.clientX - startX))
  }
  const onUp = () => {
    orderPaneDragging.value = false
    writeOrderPaneWidth(paneWidthStorage, orderPaneWidth.value)
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

function resetOrderPaneWidth() {
  orderPaneWidth.value = ORDER_PANE_DEFAULT_WIDTH
  writeOrderPaneWidth(paneWidthStorage, orderPaneWidth.value)
}

const SECTION_LABELS = {
  work_order: '工单信息',
  station_hour: '污染物小时时序',
  station_5minute: '5分钟原始监测',
  band: '同城对比带',
  weather: '气象时序',
  alarms: '站房设备告警',
  env_power: '站房动环历史',
  qc: '质控任务清单',
}
const SOURCE_TABLE_FIELDS = {
  band: 'band',
  alarms: 'alarm_logs',
  env_power: 'table_rows',
  qc: 'qc_tasks',
}

const PAGE_SIZE = 10
const orders = ref([])
const statuses = ref([])
const total = ref(0)
const listLoading = ref(false)
const keyword = ref('')
const statusFilter = ref('')
const startDate = ref('')
const endDate = ref('')
const page = ref(1)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))

const selectedCode = ref(null)
const detail = ref(null)
const detailLoading = ref(false)
const sourceCache = ref({})
const retryingSourceKeys = ref([])
const actionError = ref('')

const entry = computed(() => detail.value?.entry || {})
const index = computed(() => detail.value?.index || {})
const judgment = computed(() => index.value.judgment || null)
const humanDecision = computed(() => detail.value?.human_decision || null)
const judgmentReason = computed(() => workOrderJudgmentReason(judgment.value))
const awaitingFreshDetail = ref(false)
const blockedFeedback = ref(null)
const feedbackError = ref('')
const feedbackBusy = computed(() => workOrderFeedbackPending(selectedCode.value))
const feedbackTarget = computed(() => {
  const target = workOrderFeedbackTarget(entry.value, judgment.value)
  return target && !(blockedFeedback.value?.review_id === target.review_id && blockedFeedback.value.version === target.version) ? target : null
})
const reviewSuggestion = computed(() => {
  const decision = judgment.value?.decision
  return REVIEW_DECISION_LABELS[decision] || decision || '待研判'
})
// AI 时间线结论梳理（task_reviews.sections 回写）：工作台以"事件脉络"卡片展示，
// 与快速研判卡片分工——卡片只留结论，详细脉络在这里与证据数据对照。
const narrativeSections = computed(() => (judgment.value?.sections || [])
  .filter(section => section && Array.isArray(section.fields) && section.fields.length))
const operations = computed(() => index.value.operations || [])

function tableRows(key) {
  const data = sourceCache.value[key]?.data || {}
  const field = SOURCE_TABLE_FIELDS[key]
  return field ? (data[field] || []) : []
}

function tableColumns(key, rows) {
  if (!rows.length) return []
  const keys = Object.keys(rows[0] || {})
  const preferred = TABLE_PREFERRED_COLUMNS[key] || []
  const ordered = [
    ...preferred.filter(name => keys.includes(name)),
    ...keys.filter(name => !preferred.includes(name)),
  ]
  return ordered
    .map(name => ({ key: name, label: columnLabel(name) }))
    .filter(column => column.label)
    .slice(0, 12)
}

const evidenceSections = computed(() => {
  const sources = index.value.sources || {}
  return Object.keys(SECTION_LABELS)
    // 工作台：原始工单内容固定在左栏展示，「其他证据」里不再重复工单信息
    .filter(key => (sources[key] || key === 'station_5minute') && (!hosted || key !== 'work_order'))
    .map(key => {
      const source = sources[key] || { status: 'skipped', summary: '历史审核包未保存5分钟证据源' }
      const rows = tableRows(key)
      const loaded = sourceCache.value[key]
      const loadFailed = loaded?.status === 'failed'
      return {
        key,
        label: SECTION_LABELS[key],
        status: loadFailed ? 'failed' : (source.status || 'skipped'),
        recordCount: source.record_count,
        summary: loadFailed ? (loaded.summary || '证据获取失败，请重试。') : (source.summary || ''),
        truncatedNote: source.truncated ? '索引未含全部行，完整数据在分文件中' : '',
        rows,
        columns: tableColumns(key, rows),
      }
    })
})

// 剔除建议涉及的目标/同站互证之外的污染物：补画曲线用色与单位覆盖由共享模块提供，
// 气象图污染物面板续取同一套。
const stationHourData = computed(() => sourceCache.value.station_hour?.data || {})

// 小时时序图按污染物拆图（目标曲线/同站互证曲线/剔除区间逐项独立成图），装配逻辑与
// 气象图污染物面板共用 reviewTimeSeriesData，保证曲线名称与颜色两图一致。
const hourlyChartBundle = computed(() => buildPollutantCharts({
  data: stationHourData.value,
  fallbackPollutant: entry.value.pollutant,
  markAreas: index.value.mark_areas || [],
  bandRows: bandRows.value,
  bandComparisonCollapsed: bandComparisonCollapsed.value,
  bandDistrictName: sourceCache.value.band?.data?.district_name || '同域',
}))
const pollutantCharts = computed(() => hourlyChartBundle.value.charts)
const pollutantColorMap = computed(() => hourlyChartBundle.value.colorMap)

const fiveMinuteData = computed(() => sourceCache.value.station_5minute?.data || {})
const fiveMinuteCoverage = computed(() => fiveMinuteData.value.coverage || {})
const isPm25Order = computed(() => !supportsFiveMinutePollutant(entry.value.pollutant))
const fiveMinuteHasData = computed(() => fiveMinutePollutants(fiveMinuteData.value)
  .some(code => fiveMinuteData.value.points_by_pollutant?.[code]?.length))
const fiveMinuteColorMap = computed(() => fiveMinuteColors(fiveMinuteData.value, pollutantColorMap.value))
const fiveMinuteMode = ref('handling')
const fiveMinutePollutant = ref('')
const fiveMinuteFlaggedOnly = ref(false)
const fiveMinuteWindowOptions = [
  { key: 'handling', label: '处置与质控窗口' },
  { key: 'day', label: '故障当日' },
  { key: 'full', label: '完整取证窗口' },
]
const fiveMinuteGroups = computed(() => {
  const codes = fiveMinutePollutants(fiveMinuteData.value)
  const target = String(entry.value.pollutant || '').toUpperCase()
  return switcherPollutantGroups(codes).map(group => ({
    members: group.members,
    code: group.members.join('/'),
    color: fiveMinuteColorMap.value[group.members[0]],
    target: group.members.includes(target),
  })).sort((left, right) => Number(right.target) - Number(left.target))
})
const fiveMinuteOptions = computed(() => fiveMinuteGroups.value)
const fiveMinuteActiveGroup = computed(() => {
  const selected = fiveMinuteGroups.value.find(group => group.code === fiveMinutePollutant.value)
  if (!selected && isPm25Order.value) return ''
  return (selected || fiveMinuteGroups.value[0])?.code || ''
})
const fiveMinuteChartBundle = computed(() => buildFiveMinuteSeries(fiveMinuteData.value, {
  selected: fiveMinuteActiveGroup.value,
  target: entry.value.pollutant,
  colorMap: fiveMinuteColorMap.value,
  mode: fiveMinuteMode.value,
  flaggedOnly: fiveMinuteFlaggedOnly.value,
}))
const fiveMinuteActiveMembers = computed(() => fiveMinuteChartBundle.value.group?.members
  || fiveMinuteGroups.value.find(group => group.code === fiveMinuteActiveGroup.value)?.members || [])
const fiveMinuteSeries = computed(() => fiveMinuteChartBundle.value.series)
const fiveMinuteVisibleWindow = computed(() => fiveMinuteChartBundle.value.window)
const fiveMinuteUnit = computed(() => {
  const units = new Set(fiveMinuteSeries.value.map(item => item.unit))
  return units.size === 1 ? [...units][0] : ''
})
const fiveMinuteRows = computed(() => fiveMinuteTableRows(fiveMinuteData.value, fiveMinuteActiveMembers.value, {
  flaggedOnly: fiveMinuteFlaggedOnly.value,
  window: fiveMinuteWindow(fiveMinuteData.value, fiveMinuteMode.value),
}))

// 同城对比带：取证侧只存聚合行（本站 target + 同城最低/中位/最高）。聚合行叠加在小时时序图上
// 与站内序列同图对照；同区只有 1 个省控对比站时最低/中位/最高三值相同，合并为一条"同城对比站"线。
// 对比带区块本身不再重复画图（与主图完全重叠），只展示范围说明与数据表。
const bandRows = computed(() => (sourceCache.value.band?.data?.band || [])
  .filter(row => row && row.time)
  .slice()
  .sort((left, right) => String(left.time).localeCompare(String(right.time))))
const bandComparisonCollapsed = computed(() => bandRows.value.length > 0 && bandRows.value.every(row => (
  row.min == null || row.max == null || Number(row.min) === Number(row.max)
)))
const bandSubtitle = computed(() => {
  const data = sourceCache.value.band?.data || {}
  const scopeText = data.scope === 'same_city' ? '同城' : '同区县'
  const base = `${scopeText}省控对比${data.district_name ? `（${data.district_name}）` : ''} · 共 ${bandRows.value.length} 小时`
  return bandComparisonCollapsed.value ? `${base}；同域仅 1 个对比站，最低/中位/最高为同一序列` : base
})
const weatherRows = computed(() => sourceCache.value.weather?.data?.rows || [])
const weatherPayload = computed(() => ({
  start: entry.value.window_start,
  end: entry.value.window_end,
  data: weatherRows.value,
}))
// 气象图污染物切换（参照智能事件「目标站与对比站小时趋势」的右上角切换器）：
// 全污染物同图叠加难以辨认，改为一次只画选中组的曲线：互为配对的污染物（NO↔NO2、
// PM10↔PM2.5）并成一组（两组的曲线完全相同，本站/互证只是互换，拆开是重复），
// 组内两条都是本站曲线；单向配对（O3→NO2）与无配对（SO2/CO）独立成组，选中时
// 补配对污染物的同站互证曲线。默认选中工单目标污染物所在组。
const WEATHER_POLLUTANT_ORDER = ['PM10', 'PM2.5', 'SO2', 'NO', 'NO2', 'CO', 'O3']
const weatherPollutant = ref('')
const weatherPointsByPollutant = computed(() => hourlyChartBundle.value.seriesPointsByPollutant || {})
const weatherTargetCode = computed(() => String(hourlyChartBundle.value.targetCode || entry.value.pollutant || '').toUpperCase())
const weatherPollutantCodes = computed(() => {
  const pointsByPollutant = weatherPointsByPollutant.value
  return [
    ...WEATHER_POLLUTANT_ORDER,
    ...Object.keys(pointsByPollutant).map(code => String(code).toUpperCase()),
  ]
    .map(code => (code === 'PM2_5' || code === 'PM25' ? 'PM2.5' : code))
    .filter((code, idx, list) => list.indexOf(code) === idx && (pointsByPollutant[code] || []).length)
})
// 污染物 → 曲线色：小时时序图已有的沿用（跨图同色），其余从补画色板续取且整图内不重色。
const weatherColorMap = computed(() => {
  const colors = { ...pollutantColorMap.value }
  const used = new Set(Object.values(colors))
  let extraIndex = 0
  for (const code of weatherPollutantCodes.value) {
    if (colors[code]) continue
    let color = EXTRA_POLLUTANT_COLORS[extraIndex++ % EXTRA_POLLUTANT_COLORS.length]
    for (let step = 0; step < EXTRA_POLLUTANT_COLORS.length && used.has(color); step += 1) {
      color = EXTRA_POLLUTANT_COLORS[extraIndex++ % EXTRA_POLLUTANT_COLORS.length]
    }
    colors[code] = color
    used.add(color)
  }
  return colors
})
const weatherPollutantGroups = computed(() => switcherPollutantGroups(weatherPollutantCodes.value)
  .map(group => ({ members: group.members, label: group.members.join('/') })))
const weatherPollutantOptions = computed(() => weatherPollutantGroups.value.map(group => ({
  code: group.label,
  label: group.label,
  color: weatherColorMap.value[group.members[0]],
})))
const weatherActiveGroup = computed(() => {
  const groups = weatherPollutantGroups.value
  if (!groups.length) return null
  const selected = groups.find(group => group.label === weatherPollutant.value)
  if (selected) return selected
  const target = weatherTargetCode.value
  return groups.find(group => group.members.includes(target)) || groups[0]
})
const weatherSelectedSeries = computed(() => {
  const group = weatherActiveGroup.value
  const pointsByPollutant = weatherPointsByPollutant.value
  if (!group) return []
  const unitOf = pollutant => POLLUTANT_UNIT_OVERRIDES[pollutant] || stationHourData.value.unit || 'μg/m³'
  const series = group.members
    .filter(member => (pointsByPollutant[member] || []).length)
    .map(member => ({
      name: `${member}（本站）`, unit: unitOf(member),
      color: weatherColorMap.value[member] || '#2f86e0', points: pointsByPollutant[member],
    }))
  if (!series.length) return []
  // 单向配对组（如 O3）补配对污染物的同站互证曲线；双向组两条本站曲线本身即互为同站互证，不另补
  if (group.members.length === 1) {
    const pair = CHART_COMPARISON_PAIRS[group.members[0]]
    if (pair && pair !== group.members[0] && (pointsByPollutant[pair] || []).length) {
      series.push({
        name: `${pair}（同站互证）`, unit: unitOf(pair),
        color: weatherColorMap.value[pair] || '#9b8cff', points: pointsByPollutant[pair],
      })
    }
  }
  return series
})
// 区间归属与小时时序图一致：标注了污染物的区间随所属组显示，
// 无归属（或归属污染物无曲线）回落主目标组，由图表回退默认琥珀色。
const weatherSelectedAreas = computed(() => {
  const group = weatherActiveGroup.value
  if (!group) return []
  const targetCode = weatherTargetCode.value
  const pointsByPollutant = weatherPointsByPollutant.value
  return (index.value.mark_areas || []).filter(area => {
    const owner = areaPollutant(area)
    if (!owner) return group.members.includes(targetCode)
    return group.members.includes(owner)
      || (group.members.includes(targetCode) && !(pointsByPollutant[owner] || []).length)
  }).map(area => {
    const color = weatherColorMap.value[areaPollutant(area)]
    return color ? { ...area, color } : { ...area }
  })
})
const weatherEntry = computed(() => ({
  title: '站点污染物与气象时序',
  unit: stationHourData.value.unit || 'μg/m3',
  // 只画切换器选中组的本站/同站互证曲线，名称与颜色和小时时序图保持一致
  series: weatherSelectedSeries.value,
}))

const workOrderData = computed(() => sourceCache.value.work_order?.data || {})
const expandedQcKeys = ref([])
const expandedSourceKeys = ref([])
const TABLE_ROW_LIMIT = 20

function toggleQcDetail(key) {
  expandedQcKeys.value = expandedQcKeys.value.includes(key)
    ? expandedQcKeys.value.filter(item => item !== key)
    : [...expandedQcKeys.value, key]
}

function toggleSourceRows(key) {
  expandedSourceKeys.value = expandedSourceKeys.value.includes(key)
    ? expandedSourceKeys.value.filter(item => item !== key)
    : [...expandedSourceKeys.value, key]
}

function visibleRows(source) {
  if (expandedSourceKeys.value.includes(source.key)) return source.rows
  return source.rows.slice(0, TABLE_ROW_LIMIT)
}

// 质控任务：只保留目标污染物任务，展示合格结果并可展开质控曲线。
// 证据包 qc 分文件里的 detail 是取证侧结构（status / run_log / curve 均为工具返回包裹，
// 曲线原始行键为 timePoint / dataValue），而 QcTaskDetailPanel 期望对话侧 visual 的
// qc_task_detail 结构（steps / curve[{time_point, value}] / …）。这里做一次归一化投影，
// 与 AI 事件研判右侧的质控详情展示同构。
function pickFirst(source, ...keys) {
  for (const key of keys) {
    const value = source?.[key]
    if (value !== undefined && value !== null && value !== '') return value
  }
  return undefined
}

const STEP_STATUS_BY_TEXT = [['待执行', 0], ['执行中', 1], ['已完成', 2], ['已中止', 3], ['中止中', 4]]

function stepStatusValue(status) {
  if (typeof status === 'number') return status
  const text = String(status ?? '')
  const hit = STEP_STATUS_BY_TEXT.find(([label]) => text.includes(label))
  return hit ? hit[1] : undefined
}

function normalizeSteps(steps) {
  return (Array.isArray(steps) ? steps : [])
    .filter(step => step && typeof step === 'object')
    .map(step => ({
      name: pickFirst(step, 'name', 'StepName', 'stepName', 'label'),
      status: stepStatusValue(pickFirst(step, 'status', 'Status')),
      actions: (Array.isArray(step.actions) ? step.actions : [])
        .filter(action => action && typeof action === 'object')
        .map(action => ({
          name: pickFirst(action, 'name', 'ActionName', 'actionName'),
          value: pickFirst(action, 'value', 'ActionParameter', 'actionParameter'),
          status: stepStatusValue(pickFirst(action, 'status', 'Status')),
        })),
    }))
}

function normalizeValueRows(rows) {
  return (Array.isArray(rows) ? rows : [])
    .filter(row => row && typeof row === 'object')
    .map(row => ({
      name: pickFirst(row, 'name', 'DataName', 'dataName', 'Name'),
      value: pickFirst(row, 'value', 'DataValue', 'dataValue', 'Value') ?? '',
    }))
}

function normalizeRunLogs(rows) {
  return (Array.isArray(rows) ? rows : [])
    .filter(row => row && typeof row === 'object')
    .map(row => ({
      record_time: pickFirst(row, 'record_time', 'recordTime', 'RecordTime'),
      target: pickFirst(row, 'target', 'Target'),
      message: pickFirst(row, 'message', 'Message', 'strEvent', 'StrEvent'),
    }))
}

// 平台无效观测值以 -99 / -999 标记，绘图前与对话侧一致地过滤。
function normalizeCurve(rows) {
  return (Array.isArray(rows) ? rows : [])
    .filter(row => row && typeof row === 'object')
    .map(row => ({
      time_point: pickFirst(row, 'time_point', 'timePoint', 'TimePoint', 'time', 'Time'),
      value: Number(pickFirst(row, 'value', 'dataValue', 'DataValue', 'Value')),
      unit: pickFirst(row, 'unit', 'Unit') || '',
      is_qcing: Boolean(pickFirst(row, 'is_qcing', 'isQCing', 'IsQCing')),
    }))
    .filter(point => point.time_point && Number.isFinite(point.value))
    .sort((left, right) => String(left.time_point).localeCompare(String(right.time_point)))
}

function qcPanelDetail(detail) {
  if (!detail || typeof detail !== 'object') return null
  // 证据包直接存 visual 同构结构时无需投影
  if (Array.isArray(detail.steps) || Array.isArray(detail.curve)) return detail
  const statusData = detail.status?.data
  const statusTask = (statusData && typeof statusData === 'object' && statusData.task) || {}
  const snapshot = detail.status_detail || {}
  const ref = (detail.task && typeof detail.task === 'object') ? detail.task : {}
  const historyRow = ref.history_row || {}
  const historyDetail = ref.history_detail || snapshot.history_detail || {}
  return {
    task: {
      ...ref,
      r_id: statusTask.r_id ?? ref.r_id,
      r_start: statusTask.r_start ?? ref.r_start,
      station_code: statusTask.station_code ?? historyRow.stationCode,
      unique_code: statusTask.unique_code ?? historyRow.uniqueCode,
      station_name: statusTask.station_name ?? historyRow.stationName,
      poll: statusTask.poll ?? ref.pollutant ?? historyRow.poll,
      qc_type: statusTask.qc_type ?? ref.qc_type ?? historyRow.qcType,
      task_status: statusTask.task_status,
      task_status_label: statusTask.task_status_label,
      qc_result: statusTask.qc_result ?? ref.qc_result ?? historyRow.qcResult ?? historyDetail.QCResult,
      relevant_value: statusTask.relevant_value ?? historyRow.rValue ?? historyDetail.RelevantValue,
      inaccuracy: statusTask.inaccuracy ?? historyRow.inac ?? historyDetail.Inaccuracy,
      start_time: statusTask.start_time ?? ref.r_start ?? historyRow.rStartStr ?? historyRow.rStart,
      end_time: statusTask.end_time ?? ref.end_time ?? historyRow.endTimeStr ?? historyRow.endTime,
      zero_air_flow: statusTask.zero_air_flow ?? historyDetail.ZeroAirFlow,
      std_air_flow: statusTask.std_air_flow ?? historyDetail.StdAirFlow,
      task_type_name: statusTask.task_type_name ?? historyRow.qcType,
    },
    steps: normalizeSteps(statusData?.steps ?? snapshot.steps),
    result_values: normalizeValueRows(statusData?.result_values ?? snapshot.result_values ?? ref.result_values),
    data_values: normalizeValueRows(statusData?.data_values ?? snapshot.data_values ?? ref.data_values),
    run_logs: normalizeRunLogs(statusData?.run_logs ?? detail.run_log?.data),
    curve: normalizeCurve(detail.curve?.data),
    updated_at: detail.status?.metadata?.queried_at ?? null,
  }
}

const qcTasks = computed(() => {
  const tasks = sourceCache.value.qc?.data?.qc_tasks || []
  return tasks.map(task => {
    const detail = qcPanelDetail(task.detail)
    const detailTask = detail?.task || {}
    return {
      ...task,
      poll: task.target_pollutant || task.poll || detailTask.poll,
      qcType: task.qcType || detailTask.qc_type,
      qc_result: detailTask.qc_result || task.qc_result || task.result,
      task_status_label: detailTask.task_status_label,
      detail,
    }
  })
})

// 注意顺序：必须先判"不合格"再判"合格"，否则"不合格"作为子串会先命中 /合格/。
const QC_FAIL_PATTERN = /不合格|异常|超(?:控制|警告)限|fail|ng/i
const QC_PASS_PATTERN = /合格|pass|normal|success/i

function qcResultText(task) {
  const result = String(task.qc_result || '').trim()
  if (!result) return task.task_status_label || '结果未知'
  if (QC_FAIL_PATTERN.test(result)) return '不合格'
  if (QC_PASS_PATTERN.test(result)) return '合格'
  return result
}

function qcResultClass(task) {
  const result = String(task.qc_result || '').trim()
  if (QC_FAIL_PATTERN.test(result)) return 'bad'
  if (QC_PASS_PATTERN.test(result)) return 'ok'
  return 'neutral'
}

const envEmptyHint = computed(() => {
  const source = index.value.sources?.env_power || {}
  if (source.status === 'skipped') return source.summary || '无动环类告警，未抓取动环历史。'
  return '窗口内无动环异常记录（正常逐时数据已过滤，不参与研判）。'
})

// ---- 时间线视图 ----
// 时间线是主工作面的导航：范围取取证窗口，与同轴的小时曲线共用横轴（左右留白也一致）；
// 节点是证据包里带时间的系统事实。点选节点后，右侧面板与曲线上的竖线随之切换。
const TIMELINE_INSET = Object.freeze({ left: 48, right: 12 })
const activeTab = ref('evidence')
const selectedNodeId = ref(null)
const hoverTime = ref(null)
// 点曲线上的某一刻后，时刻切片固定到那个小时；换节点后回到节点自己的时刻
const sliceTime = ref(null)
const activeChart = ref('')
const sourcesPageRef = ref(null)

const timelineNodes = computed(() => buildTimelineNodes({
  workOrder: workOrderData.value,
  qcTasks: qcTasks.value,
  dataImpacts: judgment.value?.data_impact || [],
}))
// 事件脉络的事件带（工单流转/质控/告警；剔除区间已画在图上，faultReviewEvents 自行排除）
const faultEvents = computed(() => faultReviewEvents(timelineNodes.value, workOrderData.value, sourceCache.value.alarms?.data?.alarm_logs))
// AI 梳理（judgment.sections）挂到事件节点上：LLM 给的「事件脉络」结构节按 key 确定性挂载，
// 没有这一节的存量包按步骤类字段名保守挂；挂不上的留在 rest，由「AI 解读」弹窗兜底展示
const faultNarrative = computed(() => faultNarrativeByNode(judgment.value?.sections || [], faultEvents.value))
const timelineScale = computed(() => timelineRange(entry.value.window_start, entry.value.window_end, timelineNodes.value))
const timelineIntervals = computed(() => timelineNodes.value.filter(node => node.kind === 'disposition'))
const selectedNode = computed(() => timelineNodes.value.find(node => node.id === selectedNodeId.value) || null)

// 进入工单时默认选中要核验的节点（见 pickDefaultNode）；选中项在证据重新取数后不存在时重新挑。
watch(timelineNodes, nodes => {
  if (!nodes.some(node => node.id === selectedNodeId.value)) selectedNodeId.value = pickDefaultNode(nodes)?.id ?? null
}, { immediate: true })
watch(selectedNodeId, () => { sliceTime.value = null })

function selectNode(id) {
  selectedNodeId.value = id
  activeTab.value = 'evidence'
}

const focusChart = computed(() => pollutantCharts.value.find(chart => chart.pollutant === activeChart.value) || pollutantCharts.value[0] || null)
const pollutantSwitchWidth = computed(() => pollutantCharts.value.reduce((sum, chart) => sum + String(chart.pollutant).length * 7 + 30, 0))

const floorHour = time => {
  const date = new Date(time)
  date.setMinutes(0, 0, 0)
  return date.getTime()
}
const sliceHour = computed(() => sliceTime.value ?? selectedNode.value?.start ?? null)
const sliceLabel = computed(() => (sliceHour.value === null ? '' : `${fmtDay(sliceHour.value)} ${fmtClock(floorHour(sliceHour.value))}`))
const timeSlice = computed(() => (sliceHour.value === null ? [] : buildTimeSlice(sliceHour.value, {
  points: stationHourData.value.points,
  unit: stationHourData.value.unit,
  band: bandRows.value,
  weather: weatherRows.value,
  env: sourceCache.value.env_power?.data?.table_rows,
  fiveMinute: fiveMinuteData.value,
  pollutant: entry.value.pollutant,
})))

const kindLabel = node => NODE_KIND_LABELS[node.kind] || node.kind
const originLabel = node => NODE_ORIGIN_LABELS[node.origin] || node.origin
const nodeTimeText = computed(() => (selectedNode.value ? fmtSpanFull(selectedNode.value.start, selectedNode.value.end) : ''))
const nodeDuration = computed(() => (selectedNode.value?.end ? fmtDuration(selectedNode.value.end - selectedNode.value.start) : ''))
const rangeText = computed(() => fmtSpanFull(timelineScale.value.start, timelineScale.value.end))
const windowFacts = computed(() => hourlyFacts(
  stationHourData.value.points, timelineScale.value.start, timelineScale.value.end, stationHourData.value.unit
))
const nodeFacts = computed(() => (selectedNode.value
  ? hourlyFacts(stationHourData.value.points, selectedNode.value.start, selectedNode.value.end ?? selectedNode.value.start, stationHourData.value.unit)
  : {}))

const factsText = facts => [
  `${facts.count} 个小时值${facts.missing ? `，缺测 ${facts.missing}` : ''}`,
  facts.peak
    ? `峰值 ${facts.peak.value}（${fmtClock(facts.peak.time)}）、谷值 ${facts.low.value}（${fmtClock(facts.low.time)}）、均值 ${Math.round(facts.mean * 100) / 100}`
    : '',
].filter(Boolean).join('；') + (facts.unit ? ` ${facts.unit}` : '')

const reasonablenessLabel = status => ({ pass: '合理', uncertain: '不确定', fail: '不合理' }[status] || status)
const reasonablenessClass = status => ({ pass: 'ok', uncertain: 'neutral', fail: 'bad' }[status] || 'neutral')

// 质控节点在窄面板里只放结论性的事实：结果值与计算数据项（相对误差、响应浓度、标气真实值等）。
// "任务结果"与上面的结果标签重复，不再单列。
const qcValues = computed(() => {
  const detail = selectedNode.value?.task?.detail
  if (!detail) return []
  return [...(detail.result_values || []), ...(detail.data_values || [])]
    .filter(row => row && row.name && row.name !== '任务结果')
    .map(row => ({ name: row.name, value: row.value || '—' }))
})
// 步骤只给一句概括（"11 步全部完成"）；逐步的动作项体量大，放在「其他证据」的完整详情里
const qcStepSummary = computed(() => {
  const steps = selectedNode.value?.task?.detail?.steps
  if (!Array.isArray(steps) || !steps.length) return ''
  const count = status => steps.filter(step => step.status === status).length
  const parts = []
  if (count(2)) parts.push(`完成 ${count(2)}`)
  if (count(1)) parts.push(`执行中 ${count(1)}`)
  if (count(3) || count(4)) parts.push(`中止 ${count(3) + count(4)}`)
  if (steps.length - count(0) - count(1) - count(2) - count(3) - count(4) > 0) parts.push(`其余 ${steps.length - count(0) - count(1) - count(2) - count(3) - count(4)}`)
  return parts.length === 1 && parts[0] === `完成 ${steps.length}`
    ? `${steps.length} 步全部完成`
    : `${steps.length} 步：${parts.join('、')}`
})
// 从质控节点跳到「其他证据」里同一任务的完整详情：先展开那一张，再滚到那张卡片
function openTimelineQc(id) {
  selectedNodeId.value = id
  openQcDetail()
}

function openQcDetail() {
  const key = selectedNode.value?.task?.rId
  if (key !== undefined && key !== null && !expandedQcKeys.value.includes(key)) {
    expandedQcKeys.value = [...expandedQcKeys.value, key]
  }
  activeTab.value = 'sources'
  nextTick(() => scrollToSource('qc', key ?? undefined))
}

// 证据区较矮时，时刻切片只留主数据一行：气象、动环、5 分钟点数这类背景数据收进"展开"，
// 把高度让给时间线带和曲线，切片也不会被挤出可视区。阈值取"时间线带最矮 144px + 曲线像样的
// 170px + 三行切片 62px"：矮于它，三行切片就会把曲线压到最矮。
const COMPACT_EVIDENCE_HEIGHT = 376
const evidenceRef = ref(null)
const compactEvidence = ref(false)
const sliceExpanded = ref(false)
const sliceCollapsed = computed(() => compactEvidence.value && !sliceExpanded.value)
let evidenceObserver = null
// 证据区随详情视图创建与销毁（v-if），列表态挂载时它还不存在：等元素出现再挂观察器
watch(evidenceRef, (element, previous) => {
  if (!element) return
  evidenceObserver ||= new ResizeObserver(([entry]) => {
    // 页签切走时证据区不显示（高度为 0），这时不改判定
    if (entry.contentRect.height > 0) compactEvidence.value = entry.contentRect.height < COMPACT_EVIDENCE_HEIGHT
  })
  if (previous) evidenceObserver.unobserve(previous)
  evidenceObserver.observe(element)
}, { immediate: true })
onBeforeUnmount(() => evidenceObserver?.disconnect())

// 节点前后的 5 分钟曲线：全量序列按节点对应的时间范围截取（见 nodeFocus）。
const nodeMinute = computed(() => {
  const node = selectedNode.value
  if (!node || !fiveMinuteHasData.value) return null
  const focus = nodeFocus(node)
  const bundle = buildFiveMinuteSeries(fiveMinuteData.value, {
    selected: fiveMinuteActiveGroup.value,
    target: entry.value.pollutant,
    colorMap: fiveMinuteColorMap.value,
    mode: 'full',
  })
  if (!bundle.series.length) return { focus, series: [] }
  return {
    focus,
    series: bundle.series.map(item => ({
      ...item,
      points: item.points.filter(point => {
        const time = toTime(point.time)
        return time !== null && time >= focus.start && time <= focus.end
      }),
    })),
  }
})
const minuteWindowText = computed(() => {
  const focus = nodeMinute.value?.focus
  if (!focus) return ''
  return fmtDay(focus.start) === fmtDay(focus.end)
    ? `${fmtDay(focus.start)} ${fmtClock(focus.start)}~${fmtClock(focus.end)}`
    : fmtSpanFull(focus.start, focus.end)
})

// 核验项按结果分组：不通过、不确定在前；通过的整组折叠，只留一行计数。
const CHECK_GROUPS = [['fail', '不通过'], ['uncertain', '不确定 / 待补证'], ['pass', '通过'], ['not_applicable', '不适用']]
const checkGroups = computed(() => CHECK_GROUPS
  .map(([key, label]) => ({ key, label, items: (judgment.value?.checks || []).filter(check => check.status === key) }))
  .filter(group => group.items.length))
const checkAlertCount = computed(() => (judgment.value?.checks || [])
  .filter(check => check.status === 'fail' || check.status === 'uncertain').length)
const checkChipClass = status => ({ pass: 'ok', fail: 'bad' }[status] || 'neutral')
const reviewBasisText = computed(() => (judgment.value?.review_basis || []).join('、') || '未列明')

const tabs = computed(() => [
  { key: 'evidence', label: '事件脉络' },
  // 工作台只剩事件脉络：核验项、AI 梳理不显示，「其他证据」也下线——小时曲线/互证/同域对照/
  // 气象（风速风向、温湿压）/5 分钟曲线/告警/质控都在时间线上，原始工单与附件在左栏。
  // 核验项与完整证据清单在任务调度中心的独立详情里看
  ...(hosted ? [] : [{
    key: 'checks', label: '核验项',
    badge: checkAlertCount.value ? `${checkAlertCount.value} 项需关注` : '', alert: checkAlertCount.value > 0,
  }]),
  ...(hosted ? [] : [{ key: 'narrative', label: 'AI 梳理', badge: judgment.value ? '' : '未研判', alert: false }]),
  ...(hosted ? [] : [{ key: 'sources', label: '其他证据' }]),
])

const sourceState = status => (status === 'success' ? 'ok' : (status === 'failed' || status === 'partial' ? 'warn' : 'empty'))
const sourceAnchors = computed(() => [
  ...evidenceSections.value.map(source => ({ key: source.key, label: source.label, state: sourceState(source.status) })),
  { key: 'operations', label: '操作记录', state: operations.value.length ? 'ok' : 'empty' },
])

// 「其他证据」页里的来源导航：页签内滚动到对应来源；给了 key（某个质控任务）时滚到那一张卡片。
function scrollToSource(key, anchor = null) {
  const container = sourcesPageRef.value
  const target = (anchor && document.getElementById(`wor-qc-${anchor}`)) || document.getElementById(`wor-section-${key}`)
  if (!container || !target) return
  const offset = target.getBoundingClientRect().top - container.getBoundingClientRect().top
  container.scrollTo({ top: Math.max(0, container.scrollTop + offset - 44), behavior: 'smooth' })
}

const attachmentUrls = ref({})
// 下载成功但取文件失败的附件：卡片上写"加载失败"，不再显示成已就绪
const attachmentFailures = ref(new Set())
const previewUrl = ref(null)
// 竖长的附件（手机截图的工作汇报、文档扫描）：缩到一屏高后字看不清，改为放宽后上下滚动
const previewTall = ref(false)
// 缩略图已经解码过同一张图时，大图的 load 会在监听挂上之前就触发：挂载时直接量一次
function measurePreview(image) {
  if (image?.complete && image.naturalWidth) {
    previewTall.value = image.naturalHeight > image.naturalWidth * 1.25
  }
}

// 平台序列化残留（如 wo.stationCode = System.Collections.Generic.List`1[System.String]）不展示。
const SERIALIZER_NOISE = /^System\./
// 平台时间串统一成 "YYYY-MM-DD HH:mm:ss"（去掉 T 与毫秒），与平台页面显示一致。
const ISO_TIME = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$/

function factValue(value) {
  if (typeof value === 'boolean') return value ? '是' : '否'
  const text = String(value)
  const time = text.match(ISO_TIME)
  if (time) return `${time[1]} ${time[2].length === 5 ? `${time[2]}:00` : time[2]}`
  return woValueLabel(text)
}

function scalarFacts(source, excludeKeys = []) {
  if (!source || typeof source !== 'object') return []
  return Object.entries(source)
    .filter(([key, value]) => !excludeKeys.includes(key)
      && value != null && value !== '' && ['string', 'number', 'boolean'].includes(typeof value)
      // 有 *Str 中文字段时丢弃同名的枚举原值字段（orderType/orderStatus…）
      && !(WO_RAW_ENUM_KEYS.has(key) && source[`${key}Str`] != null))
    .map(([key, value]) => ({ key, label: woDetailLabel(key), value: factValue(value) }))
    .filter(item => item.label && !SERIALIZER_NOISE.test(item.value))
}

// 流程节点：详单里的 currentPoint / prevPoint 是节点 GUID，按 workFlowInfo.stepList 的
// guid→taskName 映射成平台页面显示的中文节点名。
const workflowNodeNames = computed(() => Object.fromEntries(
  (workOrderData.value.workFlowInfo?.stepList || [])
    .filter(step => step?.guid)
    .map(step => [String(step.guid), String(step.taskName || '').trim()])
    .filter(([, name]) => name)))

// 源平台详单结构：data.order（清单条目）+ data.wo（详单主表）；主表优先，清单补缺
const woFacts = computed(() => {
  const data = workOrderData.value
  const merged = { ...(data.order || {}), ...(data.wo || {}) }
  const nodes = workflowNodeNames.value
  const currentPoint = merged.currentPointName || nodes[String(merged.currentPoint || '')] || ''
  const prevPoint = nodes[String(merged.prevPoint || '')] || ''
  const resolved = [
    currentPoint ? { key: 'currentPointName', label: '当前节点', value: currentPoint } : null,
    prevPoint ? { key: 'prevPoint', label: '上一节点', value: prevPoint } : null,
  ].filter(Boolean)
  return [...resolved, ...scalarFacts(merged, ['currentPoint', 'prevPoint', 'currentPointName', 'stationCode'])]
    .sort((left, right) => {
      const leftIndex = WO_FIELD_ORDER.indexOf(left.key)
      const rightIndex = WO_FIELD_ORDER.indexOf(right.key)
      if (leftIndex >= 0 || rightIndex >= 0) {
        return (leftIndex < 0 ? WO_FIELD_ORDER.length : leftIndex)
          - (rightIndex < 0 ? WO_FIELD_ORDER.length : rightIndex)
      }
      return left.label.localeCompare(right.label, 'zh-Hans')
    })
    .slice(0, 32)
})

// 工作台左栏「原始工单」的兜底字段集：与运维平台详单同源，先滤掉编码类字段与"标题"，
// 再由下方 extraOrderFacts 滤掉复制平台版式时已展示的字段，收进"其他信息"。
const orderFacts = computed(() => woFacts.value.filter(field =>
  !['workingOrderCode', 'workOrderCode', 'orderCode', 'orderNo', 'workOrderNo'].includes(field.key)
  && !/工单(号|编码)/.test(field.label)
  && field.label !== '标题'))

// 运维平台详情页「工单信息」分区（FaultOrder.vue 同款行名与行序）：工单号/站点/建单时间/建单人/工单内容/工单状态；
// 工单标题在左栏顶部只出现一次，平台详情页顶部的大标题（orderTypeStr）缩为居中小标题。
const woMerged = computed(() => ({ ...workOrderData.value.order, ...workOrderData.value.wo }))
const woInfoType = computed(() => {
  const raw = woMerged.value.orderTypeStr || woMerged.value.orderType
  if (raw == null || String(raw).trim() === '') return ''
  const text = factValue(raw)
  return SERIALIZER_NOISE.test(text) ? '' : text
})
const woInfoFacts = computed(() => {
  const data = woMerged.value
  const station = [data.province, data.city, data.stationName || data.siteName]
    .map(part => String(part ?? '').trim()).filter(Boolean)
  const rows = [
    { key: 'workingOrderCode', label: '工单号', value: data.workingOrderCode },
    { key: 'station', label: '站点', value: [...new Set(station)].join(' - ') || entry.value.site_name || '' },
    { key: 'createTime', label: '建单时间', value: data.createTime },
    { key: 'createUserName', label: '建单人', value: data.createUserName },
    { key: 'orderContent', label: '工单内容', value: data.orderContent },
    { key: 'orderStatus', label: '工单状态', value: data.orderStatusStr || data.orderStatus || data.statusStr },
  ]
  return rows
    .filter(row => row.value != null && String(row.value).trim() !== '')
    .map(row => ({ ...row, value: factValue(row.value) }))
    .filter(row => !SERIALIZER_NOISE.test(row.value))
})

// 故障现象行照运维平台放在「故障设备」分区末尾（本项目标签表把 otherContent 登记为"补充内容"，此处按平台行名显示）
const woSymptomFact = computed(() => {
  const value = woMerged.value.otherContent
  if (value == null || String(value).trim() === '') return null
  const text = factValue(value)
  return SERIALIZER_NOISE.test(text) ? null : { key: 'otherContent', label: '故障现象', value: text }
})

// 复制平台版式已覆盖的字段不再进「其他信息」，避免重复
const WO_COPIED_FACT_KEYS = new Set([
  'workingOrderCode', 'workOrderCode', 'orderCode', 'orderNo', 'workOrderNo', 'orderTitle',
  'orderType', 'orderTypeStr', 'createTime', 'createUserName', 'orderContent',
  'orderStatus', 'orderStatusStr', 'statusStr',
  'province', 'city', 'stationName', 'stationCode', 'stationCodeStr', 'siteName',
  'otherContent', 'currentPoint', 'prevPoint', 'currentPointName',
])
const extraOrderFacts = computed(() => orderFacts.value.filter(field => !WO_COPIED_FACT_KEYS.has(field.key)))

const deviceSections = computed(() => Object.entries(DEVICE_SECTION_LABELS)
  .map(([key, label]) => ({ key, label, entries: scalarFacts(workOrderData.value[key]).slice(0, 12) }))
  .filter(section => section.entries.length))

// 流程节点：stepList 是工作流定义（status/ createTime 都是模板信息，不能当进度与时间用），
// 进度按 details 里的 processStep 是否已处理判断，当前节点取 order.currentPointFormCode。
// 步骤条按运维平台详情页展示：图标按 formCode 选（work-icon1~4 与平台同源），处理人/时间取 details。
const STEP_ICON_BY_FORM = { CreateOrder: 1, FaultProcess: 2, FaultReview: 3, FaultApprove: 4 }
const woSteps = computed(() => {
  const data = workOrderData.value
  const steps = data.workFlowInfo?.stepList || []
  const currentNodeCode = String(data.order?.currentPointFormCode || data.wo?.currentPointFormCode || '').trim()
  const processedAt = new Map()
  const processedBy = new Map()
  ;(data.details || []).forEach(row => {
    const code = String(row?.processStep || '').trim()
    if (!code) return
    const time = row.processTimeStr || row.processEdtTime || row.processSdtTime || ''
    if (!processedAt.has(code) || String(time) > String(processedAt.get(code))) {
      processedAt.set(code, time)
      processedBy.set(code, String(row.processUserName || row.handlerName || row.userName || '').trim())
    }
  })
  return steps
    .map((step, index) => {
      const code = String(step?.formCode || '').trim()
      const done = processedAt.has(code)
      const active = !done && code && code === currentNodeCode
      return {
        name: String(step?.taskName || step?.name || '').trim(),
        icon: STEP_ICON_BY_FORM[code] || Math.min(index + 1, 4),
        user: processedBy.get(code) || '',
        statusText: done ? '已完成' : (active ? '进行中' : '待处理'),
        statusKey: done ? 'ok' : (active ? 'info' : 'pending'),
        time: done ? processedAt.get(code) : '',
      }
    })
    .filter(step => step.name)
})

const woDetails = computed(() => (workOrderData.value.details || [])
  .map(row => {
    if (!row || typeof row !== 'object') return null
    const pick = keys => keys.map(key => row[key]).find(value => value != null && value !== '') || ''
    return {
      time: pick(DETAIL_TIME_KEYS),
      user: pick(DETAIL_USER_KEYS),
      content: pick(DETAIL_CONTENT_KEYS),
      step: pick(DETAIL_STEP_KEYS),
    }
  })
  .filter(item => item && (item.content || item.time || item.user || item.step)))
const filingDetails = computed(() => woDetails.value.filter(item => item.content))

const woAttachments = computed(() => (workOrderData.value.attachments || [])
  .map((attachment, index) => {
    const name = String(attachment?.fileName || `附件 ${index + 1}`)
    const type = String(attachment?.content_type || '')
    // 平台把图片附件的类型写成 application/jpg 这类非 image/ 值，图片与否主要看扩展名
    const isImage = type.startsWith('image/')
      || /\.(png|jpe?g|jfif|gif|bmp|webp)$/i.test(name)
    return {
      index,
      name,
      type,
      // 平台附件自带 functionCode/typeCode（FaultProcess/FaultReview/FaultApprove），按步骤挂附件表用
      typeCode: String(attachment?.typeCode || attachment?.type_code || ''),
      status: attachmentFailures.value.has(index) ? 'load_failed' : (attachment?.download_status || 'pending'),
      isImage,
      size: attachment?.size_bytes || 0,
      url: attachmentUrls.value[index] || null,
    }
  }))

// 步骤处理章节（平台 FaultStepList）：证据包里 stepList 通常只有任务定义、没有 orderDetailDto
//（灌南单实测全为空），所以以工单流转记录 details 为主还原每个步骤的提交内容，stepList 的
// orderDetailDto 存在时只补充 details 没有的字段（处理方式、远程处理、更换时间等）。
// 故障处理看处理说明，审核/审批看是否通过与审核说明（平台对灌南单未回审核意见文本），
// 处理人/时间取该步骤记录，附件按步骤码挂（attachment.typeCode = details[].processStep）。
const STEP_PROCESS_TYPE_LABELS = { 1: '现场维修', 2: '返厂维修', 3: '换回原机', 4: '其他' }
const woStepSections = computed(() => {
  const details = workOrderData.value.details || []
  const detailOf = code => details.find(row => row && code && String(row.processStep || '') === code)
  const sections = []
  const usedRows = new Set()
  const build = (title, formCode, row, dto) => {
    const rows = []
    const push = (label, value) => {
      if (value == null || String(value).trim() === '') return
      rows.push({ key: `${formCode || 'step'}-${rows.length}`, label, value: factValue(value) })
    }
    const fault = dto?.faultDto && typeof dto.faultDto === 'object' ? dto.faultDto : {}
    if (formCode === 'FaultProcess') {
      if (row?.isCancel != null || dto?.isCancel != null) {
        push('是否作废', (row?.isCancel ?? dto?.isCancel) ? '是（工单结束）' : '否')
      }
      if (fault.isRemote != null) push('远程处理', Number(fault.isRemote) ? '是（工单结束）' : '否')
      const processType = dto?.faultProcessType ?? row?.faultProcessType
      if (!Number(fault.isRemote) && processType != null) {
        push('处理方式', STEP_PROCESS_TYPE_LABELS[Number(processType)] || processType)
      }
      push('更换时间', fault.changeTime)
      push('处理说明', row?.submitRemark || dto?.submitRemark || row?.processContent)
    } else if (formCode === 'FaultReview' || formCode === 'FaultApprove') {
      if (row?.isSubmit || dto?.isSubmit) {
        push('是否通过', (row?.processStatus ?? dto?.processStatus) ? '通过' : '不通过')
      }
      push('审核说明', row?.submitRemark || dto?.submitRemark)
    } else {
      push('处理说明', row?.submitRemark || dto?.submitRemark || row?.processContent)
    }
    const submit = row?.isSubmit ? row : (dto?.isSubmit ? dto : null)
    if (submit) {
      push('处理人', submit.processUserName)
      push('处理时间', submit.processTimeStr || submit.processEdtTime)
    }
    const attachments = formCode
      ? woAttachments.value.filter(item => item.typeCode && item.typeCode === formCode)
      : []
    if (!rows.length && !attachments.length) return
    sections.push({ key: String(row?.id || formCode || `step-${sections.length}`), title, rows, attachments })
  }
  // 先按平台步骤顺序；details 里有、stepList 里没有的步骤随后补上，不丢流转记录
  for (const step of (workOrderData.value.workFlowInfo?.stepList || [])) {
    const formCode = String(step?.formCode || '')
    if (!formCode || formCode === 'CreateOrder') continue
    const dto = step?.orderDetailDto && typeof step.orderDetailDto === 'object' ? step.orderDetailDto : null
    const row = detailOf(formCode)
    if (!row && !dto) continue
    if (row) usedRows.add(row)
    build(String(dto?.processStepName || step.taskName || row?.processStepName || '').trim() || formCode, formCode, row, dto)
  }
  for (const row of details) {
    if (!row || usedRows.has(row)) continue
    const formCode = String(row.processStep || '')
    const title = String(row.processStepName || '').trim()
    if (!title || formCode === 'CreateOrder') continue
    build(title, formCode, row, null)
  }
  return sections
})

// 日志表（平台 OrderLogs）：details 行完整字段——序号/步骤/处理人/开始时间/结束时间/说明/处理状态/超时信息
const woLogs = computed(() => (workOrderData.value.details || [])
  .map((row, index) => {
    if (!row || typeof row !== 'object') return null
    const pick = keys => keys.map(key => row[key]).find(value => value != null && value !== '') || ''
    const log = {
      index: index + 1,
      step: pick(DETAIL_STEP_KEYS),
      user: pick(DETAIL_USER_KEYS),
      start: pick(['processSdtTime', 'sdtTime', 'createTime']),
      end: pick(['processEdtTime', 'edtTime']),
      remark: pick(DETAIL_CONTENT_KEYS),
      // 审核/审批步骤看通过与否，其他步骤（建单、故障处理）只说明已提交
      status: row.isSubmit ? (/Review|Approve/.test(String(row.processStep || '')) ? (row.processStatus ? '通过' : '不通过') : '已提交') : '',
      over: pick(['overRemark']),
    }
    if (!log.step && !log.user && !log.remark && !log.start && !log.end) return null
    return log
  })
  .filter(Boolean))

// 步骤章节已挂过的附件不再在整单附件块里重复
const orphanAttachments = computed(() => {
  const grouped = new Set(woStepSections.value.flatMap(section => section.attachments.map(item => item.index)))
  return woAttachments.value.filter(item => !grouped.has(item.index))
})

let attachmentLoadSeq = 0
function releaseAttachmentUrls() {
  ++attachmentLoadSeq
  Object.values(attachmentUrls.value).forEach(url => URL.revokeObjectURL(url))
  attachmentUrls.value = {}
  attachmentFailures.value = new Set()
  previewUrl.value = null
  previewTall.value = false
}

async function loadAttachmentUrls(code, seq) {
  releaseAttachmentUrls()
  const attachmentSeq = attachmentLoadSeq
  const attachments = workOrderData.value.attachments || []
  if (!attachments.length) return
  const urls = {}
  const failed = new Set()
  await Promise.all(attachments.map(async (attachment, index) => {
    if (attachment?.download_status !== 'success') return
    try {
      urls[index] = await fetchWorkOrderReviewAttachmentUrl(code, index)
    } catch {
      // 单个附件加载失败不阻断整体展示，卡片标出"加载失败"
      failed.add(index)
    }
  }))
  if (seq !== openDetailSeq || attachmentSeq !== attachmentLoadSeq) {
    Object.values(urls).forEach(url => URL.revokeObjectURL(url))
    return
  }
  attachmentUrls.value = urls
  attachmentFailures.value = failed
}

const statusClass = status => ({
  '已归档': 'st-ok',
  '待归档': 'st-info',
  '已通过': 'st-ok',
  '待增量研判': 'st-warn',
  '增量研判中': 'st-warn',
  '增量研判失败': 'st-bad',
  '已退回': 'st-bad',
  '待补证': 'st-warn',
  '处置中': 'st-warn',
  '待审核': 'st-info',
}[status] || 'st-info')

function pad(value) {
  return String(value).padStart(2, '0')
}

function shortTime(value) {
  const text = String(value || '')
  return text.length >= 16 ? text.slice(5, 16) : text
}

// 步骤条日期用短格式（MM-DD HH:mm），完整时间在处理过程里有
function shortStepDate(value) {
  const parsed = new Date(value)
  if (!Number.isFinite(parsed.getTime())) return String(value)
  return `${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
}

function formatTime(value) {
  if (!value) return '—'
  const parsed = new Date(value)
  if (!Number.isFinite(parsed.getTime())) return String(value).slice(0, 16)
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
}

async function loadOrders() {
  listLoading.value = true
  actionError.value = ''
  try {
    const payload = await listWorkOrderReviews({
      keyword: keyword.value || undefined,
      status: statusFilter.value || undefined,
      start_date: startDate.value || undefined,
      end_date: endDate.value || undefined,
      limit: PAGE_SIZE,
      offset: (page.value - 1) * PAGE_SIZE,
    })
    orders.value = payload.orders || []
    statuses.value = payload.statuses || []
    total.value = payload.total ?? orders.value.length
  } catch (error) {
    actionError.value = error.message
  } finally {
    listLoading.value = false
  }
}

function applyFilters() {
  page.value = 1
  loadOrders()
}

function resetFilters() {
  keyword.value = ''
  statusFilter.value = ''
  startDate.value = ''
  endDate.value = ''
  applyFilters()
}

function changePage(target) {
  if (target < 1 || target > totalPages.value || target === page.value) return
  page.value = target
  loadOrders()
}

async function fetchSource(code, name) {
  try {
    return await getWorkOrderReviewSource(code, name)
  } catch (error) {
    return { source: name, status: 'failed', summary: error?.message || '证据获取失败，请重试。', data: null }
  }
}

async function loadDetailSources(code, payload, seq, isCurrent = () => seq === openDetailSeq) {
  const names = Object.keys(SECTION_LABELS).filter(name => payload.index?.sources?.[name])
  const sources = await Promise.all(names.map(async name => [name, await fetchSource(code, name)]))
  if (!isCurrent()) return
  sourceCache.value = Object.fromEntries(sources)
  // 附件后台读取，不延迟首屏。
  void loadAttachmentUrls(code, seq)
}

async function retrySource(name) {
  const code = selectedCode.value
  if (!code || retryingSourceKeys.value.includes(name)) return
  retryingSourceKeys.value = [...retryingSourceKeys.value, name]
  const nextCache = { ...sourceCache.value }
  delete nextCache[name]
  sourceCache.value = nextCache
  const seq = openDetailSeq
  try {
    const source = await fetchSource(code, name)
    if (seq === openDetailSeq) sourceCache.value = { ...sourceCache.value, [name]: source }
  } finally {
    if (seq === openDetailSeq) retryingSourceKeys.value = retryingSourceKeys.value.filter(key => key !== name)
  }
}

// 切换工单或离开时，让旧详情、证据及反馈响应失效。
let openDetailSeq = 0
let refreshSeq = 0
let refreshInFlight = false
let detailTimer
const refreshError = ref('')

function validateDetail(payload, code) {
  if (payload?.entry?.working_order_code !== code || !payload.index) throw new Error('工单详情与当前工单不匹配。')
  return payload
}

async function openDetail(code) {
  const seq = ++openDetailSeq
  selectedCode.value = code
  detail.value = null
  sourceCache.value = {}
  releaseAttachmentUrls()
  expandedQcKeys.value = []
  expandedSourceKeys.value = []
  weatherPollutant.value = ''
  fiveMinuteMode.value = 'handling'
  fiveMinutePollutant.value = ''
  fiveMinuteFlaggedOnly.value = false
  activeTab.value = 'evidence'
  activeChart.value = ''
  sliceTime.value = null
  hoverTime.value = null
  retryingSourceKeys.value = []
  blockedFeedback.value = null
  awaitingFreshDetail.value = false
  refreshInFlight = false
  feedbackError.value = ''
  refreshError.value = ''
  actionError.value = ''
  detailLoading.value = true
  try {
    if (hosted) await waitForWorkOrderFeedback(code)
    if (seq !== openDetailSeq) return
    const payload = validateDetail(await getWorkOrderReview(code), code)
    if (seq !== openDetailSeq) return
    detail.value = payload
    await loadDetailSources(code, payload, seq)
  } catch (error) {
    if (seq !== openDetailSeq) return
    detail.value = null
    actionError.value = error.message
  } finally {
    if (seq === openDetailSeq) detailLoading.value = false
  }
}

// 轮询只读索引与状态。证据索引有变化时才重取分文件，保留时间线与当前页签。
async function refreshCurrentDetail() {
  const code = selectedCode.value
  if (!code || !detail.value || detailLoading.value || feedbackBusy.value || refreshInFlight) return
  const seq = openDetailSeq
  const request = ++refreshSeq
  const isCurrent = () => seq === openDetailSeq && request === refreshSeq
  refreshInFlight = true
  try {
    const payload = validateDetail(await getWorkOrderReview(code), code)
    if (!isCurrent()) return
    if (payload.entry.review_id === entry.value.review_id && payload.entry.review_version < entry.value.review_version) return
    if (payload.index.updated_at !== index.value.updated_at
      || JSON.stringify(payload.index.sources) !== JSON.stringify(index.value.sources)) {
      await loadDetailSources(code, payload, seq, isCurrent)
    }
    if (!isCurrent()) return
    if (JSON.stringify(payload) !== JSON.stringify(detail.value)) detail.value = payload
    refreshError.value = ''
  } catch (error) {
    if (isCurrent()) refreshError.value = `工单状态刷新失败：${error.message}`
  } finally {
    if (isCurrent()) refreshInFlight = false
  }
}

async function submitFeedback(shown, verdict, reason) {
  const target = feedbackTarget.value
  if (!hosted || !props.feedbackEnabled || !target || !shown || feedbackBusy.value || awaitingFreshDetail.value) return
  if (target.code !== shown.code || target.review_id !== shown.review_id || target.version !== shown.version) return
  const seq = openDetailSeq
  let body
  try {
    body = workOrderFeedbackBody(target, verdict, reason)
  } catch (error) {
    feedbackError.value = error.message
    return
  }
  // 反馈提交前发出的 GET 即使晚到，也不能回退已确认的状态。
  ++refreshSeq
  refreshInFlight = false
  awaitingFreshDetail.value = true
  feedbackError.value = ''
  try {
    const { entry: updated } = await submitWorkOrderReviewFeedback(target.code, body)
    if (seq !== openDetailSeq) return
    if (updated?.working_order_code !== target.code) throw new Error('反馈响应与当前工单不匹配。')
    detail.value = { ...detail.value, entry: updated }
    emit('feedback-saved')
  } catch (error) {
    if (seq !== openDetailSeq) return
    feedbackError.value = error.message
    if (error.status === 409) {
      blockedFeedback.value = target
      emit('feedback-saved')
    }
  } finally {
    if (seq === openDetailSeq) {
      await refreshCurrentDetail()
      if (seq === openDetailSeq) awaitingFreshDetail.value = false
    }
  }
}

onMounted(() => {
  if (hosted) detailTimer = setInterval(() => {
    if (!document.hidden) void refreshCurrentDetail()
  }, 3_000)
})
onBeforeUnmount(() => {
  ++openDetailSeq
  clearInterval(detailTimer)
  releaseAttachmentUrls()
})

// 刷新当前视图：详情态重取当前工单证据包，列表态刷新工单清单
function refreshView() {
  if (selectedCode.value) openDetail(selectedCode.value)
  else loadOrders()
}

function backToList() {
  if (props.listReturnCloses) {
    emit('close')
    return
  }
  ++openDetailSeq
  selectedCode.value = null
  detail.value = null
  releaseAttachmentUrls()
  loadOrders()
}

watch(() => props.workspaceCommand, command => {
  const code = command?.working_order_code
  if (!code) return
  if (code === selectedCode.value && detail.value) return
  openDetail(String(code))
}, { immediate: true })

if (!hosted && !selectedCode.value) loadOrders()
</script>

<style scoped>
.wor-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-muted);
  color: var(--text-1);
  font-size: var(--text-size-sm);
}

.wor-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  min-height: var(--panel-header-h);
  padding: var(--space-2) var(--space-4);
  border-bottom: 1px solid var(--border-1);
  background: var(--bg-container);
}

.wor-title h3 {
  margin: 0;
  font-size: var(--text-size-lg);
  font-weight: var(--font-weight-semibold);
  line-height: var(--line-height-title);
  color: var(--text-1);
}

.wor-title p {
  margin: 2px 0 0;
  font-size: var(--text-size-xs);
  color: var(--text-3);
}

.wor-header-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

/* 按钮：默认 / hover / active / disabled 四态 + focus-visible */
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--space-1);
  min-height: var(--control-h-md);
  padding: 0 var(--space-3);
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--text-size-sm);
  line-height: var(--line-height-compact);
  cursor: pointer;
  white-space: nowrap;
  transition: color var(--transition-base), background var(--transition-base), border-color var(--transition-base);
}

.btn:hover:not(:disabled) {
  color: var(--color-primary);
  border-color: var(--color-primary);
}

.btn:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.btn:disabled {
  background: var(--bg-disabled);
  border-color: var(--border-3);
  color: var(--text-disabled);
  cursor: not-allowed;
}

.btn--primary {
  background: var(--color-primary);
  border-color: var(--color-primary);
  color: var(--bg-container);
}

.btn--primary:hover:not(:disabled) {
  background: var(--color-primary-hover);
  border-color: var(--color-primary-hover);
  color: var(--bg-container);
}

.btn--primary:active:not(:disabled) {
  background: var(--color-primary-active);
  border-color: var(--color-primary-active);
}

.btn--danger {
  background: var(--color-danger);
  border-color: var(--color-danger);
  color: var(--bg-container);
}

.btn--danger:hover:not(:disabled) {
  background: var(--color-danger-hover);
  border-color: var(--color-danger-hover);
  color: var(--bg-container);
}

.btn--text {
  padding: 0 var(--space-2);
  border-color: transparent;
  background: transparent;
  color: var(--text-2);
}

.btn--text:hover:not(:disabled) {
  color: var(--color-primary);
  background: var(--color-primary-bg);
  border-color: transparent;
}

.close-btn .icon {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
}

.wor-banners {
  display: grid;
  gap: var(--space-1);
  padding: var(--space-2) var(--space-4) 0;
}

.action-error {
  margin: 0;
  font-size: var(--text-size-xs);
  color: var(--color-danger);
}

.action-message {
  margin: 0;
  font-size: var(--text-size-xs);
  color: var(--color-success);
}

.wor-list-view,
.wor-detail-view {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-3) var(--space-4) var(--space-5);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.wor-detail-view {
  overflow: hidden;
}
.wor-detail-view.is-workbench {
  gap: 7px;
  padding: 9px 16px 11px;
}
/* 拖分割线调左栏宽度期间：全局十字光标并禁止选中文本（同骨架 is-dragging） */
.wor-detail-view.is-pane-dragging {
  user-select: none;
  cursor: col-resize;
}
/* 工作台两栏：左侧原始工单、右侧事件脉络。非 hosted 时两层容器 display:contents，不影响独立详情 */
.wor-panes, .wor-main-pane { display: contents; }
.wor-panes.is-hosted {
  display: flex;
  flex: 1;
  min-height: 0;
  gap: 0;
}
.wor-panes.is-hosted .wor-main-pane {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  min-height: 0;
  /* 分割线拖拽柄占 4px，这里留 10px：与柄合计 14px，保持原左右栏间距 */
  padding-left: 10px;
}
.wor-order-pane {
  display: flex;
  /* 宽度由内联 flex-basis 提供（默认 500，可拖拽调整，见 jiangsuWorkOrderReviewPaneWidth.js） */
  flex: 0 0 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}
/* 页签行右端的 AI 建议与状态（不单独占行） */
.wor-tab-meta { margin-left: auto; display: inline-flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 6px; min-width: 0; }
.wor-order-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px 14px;
  border: 1px solid var(--border-2, #e2e8f0);
  border-radius: 10px;
  background: var(--bg-container);
}
.wor-order-title {
  margin: 0 0 8px;
  font-size: 14px;
  line-height: 20px;
  color: var(--text-1);
}
.wor-order-facts { margin: 0; }
.wor-order-facts dt {
  margin-top: 8px;
  color: var(--text-3);
  font-size: 12px;
}
.wor-order-facts dd {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 19px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.wor-order-section { margin: 0; }
/* —— 运维平台故障工单详情版式（FaultOrder.vue 1000px 版适配 330px 窄栏）—— */
/* 步骤条：平台 working-order-step 的节点圆标与连接线；已处理/进行中彩色，未处理灰显 */
.wor-wo-step {
  display: flex;
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
  user-select: none;
}
.wor-wo-step-item {
  position: relative;
  display: flex;
  flex: 1;
  justify-content: center;
  text-align: center;
  opacity: 0.4;
  filter: grayscale(100%);
}
.wor-wo-step-item.is-done { opacity: 1; filter: grayscale(0); }
.wor-wo-step-item::before,
.wor-wo-step-item::after {
  content: '';
  position: absolute;
  top: 16px;
  width: calc(50% - 33px);
  height: 2px;
  background-color: #3d95f2;
}
.wor-wo-step-item::before { left: 0; }
.wor-wo-step-item::after { right: 0; }
.wor-wo-step-item:first-child::before,
.wor-wo-step-item:last-child::after { display: none; }
.wor-wo-step-inner {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 66px;
}
.wor-wo-step-icon {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background-color: #3d95f2;
  background-size: cover;
}
.wor-wo-step-icon.is-icon1 { background-image: url('../../assets/workorder/work-icon1.png'); }
.wor-wo-step-icon.is-icon2 { background-image: url('../../assets/workorder/work-icon2.png'); }
.wor-wo-step-icon.is-icon3 { background-image: url('../../assets/workorder/work-icon3.png'); }
.wor-wo-step-icon.is-icon4 { background-image: url('../../assets/workorder/work-icon4.png'); }
.wor-wo-step-title {
  margin-top: 2px;
  font-size: 11px;
  font-weight: bold;
  line-height: 15px;
  color: var(--text-1);
  white-space: nowrap;
}
.wor-wo-step-sub {
  max-width: 66px;
  font-size: 10px;
  line-height: 13px;
  color: var(--text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wor-wo-step-sub.is-date { color: var(--text-3); }
.wor-wo-step-sub.is-doing { color: #3d95f2; }
/* 平台详情页顶部的大标题（工单类型）在窄栏缩为居中小标题 */
.wor-wo-maintitle { margin: 8px 0 0; text-align: center; font-size: 13px; color: var(--text-2); }
/* 分区标题：平台 working-order-title 的蓝色左竖条样式 */
.wor-wo-heading {
  height: 16px;
  margin: 14px 0 8px;
  padding-left: 12px;
  font-size: 13px;
  line-height: 16px;
  font-weight: bold;
  color: var(--text-1);
  border-left: 5px solid #488fff;
}
/* 字段行：平台 working-order-content 的「标签两端对齐＋：」同行行式 */
.wor-order-facts.is-rows { padding-left: 2px; }
.wor-order-fact {
  display: flex;
  align-items: flex-start;
  margin-top: 6px;
  font-size: 12px;
  line-height: 18px;
}
.wor-order-fact dt {
  /* 64px 放得下 4 字标签＋全角冒号不折行；两端对齐是平台 order-text 的行式 */
  flex: 0 0 64px;
  margin-top: 0;
  color: var(--text-2);
  text-align: justify;
  text-align-last: justify;
}
.wor-order-fact dt::after { content: '：'; }
.wor-order-fact dd {
  flex: 1;
  min-width: 0;
  margin: 0;
  color: var(--text-1);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
/* 日志表：平台 working-order-table（表头 #e3effc、边框 #becad7）；窄栏放不下时横向滑动 */
.wor-wo-table-wrap {
  margin-top: 2px;
  overflow-x: auto;
}
.wor-wo-table {
  width: 100%;
  min-width: 620px;
  border-collapse: collapse;
  font-size: 12px;
  line-height: 18px;
  color: var(--text-1);
}
.wor-wo-table th,
.wor-wo-table td {
  padding: 4px 6px;
  border: 1px solid #becad7;
  text-align: center;
  vertical-align: top;
}
.wor-wo-table th {
  background: #e3effc;
  font-weight: bold;
  white-space: nowrap;
}
/* 单元格不换行：列宽由内容撑开，超出部分交给外层横向滑条 */
.wor-wo-table td { white-space: nowrap; }
.wor-wo-table td.is-text { min-width: 120px; text-align: left; white-space: normal; word-break: break-all; }
.is-workbench .detail-header { align-items: center; }
.is-workbench .detail-heading {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  min-width: 0;
  gap: 8px;
}
.is-workbench .status-badge { flex: none; }
.is-workbench .detail-heading h3 {
  flex: 0 1 auto;
  min-width: 0;
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 时间线视图：标题行 → 页签 → 时间线图；独立详情沿用原摘要条 */
.tl-summary { flex: none; }
.tl-summary :deep(.review-summary) { margin: 0; }
.is-workbench .tl-summary,
.fault-review-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.fault-review-site { flex: none; max-width: 40%; overflow: hidden; color: var(--text-3); font-size: var(--text-size-xs); text-overflow: ellipsis; white-space: nowrap; }
/* 原因文字占需要的宽度，放不下才省略；「完整意见」紧跟其后 */
.fault-review-summary { flex: 0 1 auto; }
.fault-review-suggestion {
  flex: none;
  padding: 2px 7px;
  border-radius: 4px;
  background: var(--bg-container);
  color: var(--text-2);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}
.fault-review-suggestion.is-approve { background: #e5f3f7; color: #1a6582; }
.fault-review-suggestion.is-reject { background: #fcece9; color: #a52e2a; }
.fault-review-suggestion.is-needs_evidence,
.fault-review-suggestion.is-needs_action { background: #fff3d9; color: #875509; }
.fault-review-summary > p {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  margin: 0;
  color: var(--text-2);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.fault-review-summary > button { flex: none; }
.fault-filing-facts { display: grid; gap: 9px; margin: 0 0 12px; }
.fault-filing-facts dt { margin-bottom: 2px; color: var(--text-3); }
.fault-filing-facts dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.fault-filing-section { margin-bottom: 10px; }
.fault-filing-section h4 { margin: 0 0 5px; font-size: 13px; }
.fault-filing-section .history-list span { white-space: pre-wrap; overflow-wrap: anywhere; }

/* 页签行：左边是页签，右边（仅"事件脉络"页）是时间线带里颜色与形状的图例 */
.tl-tabbar {
  display: flex;
  flex: none;
  align-items: center;
  border-bottom: 1px solid var(--border-2);
}

.tl-tabs {
  display: flex;
  min-width: 0;
  gap: 2px;
}

.tl-tab {
  height: 30px;
  padding: 0 12px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--text-size-sm);
  cursor: pointer;
}

.tl-tab:hover {
  color: var(--color-primary);
}

.tl-tab.is-active {
  color: var(--color-primary);
  font-weight: var(--font-weight-semibold);
  box-shadow: inset 0 -2px 0 var(--color-primary);
}

.tl-tab em {
  margin-left: 5px;
  padding: 0 6px;
  border-radius: var(--radius-pill, 999px);
  background: var(--bg-muted);
  color: var(--text-3);
  font-size: var(--text-size-xs);
  font-style: normal;
  font-weight: 400;
}

.tl-tab em.is-alert {
  background: var(--color-warning-bg, #fff7e6);
  color: var(--color-warning-text, #ad6800);
}

.tl-legend {
  display: inline-flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  margin-left: auto;
  padding-right: 8px;
  color: var(--text-3);
  font-size: var(--text-size-xs);
  white-space: nowrap;
}
.tl-legend > i { margin-left: 10px; }
.tl-legend > i:first-child { margin-left: 0; }
.tl-legend-dot,
.tl-legend-bar { flex: none; background: var(--tone, #94a3b8); }
.tl-legend-dot { width: 8px; height: 8px; border-radius: 50%; }
.tl-legend-bar { width: 14px; height: 5px; border-radius: 2px; }
.tl-legend .tone-pass { --tone: var(--color-success, #1e7f46); }
.tl-legend .tone-fail { --tone: var(--color-danger, #cf1322); }
.tl-legend .tone-process { --tone: #2563c4; }
.tl-legend .tone-exclude { --tone: #d4380d; }
.tl-legend .tone-uncertain { --tone: #d48806; }
.tl-legend .tone-keep { --tone: #389e0d; }

.tl-evidence {
  display: grid;
  flex: 1 1 0%;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 34%);
  min-height: 0;
  overflow: hidden;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md);
  background: var(--bg-container);
}

/* 时间线带按"放得下所有行"向主工作面要高度，空间不够时被压缩到每侧一行加折叠入口，余下都给曲线 */
.tl-time {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
  border-right: 1px solid var(--border-2);
}

/* 时间线带与曲线按大约一半对半分：带的固定开销（两侧轴带、轴线、刻度）约 48px，其余都给卡片行 */
/* 时间线带的高度由组件自己按行数给出（根元素上的 flex），这里不再按百分比定 */
.tl-slice {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 10px;
  margin: 0;
  padding: 4px 8px 5px 12px;
  border-top: 1px solid var(--border-1);
  background: var(--bg-muted);
  color: var(--text-2);
  font-size: var(--text-size-xs);
}

.tl-slice > div {
  display: flex;
  align-items: baseline;
  gap: 5px;
}

.tl-slice dt { color: var(--text-3); }
.tl-slice dd { margin: 0; font-weight: 500; }
.tl-slice-at dd {
  color: var(--text-1);
  font-family: var(--font-mono);
  font-weight: 600;
}
.tl-slice .is-missing dd { color: var(--color-danger); }
.tl-slice.is-empty { color: var(--text-3); }
/* 证据区较矮时收起气象、动环、5 分钟点数这类背景数据，切片保持一行不换行：
   各项不压缩，放不下时只让最长的"同区省控站"省略，右侧的展开入口始终可见 */
.tl-slice.is-collapsed { flex-wrap: nowrap; }
.tl-slice.is-collapsed > .is-secondary { display: none; }
.tl-slice.is-collapsed > div { flex: none; white-space: nowrap; }
.tl-slice.is-collapsed > .is-band { flex: 0 1 auto; min-width: 0; }
.tl-slice.is-collapsed > .is-band dd { overflow: hidden; text-overflow: ellipsis; }
/* 矮屏下展开气象与动环：展开后的两三行盖在曲线底部的横轴上，不把证据区撑出滚动条 */
.tl-slice.is-popover {
  position: absolute;
  z-index: 3;
  right: 0;
  bottom: 0;
  left: 0;
  border-bottom: 0;
  box-shadow: 0 -6px 14px rgba(31, 42, 68, .12);
}
.tl-slice-actions {
  display: inline-flex;
  flex: none;
  align-items: baseline;
  gap: 12px;
  margin-left: auto;
  white-space: nowrap;
}
/* 点过曲线后切片停在点选的小时：给出回到节点时刻的入口 */
.tl-slice-reset {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-primary);
  font: inherit;
  font-size: var(--text-size-xs);
  cursor: pointer;
}

.tl-node {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}

/* 节点面板的标题条：左侧色条取节点类别的颜色（与时间线上的标记同色） */
.tl-node-head {
  --tone: var(--color-primary);
  display: grid;
  flex: none;
  gap: 3px;
  padding: 9px 14px 8px;
  border-bottom: 1px solid var(--border-1);
  border-left: 3px solid var(--tone);
}

.tl-node-head.tone-process { --tone: #2563c4; }
.tl-node-head.tone-pass { --tone: var(--color-success, #1e7f46); }
.tl-node-head.tone-fail { --tone: var(--color-danger, #cf1322); }
.tl-node-head.tone-unknown { --tone: #94a3b8; }
.tl-node-head.tone-exclude { --tone: #d4380d; }
.tl-node-head.tone-uncertain { --tone: #d48806; }
.tl-node-head.tone-keep { --tone: #389e0d; }
.tl-node-head.tone-missing { --tone: #64748b; }

/* 第一行：节点类别与来源在左、时间在右；第二行：节点名称 */
.tl-node-meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 10px;
}
.tl-node-kind { color: var(--text-3); font-size: var(--text-size-xs); white-space: nowrap; }
.tl-node-head strong { color: var(--text-1); font-size: var(--text-size-base); font-weight: var(--font-weight-semibold); }
.tl-node-head time { color: var(--text-2); font-family: var(--font-mono); font-size: 12px; text-align: right; }

.tl-kv {
  display: grid;
  /* 标签列随最长的标签撑开（不少于 72px）："校准仪输出真实值"这类标签不折成两行 */
  grid-template-columns: minmax(72px, max-content) minmax(0, 1fr);
  gap: 8px 10px;
  margin: 0;
  padding: 10px 14px;
}

.tl-kv dt { color: var(--text-3); font-size: var(--text-size-xs); }
.tl-kv dd {
  margin: 0;
  color: var(--text-1);
  font-size: var(--text-size-sm);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.tl-pre { white-space: pre-wrap; }
.tl-inline-muted { margin-left: 6px; color: var(--text-3); font-size: var(--text-size-xs); }
.tl-node-empty { margin: 0; padding: 10px 14px; color: var(--text-3); font-size: var(--text-size-sm); }

.tl-list { margin: 0; padding-left: 18px; }
.tl-list li + li { margin-top: 3px; }

.tl-node-block {
  display: grid;
  gap: 6px;
  padding: 10px 14px;
  border-top: 1px solid var(--border-1);
}
.tl-node-block h5 { margin: 0; color: var(--text-2); font-size: 12px; font-weight: 600; }
.tl-node-block p { margin: 0; color: var(--text-2); font-size: var(--text-size-sm); line-height: 1.6; }
.tl-node-block .link-btn { justify-self: start; }

.tl-source-list {
  display: grid;
  gap: 5px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.tl-source-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-1);
  font-size: var(--text-size-sm);
}
.tl-source-list em { margin-left: auto; color: var(--text-3); font-size: var(--text-size-xs); font-style: normal; }
.tl-source-dot,
.tl-source-nav i {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--text-disabled);
}
.tl-source-dot.st-ok,
.tl-source-nav .st-ok i { background: var(--color-success); }
.tl-source-dot.st-warn,
.tl-source-nav .st-warn i { background: var(--color-warning, #d7a84e); }

.tl-page {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  gap: var(--space-3);
  min-height: 0;
  overflow: auto;
  padding-right: 4px;
}

.tl-page-lead { margin: 0; color: var(--text-3); font-size: var(--text-size-xs); }

/* 核验项分组：左侧色条给出该组的结论色（不通过红、待补证橙、通过绿） */
.tl-check-group {
  flex: none;
  border: 1px solid var(--border-2);
  border-left: 3px solid var(--border-3, #d9d9d9);
  border-radius: var(--radius-md);
  background: var(--bg-container);
}
.tl-check-group.is-fail { border-left-color: var(--color-danger); }
.tl-check-group.is-uncertain { border-left-color: #d48806; }
.tl-check-group.is-pass { border-left-color: var(--color-success); }

.tl-check-group > summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--space-2) var(--space-3);
  color: var(--text-1);
  cursor: pointer;
  list-style: none;
}
.tl-check-group > summary::-webkit-details-marker { display: none; }
.tl-check-group > summary h4 { margin: 0; font-size: var(--text-size-base); font-weight: var(--font-weight-semibold); }
.tl-check-group > summary span { color: var(--text-3); font-size: var(--text-size-xs); }

.tl-check { padding: var(--space-2) var(--space-3); border-top: 1px solid var(--border-1); }
.tl-check header { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.tl-check header strong { color: var(--text-1); font-size: var(--text-size-sm); }
.tl-check-scope { margin-left: auto; color: var(--text-3); font-size: var(--text-size-xs); }
.tl-check p {
  margin: 5px 0 0;
  color: var(--text-2);
  font-size: var(--text-size-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.tl-check-missing { padding: 5px 8px; border-radius: var(--radius-sm); background: var(--color-warning-bg, #fffbe6); color: var(--color-warning-text, #ad6800) !important; }
.tl-check-missing b { margin-right: 8px; font-weight: 600; }

/* 「其他证据」页：来源导航吸顶，点一下在页内滚到对应来源 */
.tl-source-nav {
  position: sticky;
  top: 0;
  z-index: 3;
  display: flex;
  flex: none;
  flex-wrap: wrap;
  gap: 4px;
  padding: 6px 8px;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md);
  background: var(--bg-container);
}

.tl-source-nav button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--border-3);
  border-radius: var(--radius-pill, 999px);
  background: var(--bg-container);
  color: var(--text-2);
  font: inherit;
  font-size: var(--text-size-xs);
  cursor: pointer;
}

.tl-source-nav button:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

/* 质控任务卡片 */
.qc-task-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.qc-task-card {
  display: grid;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
}

.qc-task-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}

.qc-task-title {
  display: grid;
  gap: 2px;
}

.qc-task-title strong {
  font-size: var(--text-size-sm);
  color: var(--text-1);
}

.link-btn {
  align-self: flex-start;
  border: 0;
  background: transparent;
  color: var(--color-primary);
  cursor: pointer;
  padding: 0;
  font-size: var(--text-size-sm);
  font-family: inherit;
}

.link-btn:hover {
  text-decoration: underline;
}

.qc-task-detail {
  border-top: 1px dashed var(--border-2);
  padding-top: var(--space-3);
}

.wor-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

.wor-date-sep {
  color: var(--text-3);
}

.wor-date {
  min-height: var(--control-h-md);
  padding: 0 var(--space-2);
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--text-size-sm);
}

.wor-date:hover {
  border-color: var(--color-primary-hover);
}

.wor-date:focus {
  outline: none;
  border-color: var(--color-primary);
}

.wor-date:focus-visible {
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.wor-search {
  flex: 1;
  min-height: var(--control-h-md);
  padding: 0 var(--space-3);
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--text-size-sm);
}

.wor-search::placeholder {
  color: var(--text-3);
}

.wor-search:hover {
  border-color: var(--color-primary-hover);
}

.wor-search:focus {
  outline: none;
  border-color: var(--color-primary);
}

.wor-search:focus-visible {
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.wor-status-select {
  min-height: var(--control-h-md);
  padding: 0 var(--space-2);
  border: 1px solid var(--border-3);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--text-size-sm);
}

.wor-status-select:hover {
  border-color: var(--color-primary-hover);
}

.wor-status-select:focus {
  outline: none;
  border-color: var(--color-primary);
}

.wor-status-select:focus-visible {
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.wor-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  padding: var(--space-7) var(--space-3);
  color: var(--text-3);
  font-size: var(--text-size-sm);
}

.spinner {
  width: 16px;
  height: 16px;
  border: 2px solid var(--color-primary-bg-hover);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: wor-spin 0.8s linear infinite;
}

.spinner--sm {
  width: 12px;
  height: 12px;
}

@keyframes wor-spin {
  to { transform: rotate(360deg); }
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-7) var(--space-4);
  text-align: center;
}

.empty-icon {
  width: 48px;
  height: 48px;
  fill: none;
  stroke: var(--text-disabled);
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.empty-title {
  margin: 0;
  font-size: var(--text-size-base);
  color: var(--text-2);
}

.empty-hint {
  margin: 0;
  font-size: var(--text-size-xs);
  color: var(--text-3);
}

/* 工单列表：智能事件中心同款表格形态，整行可点，操作列显式“详情” */
.wor-order-table th {
  white-space: nowrap;
}

.wor-order-table .order-title-cell {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wor-order-table .status-badge {
  vertical-align: middle;
}

.wor-order-row {
  cursor: pointer;
}

.wor-order-row:hover td {
  background: var(--color-primary-bg);
}

.wor-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: var(--space-3);
  font-size: var(--text-size-xs);
  color: var(--text-2);
}

.wor-pagination button {
  min-width: 64px;
  min-height: 28px;
  padding: 0 var(--space-2);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  background: var(--bg-container);
  color: var(--text-1);
  cursor: pointer;
  font-size: var(--text-size-xs);
  font-family: inherit;
}

.wor-pagination button:hover:not(:disabled) {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.wor-pagination button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.order-code {
  font-family: var(--font-mono);
  font-size: var(--text-size-xs);
  color: var(--text-2);
}

/* 状态徽章（规范 §6.3） */
.status-badge {
  flex: none;
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 var(--space-2);
  border-radius: var(--radius-sm);
  font-size: var(--text-size-xs);
}

.st-ok { background: var(--color-success-bg); color: var(--color-success); }
.st-info { background: var(--color-primary-bg); color: var(--color-primary); }
.st-warn { background: var(--color-warning-bg); color: var(--color-warning-text); }
.st-bad { background: var(--color-danger-bg); color: var(--color-danger); }

.detail-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-2);
}

.detail-heading h3 {
  margin: var(--space-1) 0;
  font-size: var(--text-size-lg);
  font-weight: var(--font-weight-semibold);
  color: var(--text-1);
}

.detail-heading p {
  margin: 0;
  font-size: var(--text-size-xs);
  color: var(--text-3);
}

/* 旧入口仅展示证据，并引导到审核工作台。 */
.action-hint {
  margin: 0;
  padding: var(--space-2) var(--space-3);
  border: 1px dashed var(--border-2);
  border-radius: var(--radius-sm);
  color: var(--text-3);
  font-size: var(--text-size-xs);
}

.section-card {
  display: grid;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md);
  background: var(--bg-container);
}

.section-card.judgment {
  border-left: 3px solid var(--color-primary);
}

/* AI 梳理：分节整理的事实，字段为 label/value 对照；节序号与页面上说的"第几节"对应 */
.section-card.narrative {
  border-left: 3px solid var(--color-primary);
}
.narrative-index {
  display: inline-grid;
  width: 18px;
  height: 18px;
  margin-right: 8px;
  place-content: center;
  border-radius: 50%;
  background: var(--color-primary-bg, #eaf3ff);
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 600;
}
.narrative-fields {
  display: grid;
  grid-template-columns: minmax(96px, 18%) 1fr;
  gap: 0;
  margin: 0;
  border: 1px solid var(--border-1);
  border-radius: var(--radius-sm);
  overflow: hidden;
}
.narrative-fields dt,
.narrative-fields dd {
  padding: 6px 12px;
  border-bottom: 1px solid var(--border-1);
  line-height: 1.6;
}
.narrative-fields > :nth-last-child(-n + 2) { border-bottom: 0; }
.narrative-fields dt {
  color: var(--text-3);
  background: var(--bg-muted);
  font-weight: 500;
}
.narrative-fields dd {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
@media (max-width: 720px) {
  .narrative-fields {
    grid-template-columns: 1fr;
    gap: 2px;
  }
  .narrative-fields dd {
    margin-bottom: 8px;
  }
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}

.section-head h4 {
  margin: 0;
  font-size: var(--text-size-base);
  font-weight: var(--font-weight-semibold);
  color: var(--text-1);
}

.source-meta {
  margin-left: auto;
  color: #64748b;
  font-size: var(--text-size-xs);
}
.source-retry {
  flex: none;
  height: 26px;
  padding: 0 9px;
  border: 1px solid #ffccc7;
  border-radius: 5px;
  background: #fff;
  color: #cf1322;
  font: 12px var(--font-family);
  cursor: pointer;
}
.source-retry:hover:not(:disabled) { background: #fff1f0; }
.source-retry:disabled { opacity: 0.6; cursor: wait; }

.source-meta.st-success,
.source-meta.st-pass { color: var(--color-success); }
.source-meta.st-failed,
.source-meta.st-empty { color: var(--color-danger); }
.source-meta.st-partial,
.source-meta.st-unavailable { color: var(--color-warning-text); }

.five-minute-note { margin: 0; color: var(--text-3); font-size: var(--text-size-xs); }
.five-minute-coverage { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-3); padding: var(--space-2) var(--space-3); border: 1px solid var(--border-1); border-radius: var(--radius-sm); font-size: var(--text-size-xs); }
.five-minute-coverage strong { color: var(--color-success); font-weight: var(--font-weight-medium); }
.five-minute-coverage small { color: var(--text-3); }
.five-minute-coverage.warning { border-color: var(--color-warning, #d7a84e); background: var(--color-warning-bg); }
.five-minute-coverage.warning strong { color: var(--color-warning-text); }
.five-minute-coverage p { flex-basis: 100%; margin: 0; color: var(--color-warning-text); line-height: 1.6; }
.five-minute-controls { display: flex; align-items: center; flex-wrap: wrap; justify-content: space-between; gap: var(--space-2); }
.five-minute-window-options { display: flex; flex-wrap: wrap; gap: 4px; }
.five-minute-window-options button { padding: 4px 8px; border: 1px solid var(--border-2); border-radius: var(--radius-sm); background: transparent; color: var(--text-2); font: inherit; font-size: var(--text-size-xs); cursor: pointer; }
.five-minute-window-options button.active { border-color: var(--color-primary); background: var(--color-primary-bg); color: var(--color-primary); }
.five-minute-flag-filter { display: inline-flex; align-items: center; gap: 5px; color: var(--text-2); font-size: var(--text-size-xs); cursor: pointer; }
.five-minute-flag-filter input { accent-color: var(--color-primary); }
.five-minute-actions { display: flex; flex-wrap: wrap; gap: var(--space-4); }
.five-minute-table { max-height: 360px; overflow: auto; }
.five-minute-table td:first-child { white-space: nowrap; }

.source-summary {
  margin: 0;
  font-size: var(--text-size-sm);
  color: var(--text-2);
}

.source-empty {
  margin: 0;
  font-size: var(--text-size-sm);
  color: var(--text-3);
}

/* 气象图污染物切换器（参照智能事件对比图的右上角切换按钮组），色标与曲线同色 */
.pollutant-switch {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  border-radius: 4px;
  padding: 2px;
  background: #f5f7fa;
}

.pollutant-switch button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 48px;
  border: 0;
  border-radius: 4px;
  padding: 5px 8px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  font-size: 12px;
  font-family: inherit;
  transition: all 0.15s ease;
}

.pollutant-switch button.active {
  background: var(--bg-container);
  color: var(--color-primary);
  box-shadow: 0 1px 3px rgba(31, 42, 68, 0.14);
  font-weight: 600;
}

.pollutant-switch .switch-swatch {
  width: 12px;
  height: 3px;
  border-radius: 2px;
  flex: 0 0 auto;
}

/* 同城对比带区块的范围说明（图已并入「事件脉络」页的小时曲线，本区块只剩说明与数据表） */
.band-scope-note {
  margin: 0;
  font-size: var(--text-size-sm);
  color: var(--text-2);
}

.muted {
  font-size: var(--text-size-xs);
  color: var(--text-3);
}

.chip {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 var(--space-2);
  border-radius: var(--radius-sm);
  font-size: var(--text-size-xs);
  background: var(--bg-muted);
  color: var(--text-2);
}

.chip.ok { background: var(--color-success-bg); color: var(--color-success); }
.chip.bad { background: var(--color-danger-bg); color: var(--color-danger); }
.chip.neutral { background: var(--bg-muted); color: var(--text-2); }

/* 工单信息：信息表样式（对齐平台详单排版）——标签+取值成对排列，不用逐个字段的框线，
   长文本（描述、内容）自动占满整行。 */
.fact-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 2px var(--space-5);
}

.fact-row {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  min-width: 0;
  padding: 3px 0;
}

.fact-row.wide {
  grid-column: 1 / -1;
}

.fact-row > span {
  flex: none;
  width: 76px;
  font-size: var(--text-size-xs);
  color: var(--text-3);
}

.fact-row > strong {
  min-width: 0;
  font-size: var(--text-size-sm);
  font-weight: 500;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.fact-row.wide > strong {
  white-space: pre-wrap;
  line-height: 1.6;
}

.table-scroll {
  overflow-x: auto;
}

/* 卡片内数据表：规范 §6.4 无边框紧凑变体 */
.evidence-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-size-sm);
}

.evidence-table th,
.evidence-table td {
  padding: var(--space-2);
  text-align: left;
  vertical-align: top;
  color: var(--text-1);
  border-bottom: 1px solid var(--border-1);
}

.evidence-table th {
  background: var(--bg-muted);
  color: var(--text-2);
  font-weight: var(--font-weight-semibold);
  white-space: nowrap;
}

.evidence-table tbody tr:last-child td {
  border-bottom: 0;
}

.truncated-note {
  margin: 0;
  font-size: var(--text-size-xs);
  color: var(--color-warning-text);
}

.history-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  gap: var(--space-2);
  font-size: var(--text-size-sm);
  color: var(--text-1);
}

.history-list li {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.history-list li strong {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-1);
}

.history-list li span {
  color: var(--text-2);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.history-list small {
  color: var(--text-3);
}

/* 遮罩：仅图片预览使用（人工操作对话框已移除，操作统一在任务调度中心审核卡片） */
.dialog-mask {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  display: grid;
  place-items: center;
  padding: var(--space-4);
  background: rgba(15, 23, 42, 0.38);
}

/* 工单信息分区（设备/流程/处置/附件）：只用一条细分割线分区，不再套框 */
.fact-block {
  display: grid;
  gap: var(--space-1);
  padding-top: var(--space-2);
  border-top: 1px solid var(--border-1);
}

.fact-block h5 {
  margin: 0;
  font-size: 12px;
  color: var(--text-2);
  font-weight: 600;
}

.step-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.step-list li {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 2px 0;
  font-size: 12px;
  color: var(--text-1);
}

.step-list li small {
  margin-left: auto;
  color: var(--text-3);
}

.step-list li em {
  font-style: normal;
  font-size: 11px;
  color: var(--text-3);
}

.step-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #b6c2d2;
  flex: none;
}

.step-dot.st-ok {
  background: #1e7f46;
}

.step-dot.st-info {
  background: #2563c4;
}

/* 节点面板的流程节点里，当前节点高亮 */
.step-list li.is-current {
  padding: 3px 6px;
  border-radius: var(--radius-sm);
  background: var(--color-primary-bg);
}
.step-list li.is-current strong {
  color: var(--color-primary);
}

.image-mask {
  z-index: calc(var(--z-modal) + 1);
}

.narrative-mask {
  z-index: calc(var(--z-modal) + 1);
}

.narrative-card {
  display: flex;
  flex-direction: column;
  width: min(680px, 94vw);
  max-height: 86vh;
  box-sizing: border-box;
  padding: 14px 18px 16px;
  overflow: auto;
  border-radius: 10px;
  background: var(--bg-container);
  box-shadow: var(--shadow-3);
}

.narrative-card .section-head { align-items: baseline; }
.narrative-card .section-head .muted { flex: 1 1 auto; font-size: 12px; }
.narrative-close { flex: none; }
.narrative-comment { margin-top: 6px; }
.narrative-rest-title { margin: 14px 0 6px; color: var(--text-2); font-size: 13px; }
.narrative-rest { margin: 0 0 10px; padding: 8px 12px; border: 1px solid var(--border-2, #e2e8f0); border-radius: 8px; background: #f8fafc; }
.narrative-rest h6 { margin: 0 0 4px; font-size: 12px; }
.narrative-rest dl { margin: 0; }
.narrative-rest dt { margin-top: 5px; color: var(--text-3); font-size: 12px; }
.narrative-rest dd { margin: 1px 0 0; font-size: 12px; line-height: 19px; white-space: pre-wrap; overflow-wrap: anywhere; }

.preview-scroll {
  display: grid;
  place-items: center;
  width: 100%;
  max-height: 100%;
  overflow: auto;
}

.preview-scroll.is-tall {
  place-items: start center;
  padding: 16px 0 40px;
}

.preview-scroll.is-tall .preview-image {
  width: min(92vw, 1040px);
  max-height: none;
}

.preview-image {
  max-width: min(92vw, 1200px);
  max-height: 86vh;
  border-radius: 8px;
  box-shadow: var(--shadow-3);
  cursor: zoom-out;
}

.preview-close {
  position: fixed;
  top: 16px;
  right: 20px;
  background: #fff;
}
</style>


