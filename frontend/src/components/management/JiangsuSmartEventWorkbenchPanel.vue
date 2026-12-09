<template>
  <section ref="rootRef" class="smart-event-center" :class="{ 'detail-mode': viewMode !== 'list', 'workbench-fit': workbenchActive }">
    <header v-if="!hosted" class="panel-header">
      <div class="panel-title">
        <i class="title-mark"></i>
        <h2>{{ viewMode === 'list' ? '智能事件中心' : viewMode === 'config' ? '事件中心配置' : '智能事件详情' }}</h2>
      </div>
      <div class="header-actions">
        <template v-if="viewMode === 'list'">
          <button type="button" :disabled="loading" @click="loadEvents"><span class="button-icon">↻</span>刷新</button>
          <button type="button" class="close" @click="$emit('close')">关闭</button>
        </template>
        <!-- 对话右侧 tab 模式（showListActions=false）定位是当前事件的证据包展示，不提供返回列表 -->
        <button v-else-if="showListActions" type="button" class="header-back-button" @click="backToList">返回列表</button>
      </div>
    </header>

    <section v-if="viewMode === 'list'" class="event-list-page" aria-label="智能事件列表">
      <div class="list-toolbar">
        <div class="filter-row">
          <label><span>事件状态</span><select v-model="statusFilter" aria-label="状态筛选" @change="loadEvents()"><option value="">全部状态</option><option v-for="value in statusOptions" :key="value" :value="value">{{ value }}</option></select></label>
          <div ref="typeFilterRef" class="type-filter">
            <span>事件类型</span>
            <button type="button" class="type-select-trigger" :aria-expanded="typeMenuOpen" aria-label="事件类型筛选" @click="toggleTypeMenu">
              <span class="type-trigger-text">{{ typeTriggerLabel }}</span>
              <i class="type-trigger-arrow" :class="{ open: typeMenuOpen }"></i>
            </button>
            <div v-if="typeMenuOpen" class="type-menu">
              <label v-for="value in typeOptions" :key="value" class="type-option">
                <input type="checkbox" :value="value" v-model="selectedEventTypes" @change="scheduleTypeLoad" />
                <span>{{ value }}</span>
              </label>
              <div class="type-menu-actions">
                <button type="button" @click="clearTypeSelection">清空</button>
                <button type="button" @click="closeTypeMenu">完成</button>
              </div>
            </div>
          </div>
          <label v-if="levelOptions.length"><span>等级</span><select v-model="levelFilter" aria-label="等级筛选" @change="loadEvents()"><option value="">全部等级</option><option v-for="value in levelOptions" :key="value" :value="value">{{ value }}</option></select></label>
          <label class="time-filter"><span>开始时间</span><input v-model="listStartTime" type="datetime-local" aria-label="事件开始时间筛选" /></label>
          <label class="time-filter"><span>结束时间</span><input v-model="listEndTime" type="datetime-local" aria-label="事件结束时间筛选" /></label>
          <label class="keyword-filter"><span>关键词</span><input v-model="keyword" type="search" placeholder="事件编号、站点或事件名称" @keyup.enter="loadEvents" /></label>
          <button type="button" class="primary-button" :disabled="loading" @click="loadEvents">查询 <i class="search-icon" aria-hidden="true"></i></button>
          <button type="button" class="secondary-button" :disabled="loading" @click="resetFilters">重置 <span>↻</span></button>
          <button type="button" class="config-button" :disabled="loading" @click="openConfig">⚙ 设置</button>
        </div>
        <span v-if="actionMessage" class="action-message list-action-message">{{ actionMessage }}</span>
      </div>
      <div class="list-metrics">
        <div class="metric-total"><i></i><span>事件总数</span><strong>{{ listStats.total }}</strong></div>
        <div class="metric-pending"><i></i><span>待 AI 研判</span><strong>{{ pendingCount }}</strong></div>
        <div class="metric-station"><i></i><span>涉及站点</span><strong>{{ stationCount }}</strong></div>
        <div class="metric-sync"><i></i><span>最近同步</span><strong>{{ syncing ? '同步中…' : lastSyncTime }}</strong></div>
        <b>共 {{ totalEvents }} 条</b>
      </div>
      <div v-if="loading && !events.length" class="state">正在加载事件...</div>
      <div v-else-if="error && !events.length" class="state error">{{ error }}</div>
      <div v-else-if="!filteredEvents.length" class="state">暂无符合条件的智能事件</div>
      <div v-else class="event-table-wrap">
        <table class="event-table">
          <thead><tr><th>序号</th><th>状态</th><th>事件名称</th><th>线索标签</th><th>AI事件类型</th><th>数据影响</th><th>等级</th><th>站点</th><th>发生时间</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="(event, index) in filteredEvents" :key="event.event_id" @click="openDetail(event.event_id)">
              <td>{{ (currentPage - 1) * PAGE_SIZE + index + 1 }}</td>
              <td><span class="table-chip" :class="statusClass(event)">{{ event.event_status || '待研判' }}</span></td>
              <td><div class="event-name"><strong>{{ event.event_name || event.initial_event_name || '待研判事件' }}</strong><small>{{ event.alarm_content || '暂无具体告警内容' }}</small></div></td>
              <td class="tag-cell">
                <div class="tag-chip-wrap">
                  <span v-for="chip in visibleTagChips(event)" :key="chip.label" class="clue-chip" :class="chip.klass">{{ chip.label }}</span>
                  <button v-if="hiddenTagCount(event) > 0" type="button" class="tag-more" @click.stop="expandTags(event.event_id)">更多 {{ hiddenTagCount(event) }} 个</button>
                </div>
                <span v-if="event.pending_delta" class="delta-flag">新增线索待研判</span>
              </td>
              <td>{{ event.ai_event_type || event.event_type || '待研判' }}</td>
              <td>{{ displayDataImpact(event) }}</td>
              <td>{{ event.ai_suggested_level || '待研判' }}</td>
              <td>{{ event.site_name || event.site_id || '未知站点' }}</td>
              <td>{{ formatTime(event.latest_occurrence_time || event.event_start_time) }}</td>
              <td class="operation-cell">
                <button v-if="!hasCompletedJudgment(event) || event.pending_delta" type="button" class="ai-button" :disabled="event.archived || isAiBusy(event.event_id)" @click.stop="dispatchAiJudgment(event)">
                  {{ isAiBusy(event.event_id) ? '研判中…' : 'AI研判' }}
                </button>
                <!-- 按钮名对齐任务调度中心：查看详情直达整页工作台，进入对话区恢复研判执行会话 -->
                <button v-if="event.review_id" type="button" class="detail-button" :disabled="conversationState.busy" @click.stop="openJudgmentConversation(event)">
                  {{ isConversationOpening(event.event_id) ? '打开中…' : '进入对话区' }}
                </button>
                <button type="button" class="detail-button" @click.stop="openDetail(event.event_id)">查看详情</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <nav class="event-pagination" aria-label="事件分页">
        <span>共 {{ totalEvents }} 条，每页 {{ PAGE_SIZE }} 条</span>
        <button type="button" :disabled="loading || currentPage <= 1" @click="loadEvents(currentPage - 1)">上一页</button>
        <span>第 {{ currentPage }} / {{ totalPages }} 页</span>
        <button type="button" :disabled="loading || currentPage >= totalPages" @click="loadEvents(currentPage + 1)">下一页</button>
      </nav>
    </section>

    <section v-else-if="viewMode === 'config'" class="config-page" aria-label="事件中心配置">
      <div class="config-header">
        <h3>智能事件中心参数配置</h3>
        <p>修改后点击保存，参数将在下一次研判或数据检测时生效。</p>
      </div>
      <div v-if="configBusy" class="state">正在加载配置...</div>
      <div v-else-if="configError" class="state error">{{ configError }}</div>
      <div v-else class="config-body">
        <div class="config-section">
          <h4>事件合并</h4>
          <div class="config-row">
            <label>同日合并窗口（分钟）<input v-model.number="configDraft.event_merge_window_minutes" type="number" min="0" /></label>
          </div>
        </div>
        <div class="config-section">
          <h4>自动研判与回扫</h4>
          <div class="config-row">
            <label>自动 AI 研判<select v-model="configDraft.auto_ai_enabled"><option :value="true">开启</option><option :value="false">关闭</option></select></label>
            <label>线索扫描周期（分钟）<input v-model.number="configDraft.schedule_interval_minutes" type="number" min="1" max="1440" /></label>
            <label>延迟线索回扫（小时）<input v-model.number="configDraft.rescan_lookback_hours" type="number" min="1" max="168" /></label>
            <label>证据刷新周期（分钟）<input v-model.number="configDraft.evidence_refresh_minutes" type="number" min="1" max="1440" /></label>
            <label>每轮证据采集数<input v-model.number="configDraft.evidence_batch_size" type="number" min="1" max="1000" /></label>
            <label>AI 最大并发数<input v-model.number="configDraft.ai_max_concurrency" type="number" min="1" max="10" /></label>
            <label>失败后最多重试次数<input v-model.number="configDraft.ai_max_retries" type="number" min="0" max="10" /></label>
            <label>首次重试等待（分钟）<input v-model.number="configDraft.ai_retry_delay_minutes" type="number" min="1" max="1440" /></label>
          </div>
        </div>
        <div class="config-section">
          <h4>数据检测阈值</h4>
          <div class="config-row">
            <label>站点级断数因子数阈值<input v-model.number="configDraft.station_missing_factor_threshold" type="number" min="1" /></label>
            <label>多仪器断数因子数阈值<input v-model.number="configDraft.multi_instrument_threshold" type="number" min="1" /></label>
            <label>异常数据变化率阈值（%）<input v-model.number="configDraft.data_anomaly_threshold_pct" type="number" min="1" max="100" /></label>
            <label>PM 突升阈值（%）<input v-model.number="configDraft.pm_rise_threshold_pct" type="number" min="1" max="100" /></label>
          </div>
        </div>
        <div class="config-section">
          <h4>视频识别</h4>
          <div class="config-row">
            <label>视频标签置信度阈值<input v-model.number="configDraft.video_tag_confidence_threshold" type="number" min="0" max="1" step="0.05" /></label>
          </div>
        </div>
        <div class="config-section">
          <h4>浓度超限阈值（μg/m³，留空不检测）</h4>
          <div class="config-row">
            <label>SO2<input v-model.number="configDraft.pollutant_hour_limits.SO2" type="number" min="0" /></label>
            <label>NO2<input v-model.number="configDraft.pollutant_hour_limits.NO2" type="number" min="0" /></label>
            <label>O3<input v-model.number="configDraft.pollutant_hour_limits.O3" type="number" min="0" /></label>
            <label>PM10<input v-model.number="configDraft.pollutant_hour_limits.PM10" type="number" min="0" /></label>
            <label>PM2.5<input v-model.number="configDraft.pollutant_hour_limits['PM2.5']" type="number" min="0" /></label>
            <label>CO<input v-model.number="configDraft.pollutant_hour_limits.CO" type="number" min="0" placeholder="留空不检测" /></label>
          </div>
        </div>
        <div class="config-section">
          <h4>AI 事件类型字典</h4>
          <div class="config-row">
            <label class="full-width-label">每行一个类型，AI 研判时必须从这些类型中选取：</label>
            <textarea v-model="configDraft._aiDictionaryText" rows="6" class="dictionary-input" @blur="parseDictionaryText"></textarea>
          </div>
        </div>
        <div class="config-actions">
          <span v-if="configSaveMessage" class="config-save-msg" :class="configSaveOk ? 'ok' : 'err'">{{ configSaveMessage }}</span>
          <button type="button" class="primary-button" :disabled="configSaving" @click="saveConfig">保存配置</button>
          <button type="button" class="secondary-button" @click="backToList">返回列表</button>
        </div>
      </div>
    </section>

    <section v-else class="event-detail" aria-label="智能事件详情">
        <div v-if="detailLoading" class="state">正在加载详情...</div>
        <section v-else-if="workspaceMode === 'compare'" class="compare-view" aria-label="事件对比">
          <header class="detail-header">
            <div><h3>事件对比</h3><p>事件横向比较</p></div>
          </header>
          <article v-for="event in compareEvents" :key="event.event_id" class="compare-card">
            <strong>{{ event.event_name || event.initial_event_name }}</strong>
            <span>{{ event.site_name || event.site_id }} · {{ event.primary_clue_tag || event.event_type }}</span>
            <em>{{ event.event_status || '未研判' }}</em>
          </article>
        </section>
        <section v-else-if="workspaceMode === 'history' && selectedEvent" class="history-view" aria-label="事件操作历史">
          <header class="detail-header">
            <div><h3>操作历史</h3><p>{{ selectedEvent.event_name || selectedEvent.initial_event_name }}</p></div>
          </header>
          <div v-if="!operationRecords.length" class="state">暂无操作记录</div>
          <ol v-else class="history-list"><li v-for="(record, index) in operationRecords" :key="`${record.created_at || index}`"><strong>{{ record.action || record.operation || '事件操作' }}</strong><span>{{ record.message || record.summary || record.status || '已记录' }}</span><small>{{ formatTime(record.created_at || record.updated_at) }}</small></li></ol>
        </section>
        <div v-else-if="!selectedEvent" class="state">选择一个事件查看固定详情</div>
        <template v-else>
          <header class="detail-header">
            <div>
              <h3>{{ selectedEvent.event_name || selectedEvent.initial_event_name }}</h3>
              <p>{{ selectedEvent.site_name || selectedEvent.site_id }} · {{ selectedEvent.event_type }}</p>
            </div>
            <span class="status-badge">{{ selectedEvent.event_status || '未研判' }}</span>
          </header>
          <p
            v-if="actionMessage || error"
            class="detail-action-message"
            :class="{ 'is-error': error }"
            :role="error ? 'alert' : 'status'"
          >{{ error || actionMessage }}</p>
          <div class="tl-summary">
            <JiangsuReviewDecisionSummary
              kind="smart-event"
              :decision="reviewContext?.decision"
              :comment="judgmentSummary"
              :impacts="reviewContext?.data_impact || []"
              :event="selectedEvent"
            />
          </div>

          <div class="tl-tabbar">
            <nav class="tl-tabs" role="tablist" aria-label="研判内容">
              <button
                v-for="tab in detailTabs"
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
            <span v-if="activeTab === 'timeline'" class="tl-legend" aria-hidden="true">
              <i class="tl-legend-dot tone-clue"></i>线索告警
              <i class="tl-legend-dot tone-judge"></i>AI 研判
              <i class="tl-legend-dot tone-process"></i>运维处置
              <i v-if="hasQcNodes" class="tl-legend-dot tone-pass"></i>合格
              <i v-if="hasQcNodes" class="tl-legend-dot tone-fail"></i>不合格
              <i class="tl-legend-bar tone-exclude"></i>剔除
              <i class="tl-legend-bar tone-uncertain"></i>待补证
              <i class="tl-legend-bar tone-keep"></i>保留
            </span>
            <!-- 证据刷新是全局动作：任何页签都能重新抓包；图例只描述时间线带的颜色语义 -->
            <button type="button" class="tl-source-refresh" :disabled="evidenceBusy" @click="collectEvidence">
              {{ evidenceBusy ? '正在重新获取…' : '重新获取证据' }}
            </button>
          </div>

          <!-- 事件脉络：左栏是时间线带 + 同轴小时曲线 + 时刻切片，右栏随选中节点切换 -->
          <div v-show="activeTab === 'timeline'" ref="evidenceRef" class="tl-evidence">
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
                :empty-hints="TIMELINE_EMPTY_HINTS"
                @select="selectNode"
              />
              <JiangsuTimelineHourChart
                :title="chartTitle"
                :series="timelineSeries"
                :unit="activePollutantMeta?.unit || ''"
                :range="timelineScale"
                :inset="TIMELINE_INSET"
                :intervals="timelineIntervals"
                :window="eventWindow"
                :nodes="timelineNodes"
                :focus="selectedNode"
                :mark-at="sliceTime"
                :tools-width="chartPollutants.length > 1 ? pollutantSwitchWidth : 0"
                @pick="sliceTime = $event"
                @hover="hoverTime = $event"
              >
                <template v-if="chartPollutants.length > 1" #tools>
                  <div class="pollutant-switch" role="group" aria-label="小时曲线污染物切换">
                    <button
                      v-for="item in chartPollutants"
                      :key="item.key"
                      type="button"
                      :class="{ active: activePollutantKey === item.key }"
                      :aria-pressed="activePollutantKey === item.key"
                      @click="chartPollutantKey = item.key"
                    >
                      <i class="switch-swatch" :style="{ background: item.key === activePollutantKey ? '#1677ff' : '#d48806' }"></i>{{ item.code }}
                    </button>
                  </div>
                </template>
              </JiangsuTimelineHourChart>

              <!-- 时刻切片：选中节点（或点曲线）所在小时，目标污染物的本站与同区值。
                   证据区较矮时只留主数据一行，城市气象这类背景数据收进右侧的"展开" -->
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
                  >{{ sliceExpanded ? '收起 ▴' : '气象 ▾' }}</button>
                  <button v-if="sliceTime !== null" type="button" class="tl-slice-reset" @click="sliceTime = null">回到节点时刻</button>
                </span>
              </dl>
              <p v-else-if="sliceHour !== null" class="tl-slice is-empty">
                {{ sliceLabel }}：这一小时没有数据
                <button v-if="sliceTime !== null" type="button" class="tl-slice-reset" @click="sliceTime = null">回到节点时刻</button>
              </p>
            </div>

            <aside class="tl-node" aria-label="节点证据">
              <!-- 未选中节点：事件概况与证据来源 -->
              <template v-if="!selectedNode">
                <header class="tl-node-head">
                  <strong>事件概况</strong>
                  <span class="muted">点选时间线上的节点，这里切换对应证据</span>
                </header>
                <dl class="tl-kv">
                  <dt>事件窗口</dt>
                  <dd>{{ eventWindowText }}</dd>
                  <dt>AI 事件类型</dt>
                  <dd>{{ selectedEvent.ai_event_type || selectedEvent.event_type || '待研判' }}</dd>
                  <dt>建议等级</dt>
                  <dd>{{ selectedEvent.ai_suggested_level || '待研判' }}</dd>
                  <dt>数据影响</dt>
                  <dd>{{ displayDataImpact(selectedEvent) }}</dd>
                  <dt>研判轮次</dt>
                  <dd>{{ judgmentRounds || '待研判' }}</dd>
                </dl>
                <section class="tl-node-block">
                  <h5>证据来源</h5>
                  <ul class="tl-source-list">
                    <li v-for="entry in evidenceSourceEntries" :key="entry.key">
                      <i class="tl-source-dot" :class="`st-${anchorStateOf(entry.value)}`"></i>
                      <span>{{ entry.label }}</span>
                      <em>{{ sourceStatus(entry.value) }}</em>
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

                <!-- 线索告警：事件的原点 -->
                <template v-if="selectedNode.kind === 'clue'">
                  <dl class="tl-kv">
                    <dt>告警类型</dt>
                    <dd>{{ selectedNode.type || '—' }}</dd>
                    <template v-if="selectedNode.source">
                      <dt>线索来源</dt>
                      <dd>{{ selectedNode.source }}</dd>
                    </template>
                    <template v-if="selectedNode.category">
                      <dt>线索类别</dt>
                      <dd>{{ selectedNode.category }}</dd>
                    </template>
                  </dl>
                  <section class="tl-node-block">
                    <h5>告警内容</h5>
                    <p class="tl-pre">{{ selectedNode.content }}</p>
                  </section>
                </template>

                <!-- AI 研判轮次 -->
                <template v-else-if="selectedNode.kind === 'judgment'">
                  <dl class="tl-kv">
                    <dt>完成时间</dt>
                    <dd>{{ formatTime(selectedNode.at) }}</dd>
                  </dl>
                  <section v-if="selectedNode.response" class="tl-node-block">
                    <h5>研判结论</h5>
                    <p class="tl-pre">{{ selectedNode.response }}</p>
                  </section>
                  <section class="tl-node-block">
                    <button type="button" class="link-btn" @click="activeTab = 'narrative'">查看完整 AI 梳理</button>
                  </section>
                </template>

                <!-- 质控记录：证据包只保留严重类型，出现即需要解释的质控事实 -->
                <template v-else-if="selectedNode.kind === 'qc'">
                  <dl class="tl-kv">
                    <dt>结果</dt>
                    <dd>
                      <span class="chip" :class="selectedNode.tone === 'pass' ? 'ok' : (selectedNode.tone === 'fail' ? 'bad' : 'neutral')">{{ selectedNode.resultText }}</span>
                    </dd>
                    <template v-if="selectedNode.station">
                      <dt>站点</dt>
                      <dd>{{ selectedNode.station }}</dd>
                    </template>
                  </dl>
                  <section class="tl-node-block">
                    <p>严重质控结果是研判必须解释的事实；同日的其他质控操作见「其他证据」。</p>
                    <button type="button" class="link-btn" @click="jumpSource('qc_history')">查看质控操作记录</button>
                  </section>
                </template>

                <!-- 仪器状态异常 -->
                <template v-else-if="selectedNode.kind === 'instrument'">
                  <dl v-if="selectedNode.unit" class="tl-kv">
                    <dt>单位</dt>
                    <dd>{{ selectedNode.unit }}</dd>
                  </dl>
                  <section v-if="selectedNode.abnormal.length" class="tl-node-block">
                    <h5>异常点（{{ selectedNode.abnormal.length }}）</h5>
                    <ul class="tl-list">
                      <li v-for="(point, index) in selectedNode.abnormal.slice(0, 6)" :key="index">
                        {{ formatTime(point.t) }} {{ point.v }}<template v-if="point.m">（{{ point.m }}）</template>
                      </li>
                    </ul>
                  </section>
                  <section class="tl-node-block">
                    <button type="button" class="link-btn" @click="jumpSource('instrument_status')">查看仪器状态明细</button>
                  </section>
                </template>

                <!-- 数据处置：核定区间、依据与合理性 -->
                <template v-else-if="selectedNode.kind === 'disposition' && selectedNode.impact">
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
                  </dl>
                  <section v-if="nodeImpactFacts.count" class="tl-node-block">
                    <h5>区间内小时值</h5>
                    <p>{{ factsText(nodeImpactFacts) }}</p>
                  </section>
                </template>

                <!-- 运维工单（合规检索）：同日已有的人工处置 -->
                <template v-else-if="selectedNode.kind === 'compliance'">
                  <dl class="tl-kv">
                    <template v-if="selectedNode.orderCode">
                      <dt>工单号</dt>
                      <dd>{{ selectedNode.orderCode }}</dd>
                    </template>
                    <template v-if="selectedNode.orderType">
                      <dt>类型</dt>
                      <dd>{{ selectedNode.orderType }}</dd>
                    </template>
                    <template v-if="selectedNode.orderStatus">
                      <dt>状态</dt>
                      <dd>{{ selectedNode.orderStatus }}</dd>
                    </template>
                    <template v-if="selectedNode.who">
                      <dt>处理人</dt>
                      <dd>{{ selectedNode.who }}</dd>
                    </template>
                  </dl>
                  <section class="tl-node-block">
                    <button type="button" class="link-btn" @click="jumpSource('compliance')">查看运维工单检索</button>
                  </section>
                </template>

                <!-- 门禁记录 -->
                <template v-else-if="selectedNode.kind === 'door'">
                  <dl class="tl-kv">
                    <template v-if="selectedNode.doorName">
                      <dt>门禁点</dt>
                      <dd>{{ selectedNode.doorName }}</dd>
                    </template>
                    <template v-if="selectedNode.eventType">
                      <dt>事件类型</dt>
                      <dd>{{ selectedNode.eventType }}</dd>
                    </template>
                  </dl>
                </template>

                <!-- 处置操作：谁在什么时候做了什么 -->
                <template v-else-if="selectedNode.kind === 'operation'">
                  <dl class="tl-kv">
                    <dt>操作人</dt>
                    <dd>{{ selectedNode.who || '系统' }}</dd>
                  </dl>
                  <section v-if="selectedNode.summary" class="tl-node-block">
                    <h5>说明</h5>
                    <p class="tl-pre">{{ selectedNode.summary }}</p>
                  </section>
                  <section v-if="operationOrderCode" class="tl-node-block">
                    <h5>平台工单</h5>
                    <p>{{ operationOrderCode }}</p>
                  </section>
                </template>
              </template>
            </aside>
          </div>

          <!-- 核验项：AI 研判自查的核验结论，不通过、待补证在前并展开 -->
          <section v-if="activeTab === 'checks'" class="tl-page" aria-label="核验项">
            <p v-if="!reviewChecks.length" class="source-empty">
              {{ reviewContext ? '本轮审核没有列核验项。' : '当前入口没有关联审核结果；完成研判并提交审核结论后，这里会展示核验项。' }}
            </p>
            <template v-else>
              <p class="tl-page-lead">AI 研判自查核验项 · 共 {{ reviewChecks.length }} 项</p>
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

          <!-- AI 梳理：研判结论全文、分项依据与轮次记录 -->
          <section v-if="activeTab === 'narrative'" class="tl-page tl-narrative" aria-label="AI 梳理">
            <p v-if="selectedEvent.data_impact_conflict" class="delta-note" role="status">{{ selectedEvent.data_impact_conflict_note }}</p>
            <template v-if="judgment?.final_response">
              <div class="tl-page-card">
                <header class="section-head">
                  <h4>研判结论</h4>
                  <span class="muted">{{ formatTime(judgment.completed_at || judgment.updated_at) }}</span>
                </header>
                <div v-if="judgmentText" class="j-note"><MarkdownRenderer :content="judgmentText" :streaming="false" /></div>
                <p v-else class="source-empty">本轮研判没有留下结论文本。</p>
              </div>
              <details v-if="judgmentDetails.length" :key="selectedEvent.event_id" class="judgment-details tl-page-card">
                <summary>完整研判分析与依据</summary>
                <section v-for="item in judgmentDetails" :key="item.key">
                  <h4>{{ item.label }}</h4>
                  <MarkdownRenderer :content="item.value" :streaming="false" />
                </section>
              </details>
            </template>
            <div v-else class="tl-page-card">
              <p class="muted">当前状态为{{ selectedEvent?.event_status || '未研判' }}：系统已完成线索归并和标签保留，AI 研判完成后将写入事件名称、事件类型、数据影响、事件等级和摘要说明。</p>
            </div>
            <div v-if="!selectedEvent?.archived" class="disposal-actions judgment-actions tl-page-card">
              <button v-if="!hasCompletedJudgment(selectedEvent) || selectedEvent?.pending_delta" type="button" class="disposal-button" :disabled="isAiBusy(String(selectedEvent?.event_id || ''))" @click="dispatchAiJudgment(selectedEvent)">
                {{ isAiBusy(String(selectedEvent?.event_id || '')) ? '研判中…' : (judgment?.final_response ? 'AI 增量研判' : '执行 AI 研判') }}
              </button>
              <p v-else class="judgment-done-note">AI 研判已完成，不再提供手动研判入口；后续合并新线索或提交事件反馈时会自动发起增量研判。</p>
            </div>
            <div v-if="selectedEvent?.pending_delta" class="delta-note">本事件在上一轮研判后合并了 {{ (selectedEvent.pending_delta.clue_ids || []).length }} 条新线索，触发 AI 研判将进行增量研判。</div>
            <div v-if="judgmentHistory.length" class="judgment-history tl-page-card">
              <h4>研判轮次记录（共 {{ judgmentHistory.length + (judgment?.final_response ? 1 : 0) }} 轮）</h4>
              <ol>
                <li v-for="item in judgmentHistory" :key="`${item.round}-${item.task_id || item.archived_at}`">
                  <strong>第 {{ item.round }} 轮</strong>
                  <span>{{ formatTime(item.completed_at || item.archived_at) }}</span>
                  <MarkdownRenderer :content="item.final_response" :streaming="false" />
                </li>
              </ol>
            </div>
          </section>

          <!-- 处置：派单 / 反馈 / 审核归档入口，操作历史与关联任务 -->
          <section v-if="activeTab === 'disposal'" class="tl-page" aria-label="处置操作">
            <div class="tl-page-card">
              <div v-show="!selectedEvent.archived" class="disposal-actions">
                <button type="button" class="disposal-button primary" :disabled="!['待复核', '已反馈'].includes(selectedEvent.event_status)" @click="openDispatchPage">派单处理</button>
                <button type="button" class="disposal-button" :disabled="!['待复核', '待反馈', '已反馈'].includes(selectedEvent.event_status)" @click="openFeedbackDialog">事件反馈</button>
                <button v-if="!hosted" type="button" class="disposal-button" @click="reviewDialogVisible = true" :disabled="!selectedEvent.review_id">审核与归档</button>
              </div>
              <p v-if="selectedEvent.archived" class="judgment-done-note">事件已归档，处置入口已关闭；历史操作见下方记录。</p>
              <div class="operation-history-block" aria-label="操作历史">
                <h4>操作历史</h4>
                <p v-if="!operationRecords.length" class="source-empty">暂无处置记录</p>
                <ol v-else class="operation-list">
                  <li v-for="(record, index) in operationRecords" :key="record.operation_id || index">
                    <strong>{{ operationActionLabel(record.action) }}</strong>
                    <span>{{ record.summary }}</span>
                    <small>{{ formatTime(record.created_at) }} · {{ record.actor?.username || '系统' }}</small>
                  </li>
                </ol>
              </div>
            </div>
            <div class="tl-page-card">
              <div class="task-section">
                <!-- 工作台内任务执行详情页签已下线：卡片只读展示轮次状态，报告与会话回放去任务调度中心；
                     管理面板（任务调度中心「查看详情」）保留进入任务工作区的跳转 -->
                <component
                  :is="hosted ? 'div' : 'button'"
                  v-for="task in tasks"
                  :key="task.task_id"
                  :class="['task-card', { 'is-static': hosted }]"
                  v-bind="hosted ? {} : { type: 'button' }"
                  @click="hosted ? null : $emit('open-task', task)"
                >
                  <span><strong>{{ task.title || 'AI 研判任务' }}</strong><small>{{ task.status || '待执行' }}<template v-if="task.automatic_attempts"> · 已自动尝试 {{ task.automatic_attempts }} 次</template><template v-if="task.retry_exhausted"> · 已达重试上限，请人工处理</template><template v-else-if="task.next_retry_at"> · 下次重试 {{ formatTime(task.next_retry_at) }}</template></small></span>
                  <span v-if="!hosted" class="task-arrow">进入任务 →</span>
                </component>
                <p v-if="!tasks.length" class="source-empty">暂无关联研判任务</p>
                <p v-else-if="hosted" class="judgment-done-note">研判执行详情与报告在任务调度中心查看。</p>
              </div>
            </div>
          </section>

          <!-- 其他证据：事件基础信息与各来源的完整数据；来源导航吸顶，点一下滚到对应来源 -->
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
            <p class="tl-page-lead">共 {{ evidenceSourceEntries.length }} 类来源 · 失败、无记录与暂不可用分别标识</p>
            <article
              v-for="section in sourceSections"
              :id="`smart-evidence-${section.key}`"
              :key="section.key"
              class="workbench-section"
            >
              <header class="workbench-section-header">
                <h3>{{ section.label }}</h3>
                <span v-if="section.key !== 'event'" class="source-status" :class="sourceStatusClass(section.value)">{{ sourceStatus(section.value) }}</span>
              </header>

                  <template v-if="section.key === 'event'">
                    <div class="event-grid">
                      <div v-for="fact in eventFacts" :key="fact.label" class="event-grid-item"><span>{{ fact.label }}</span><strong>{{ fact.value }}</strong></div>
                    </div>
                    <section class="merged-alarm-content" aria-label="全部告警内容">
                      <h4>告警内容<span class="alarm-count">（{{ detailAlarmRows.length }} 条<template v-if="detailAlarmGroups.length > 1 && detailAlarmGroups.length < detailAlarmRows.length"> · 已归并为 {{ detailAlarmGroups.length }} 组</template>）</span></h4>
                      <ol v-if="detailAlarmRows.length">
                        <li v-for="group in detailAlarmGroups" :key="group.key">
                          <template v-if="group.kind === 'single'">
                            <div class="alarm-meta"><time>{{ formatTime(group.rows[0].time) }}</time><strong>{{ group.rows[0].type }}</strong></div>
                            <p>{{ group.rows[0].content }}</p>
                          </template>
                          <template v-else>
                            <div class="alarm-meta">
                              <time>{{ alarmGroupTimeText(group) }}</time>
                              <strong>{{ group.title }}</strong>
                              <span class="alarm-group-badge">×{{ group.count }}</span>
                            </div>
                            <p v-for="(line, index) in group.summaries" :key="index" class="alarm-group-summary">{{ line }}</p>
                            <details class="alarm-group-raw">
                              <summary>展开逐条（{{ group.count }} 条）</summary>
                              <ol>
                                <li v-for="alarm in group.rows" :key="alarm.key">
                                  <div class="alarm-meta"><time>{{ formatTime(alarm.time) }}</time><strong>{{ alarm.type }}</strong></div>
                                  <p>{{ alarm.content }}</p>
                                </li>
                              </ol>
                            </details>
                          </template>
                        </li>
                      </ol>
                      <p v-else class="source-empty">暂无具体告警内容</p>
                    </section>
                    <div v-if="detailTagChips.length" class="detail-tag-row" aria-label="线索标签集合">
                      <span class="detail-tag-title">线索标签</span>
                      <div class="tag-chip-wrap">
                        <span v-for="chip in detailTagChips" :key="chip.label" class="clue-chip" :class="chip.klass" :title="chip.source">{{ chip.label }}</span>
                      </div>
                    </div>
                  </template>

                  <template v-else>
                    <p v-if="section.key === 'instrument_status'" class="source-summary">目标污染物：{{ selectedEvent.evidence_package?.collection_policy?.instrument_target_pollutants?.join('、') || '未识别' }}</p>
                    <p class="source-summary">{{ section.key === 'video' ? `可预览图片 ${videoEvidenceRows(section).length} 张` : (section.value?.summary || '尚未抓取该数据源') }}</p>
                    <div class="source-meta"><span>记录数 {{ sourceRecordCount(section.value) }}</span><span v-if="section.value?.metadata?.time_range">{{ formatTimeRange(section.value.metadata.time_range) }}</span></div>

                    <template v-if="section.key === 'video'">
                      <div v-if="videoEvidenceRows(section).length" class="video-evidence-grid">
                        <figure v-for="item in videoEvidenceRows(section)" :key="item.index" class="video-evidence-card">
                          <img v-if="item.path && videoImageUrls[item.index]" :src="videoImageUrls[item.index]" :alt="`${item.row.title || '视频'}截图`" loading="lazy" @click="previewImageUrl = videoImageUrls[item.index]">
                          <div v-else class="video-evidence-missing">暂无可预览图片</div>
                          <figcaption><strong>{{ item.row.title || '视频线索' }}</strong><span>{{ formatTime(item.row.time) }}</span></figcaption>
                        </figure>
                      </div>
                      <p v-else class="source-empty">暂无视频监控记录</p>
                    </template>
                    <template v-else-if="section.key === 'comparison'">
                      <div class="comparison-overview">
                        <div><span>目标站点</span><strong>{{ comparisonTargetName }}</strong></div>
                        <div><span>同区县对比站点</span><strong>{{ comparisonNearbyCount }}</strong><small>个</small></div>
                        <div><span>全市其余站点</span><strong>{{ comparisonCityCount }}</strong><small>个</small></div>
                      </div>
                      <div v-if="comparisonDeltaRows.length" class="comparison-analysis-grid">
                        <section class="comparison-analysis-panel">
                          <h4>事件时段均值差异</h4>
                          <table class="source-table comparison-delta-table"><thead><tr><th>污染物</th><th>本站 − 同区县</th><th>本站 − 全市其余</th></tr></thead><tbody><tr v-for="row in comparisonDeltaRows" :key="row.name"><td>{{ row.name }}</td><td>{{ row.nearby }}</td><td>{{ row.city }}</td></tr></tbody></table>
                        </section>
                        <section class="comparison-analysis-panel">
                          <h4>趋势一致性</h4>
                          <table class="source-table comparison-delta-table"><thead><tr><th>污染物</th><th>本站趋势</th><th>同区县趋势</th><th>一致性</th><th>相关系数</th><th>对齐小时</th></tr></thead><tbody><tr v-for="row in comparisonTrendRows" :key="`${row.name}-trend`"><td>{{ row.name }}</td><td>{{ row.target }}</td><td>{{ row.nearby }}</td><td>{{ row.consistent }}</td><td>{{ row.correlation }}</td><td>{{ row.hours }}</td></tr></tbody></table>
                        </section>
                      </div>
                      <div v-if="deltaChartOption" class="regional-delta-block" aria-label="区域差异柱状图">
                        <h4>区域差异（本站均值 − 区域均值，事件时段）</h4>
                        <div :ref="el => { deltaChartRef = el }" class="chart-canvas delta-canvas"></div>
                        <p class="delta-legend">蓝色柱：与周边站点差值；红色柱：与全市其余站点差值。正值表示本站高于区域背景，负值表示低于区域背景。</p>
                      </div>
                      <div v-if="comparisonChartOption" class="comparison-records-wrap">
                        <div class="comparison-chart-header">
                          <h4>目标站与对比站小时趋势</h4>
                          <div class="comparison-pollutant-switch" role="group" aria-label="片区对比污染物切换">
                            <button v-for="item in POLLUTANT_SERIES" :key="item.key" type="button" :class="{ active: comparisonPollutant === item.key }" :aria-pressed="comparisonPollutant === item.key" @click="comparisonPollutant = item.key">{{ item.label }}</button>
                          </div>
                        </div>
                        <div :ref="el => { comparisonChartRef = el }" class="chart-canvas comparison-chart-canvas" aria-label="目标站与对比站小时趋势图"></div>
                      </div>
                      <p v-if="!comparisonDeltaRows.length && !sourceRows(section).length" class="source-empty">暂无片区对比结果</p>
                    </template>
                    <template v-else-if="section.key === 'weather'">
                      <div class="minute-line-chart" aria-label="气象折线时序图">
                        <div v-if="weatherChartOption && weatherSwitchOptions.length > 1" class="comparison-pollutant-switch weather-pollutant-switch" role="group" aria-label="气象图污染物切换">
                          <button v-for="item in weatherSwitchOptions" :key="item.label" type="button" :class="{ active: weatherActiveLabel === item.label }" :aria-pressed="weatherActiveLabel === item.label" @click="weatherPollutant = item.label">{{ item.label }}</button>
                        </div>
                        <div v-if="weatherChartOption" :ref="el => { weatherChartRef = el }" class="chart-canvas weather-chart-canvas"></div>
                        <p v-else class="source-empty">暂无气象时序数据，无法绘制气象图</p>
                      </div>
                      <div v-if="sourceRows(section).length" class="source-table-wrap">
                        <table class="source-table"><thead><tr><th v-for="column in sourceColumns(section)" :key="column.key">{{ column.label }}</th></tr></thead><tbody><tr v-for="(row, index) in visibleSourceRows(section)" :key="index"><td v-for="column in sourceColumns(section)" :key="column.key" :title="displayCell(row, column.key)">{{ displayCell(row, column.key) }}</td></tr></tbody></table>
                      </div>
                    </template>

                    <div v-else-if="sourceRows(section).length" class="source-table-wrap" :class="{ 'monitoring-table-wrap': section.key === 'instrument_status' }">
                      <table class="source-table"><thead><tr><th v-for="column in sourceColumns(section)" :key="column.key">{{ column.label }}</th></tr></thead><tbody><tr v-for="(row, index) in visibleSourceRows(section)" :key="index"><td v-for="column in sourceColumns(section)" :key="column.key" :title="displayCell(row, column.key)">{{ displayCell(row, column.key) }}</td></tr></tbody></table>
                    </div>
                    <p v-else class="source-empty">暂无{{ section.label }}数据</p>
                    <div v-if="sourceRowExpandable(section)" class="source-rows-disclosure">
                      <span>{{ expandedEvidenceKeys.has(section.key) ? `已展示全部 ${sourceRows(section).length} 条记录` : `当前展示前 12 条样例，共 ${sourceRows(section).length} 条记录` }}</span>
                      <button type="button" @click="toggleEvidenceRows(section.key)">{{ expandedEvidenceKeys.has(section.key) ? '收起为样例' : '查看全部记录' }}</button>
                    </div>
                  </template>
                </article>
            </section>
        </template>
      </section>
      <div v-if="dispatchDialogVisible" class="archive-overlay" role="dialog" aria-modal="true" aria-label="工单派发">
        <div class="archive-dialog dispatch-dialog">
          <header><strong>工单派发</strong><button type="button" aria-label="关闭工单派发窗口" @click="dispatchDialogVisible = false">×</button></header>
          <div class="dispatch-body">
            <dl class="dispatch-facts">
              <div><dt>事件名称</dt><dd>{{ selectedEvent?.event_name || selectedEvent?.initial_event_name || '-' }}</dd></div>
              <div><dt>站点</dt><dd>{{ selectedEvent?.site_name || selectedEvent?.site_id || '-' }}</dd></div>
              <div><dt>事件识别类型</dt><dd>{{ dispatchAlarmType }}</dd></div>
              <div><dt>事件等级</dt><dd>{{ selectedEvent?.ai_suggested_level || '待定' }}</dd></div>
            </dl>
            <div class="dispatch-form">
              <label class="dispatch-field">
                <span>报警类型（平台定义） <i class="required">*</i></span>
                <select v-model="dispatchOrder.orderType">
                  <option v-for="option in platformOrderTypeOptions" :key="option.value" :value="option.value">
                    {{ option.label }}（{{ option.value }}）
                  </option>
                </select>
              </label>
              <div class="dispatch-field">
                <span>紧急程度 <i class="required">*</i></span>
                <div class="radio-group">
                  <label v-for="option in urgencyOptions" :key="option.value" class="radio-option">
                    <input v-model="dispatchOrder.urgencyType" type="radio" :value="option.value" />
                    <span>{{ option.label }}</span>
                  </label>
                </div>
              </div>
              <div class="dispatch-field">
                <span>下发方式 <i class="required">*</i></span>
                <div class="checkbox-group">
                  <label v-for="option in issueOptions" :key="option.value" class="checkbox-option">
                    <input v-model="dispatchOrder.issuedTypes" type="checkbox" :value="option.value" />
                    <span>{{ option.label }}</span>
                  </label>
                </div>
              </div>
              <label class="dispatch-field">
                <span>指派人员</span>
                <input v-model="dispatchOrder.assignee" type="text" placeholder="运维处置人员" />
              </label>
              <label class="dispatch-field">
                <span>工单标题 <i class="required">*</i></span>
                <input v-model="dispatchOrder.title" type="text" placeholder="请输入工单标题" />
              </label>
              <label class="dispatch-field dispatch-description">
                <span>工单内容 <i class="required">*</i></span>
                <textarea v-model="dispatchOrder.description" rows="5" placeholder="请输入现场核查要求与处置说明" />
              </label>
            </div>
          </div>
          <div class="confirmation-actions dispatch-actions">
            <button type="button" class="secondary-button" @click="dispatchDialogVisible = false">取消</button>
            <button type="button" class="primary-button" :disabled="confirmationBusy || !dispatchSubmitReady" @click="submitDispatchOrder">{{ confirmationBusy ? '提交中…' : '提交派单' }}</button>
          </div>
        </div>
      </div>
      <div v-if="feedbackDialogVisible" class="archive-overlay" role="dialog" aria-modal="true" aria-label="事件反馈">
        <div class="archive-dialog">
          <header><strong>事件反馈</strong><button type="button" aria-label="关闭事件反馈窗口" @click="feedbackDialogVisible = false">×</button></header>
          <p class="dialog-note">反馈将以增量对话提交给上一轮 AI 研判，研判结论会被更新替换。</p>
          <label class="dispatch-description"><span>反馈信息</span><textarea v-model="feedbackText" rows="5" placeholder="请输入现场处理结果、核查结论或补充说明" /></label>
          <label class="dispatch-attachment"><span>附件（仅记录附件名称）</span><input type="file" multiple @change="handleFeedbackAttachments" /></label>
          <p v-if="feedbackAttachmentNames.length" class="attachment-names">已选择：{{ feedbackAttachmentNames.join('、') }}</p>
          <div class="confirmation-actions">
            <button type="button" class="primary-button" :disabled="confirmationBusy || !feedbackText.trim()" @click="submitFeedback">提交反馈</button>
            <button type="button" class="secondary-button" @click="feedbackDialogVisible = false">取消</button>
          </div>
        </div>
      </div>
      <div v-if="reviewDialogVisible && selectedEvent?.review_id" class="archive-overlay" role="dialog" aria-modal="true" aria-label="审核事项">
        <div class="archive-dialog" style="height:85vh;display:flex;flex-direction:column;width:min(1000px,95vw)">
          <button type="button" @click="reviewDialogVisible = false">关闭</button>
          <TaskReviewPanel :review-id="selectedEvent.review_id" compact @updated="refreshSelectedReview" />
        </div>
      </div>
      <div v-if="previewImageUrl" class="image-preview-overlay" role="dialog" aria-modal="true" aria-label="图片预览" @click.self="previewImageUrl = ''">
        <button type="button" class="image-preview-close" aria-label="关闭图片预览" @click="previewImageUrl = ''">×</button>
        <img :src="previewImageUrl" alt="放大预览" class="image-preview-image">
      </div>
  </section>
</template>

<script setup>
// 智能事件研判工作台专用的事件面板（时间线版，仍在开发）：详情视图以横向事件脉络为主，
// 分页签为 事件脉络 / 核验项 / AI 梳理 / 处置 / 其他证据。研判中心与任务调度中心
// 「查看详情」使用原版 JiangsuSmartEventCenterPanel（证据目录滚动式布局），两版并存。
import { eventAlarmRows, groupAlarmRows } from './jiangsuEventAlarms.js'
import TaskReviewPanel from '@/components/reviews/TaskReviewPanel.vue'
import { jiangsuJudgmentDetails } from './jiangsuJudgmentPresentation.js'
import { computed, inject, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { authFetch } from '@/auth/http'
import * as echarts from 'echarts'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import JiangsuReviewDecisionSummary from './JiangsuReviewDecisionSummary.vue'
import JiangsuTimelineBand from './JiangsuTimelineBand.vue'
import JiangsuTimelineHourChart from './JiangsuTimelineHourChart.vue'
import { NODE_ORIGIN_LABELS, fmtClock, fmtDay, fmtSpanFull, hourlyFacts } from './jiangsuWorkOrderTimeline.js'
import {
  POLLUTANT_KEYS, SMART_EVENT_KIND_LABELS, buildSmartEventNodes,
  chartPoints, nearbyHourly, operationActionLabel, pollutantByCode, pollutantMeta,
  recordPollutant, smartEventRange, smartEventSlice, smartEventWindow,
  stationHourly, targetPollutant,
} from './jiangsuSmartEventTimeline.js'
import { getTaskReview } from '@/services/taskReviewsApi.js'
import { CHART_PRIMARY, CHART_ALARM } from '@/services/chart/chartColors'
import { CHART_COMPARISON_PAIRS, switcherPollutantGroups } from '@/components/visualization/reviewTimeSeriesData.js'
import { WORKBENCH_CONTEXT } from '@/components/workbench/useWorkbench.js'
import {
  dispatchJiangsuSmartEventOrder,
  getJiangsuSmartEvent,
  getJiangsuSmartEventConfig,
  getJiangsuSmartEventDemoWindow,
  listJiangsuSmartEventTasks,
  listJiangsuSmartEvents,
  collectJiangsuSmartEventEvidence,
  submitJiangsuSmartEventFeedback,
  dispatchJiangsuSmartEventAiJudgment,
  saveJiangsuSmartEventConfig,
} from '@/services/jiangsuSmartEventsApi.js'

const props = defineProps({
  initialEventId: { type: String, default: '' },
  workspaceCommand: { type: Object, default: null },
  category: { type: String, default: 'all' },
  conversationState: { type: Object, default: () => ({ reviewId: '', busy: false, error: '' }) },
  // 对话右侧 tab 置 false：定位是当前事件的证据包展示，隐藏顶栏「返回列表」；
  // 整页管理面板保持默认 true，返回列表仍是常规导航
  showListActions: { type: Boolean, default: true },
  reviewContext: { type: Object, default: null }
})
const emit = defineEmits(['close', 'open-task', 'open-judgment-conversation'])

// 作为工作台主工作面嵌入时（骨架提供上下文），标题栏不再显示；人工处置由工作台底部常驻的
// 决策栏承担，"审核与归档"弹窗不再重复出现。其余入口没有该上下文，行为不变。
const hosted = Boolean(inject(WORKBENCH_CONTEXT, null))

const DEFAULT_LIST_TIME_FORMATTER = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})
const toDatetimeLocal = value => {
  const parts = Object.fromEntries(DEFAULT_LIST_TIME_FORMATTER.formatToParts(value).map(part => [part.type, part.value]))
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`
}
// 演示冻结窗口（由后端 /demo-window 下发）；null = 未开启冻结，使用最近三天滚动窗口（含今天，同任务调度中心）。
const freezeRange = ref(null)
const defaultListTimeRange = () => {
  if (freezeRange.value) return { ...freezeRange.value }
  const end = new Date()
  const start = new Date(end.getTime() - 2 * 24 * 60 * 60 * 1000)
  const parts = Object.fromEntries(DEFAULT_LIST_TIME_FORMATTER.formatToParts(start).map(part => [part.type, part.value]))
  return {
    start: `${parts.year}-${parts.month}-${parts.day}T00:00`,
    end: toDatetimeLocal(end),
  }
}
const initialListTimeRange = defaultListTimeRange()
const events = ref([])
const PAGE_SIZE = 10
const currentPage = ref(1)
const totalEvents = ref(0)
const totalPages = computed(() => Math.max(1, Math.ceil(totalEvents.value / PAGE_SIZE)))
const listStats = ref({ total: 0, pending: 0, stations: 0 })
const listFilters = ref({ statuses: [], types: [], levels: [] })
const activeQuery = ref({})
const applyListPage = payload => {
  events.value = payload.events || []
  totalEvents.value = payload.total ?? events.value.length
  currentPage.value = payload.page || 1
  listStats.value = payload.stats || { total: totalEvents.value, pending: 0, stations: 0 }
  listFilters.value = { statuses: [], types: [], levels: [], ...(payload.filters || {}) }
}
const selectedId = ref(props.initialEventId || '')
const selectedEvent = ref(null)
const reviewEvidence = ref([])
const tasks = ref([])
const keyword = ref('')
const statusFilter = ref('')
// 事件类型筛选以数组为准；空数组 = 入口类别全部类型（智能事件中心则为全部事件类型）。
const selectedEventTypes = ref([])
const levelFilter = ref('')
// 列表默认与后端默认查询范围一致：当天 00:00 至当前时刻（上海时间）。
const listStartTime = ref(initialListTimeRange.start)
const listEndTime = ref(initialListTimeRange.end)
const lastSync = ref(null)
const loading = ref(false)
const detailLoading = ref(false)
const error = ref('')
const workspaceMode = ref('detail')
const compareEvents = ref([])
const evidenceFocus = ref('')
const confirmationBusy = ref(false)
const actionMessage = ref('')
const dispatchDialogVisible = ref(false)
const feedbackDialogVisible = ref(false)
const feedbackText = ref('')
const feedbackAttachmentNames = ref([])
const dispatchOrder = ref({ orderType: 'InstrumentFault', urgencyType: 'Middle', issuedTypes: ['App'], assignee: '运维处置人员', title: '', description: '' })
// 平台「运维告警工单」类型枚举，请求必须使用平台定义值；详情接口返回后覆盖。
const platformOrderTypeOptions = ref([
  { value: 'PersonIntrusion', label: '人员入侵报警' },
  { value: 'FogCannon', label: '雾炮喷淋报警' },
  { value: 'InstrumentFault', label: '仪器故障报警' },
])
const urgencyOptions = [
  { value: 'Normal', label: '一般' },
  { value: 'Middle', label: '中等' },
  { value: 'Urgent', label: '紧急' },
]
const issueOptions = [
  { value: 'App', label: 'App 推送' },
  { value: 'SMS', label: '短信' },
  { value: 'Mail', label: '邮件' },
]
const viewMode = ref(props.initialEventId ? 'detail' : 'list')
// 与详情区 <template v-else> 分支条件一致：仅固定详情工作台启用纵向撑满布局。
const workbenchActive = computed(() => viewMode.value === 'detail' && !detailLoading.value && workspaceMode.value === 'detail' && Boolean(selectedEvent.value))
const evidenceBusy = ref(false)
const aiBusyIds = ref(new Set())
watch(() => props.conversationState, state => {
  actionMessage.value = state?.error || ''
})
const videoImageUrls = ref({})
const previewImageUrl = ref('')
const judgment = computed(() => selectedEvent.value?.ai_judgment || null)
const judgmentHistory = computed(() => Array.isArray(selectedEvent.value?.judgment_history) ? selectedEvent.value.judgment_history : [])
const judgmentRounds = computed(() => judgmentHistory.value.length + (judgment.value?.final_response ? 1 : 0))
const eventConfig = ref(null)

const judgmentText = computed(() => judgment.value?.final_response || '')
const judgmentDetails = computed(() => jiangsuJudgmentDetails(selectedEvent.value?.ai_structured_judgment))
const judgmentSummary = computed(() => judgment.value?.final_response || '')
const loadEventConfig = async () => {
  try {
    const payload = await getJiangsuSmartEventConfig()
    eventConfig.value = payload.config || null
  } catch (err) {
    eventConfig.value = null
  }
}

const configBusy = ref(false)
const configError = ref('')
const configSaving = ref(false)
const configSaveMessage = ref('')
const configSaveOk = ref(false)
const configDraft = ref({
  auto_ai_enabled: true,
  schedule_interval_minutes: 60,
  rescan_lookback_hours: 24,
  evidence_refresh_minutes: 60,
  evidence_batch_size: 30,
  ai_max_concurrency: 2,
  ai_max_retries: 3,
  ai_retry_delay_minutes: 5,

  event_merge_window_minutes: 60,
  station_missing_factor_threshold: 2,
  multi_instrument_threshold: 2,
  data_anomaly_threshold_pct: 20,
  pm_rise_threshold_pct: 20,
  video_tag_confidence_threshold: 0.7,
  pollutant_hour_limits: { SO2: 150, NO2: 200, O3: 200, PM10: 150, 'PM2.5': 75, CO: null },
  ai_event_type_dictionary: [],
  initial_naming_priority: [],
  _aiDictionaryText: '',
})

const openConfig = async () => {
  viewMode.value = 'config'
  configBusy.value = true
  configError.value = ''
  configSaveMessage.value = ''
  try {
    const payload = await getJiangsuSmartEventConfig()
    const cfg = payload.config || {}
    const limits = cfg.pollutant_hour_limits || {}
    configDraft.value = {
      ...cfg,
      auto_ai_enabled: cfg.auto_ai_enabled ?? true,
      schedule_interval_minutes: cfg.schedule_interval_minutes ?? 60,
      rescan_lookback_hours: cfg.rescan_lookback_hours ?? 24,
      evidence_refresh_minutes: cfg.evidence_refresh_minutes ?? 60,
      evidence_batch_size: cfg.evidence_batch_size ?? 30,
      ai_max_concurrency: cfg.ai_max_concurrency ?? 2,
      ai_max_retries: cfg.ai_max_retries ?? 3,
      ai_retry_delay_minutes: cfg.ai_retry_delay_minutes ?? 5,

      event_merge_window_minutes: cfg.event_merge_window_minutes ?? 60,
      station_missing_factor_threshold: cfg.station_missing_factor_threshold ?? 2,
      multi_instrument_threshold: cfg.multi_instrument_threshold ?? 2,
      data_anomaly_threshold_pct: cfg.data_anomaly_threshold_pct ?? 20,
      pm_rise_threshold_pct: cfg.pm_rise_threshold_pct ?? 20,
      video_tag_confidence_threshold: cfg.video_tag_confidence_threshold ?? 0.7,
      pollutant_hour_limits: {
        SO2: limits.SO2 ?? 150,
        NO2: limits.NO2 ?? 200,
        O3: limits.O3 ?? 200,
        PM10: limits.PM10 ?? 150,
        'PM2.5': limits['PM2.5'] ?? 75,
        CO: limits.CO ?? null,
      },
      ai_event_type_dictionary: Array.isArray(cfg.ai_event_type_dictionary) ? [...cfg.ai_event_type_dictionary] : [],
      initial_naming_priority: Array.isArray(cfg.initial_naming_priority) ? [...cfg.initial_naming_priority] : [],
      _aiDictionaryText: (cfg.ai_event_type_dictionary || []).join('\n'),
    }
  } catch (err) {
    configError.value = '加载配置失败：' + (err?.message || err)
  } finally {
    configBusy.value = false
  }
}

const parseDictionaryText = () => {
  configDraft.value.ai_event_type_dictionary = configDraft.value._aiDictionaryText
    .split('\n')
    .map(s => s.trim())
    .filter(Boolean)
}

const saveConfig = async () => {
  parseDictionaryText()
  configSaving.value = true
  configSaveMessage.value = ''
  try {
    const { _aiDictionaryText, ...values } = configDraft.value
    await saveJiangsuSmartEventConfig(values)
    configSaveMessage.value = '配置已保存'
    configSaveOk.value = true
  } catch (err) {
    configSaveMessage.value = '保存失败：' + (err?.message || err)
    configSaveOk.value = false
  } finally {
    configSaving.value = false
  }
}
const aiDispatchDescription = computed(() => judgmentSummary.value || selectedEvent.value?.ai_data_impact || selectedEvent.value?.primary_clue_tag || '请根据事件证据完成现场核查与处置。')
// 事件识别类型取 AI/规则识别结果，仅作参考展示；平台告警工单类型在派单弹窗单独选择。
const dispatchAlarmType = computed(() => selectedEvent.value?.source_alarm_rule_type || selectedEvent.value?.primary_clue_tag || selectedEvent.value?.ai_event_type || selectedEvent.value?.event_type || '待识别')
const dispatchSubmitReady = computed(() => Boolean(dispatchOrder.value.orderType && dispatchOrder.value.title.trim() && dispatchOrder.value.description.trim()))
const operationRecords = computed(() => Array.isArray(selectedEvent.value?.operation_records) ? selectedEvent.value.operation_records : [])
const statusOptions = computed(() => listFilters.value.statuses)
const CATEGORY_TYPES = {
  'external-environment': ['疑似雾炮喷淋', '疑似人员进入采样区干扰操作', '疑似外界环境影响'],
  'instrument-fault': ['疑似仪器故障', '疑似站房停电', '疑似公共系统异常', '疑似站房环境影响']
}
const categoryEventTypes = computed(() => CATEGORY_TYPES[props.category] || null)
const emptyTypeOptionLabel = computed(() => '全部类型')
// 入口默认勾选该类别全部类型（仪器故障 4 类 / 外界环境 3 类），勾选态与后端筛选范围一致。
selectedEventTypes.value = [...(categoryEventTypes.value || [])]
const typeOptions = computed(() => {
  // 并集：接口可用类型 ∪ 入口类别类型 ∪ 当前筛选值，保证 Agent 指定的类别外类型也能显示。
  return [...new Set([
    ...listFilters.value.types,
    ...(categoryEventTypes.value || []),
    ...selectedEventTypes.value,
  ])]
})
const levelOptions = computed(() => listFilters.value.levels || [])
// 事件类型下拉：收起时显示“全部类型”或已选摘要，展开为复选框列表。
const typeFilterRef = ref(null)
const typeMenuOpen = ref(false)
let typeLoadTimer = null
let appliedTypeKey = ''
const typeTriggerLabel = computed(() => {
  const picked = selectedEventTypes.value
  if (!picked.length) return emptyTypeOptionLabel.value
  return picked.length === 1 ? picked[0] : `${picked[0]} 等 ${picked.length} 类`
})
const toggleTypeMenu = () => {
  typeMenuOpen.value = !typeMenuOpen.value
}
const closeTypeMenu = () => {
  if (!typeMenuOpen.value) return
  typeMenuOpen.value = false
  scheduleTypeLoad()
}
const clearTypeSelection = () => {
  selectedEventTypes.value = []
  scheduleTypeLoad()
}
const scheduleTypeLoad = () => {
  // 未点“完成”就点外部关闭、或勾选变化时，300ms 防抖后按最终选择刷新一次。
  const key = JSON.stringify(selectedEventTypes.value)
  if (key === appliedTypeKey) return
  if (typeLoadTimer) clearTimeout(typeLoadTimer)
  typeLoadTimer = setTimeout(() => {
    typeLoadTimer = null
    loadEvents()
  }, 300)
}
const handleTypeMenuPointerDown = event => {
  if (!typeMenuOpen.value) return
  if (!typeFilterRef.value?.contains(event.target)) closeTypeMenu()
}
// 事件类型已由后端接口筛选，列表直接使用接口返回结果。
const filteredEvents = computed(() => events.value)
const pendingCount = computed(() => listStats.value.pending)
const stationCount = computed(() => listStats.value.stations)
const lastSyncTime = computed(() => formatTime(lastSync.value))

const tagSourceClass = source => {
  const text = String(source || '')
  if (text.includes('视频')) return 'video'
  if (text.includes('数据')) return 'data'
  if (text.includes('断数')) return 'missing'
  if (text.includes('超限')) return 'exceed'
  if (text.includes('合规')) return 'compliance'
  if (text.includes('报警')) return 'alarm'
  return ''
}
const tagChips = event => {
  const tags = Array.isArray(event?.clue_tags) ? event.clue_tags.filter(Boolean) : []
  const groups = new Map()
  for (const tag of tags) {
    const name = tag.tag_name || tag.tag_display_text || '告警线索'
    const entry = groups.get(name) || { name, count: 0, source: tag.tag_source || '' }
    entry.count += 1
    groups.set(name, entry)
  }
  if (!groups.size) {
    const fallback = event?.primary_clue_tag || event?.source_alarm_rule_type
    if (fallback) groups.set(fallback, { name: fallback, count: 1, source: '' })
  }
  return [...groups.values()].map(entry => ({
    ...entry,
    label: entry.count > 1 ? `${entry.name} x${entry.count}` : entry.name,
    klass: tagSourceClass(entry.source),
  }))
}
const expandedTagIds = ref(new Set())
const visibleTagChips = event => {
  const chips = tagChips(event)
  return expandedTagIds.value.has(String(event.event_id)) ? chips : chips.slice(0, 6)
}
const hiddenTagCount = event => {
  const chips = tagChips(event)
  return expandedTagIds.value.has(String(event.event_id)) ? 0 : Math.max(0, chips.length - 6)
}
const expandTags = id => { expandedTagIds.value = new Set(expandedTagIds.value).add(String(id)) }
const detailTagChips = computed(() => tagChips(selectedEvent.value))
const evidenceSourceEntries = computed(() => {
  const labels = { monitoring: '本站监测数据', station_alarm: '站房设备报警', acquisition_alarm: '数采报警', environment: '动力环境历史', qc_history: '质控操作记录', compliance: '运维工单检索', comparison: '片区小时对比', weather: '气象时序数据', instrument_status: '仪器状态', door: '门禁记录', video: '视频监控记录' }
  const packageData = selectedEvent.value?.evidence_package || {}
  // 平台告警源已下线，存量旧证据包中的该源不再展示。
  // 本站小时监测数据仍保留在证据包中供研判和气象联动使用，界面统一在片区对比中呈现。
  const hiddenSources = new Set(['monitoring', 'platform_alarm', 'uploaded_workbook', 'video_clip'])
  const sources = packageData.sources || {}
  const gaps = Array.isArray(packageData.gaps) ? packageData.gaps : []
  const entries = Object.entries(sources)
    .filter(([key]) => !hiddenSources.has(key))
    .map(([key, value], index) => ({ key, label: labels[key] || key, value, index: index + 1 }))
  gaps.forEach(gap => {
    if (!gap?.source || hiddenSources.has(gap.source) || entries.some(entry => entry.key === gap.source)) return
    entries.push({
      key: gap.source,
      label: labels[gap.source] || gap.source,
      value: { status: gap.status || 'unavailable', summary: gap.reason || '该数据源暂不可用', data: [] }, index: entries.length + 1,
    })
  })
  return entries
})
const sourceSections = computed(() => [
  { key: 'event', label: '事件基础信息', value: { status: 'success', success: true } },
  ...evidenceSourceEntries.value,
])
const detailAlarmRows = computed(() => eventAlarmRows(selectedEvent.value))
const detailAlarmGroups = computed(() => groupAlarmRows(detailAlarmRows.value))
const alarmGroupTimeText = group => {
  const end = formatTime(group.endTime)
  const start = formatTime(group.startTime)
  return !group.startTime || group.startTime === group.endTime ? end : `${end} – ${start}`
}
const displayDataImpact = event => ['有数据影响', '无数据影响'].includes(event?.ai_data_impact)
  ? event.ai_data_impact : (event?.system_data_impact || '待确认')
const eventFacts = computed(() => [
  { label: '站点名称', value: selectedEvent.value?.site_name || selectedEvent.value?.site_id || '-' },
  { label: '发生时间', value: formatTime(selectedEvent.value?.latest_occurrence_time || selectedEvent.value?.event_start_time) },
  { label: '事件起始时间', value: formatTime(selectedEvent.value?.event_start_time) },
  { label: '事件结束时间', value: formatTime(selectedEvent.value?.event_end_time) },
  { label: '事件名称', value: selectedEvent.value?.event_name || selectedEvent.value?.initial_event_name || '-' },
  { label: '告警类型', value: selectedEvent.value?.source_alarm_rule_type || selectedEvent.value?.primary_clue_tag || '待识别' },
  { label: '线索数量', value: selectedEvent.value?.clue_count || detailTagChips.value.length || '-' },
  { label: 'AI事件类型', value: selectedEvent.value?.ai_event_type || '待研判' },
  { label: '处理状态', value: selectedEvent.value?.event_status || '未研判' },
  { label: '数据影响', value: displayDataImpact(selectedEvent.value) },
  { label: '系统数据影响初判', value: selectedEvent.value?.system_data_impact || '待确认' },
  { label: 'AI 研判优先级', value: selectedEvent.value?.ai_task_priority === 'urgent' ? '紧急' : '普通' },
  { label: '建议等级', value: selectedEvent.value?.ai_suggested_level || '待研判' },
  { label: '研判轮次', value: judgmentRounds.value || '待研判' },
])
const sourceColumnDefinitions = {
  station_alarm: [
    { key: 'alarmTime', label: '告警时间' }, { key: 'stationName', label: '站点名称' },
    { key: 'description', label: '告警信息' }, { key: 'alarmGrade', label: '告警等级' },
  ],
  platform_alarm: [
    { key: 'alarmtime', label: '告警时间' }, { key: 'stationName', label: '站点名称' },
    { key: 'ddruletype', label: '告警类型' }, { key: 'content', label: '告警信息' },
  ],
  acquisition_alarm: [
    { key: 'lauchTime', label: '告警时间' }, { key: 'stationName', label: '站点名称' },
    { key: 'typeStr', label: '告警类型' }, { key: 'descriptionDE', label: '告警信息' },
  ],
  environment: [
    { key: 'timePoint', label: '时间' }, { key: 'itemName', label: '监测项' },
    { key: 'value', label: '监测值' }, { key: 'mark', label: '标识' },
  ],
  qc_history: [
    { key: 'createTime', label: '记录时间' }, { key: 'stationName', label: '站点名称' },
    { key: 'missionName', label: '质控任务' }, { key: 'result', label: '质控结果' },
  ],
  compliance: [
    { key: 'createTime', label: '创建时间' }, { key: 'orderType', label: '工单类型' },
    { key: 'orderTitle', label: '工单标题' }, { key: 'workingOrderCode', label: '工单号' },
    { key: 'orderStatus', label: '工单状态' }, { key: 'handler', label: '处理人' },
  ],
  comparison: [
    { key: 'stationCode', label: '站点编码' }, { key: 'stationName', label: '站点名称' },
    { key: 'timePoint', label: '时间' }, { key: 'sO2', label: 'SO₂' },
    { key: 'nO2', label: 'NO₂' }, { key: 'co', label: 'CO' }, { key: 'o3', label: 'O₃' },
    { key: 'pM10', label: 'PM₁₀' }, { key: 'pM2_5', label: 'PM₂.₅' },
  ],
  weather: [
    { key: 'timePoint', label: '时间' }, { key: 'temperature', label: '气温' },
    { key: 'humidity', label: '湿度' }, { key: 'windSpeed', label: '风速' },
    { key: 'windDirection', label: '风向' }, { key: 'pressure', label: '气压' },
  ],
  instrument_status: [
    { key: 'pollutantName', label: '污染物' }, { key: 'dataResolution', label: '数据类型' },
    { key: 'statusName', label: '监测项' }, { key: 'targetUnit', label: '单位' },
    { key: 'timePoint', label: '时间' }, { key: 'valueSummary', label: '监测值' },
    { key: 'abnormalSummary', label: '异常点' }, { key: 'pointCount', label: '点数' },
  ],
  door: [
    { key: 'eventTime', label: '事件时间' }, { key: 'doorName', label: '门禁点' },
    { key: 'personName', label: '姓名' }, { key: 'direction', label: '出/入' },
    { key: 'eventType', label: '事件类型' },
  ],
}

const statusClass = event => {
  const status = String(event?.event_status || '')
  if (status.includes('完成') || status.includes('归档') || status.includes('已反馈')) return 'success'
  if (status.includes('处理中') || status.includes('研判') || status.includes('处置中')) return 'warning'
  return 'pending'
}

// 动作词表在 jiangsuSmartEventTimeline.js（时间线节点与操作历史共用同一套，防漂移）

const sourceStatus = source => {
  if (!source) return '未抓取'
  if (source.status === 'success') return '已获取'
  if (source.success === true && !source.status) return '已获取'
  if (source.status === 'empty') return '无记录'
  if (source.status === 'skipped') return '按条件跳过'
  if (source.status === 'unavailable') return '暂不可用'
  return source.status === 'partial' ? '部分获取' : '获取失败'
}
const sourceStatusClass = source => source?.status === 'success' || (source?.success === true && !source?.status) ? 'ok' : (source?.status === 'empty' || source?.status === 'skipped') ? 'empty' : 'bad'
const sourceRecordCount = source => {
  if (!source) return 0
  if (source.record_count != null) return source.record_count
  if (source.data?.raw_points != null) return source.data.raw_points
  if (source.data?.station_hour?.record_count != null) return Number(source.data.station_hour.record_count || 0) + Number(source.data.station_5minute?.record_count || 0)
  return Array.isArray(source.data) ? source.data.length : 0
}
const videoEvidenceRows = section => {
  const rows = sourceRows(section)
  return rows.map((row, index) => {
    const path = row?.image_path || row?.imagePath || row?.screenshot_path || row?.screenshotPath
    const evidenceIndex = reviewEvidence.value.findIndex(item => {
      const candidate = String(item?.path || '')
      return path && candidate === String(path)
    })
    return { row, index, path, evidenceIndex }
  }).filter(item => item.path)
}
const reviewEvidenceUrl = evidenceIndex => evidenceIndex >= 0 && selectedEvent.value?.review_id
  ? `/api/task-reviews/${encodeURIComponent(selectedEvent.value.review_id)}/evidence/${evidenceIndex}` : ''
const videoEvidenceUrl = item => item?.path && selectedEvent.value?.event_id
  ? `/api/jiangsu/smart-events/${encodeURIComponent(selectedEvent.value.event_id)}/video-image` : ''
const loadVideoImages = async eventId => {
  videoImageUrls.value = {}
  const response = await authFetch(`/api/jiangsu/smart-events/${encodeURIComponent(eventId)}/video-image`)
  if (response.ok) videoImageUrls.value = { 0: URL.createObjectURL(await response.blob()) }
}
const normalizeQcRow = row => ({
  ...row,
  missionName: row?.missionName || row?.Mission_Name || row?.rName || row?.taskName || row?.missionGroupName || row?.Mission_Group_Name || row?.poll || '-',
  result: row?.result || row?.Result || row?.qcResult || '-',
})
const instrumentStatusRows = source => {
  // 新证据包为映射投影（series），存量旧包为逐行原始记录，两种都兼容展示。
  const resolutions = [['five_minute', '五分钟'], ['hour', '小时']]
  const rawRows = data => Array.isArray(data) ? data : (data?.items || data?.list || data?.rows || data?.records || data?.data || [])
  const seriesRows = data => Array.isArray(data?.series) ? data.series.map(item => {
    const first = item.first_t || ''
    const last = item.last_t || ''
    const range = !first && !last
      ? '-'
      : (first && last && last !== first ? `${formatTime(first)} ~ ${formatTime(last)}` : formatTime(first || last))
    const values = [item.min, item.max].filter(value => value != null)
    const valueSummary = values.length
      ? `${values[0]}${values.length > 1 && values[0] !== values[1] ? ` ~ ${values[1]}` : ''}${item.mean != null ? `（均 ${item.mean}）` : ''}`
      : '-'
    const abnormal = Array.isArray(item.abnormal) ? item.abnormal : []
    return {
      pollutantName: item.p || '-', dataResolution: '', statusName: item.param || '-',
      targetUnit: item.unit || '-', timePoint: range, valueSummary,
      abnormalSummary: abnormal.length
        ? abnormal.slice(0, 3).map(point => `${formatTime(point.t)} ${point.v}${point.m ? `(${point.m})` : ''}`).join('；') + (abnormal.length > 3 ? ` 等${abnormal.length}个` : '')
        : '-',
      pointCount: item.n ?? '-',
    }
  }) : []
  return resolutions.flatMap(([key, label]) => {
    const data = source.data?.[key]
    const rows = Array.isArray(data?.series)
      ? seriesRows(data)
      : rawRows(data).map(row => ({
        ...row, pollutantName: row.pollutantName || row.pollutantCode || '-',
        dataResolution: label, valueSummary: row.moniterValue, abnormalSummary: '-', pointCount: '-',
      }))
    return rows.map(row => ({ ...row, dataResolution: row.dataResolution || label }))
  })
}
const sourceRows = section => {
  const source = section?.value
  if (!source) return []
  if (section.key === 'instrument_status') return instrumentStatusRows(source)
  if (Array.isArray(source.data)) {
    let rows = source.data.flatMap(row => row?.result?.alarmLogs || row?.alarmLogs || [row])
    if (section.key === 'qc_history') rows = rows.map(normalizeQcRow)
    return rows.filter(row => row && typeof row === 'object')
  }
  if (source.data && typeof source.data === 'object') {
    const rows = source.data.tableData || source.data.chartData || source.data.records || source.data.items
    return Array.isArray(rows) ? rows.filter(row => row && typeof row === 'object') : []
  }
  return []
}
const expandedEvidenceKeys = ref(new Set())
const visibleSourceRows = section => {
  const rows = sourceRows(section)
  if (section.key === 'instrument_status' || expandedEvidenceKeys.value.has(section.key)) return rows
  return rows.slice(0, 12)
}
const sourceRowExpandable = section => !['instrument_status', 'video', 'comparison'].includes(section.key)
  && sourceRows(section).length > 12
const toggleEvidenceRows = key => {
  const next = new Set(expandedEvidenceKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedEvidenceKeys.value = next
}
const sourceColumns = source => {
  return sourceColumnDefinitions[source?.key] || []
}
const displayCell = (row, column) => {
  const value = row?.[column]
  if (value == null || value === '') return '-'
  if (/(?:time|date|_at$)/i.test(column) || (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(value.trim()))) {
    return formatTime(value)
  }
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

const deltaChartRef = ref(null)
const comparisonChartRef = ref(null)
const weatherChartRef = ref(null)
let deltaChartInstance = null
let comparisonChartInstance = null
let weatherChartInstance = null
const POLLUTANT_SERIES = [
  { key: 'pM10', label: 'PM10' },
  { key: 'pM2_5', label: 'PM2.5' },
  { key: 'sO2', label: 'SO2' },
  { key: 'nO2', label: 'NO2' },
  { key: 'co', label: 'CO' },
  { key: 'o3', label: 'O3' },
]
// recordPollutant（记录行取污染物值，-99 一类缺测填充过滤）在 jiangsuSmartEventTimeline.js，
// 时间线曲线与气象图共用同一份。
const hourlyRecords = computed(() => {
  const data = selectedEvent.value?.evidence_package?.sources?.monitoring?.data?.station_hour?.data
  return Array.isArray(data) ? data.filter(row => row && typeof row === 'object').slice().sort((a, b) => String(a.timePoint || '').localeCompare(String(b.timePoint || ''))) : []
})
const regionalDeltas = computed(() => {
  const deltas = selectedEvent.value?.evidence_package?.sources?.comparison?.regional_deltas
  return deltas && typeof deltas === 'object' ? deltas : null
})
const comparisonTargetName = computed(() => {
  const comparison = selectedEvent.value?.evidence_package?.sources?.comparison
  return comparison?.target_station_name || comparison?.target_station?.name || comparison?.target_station_code || selectedEvent.value?.site_name || '-'
})
const comparisonNearbyCount = computed(() => selectedEvent.value?.evidence_package?.sources?.comparison?.regional_deltas?.nearby_stations?.station_count
  ?? selectedEvent.value?.evidence_package?.sources?.comparison?.peer_station_count ?? 0)
const comparisonCityCount = computed(() => selectedEvent.value?.evidence_package?.sources?.comparison?.regional_deltas?.city_rest_stations?.station_count
  ?? selectedEvent.value?.evidence_package?.sources?.comparison?.city_rest_station_count ?? 0)
const comparisonDeltaRows = computed(() => {
  const deltas = selectedEvent.value?.evidence_package?.sources?.comparison?.regional_deltas
  if (!deltas || typeof deltas !== 'object') return []
  const nearby = deltas.nearby_station_delta || {}
  const city = deltas.same_city_delta || {}
  const order = Array.isArray(deltas.pollutant_order) ? deltas.pollutant_order : POLLUTANT_SERIES.map(item => item.label)
  return order.filter(name => nearby[name] != null || city[name] != null).map(name => ({
    name,
    nearby: nearby[name] == null ? '-' : nearby[name],
    city: city[name] == null ? '-' : city[name],
  }))
})
const comparisonTrendRows = computed(() => {
  const trends = selectedEvent.value?.evidence_package?.sources?.comparison?.regional_deltas?.trend_comparison
  if (!trends || typeof trends !== 'object') return []
  const order = Array.isArray(selectedEvent.value?.evidence_package?.sources?.comparison?.regional_deltas?.pollutant_order)
    ? selectedEvent.value.evidence_package.sources.comparison.regional_deltas.pollutant_order
    : POLLUTANT_SERIES.map(item => item.label)
  return order.filter(name => trends[name]).map(name => ({
    name,
    target: trends[name].target_direction || '数据不足',
    nearby: trends[name].nearby_direction || '数据不足',
    consistent: trends[name].consistency || (trends[name].direction_consistent ? '一致' : '不一致/不足'),
    correlation: trends[name].pearson_correlation == null ? '-' : trends[name].pearson_correlation,
    hours: trends[name].aligned_hours ?? 0,
  }))
})
const comparisonPollutant = ref('pM10')
const comparisonRecords = computed(() => {
  const data = selectedEvent.value?.evidence_package?.sources?.comparison?.data
  return Array.isArray(data) ? data.filter(row => row && typeof row === 'object' && row.timePoint) : []
})
const comparisonChartOption = computed(() => {
  if (!comparisonRecords.value.length) return null
  const times = [...new Set(comparisonRecords.value.map(row => weatherTimeKey(row.timePoint)))].filter(Boolean).sort()
  const targetCode = String(selectedEvent.value?.site_id || '')
  const stations = new Map()
  for (const row of comparisonRecords.value) {
    const code = String(row.stationCode || row.code || '')
    if (!code) continue
    const station = stations.get(code) || { code, name: row.stationName || row.name || code, values: new Map() }
    station.values.set(weatherTimeKey(row.timePoint), recordPollutant(row, comparisonPollutant.value))
    stations.set(code, station)
  }
  if (!stations.size || !times.length) return null
  const ordered = [...stations.values()].sort((a, b) => Number(b.code === targetCode) - Number(a.code === targetCode) || a.name.localeCompare(b.name, 'zh-CN'))
  return {
    tooltip: { trigger: 'axis', confine: true },
    legend: { type: 'scroll', top: 0, left: 0, right: 0 },
    grid: { left: 58, right: 24, top: 52, bottom: 56 },
    xAxis: { type: 'category', boundaryGap: false, data: times, axisLabel: { hideOverlap: true, formatter: value => String(value).slice(5, 16) } },
    yAxis: { type: 'value', name: comparisonPollutant.value === 'co' ? 'mg/m³' : 'μg/m³', scale: true },
    dataZoom: [{ type: 'inside', filterMode: 'none' }, { type: 'slider', bottom: 8, height: 20, filterMode: 'none' }],
    series: ordered.map((station, index) => {
      const target = station.code === targetCode
      return {
        name: `${station.name}（${station.code}）${target ? ' · 目标站' : ''}`,
        type: 'line',
        showSymbol: false,
        connectNulls: false,
        lineStyle: { width: target ? 3 : 1.5, opacity: target ? 1 : 0.72 },
        itemStyle: target ? { color: CHART_ALARM } : undefined,
        z: target ? 5 : 2 + index,
        data: times.map(time => station.values.get(time) ?? null),
      }
    }),
  }
})
const deltaChartOption = computed(() => {
  if (!regionalDeltas.value) return null
  const order = Array.isArray(regionalDeltas.value.pollutant_order) && regionalDeltas.value.pollutant_order.length
    ? regionalDeltas.value.pollutant_order
    : POLLUTANT_SERIES.map(item => item.label)
  const nearby = regionalDeltas.value.nearby_station_delta || {}
  const city = regionalDeltas.value.same_city_delta || {}
  const names = order.filter(name => nearby[name] != null || city[name] != null)
  if (!names.length) return null
  return {
    tooltip: { trigger: 'axis' },
    legend: { data: ['与周边站点差值', '与全市其余站点差值'], top: 0 },
    grid: { left: 56, right: 24, top: 36, bottom: 32 },
    xAxis: { type: 'category', data: names },
    yAxis: { type: 'value', name: '差值' },
    series: [
      { name: '与周边站点差值', type: 'bar', itemStyle: { color: CHART_PRIMARY }, data: names.map(name => nearby[name] ?? null) },
      { name: '与全市其余站点差值', type: 'bar', itemStyle: { color: CHART_ALARM }, data: names.map(name => city[name] ?? null) },
    ],
  }
})
const ensureChart = (holder, instance, option) => {
  if (!holder || !option) {
    instance?.dispose()
    return null
  }
  if (instance && (instance.isDisposed() || instance.getDom() !== holder)) {
    instance.dispose()
    instance = null
  }
  const chart = instance || echarts.init(holder)
  chart.setOption(option, true)
  return chart
}
const WEATHER_SERIES = [
  { key: 'temperature', label: '气温(℃)' },
  { key: 'humidity', label: '湿度(%)' },
  { key: 'windSpeed', label: '风速(m/s)' },
  { key: 'pressure', label: '气压(hPa)' },
]
const weatherRecords = computed(() => {
  const data = selectedEvent.value?.evidence_package?.sources?.weather?.data
  const rows = Array.isArray(data) ? data.filter(row => row && typeof row === 'object' && row.timePoint) : []
  return [...rows].sort((a, b) => String(a.timePoint).localeCompare(String(b.timePoint)))
})
const weatherTimeKey = value => String(value || '').replace('T', ' ').slice(0, 19)
const weatherValue = value => {
  if (value == null || value === '' || Number(value) <= -99) return null
  return Number.isFinite(Number(value)) ? Number(value) : null
}
// 气象图污染物分组切换（与工单审核工作台同方案）：互为配对的污染物并成一组
// （PM10/PM2.5，两条都是本站曲线），一次只画选中组，避免六参数同图叠加以致难读；
// 单向配对组（O3）补配对项的同站互证曲线。默认选中事件目标污染物所在组。
const WEATHER_KEY_CODE = { pM10: 'PM10', pM2_5: 'PM2.5', sO2: 'SO2', nO2: 'NO2', co: 'CO', o3: 'O3' }
const WEATHER_CODE_COLORS = {
  PM10: '#2f86e0', 'PM2.5': '#9b8cff', SO2: '#ff8a75', NO2: '#56d6c9', CO: '#d7a84e', O3: '#8fb4ff',
}
const weatherCodeLabel = code => POLLUTANT_SERIES.find(item => WEATHER_KEY_CODE[item.key] === code)?.label || code
const weatherKeyByCode = code => POLLUTANT_SERIES.find(item => WEATHER_KEY_CODE[item.key] === code)?.key || null
const weatherAvailableCodes = computed(() => POLLUTANT_SERIES
  .filter(item => hourlyRecords.value.some(row => recordPollutant(row, item.key) != null))
  .map(item => WEATHER_KEY_CODE[item.key]))
const weatherGroups = computed(() => switcherPollutantGroups(weatherAvailableCodes.value)
  .map(group => ({ members: group.members, label: group.members.join('/') })))
const weatherPollutant = ref('')
const weatherActiveLabel = computed(() => {
  const groups = weatherGroups.value
  if (!groups.length) return ''
  const selected = groups.find(group => group.label === weatherPollutant.value)
  if (selected) return selected.label
  const targets = selectedEvent.value?.evidence_package?.collection_policy?.instrument_target_pollutants
  const normalized = (Array.isArray(targets) ? targets : []).map(item => String(item).trim().toUpperCase())
  const hit = groups.find(group => group.members.some(member => normalized.includes(member)))
  return (hit || groups[0]).label
})
const weatherSwitchOptions = computed(() => weatherGroups.value.map(group => ({
  label: group.label,
  color: WEATHER_CODE_COLORS[group.members[0]],
})))
const weatherSelectedCodes = computed(() => weatherGroups.value
  .find(group => group.label === weatherActiveLabel.value)?.members || [])
const weatherChartOption = computed(() => {
  if (!weatherRecords.value.length) return null
  const times = [...new Set([...weatherRecords.value, ...hourlyRecords.value].map(row => weatherTimeKey(row.timePoint)))].filter(Boolean).sort()
  const weatherByTime = new Map(weatherRecords.value.map(row => [weatherTimeKey(row.timePoint), row]))
  const pollutantsByTime = new Map(hourlyRecords.value.map(row => [weatherTimeKey(row.timePoint), row]))
  const pollutantSeries = code => ({
    name: `${weatherCodeLabel(code)}（本站）`, type: 'line', xAxisIndex: 0,
    yAxisIndex: code === 'CO' ? 1 : 0,
    showSymbol: false, connectNulls: false,
    itemStyle: { color: WEATHER_CODE_COLORS[code] }, lineStyle: { color: WEATHER_CODE_COLORS[code] },
    data: times.map(time => recordPollutant(pollutantsByTime.get(time), weatherKeyByCode(code))),
  })
  const series = weatherSelectedCodes.value.map(pollutantSeries)
  // 单向配对组（如 O3）补配对项的同站互证曲线；双向组两条本站曲线本身即互为同站互证
  if (weatherSelectedCodes.value.length === 1) {
    const code = weatherSelectedCodes.value[0]
    const pair = CHART_COMPARISON_PAIRS[code]
    const pairKey = pair ? weatherKeyByCode(pair) : null
    if (pair && pair !== code && pairKey
      && hourlyRecords.value.some(row => recordPollutant(row, pairKey) != null)) {
      series.push({
        name: `${weatherCodeLabel(pair)}（同站互证）`, type: 'line', xAxisIndex: 0,
        yAxisIndex: pair === 'CO' ? 1 : 0,
        showSymbol: false, connectNulls: false,
        itemStyle: { color: WEATHER_CODE_COLORS[pair] }, lineStyle: { color: WEATHER_CODE_COLORS[pair] },
        data: times.map(time => recordPollutant(pollutantsByTime.get(time), pairKey)),
      })
    }
  }
  // CO 未显示时不渲染 mg/m³ 次轴（ECharts 各 grid 的 yAxis 须连续分组，后续轴索引顺移）
  const hasCo = series.some(item => item.yAxisIndex === 1)
  const windSpeedAxis = hasCo ? 2 : 1
  series.push(...WEATHER_SERIES.map(item => ({
    name: item.label, type: 'line', xAxisIndex: item.key === 'windSpeed' ? 1 : 2,
    yAxisIndex: { windSpeed: windSpeedAxis, temperature: windSpeedAxis + 2, humidity: windSpeedAxis + 2, pressure: windSpeedAxis + 3 }[item.key],
    showSymbol: false, connectNulls: false,
    data: times.map(time => weatherValue(weatherByTime.get(time)?.[item.key])),
  })))
  series.push({
    name: '风向', type: 'scatter', xAxisIndex: 1, yAxisIndex: windSpeedAxis + 1,
    symbol: 'path://M-1,12 L-1,-5 L-4,-5 L0,-12 L4,-5 L1,-5 L1,12 Z',
    symbolSize: [8, 26], itemStyle: { color: CHART_PRIMARY },
    data: times.flatMap(time => {
      const row = weatherByTime.get(time)
      const direction = weatherValue(row?.windDirection ?? row?.windDirect)
      if (direction == null || direction < 0 || direction > 360) return []
      // 气象风向表示来向；箭头指向风吹去的方向。
      return [{ value: [time, 0.5, direction], symbolRotate: 180 - direction }]
    }),
    encode: { x: 0, y: 1, tooltip: [2] },
    tooltip: { valueFormatter: value => `${value}°（来向）` },
  })
  const xAxis = [0, 1, 2].map(gridIndex => ({
    type: 'category', gridIndex, data: times, boundaryGap: false,
    name: gridIndex === 2 ? '时间' : '',
    axisLabel: { show: gridIndex === 2, hideOverlap: true, formatter: value => String(value).slice(5, 16) },
    axisTick: { show: gridIndex === 2 },
    axisLine: { show: gridIndex === 2 },
  }))
  return {
    tooltip: { trigger: 'axis', confine: true },
    legend: { type: 'scroll', top: 0, left: 0, right: 0 },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 64, right: 108, top: 56, height: 130 },
      { left: 64, right: 108, top: 240, height: 90 },
      { left: 64, right: 108, top: 386, height: 130 },
    ],
    xAxis,
    yAxis: [
      { type: 'value', gridIndex: 0, name: '浓度 (μg/m³)', scale: true },
      ...(hasCo ? [{ type: 'value', gridIndex: 0, name: 'CO (mg/m³)', position: 'right', scale: true, splitLine: { show: false } }] : []),
      { type: 'value', gridIndex: 1, name: '风速 (m/s)', min: 0 },
      { type: 'value', gridIndex: 1, show: false, min: 0, max: 1 },
      { type: 'value', gridIndex: 2, name: '气温 (℃) / 湿度 (%)', scale: true },
      { type: 'value', gridIndex: 2, name: '气压 (hPa)', position: 'right', scale: true, splitLine: { show: false } },
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: [0, 1, 2], filterMode: 'none' },
      { type: 'slider', xAxisIndex: [0, 1, 2], bottom: 8, height: 22, filterMode: 'none' },
    ],
    series,
  }
})
watch(() => selectedEvent.value?.event_id, () => { weatherPollutant.value = '' })

// ---- 时间线视图（事件脉络）----
// 时间线是详情页的导航：范围取事件所在自然日，与同轴小时曲线共用横轴（左右留白一致）。
// 轴上是系统与数据（线索告警、AI 研判轮次、质控、仪器状态、数据处置），轴下是人的处置
// （运维工单、门禁、派单反馈）。点选节点后，右侧面板与曲线上的竖线随之切换。
const TIMELINE_INSET = Object.freeze({ left: 48, right: 12 })
const TIMELINE_EMPTY_HINTS = Object.freeze({
  system: '这一天没有带时间的系统记录与数据处置',
  people: '这一天没有运维工单、门禁与处置操作',
})
const activeTab = ref('timeline')
const selectedNodeId = ref(null)
const hoverTime = ref(null)
// 点曲线上的某一刻后，时刻切片固定到那个小时；换节点后回到节点自己的时刻
const sliceTime = ref(null)
const chartPollutantKey = ref('')

const timelineNodes = computed(() => buildSmartEventNodes({
  event: selectedEvent.value,
  review: props.reviewContext,
  evidencePackage: selectedEvent.value?.evidence_package,
}))
const timelineScale = computed(() => smartEventRange(selectedEvent.value, timelineNodes.value))
const eventWindow = computed(() => smartEventWindow(selectedEvent.value))
// 数据处置区间在曲线上画成阴影（剔除红 / 待补证橙）
const timelineIntervals = computed(() => timelineNodes.value
  .filter(node => node.kind === 'disposition')
  .map(node => ({ id: node.id, start: node.start, end: node.end ?? node.start, title: node.title, tone: node.tone })))
const selectedNode = computed(() => timelineNodes.value.find(node => node.id === selectedNodeId.value) || null)
const hasQcNodes = computed(() => timelineNodes.value.some(node => node.kind === 'qc'))

// 进入事件时默认选中事件原点（线索）；有需要人工解释的数据处置时优先它。证据重新取数后
// 选中项不存在时重新挑。
const pickSmartDefaultNode = nodes => nodes.find(node => node.kind === 'disposition' && ['exclude', 'uncertain'].includes(node.tone))
  || nodes.find(node => node.kind === 'clue')
  || nodes[0]
  || null
watch(timelineNodes, nodes => {
  if (!nodes.some(node => node.id === selectedNodeId.value)) selectedNodeId.value = pickSmartDefaultNode(nodes)?.id ?? null
}, { immediate: true })
watch(selectedNodeId, () => { sliceTime.value = null })
watch(() => selectedEvent.value?.event_id, () => {
  hoverTime.value = null
  sliceTime.value = null
  chartPollutantKey.value = ''
})

function selectNode(id) {
  selectedNodeId.value = id
}

// 小时曲线：目标污染物的本站曲线 + 同区周边均值对比曲线；目标污染物缺数时退到第一个有数的
const siteCode = computed(() => String(selectedEvent.value?.site_id || ''))
const eventTargetPollutant = computed(() => targetPollutant(selectedEvent.value, selectedEvent.value?.evidence_package))
const chartPollutants = computed(() => POLLUTANT_KEYS.filter(item => hourlyRecords.value.some(row => recordPollutant(row, item.key) != null)))
const activePollutantKey = computed(() => {
  if (chartPollutants.value.some(item => item.key === chartPollutantKey.value)) return chartPollutantKey.value
  if (eventTargetPollutant.value && chartPollutants.value.some(item => item.key === eventTargetPollutant.value.key)) return eventTargetPollutant.value.key
  return chartPollutants.value[0]?.key || ''
})
const activePollutantMeta = computed(() => pollutantMeta(activePollutantKey.value))
const chartTitle = computed(() => [selectedEvent.value?.site_name || selectedEvent.value?.site_id || '', activePollutantMeta.value?.code || '']
  .filter(Boolean).join(' '))
const timelineSeries = computed(() => {
  const meta = activePollutantMeta.value
  if (!meta) return []
  const series = [{ name: '本站', color: '#1677ff', unit: meta.unit, points: chartPoints(stationHourly(hourlyRecords.value, meta.key)) }]
  const near = nearbyHourly(comparisonRecords.value, meta.key, siteCode.value)
  if (near.length) series.push({ name: '同区均值', color: '#d48806', unit: meta.unit, points: chartPoints(near) })
  return series
})
// 右上角污染物切换占多宽，图例让开这段（与工单审核同算法）
const pollutantSwitchWidth = computed(() => chartPollutants.value.reduce((sum, item) => sum + String(item.code).length * 7 + 30, 0))

const floorHour = time => {
  const date = new Date(time)
  date.setMinutes(0, 0, 0)
  return date.getTime()
}
const sliceHour = computed(() => sliceTime.value ?? selectedNode.value?.start ?? null)
const sliceLabel = computed(() => (sliceHour.value === null ? '' : `${fmtDay(sliceHour.value)} ${fmtClock(floorHour(sliceHour.value))}`))
const timeSlice = computed(() => (sliceHour.value === null ? [] : smartEventSlice(sliceHour.value, {
  hourlyRecords: hourlyRecords.value,
  comparisonRecords: comparisonRecords.value,
  weatherRecords: weatherRecords.value,
  pollutant: activePollutantKey.value,
  targetCode: siteCode.value,
})))

const kindLabel = node => SMART_EVENT_KIND_LABELS[node.kind] || node.kind
const originLabel = node => NODE_ORIGIN_LABELS[node.origin] || node.origin
const nodeTimeText = computed(() => (selectedNode.value ? fmtSpanFull(selectedNode.value.start, selectedNode.value.end) : ''))
const eventWindowText = computed(() => {
  const window = eventWindow.value
  return window ? fmtSpanFull(window.start, window.end) : '未记录'
})

// 数据处置节点区间内的小时值事实（按处置的污染物取数）
const nodeImpactFacts = computed(() => {
  const node = selectedNode.value
  if (node?.kind !== 'disposition') return {}
  const meta = pollutantByCode(node.pollutant)
  if (!meta) return {}
  return hourlyFacts(stationHourly(hourlyRecords.value, meta.key), node.start, node.end ?? node.start, meta.unit)
})

const factsText = facts => [
  `${facts.count} 个小时值${facts.missing ? `，缺测 ${facts.missing}` : ''}`,
  facts.peak
    ? `峰值 ${facts.peak.value}（${fmtClock(facts.peak.time)}）、谷值 ${facts.low.value}（${fmtClock(facts.low.time)}）、均值 ${Math.round(facts.mean * 100) / 100}`
    : '',
].filter(Boolean).join('；') + (facts.unit ? ` ${facts.unit}` : '')

// 处置操作节点里的平台工单号（派单回执与工单流转都带）
const operationOrderCode = computed(() => {
  const details = selectedNode.value?.kind === 'operation' ? selectedNode.value.details : null
  return String(details?.work_order_code || details?.result?.work_order_code || details?.order_code || '') || ''
})

// 证据区较矮时，时刻切片只留主数据一行：城市气象这类背景数据收进"展开"，把高度让给
// 时间线带与曲线。阈值含义与工单审核一致（带最矮 144px + 曲线 170px + 三行切片 62px）。
const COMPACT_EVIDENCE_HEIGHT = 376
const evidenceRef = ref(null)
const compactEvidence = ref(false)
const sliceExpanded = ref(false)
const sliceCollapsed = computed(() => compactEvidence.value && !sliceExpanded.value)
let evidenceObserver = null
// 证据区随详情视图创建与销毁（v-show 不销毁，但列表态挂载时它还不存在）：等元素出现再挂观察器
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

// 核验项：来自审核结果（工作台把 review 传进 reviewContext）；不通过、待补证在前并展开
const CHECK_GROUPS = [['fail', '不通过'], ['uncertain', '不确定 / 待补证'], ['pass', '通过'], ['not_applicable', '不适用']]
const reviewChecks = computed(() => Array.isArray(props.reviewContext?.checks) ? props.reviewContext.checks : [])
const checkGroups = computed(() => CHECK_GROUPS
  .map(([key, label]) => ({ key, label, items: reviewChecks.value.filter(check => check.status === key) }))
  .filter(group => group.items.length))
const checkAlertCount = computed(() => reviewChecks.value
  .filter(check => check.status === 'fail' || check.status === 'uncertain' || check.missing_evidence?.length).length)
const checkChipClass = status => ({ pass: 'ok', fail: 'bad' }[status] || 'neutral')
const checkStatusLabel = status => ({ pass: '通过', fail: '不通过', uncertain: '待补证', not_applicable: '不适用' }[status] || status || '—')
const checkScopeLabel = scope => ({ core: '核心项' }[scope] || '')

const detailTabs = computed(() => [
  { key: 'timeline', label: '事件脉络' },
  {
    key: 'checks', label: '核验项',
    badge: reviewChecks.value.length ? (checkAlertCount.value ? `${checkAlertCount.value} 项需关注` : `${reviewChecks.value.length} 项`) : '',
    alert: checkAlertCount.value > 0,
  },
  { key: 'narrative', label: 'AI 梳理', badge: judgment.value?.final_response ? '' : '未研判', alert: false },
  { key: 'disposal', label: '处置', badge: tasks.value.length ? String(tasks.value.length) : '', alert: false },
  { key: 'sources', label: '其他证据' },
])
const renderCharts = () => {
  deltaChartInstance = ensureChart(deltaChartRef.value, deltaChartInstance, deltaChartOption.value)
  comparisonChartInstance = ensureChart(comparisonChartRef.value, comparisonChartInstance, comparisonChartOption.value)
  weatherChartInstance = ensureChart(weatherChartRef.value, weatherChartInstance, weatherChartOption.value)
}
const handleChartResize = () => {
  deltaChartInstance?.resize()
  comparisonChartInstance?.resize()
  weatherChartInstance?.resize()
}
// Function refs keep one DOM element inside the section v-for. Track mount/unmount
// as well as data changes so returning to an unchanged event recreates its charts.
watch([deltaChartRef, comparisonChartRef, weatherChartRef, deltaChartOption, comparisonChartOption, weatherChartOption], renderCharts, { flush: 'post' })
const rootRef = ref(null)
let chartResizeObserver = null
onMounted(() => {
  window.addEventListener('resize', handleChartResize)
  document.addEventListener('pointerdown', handleTypeMenuPointerDown)
  // 嵌入右侧面板时宽度可拖动调整，通过容器尺寸观察同步图表尺寸
  if (typeof ResizeObserver !== 'undefined') {
    chartResizeObserver = new ResizeObserver(handleChartResize)
    if (rootRef.value) chartResizeObserver.observe(rootRef.value)
  }
})

const SHANGHAI_DATE_TIME_FORMATTER = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
})
const formatTime = value => {
  if (value == null || value === '') return '时间未知'
  // 时间线节点里的是毫秒时刻，其余是平台返回的时间串
  const text = typeof value === 'number'
    ? new Date(value).toISOString()
    : String(value).trim()
  const naiveDateTime = text.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?$/)
  if (naiveDateTime) return `${naiveDateTime[1]} ${naiveDateTime[2]}:${naiveDateTime[3] || '00'}`
  const date = value instanceof Date ? value : new Date(text)
  if (Number.isNaN(date.getTime())) return typeof value === 'number' ? text : String(value)
  const parts = Object.fromEntries(SHANGHAI_DATE_TIME_FORMATTER.formatToParts(date).map(part => [part.type, part.value]))
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`
}
const formatTimeRange = values => Array.isArray(values) ? values.map(formatTime).join(' ~ ') : formatTime(values)

let detailRequestId = 0
const selectEvent = async eventId => {
  const requestId = ++detailRequestId
  selectedId.value = eventId
  detailLoading.value = true
  try {
    tasks.value = []
    listJiangsuSmartEventTasks({ event_id: eventId }).then(payload => {
      if (requestId === detailRequestId) tasks.value = payload.tasks || []
    }).catch(() => {})
    const detail = await getJiangsuSmartEvent(eventId, { refresh: false })
    if (requestId !== detailRequestId) return
    selectedEvent.value = detail.event || null
    if (Array.isArray(detail.platform_order_types) && detail.platform_order_types.length) {
      platformOrderTypeOptions.value = detail.platform_order_types
    }
    loadVideoImages(eventId).catch(() => {})
    // 审核记录（几百 KB）只用来给视频证据行对应审核证据序号，不参与详情首屏：
    // 与任务列表一样后台取，不让"正在加载详情"多等一个串行请求。
    reviewEvidence.value = []
    if (selectedEvent.value?.review_id) {
      getTaskReview(selectedEvent.value.review_id).then(review => {
        // 旧审核记录已被移除时事件证据表照常可用
        if (requestId === detailRequestId) reviewEvidence.value = review.review?.evidence || []
      }).catch(() => {})
    }
    if (eventConfig.value === null) loadEventConfig()
    actionMessage.value = ''
    workspaceMode.value = 'detail'
  } catch (err) {
    if (requestId === detailRequestId) error.value = err?.message || '事件详情加载失败'
  } finally {
    if (requestId === detailRequestId) detailLoading.value = false
  }
}

const openDetail = async eventId => {
  viewMode.value = 'detail'
  await selectEvent(eventId)
}

const isAiBusy = eventId => aiBusyIds.value.has(String(eventId))

// 与后端 _bucket_judged 对齐：已有 AI 研判结论的事件不再提供手动研判入口，避免误触发整轮重判。
const hasCompletedJudgment = event => Boolean(event?.ai_judgment?.final_response)
  || Boolean(event?.ai_event_type)
  || ['AI 已研判', '待人工确认', '已确认'].includes(String(event?.event_status || ''))

const dispatchAiJudgment = async event => {
  const eventId = String(event?.event_id || '')
  if (!eventId || isAiBusy(eventId)) return
  if (hasCompletedJudgment(event) && !event.pending_delta) {
    actionMessage.value = '该事件已完成 AI 研判，无需再次触发'
    return
  }
  aiBusyIds.value = new Set(aiBusyIds.value).add(eventId)
  error.value = ''
  actionMessage.value = ''
  try {
    const payload = await dispatchJiangsuSmartEventAiJudgment(eventId)
    const updated = payload.event
    if (updated) {
      const index = events.value.findIndex(item => String(item.event_id) === eventId)
      if (index >= 0) events.value.splice(index, 1, updated)
      if (String(selectedEvent.value?.event_id) === eventId) selectedEvent.value = updated
    }
    actionMessage.value = 'AI研判任务已提交，可在任务管理中查看'
  } catch (err) {
    actionMessage.value = err?.message || 'AI研判任务提交失败'
  } finally {
    const next = new Set(aiBusyIds.value)
    next.delete(eventId)
    aiBusyIds.value = next
  }
}

// 详情由宿主统一解析授权会话，并等待实际恢复完成，列表仅负责发起请求。
const isConversationOpening = eventId => props.conversationState.busy
  && props.conversationState.reviewId === events.value.find(item => String(item.event_id) === String(eventId))?.review_id
const openJudgmentConversation = event => {
  const eventId = String(event?.event_id || '')
  const reviewId = event?.review_id
  if (!eventId || !reviewId || props.conversationState.busy) return
  error.value = ''
  actionMessage.value = ''
  emit('open-judgment-conversation', { review_id: reviewId, category: '智能事件', subject_id: eventId })
}

const backToList = () => {
  viewMode.value = 'list'
  workspaceMode.value = 'detail'
  error.value = ''
}

// 「其他证据」页的来源导航：页签内滚动到对应来源；节点面板的"查看完整明细"也走这里（jumpSource）。
const sourcesPageRef = ref(null)
const anchorStateOf = value => ({ ok: 'ok', empty: 'empty', bad: 'warn' }[sourceStatusClass(value)] || 'empty')
const sourceAnchors = computed(() => sourceSections.value.map(section => ({
  key: section.key, label: section.label, state: anchorStateOf(section.value),
})))

function scrollToSource(key) {
  const container = sourcesPageRef.value
  const target = document.getElementById(`smart-evidence-${key}`)
  if (!container || !target) return
  const offset = target.getBoundingClientRect().top - container.getBoundingClientRect().top
  container.scrollTo({ top: Math.max(0, container.scrollTop + offset - 44), behavior: 'smooth' })
}

// 从节点面板跳到「其他证据」里的对应来源：先切页签，等页签挂载后再滚动
const jumpSource = key => {
  activeTab.value = 'sources'
  nextTick(() => scrollToSource(key))
}

const collectEvidence = async () => {
  if (!selectedEvent.value || evidenceBusy.value) return
  evidenceBusy.value = true
  error.value = ''
  actionMessage.value = ''
  try {
    const payload = await collectJiangsuSmartEventEvidence(selectedEvent.value.event_id)
    selectedEvent.value = payload.event || selectedEvent.value
    actionMessage.value = `证据包已更新（${payload.collected || 1} 个事件）`
  } catch (err) {
    error.value = err?.message || '证据包抓取失败'
  } finally {
    evidenceBusy.value = false
  }
}

const openDispatchPage = () => {
  actionMessage.value = ''
  dispatchOrder.value = {
    orderType: selectedEvent.value?.platform_order_type || 'InstrumentFault',
    urgencyType: selectedEvent.value?.ai_task_priority === 'urgent' ? 'Urgent' : 'Middle',
    issuedTypes: ['App'],
    assignee: '运维处置人员',
    title: `${selectedEvent.value?.site_name || ''}智能事件处置工单`,
    description: aiDispatchDescription.value,
  }
  dispatchDialogVisible.value = true
}

const submitDispatchOrder = async () => {
  if (!selectedEvent.value || confirmationBusy.value) return
  if (!dispatchSubmitReady.value) return
  confirmationBusy.value = true
  actionMessage.value = ''
  try {
    const payload = await dispatchJiangsuSmartEventOrder(selectedEvent.value.event_id, {
      order_type: dispatchOrder.value.orderType,
      urgency_type: dispatchOrder.value.urgencyType,
      issued_types: [...dispatchOrder.value.issuedTypes],
      assignee: dispatchOrder.value.assignee.trim() || null,
      title: dispatchOrder.value.title.trim(),
      description: dispatchOrder.value.description.trim() || null,
    })
    selectedEvent.value = payload.event || selectedEvent.value
    dispatchDialogVisible.value = false
    actionMessage.value = '派单已提交，事件进入待反馈'
  } catch (err) {
    actionMessage.value = err?.message || '派单提交失败'
  } finally {
    confirmationBusy.value = false
  }
}

const openFeedbackDialog = () => {
  actionMessage.value = ''
  feedbackText.value = ''
  feedbackAttachmentNames.value = []
  feedbackDialogVisible.value = true
}

const handleFeedbackAttachments = event => {
  feedbackAttachmentNames.value = [...(event?.target?.files || [])].map(file => file.name)
}

const submitFeedback = async () => {
  if (!selectedEvent.value || confirmationBusy.value) return
  confirmationBusy.value = true
  actionMessage.value = ''
  try {
    const payload = await submitJiangsuSmartEventFeedback(
      selectedEvent.value.event_id,
      feedbackText.value.trim(),
      feedbackAttachmentNames.value,
    )
    selectedEvent.value = payload.event || selectedEvent.value
    feedbackDialogVisible.value = false
    actionMessage.value = '反馈已提交，AI 增量研判结论将自动更新'
  } catch (err) {
    actionMessage.value = err?.message || '反馈提交失败'
  } finally {
    confirmationBusy.value = false
  }
}

const reviewDialogVisible = ref(false)
const refreshSelectedReview = async () => {
  const payload = await getJiangsuSmartEvent(selectedEvent.value.event_id, { refresh: false })
  selectedEvent.value = payload.event
}

const compare = async eventIds => {
  viewMode.value = 'detail'
  detailLoading.value = true
  try {
    const payloads = await Promise.all(eventIds.map(id => getJiangsuSmartEvent(id, { refresh: false })))
    compareEvents.value = payloads.map(payload => payload.event).filter(Boolean)
    workspaceMode.value = 'compare'
  } catch (err) {
    error.value = err?.message || '事件对比加载失败'
  } finally {
    detailLoading.value = false
  }
}

const loadEvents = async (page = 1) => {
  if (loading.value) return
  if (listStartTime.value && listEndTime.value && new Date(listStartTime.value) > new Date(listEndTime.value)) {
    error.value = '开始时间不能晚于结束时间'
    actionMessage.value = error.value
    return
  }
  stopSyncWatch()
  loading.value = true
  error.value = ''
  actionMessage.value = ''
  activeQuery.value = {
    page: Number.isInteger(page) ? page : 1,
    limit: PAGE_SIZE,
    status: statusFilter.value,
    event_types: selectedEventTypes.value.length ? selectedEventTypes.value : undefined,
    level: levelFilter.value,
    keyword: keyword.value,
    start_time: listStartTime.value || undefined,
    end_time: listEndTime.value || undefined,
  }
  appliedTypeKey = JSON.stringify(activeQuery.value.event_types || [])
  try {
    const payload = await listJiangsuSmartEvents({ ...activeQuery.value, refresh: false })
    applyListPage(payload)
    lastSync.value = payload.source_metadata?.last_sync?.synced_at || null
    loading.value = false
    watchBackgroundSync()
  } catch (err) {
    error.value = err?.message || '智能事件加载失败'
  } finally {
    loading.value = false
  }
}

const resetFilters = () => {
  statusFilter.value = ''
  selectedEventTypes.value = [...(categoryEventTypes.value || [])]
  levelFilter.value = ''
  keyword.value = ''
  const range = defaultListTimeRange()
  listStartTime.value = range.start
  listEndTime.value = range.end
  loadEvents()
}

const SYNC_POLL_INTERVAL_MS = 15000
let syncGeneration = 0
let syncPollTimer = null
const syncing = ref(false)

const stopSyncWatch = () => {
  syncGeneration += 1
  if (syncPollTimer) { clearTimeout(syncPollTimer); syncPollTimer = null }
  syncing.value = false
}

const applySyncedEvents = payload => {
  applyListPage(payload)
}

const refreshCurrentDetail = async () => {
  const eventId = String(selectedId.value || '')
  if (!eventId || viewMode.value !== 'detail' || workspaceMode.value !== 'detail' || detailLoading.value) return
  try {
    const detail = await getJiangsuSmartEvent(eventId, { refresh: false })
    if (eventId !== String(selectedId.value || '') || !detail.event) return
    const current = selectedEvent.value || {}
    const signature = event => JSON.stringify([
      event.updated_at,
      event.event_status,
      event.ai_judgment?.final_response,
      (event.operation_records || []).length,
    ])
    const responseChanged = Boolean(detail.event.ai_judgment?.final_response)
      && current.ai_judgment?.final_response !== detail.event.ai_judgment?.final_response
    if (signature(current) === signature(detail.event)) return
    selectedEvent.value = detail.event
    if (responseChanged) actionMessage.value = 'AI 研判结果已更新，当前详情已同步'
  } catch {
    // 后台刷新失败保留当前详情，下一轮继续；主动操作错误仍由操作入口显式反馈。
  }
}

const pollSyncStatus = async (generation = syncGeneration) => {
  syncPollTimer = null
  try {
    const payload = await listJiangsuSmartEvents({ ...activeQuery.value, page: currentPage.value, refresh: false })
    if (generation !== syncGeneration) return
    if (payload.source_metadata?.last_sync?.synced_at) lastSync.value = payload.source_metadata.last_sync.synced_at
    applySyncedEvents(payload)
    await refreshCurrentDetail()
  } catch (err) {
    // 后台读取失败时保留列表，下次轮询重试。
  }
  if (generation !== syncGeneration) return
  syncPollTimer = setTimeout(() => pollSyncStatus(generation), SYNC_POLL_INTERVAL_MS)
}

const watchBackgroundSync = () => {
  stopSyncWatch()
  syncPollTimer = setTimeout(() => pollSyncStatus(syncGeneration), SYNC_POLL_INTERVAL_MS)
}

onUnmounted(() => {
  stopSyncWatch()
  detailRequestId += 1
  window.removeEventListener('resize', handleChartResize)
  document.removeEventListener('pointerdown', handleTypeMenuPointerDown)
  if (typeLoadTimer) {
    clearTimeout(typeLoadTimer)
    typeLoadTimer = null
  }
  chartResizeObserver?.disconnect()
  chartResizeObserver = null
  deltaChartInstance?.dispose()
  comparisonChartInstance?.dispose()
  weatherChartInstance?.dispose()
  deltaChartInstance = null
  comparisonChartInstance = null
  weatherChartInstance = null
})

watch(() => props.initialEventId, value => { if (value && value !== selectedId.value) openDetail(value) })

// Agent 焦点值到详情页签（与页内分区）的映射；未命中时不强行切换
const EVIDENCE_FOCUS_TARGETS = {
  alarm: { tab: 'timeline' },
  event: { tab: 'timeline' },
  base: { tab: 'timeline' },
  timeline: { tab: 'timeline' },
  monitoring: { tab: 'timeline' },
  data: { tab: 'timeline' },
  weather: { tab: 'sources', section: 'weather' },
  video: { tab: 'sources', section: 'video' },
  judgment: { tab: 'narrative' },
  ai: { tab: 'narrative' },
  impact: { tab: 'narrative' },
  disposal: { tab: 'disposal' },
  operation: { tab: 'disposal' },
  task: { tab: 'disposal' },
  tasks: { tab: 'disposal' },
}
const focusEvidenceSection = async () => {
  const focusKey = String(evidenceFocus.value || '').trim().toLowerCase()
  if (!focusKey) return
  const target = EVIDENCE_FOCUS_TARGETS[focusKey]
  if (!target) return
  await nextTick()
  activeTab.value = target.tab
  if (target.section) {
    // 页签用 v-if 挂载，切过去后等一拍再滚动
    await nextTick()
    scrollToSource(target.section)
  }
}

// immediate：面板首次挂载（含右侧面板被 AI 命令打开）时也要消费当前命令
watch(() => props.workspaceCommand, command => {
  if (!command) return
  if (command.type === 'open_event_detail' && command.event_id) openDetail(String(command.event_id))
  if (command.type === 'focus_evidence' && command.event_id) {
    evidenceFocus.value = command.focus || 'evidence'
    openDetail(String(command.event_id)).then(focusEvidenceSection)
  }
  if (command.type === 'compare_events' && Array.isArray(command.event_ids)) compare(command.event_ids.map(String).filter(Boolean))
  if (command.type === 'show_operation_history' && command.event_id) {
    openDetail(String(command.event_id)).then(() => { workspaceMode.value = 'history' })
  }
  if (command.type === 'open_task' && command.task_id) {
    listJiangsuSmartEventTasks({ limit: 1000 }).then(payload => {
      const task = (payload.tasks || []).find(item => item.task_id === command.task_id || item.scheduled_task_id === command.task_id)
      if (task) emit('open-task', task)
    })
  }
  if (command.type === 'show_event_list' || command.type === 'filter_event_list') {
    viewMode.value = 'list'
    workspaceMode.value = 'detail'
    const filters = command.filters || {}
    keyword.value = filters.keyword || command.query?.keyword || ''
    statusFilter.value = filters.status || filters.event_status || ''
    levelFilter.value = filters.level || filters.ai_suggested_level || ''
    // Agent 单值 event_type 与数组 event_types 统一回填到多选；未指定类型时回到入口默认勾选。
    const commandTypes = Array.isArray(filters.event_types) && filters.event_types.length
      ? filters.event_types.map(item => String(item).trim()).filter(Boolean)
      : (String(filters.event_type || filters.type || '').trim() ? [String(filters.event_type || filters.type).trim()] : [])
    selectedEventTypes.value = commandTypes.length ? commandTypes : [...(categoryEventTypes.value || [])]
    const defaultRange = defaultListTimeRange()
    listStartTime.value = filters.start_time || filters.startTime || defaultRange.start
    listEndTime.value = filters.end_time || filters.endTime || defaultRange.end
    loadEvents()
  }
}, { deep: true, immediate: true })
// 切换入口（外界环境 ↔ 仪器故障）时，按新类别重置默认勾选并刷新列表。
watch(() => props.category, () => {
  selectedEventTypes.value = [...(categoryEventTypes.value || [])]
  loadEvents()
})
// 演示冻结模式：读取后端固定窗口并作为默认时间范围；接口缺失（未部署）时静默回退。
const applyDemoFreezeWindow = async () => {
  try {
    const payload = await getJiangsuSmartEventDemoWindow()
    if (payload?.frozen && payload?.window?.start && payload?.window?.end) {
      freezeRange.value = {
        start: toDatetimeLocal(new Date(payload.window.start)),
        end: toDatetimeLocal(new Date(payload.window.end)),
      }
      if (!activeQuery.value?.start_time) {
        listStartTime.value = freezeRange.value.start
        listEndTime.value = freezeRange.value.end
      }
    }
  } catch {
    // 非冻结模式或旧后端：保持默认当天窗口。
  }
}
applyDemoFreezeWindow().then(() => loadEvents())
</script>

<style scoped>
/* 智能事件中心 · UI 规范落地版（frontend/docs/UI_DESIGN_SPEC.md）
   主色 var(--color-primary) / 文字 var(--text-1) var(--text-2) var(--text-3) / 边框 var(--border-1) var(--border-2) var(--border-3)
   表格对齐参考产品：表头 var(--table-header-bg)/var(--table-header-text)、行线 var(--table-row-line)、斑马纹 var(--table-zebra)、外框 var(--table-border) */

/* ========== 1. 根容器与页面框架 ========== */
.smart-event-center {
  height: 100%;
  box-sizing: border-box;
  overflow: auto;
  padding: 16px;
  background: #f5f7fa;
  color: var(--text-1);
}
.smart-event-center.detail-mode {
  width: calc(100% + 32px);
  height: calc(100% + 32px);
  margin: -16px;
  padding: 0;
}

/* ========== 2. 面板头部 ========== */
.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-height: 48px;
  margin: -16px -16px 16px;
  padding: 0 16px;
  border-bottom: 1px solid var(--border-2);
  background: var(--bg-container);
}
.detail-mode .panel-header { margin: 0; border-bottom: 1px solid var(--border-1); }
.panel-title { display: flex; align-items: center; gap: 8px; }
.panel-title h2 { margin: 0; color: var(--text-1); font-size: 16px; font-weight: 600; }
.title-mark { width: 4px; height: 16px; border-radius: 1px; background: var(--color-primary); }
.header-actions { display: flex; gap: 8px; }
.header-actions .close { color: var(--text-2); }
.button-icon { margin-right: 4px; font-size: 14px; }

/* ========== 3. 按钮体系 ========== */
.header-actions button, .header-back-button, .primary-button, .secondary-button,
.detail-button, .ai-button, .config-button, .disposal-button, .confirmation-actions button {
  box-sizing: border-box;
  min-height: 32px;
  border-radius: 4px;
  padding: 4px 14px;
  font-size: 13px;
  font-family: inherit;
  line-height: 20px;
  cursor: pointer;
  transition: all 0.2s ease;
}
.primary-button, .header-back-button {
  border: 1px solid var(--color-primary);
  background: var(--color-primary);
  color: var(--bg-container);
}
.primary-button:hover, .header-back-button:hover { border-color: var(--color-primary-hover); background: var(--color-primary-hover); }
.primary-button:active, .header-back-button:active { border-color: #096dd9; background: #096dd9; }
.secondary-button, .detail-button, .config-button, .header-actions button {
  border: 1px solid var(--border-3);
  background: var(--bg-container);
  color: var(--text-1);
}
.secondary-button:hover, .detail-button:hover, .config-button:hover, .header-actions button:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}
.secondary-button:active, .detail-button:active, .config-button:active { border-color: #096dd9; color: #096dd9; }
.confirmation-actions .secondary-button { color: var(--text-1); }
.confirmation-actions .secondary-button:hover { color: var(--color-primary); }
.primary-button:disabled, .secondary-button:disabled, .detail-button:disabled,
.config-button:disabled, .header-actions button:disabled, .confirmation-actions button:disabled {
  border-color: var(--border-3);
  background: var(--bg-muted);
  color: var(--text-disabled);
  cursor: not-allowed;
}
.primary-button:disabled { border-color: var(--color-primary-disabled); background: var(--color-primary-disabled); color: var(--text-3); }

/* ========== 4. 筛选工具栏 ========== */
.list-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-height: 60px;
  box-sizing: border-box;
  padding: 12px 16px;
  border-radius: 8px 8px 0 0;
  background: var(--bg-container);
  font-size: 13px;
}
.filter-row { display: flex; flex-wrap: wrap; align-items: center; flex: 1; gap: 12px 16px; }
.filter-row label { display: flex; align-items: center; gap: 8px; color: var(--text-2); white-space: nowrap; }
.filter-row input, .filter-row select {
  width: 160px;
  min-width: 0;
  height: 32px;
  box-sizing: border-box;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  padding: 0 10px;
  background: var(--bg-container);
  color: var(--text-1);
  font-size: 13px;
  font-family: inherit;
  outline: 0;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.filter-row input::placeholder { color: var(--text-3); }
.filter-row input:hover, .filter-row select:hover, .type-select-trigger:hover { border-color: var(--color-primary-hover); }
.filter-row input:focus, .filter-row select:focus, .type-select-trigger:focus-within {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}
.filter-row .time-filter input { width: 176px; }
.filter-row .keyword-filter { flex: 1; min-width: 260px; }
.filter-row .keyword-filter input { width: auto; min-width: 210px; }
.search-icon {
  position: relative;
  display: inline-block;
  width: 9px;
  height: 9px;
  margin-left: 5px;
  box-sizing: border-box;
  border: 1.5px solid currentColor;
  border-radius: 50%;
  vertical-align: -1px;
}
.search-icon::after {
  position: absolute;
  right: -4px;
  bottom: -2px;
  width: 4px;
  height: 1.5px;
  background: currentColor;
  content: '';
  transform: rotate(45deg);
  transform-origin: left center;
}
.type-filter { position: relative; display: flex; align-items: center; gap: 8px; color: var(--text-2); white-space: nowrap; }
.type-select-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 160px;
  height: 32px;
  box-sizing: border-box;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  padding: 0 10px;
  background: var(--bg-container);
  color: var(--text-1);
  font-size: 13px;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.type-trigger-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.type-trigger-arrow {
  width: 0;
  height: 0;
  border-left: 4px solid transparent;
  border-right: 4px solid transparent;
  border-top: 5px solid var(--text-3);
  transition: transform 0.15s ease;
}
.type-trigger-arrow.open { transform: rotate(180deg); }
.type-menu {
  position: absolute;
  top: calc(100% + 4px);
  left: 56px;
  z-index: 40;
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 280px;
  max-height: 300px;
  overflow-y: auto;
  padding: 6px;
  border: 1px solid var(--border-2);
  border-radius: 6px;
  background: var(--bg-container);
  box-shadow: 0 2px 8px rgba(31, 42, 68, 0.1);
}
.type-option {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 6px;
  border-radius: 4px;
  color: var(--text-1);
  cursor: pointer;
  font-size: 13px;
}
.type-option:hover { background: var(--bg-hover); }
.type-option input { width: 13px; height: 13px; margin: 0; flex: 0 0 auto; accent-color: var(--color-primary); }
.type-menu-actions {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  margin-top: 4px;
  border-top: 1px solid var(--border-1);
  padding: 6px 4px 2px;
}
.type-menu-actions button {
  border: 1px solid var(--border-3);
  border-radius: 4px;
  background: var(--bg-container);
  color: var(--text-1);
  cursor: pointer;
  padding: 3px 10px;
  font-size: 12px;
  font-family: inherit;
}
.type-menu-actions button:hover { border-color: var(--color-primary); color: var(--color-primary); }
.action-message { color: var(--text-2); font-size: 12px; }
.detail-action-message {
  flex: none;
  margin: 0 16px 10px;
  padding: 8px 12px;
  border: 1px solid #b7eb8f;
  border-radius: 6px;
  background: #f6ffed;
  color: #237804;
  font-size: 13px;
}
.detail-action-message.is-error { border-color: #ffccc7; background: #fff1f0; color: #cf1322; }
.list-action-message { display: block; padding: 0 16px 8px; background: var(--bg-container); }

/* ========== 5. 统计条 ========== */
.list-metrics {
  display: flex;
  align-items: center;
  gap: 0;
  margin-top: 10px;
  padding: 0 16px;
  border-radius: 8px 8px 0 0;
  background: var(--bg-container);
}
.list-metrics div {
  display: flex;
  flex: none;
  align-items: center;
  gap: 7px;
  min-width: 150px;
  padding: 12px 24px 12px 0;
}
.list-metrics div i { width: 8px; height: 8px; border-radius: 50%; background: var(--color-primary); }
.list-metrics .metric-pending i { background: var(--chart-8); }
.list-metrics .metric-station i { background: var(--chart-6); }
.list-metrics .metric-sync i { background: var(--color-success); }
.list-metrics span { color: var(--text-2); font-size: 12px; }
.list-metrics strong { color: var(--text-1); font-size: 16px; font-weight: 600; white-space: nowrap; }
.list-metrics .metric-total strong { color: var(--color-primary); }
.list-metrics .metric-pending strong { color: var(--chart-8); }
.list-metrics .metric-station strong { color: var(--chart-6); }
.list-metrics .metric-sync strong { color: var(--color-success); font-size: 12px; }
.list-metrics > b { margin-left: auto; color: var(--text-2); font-size: 12px; font-weight: 400; }

/* ========== 6. 事件表格（对齐参考产品数据表格） ========== */
.event-table-wrap {
  overflow: auto;
  border: 1px solid var(--table-border);
  border-radius: 0 0 8px 8px;
  background: var(--bg-container);
}
.event-table { width: 100%; min-width: 1000px; border-collapse: collapse; table-layout: fixed; }
.event-table th, .event-table td {
  height: 40px;
  box-sizing: border-box;
  padding: 8px 12px;
  border: 1px solid var(--table-row-line);
  text-align: center;
  vertical-align: middle;
  word-break: break-word;
  font-size: 13px;
}
.event-table th { color: var(--table-header-text); background: var(--table-header-bg); font-weight: var(--font-weight-semibold); }
.event-table td { color: var(--text-1); }
.event-table tbody tr:nth-child(2n) { background: var(--table-zebra); }
.event-table tbody tr { cursor: pointer; }
.event-table tbody tr:hover { background: var(--color-primary-bg); }
.event-table th:nth-child(1) { width: 46px; }.event-table th:nth-child(2) { width: 72px; }.event-table th:nth-child(3) { width: 165px; }.event-table th:nth-child(4) { width: 100px; }.event-table th:nth-child(5) { width: 112px; }.event-table th:nth-child(6) { width: 82px; }.event-table th:nth-child(7) { width: 55px; }.event-table th:nth-child(8) { width: 105px; }.event-table th:nth-child(9) { width: 130px; }.event-table th:nth-child(10) { width: 150px; }
.event-name { display: block; text-align: left; }
.event-name strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-1); font-weight: 500; }
.event-name small { color: var(--text-3); font-size: 12px; }
.tag-cell { text-align: left; }
.operation-cell { min-width: 130px; white-space: nowrap; }
.operation-cell button { white-space: nowrap; }
.operation-cell .detail-button { margin-left: 6px; }
.detail-button, .ai-button { min-height: 28px; padding: 3px 10px; font-size: 12px; line-height: 20px; }
.ai-button { border: 1px solid var(--color-primary); background: var(--color-primary); color: var(--bg-container); }
.ai-button:hover { border-color: var(--color-primary-hover); background: var(--color-primary-hover); }
.ai-button:active { border-color: #096dd9; background: #096dd9; }
.ai-button:disabled { border-color: var(--color-primary-disabled); background: var(--color-primary-disabled); color: var(--text-3); opacity: 1; cursor: not-allowed; }
.table-chip { display: inline-flex; align-items: center; border: 1px solid transparent; border-radius: 4px; padding: 2px 8px; font-size: 12px; white-space: nowrap; }
.table-chip.pending { border-color: var(--border-2); color: var(--text-2); background: var(--bg-muted); }
.table-chip.warning { border-color: #ffe58f; color: var(--color-warning-text); background: var(--color-warning-bg); }
.table-chip.success { border-color: #b7eb8f; color: #389e0d; background: var(--color-success-bg); }
.tag-chip-wrap { display: flex; flex-wrap: wrap; gap: 4px; }
.clue-chip {
  display: inline-block;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  padding: 1px 6px;
  background: var(--bg-muted);
  color: var(--text-2);
  font-size: 11px;
}
.clue-chip.video { border-color: #d3adf7; background: #f9f0ff; color: #531dab; }
.clue-chip.data { border-color: #91d5ff; background: var(--color-primary-bg); color: #0958d9; }
.clue-chip.alarm { border-color: var(--color-danger-hover); background: var(--color-danger-bg); color: var(--color-danger); }
.clue-chip.missing { border-color: #b7eb8f; background: var(--color-success-bg); color: #389e0d; }
.clue-chip.exceed { border-color: #ffadd2; background: #fff0f6; color: #c41d7f; }
.clue-chip.compliance { border-color: #ffe58f; background: var(--color-warning-bg); color: var(--color-warning-text); }
.clue-chip.primary-ev { border-color: #91d5ff; background: var(--color-primary-bg); color: #0958d9; }
.tag-more { border: 0; background: transparent; color: var(--color-primary); cursor: pointer; padding: 2px; font-size: 11px; font-family: inherit; }
.tag-more:hover { text-decoration: underline; }
.delta-flag {
  display: inline-block;
  margin-top: 4px;
  border: 1px solid #ffe58f;
  border-radius: 4px;
  padding: 1px 6px;
  background: var(--color-warning-bg);
  color: var(--color-warning-text);
  font-size: 11px;
}
.event-pagination { display: flex; justify-content: flex-end; align-items: center; gap: 12px; padding: 12px 0; }
.event-pagination span { color: var(--text-2); font-size: 12px; }
.event-pagination button {
  min-height: 28px;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  background: var(--bg-container);
  color: var(--text-1);
  cursor: pointer;
  padding: 3px 12px;
  font-size: 12px;
  font-family: inherit;
  transition: all 0.2s ease;
}
.event-pagination button:hover:not(:disabled) { border-color: var(--color-primary); color: var(--color-primary); }
.event-pagination button:disabled { border-color: var(--border-2); background: var(--bg-muted); color: var(--text-disabled); cursor: not-allowed; }

/* ========== 7. 状态与空态 ========== */
.state { padding: 48px 10px; color: var(--text-3); text-align: center; font-size: 13px; border-radius: 0 0 8px 8px; background: var(--bg-container); }
.state.error { color: var(--color-danger); }

/* ========== 8. 详情页头部 ========== */
.detail-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  padding: 12px 16px;
  background: var(--bg-container);
}
.detail-header h3 { max-width: 600px; margin: 0; font-size: 16px; font-weight: 600; }
.detail-header p { margin: 5px 0 0; color: var(--text-2); font-size: 12px; }
.source-rows-disclosure {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 5px;
  background: #f8fafc;
  color: #64748b;
  font-size: 12px;
}
.source-rows-disclosure button { padding: 0; border: 0; background: transparent; color: #0958d9; font: inherit; cursor: pointer; }
.source-rows-disclosure button:hover { text-decoration: underline; }
.status-badge { flex: none; border: 1px solid #ffe58f; border-radius: 4px; padding: 3px 9px; color: var(--color-warning-text); background: var(--color-warning-bg); font-size: 12px; }
.muted { color: var(--text-2); font-size: 12px; }

/* ========== 9. 时间线视图（事件脉络）与页签 ========== */
/* 详情页在 detail-mode 下已占满视口（根节点定高），内容区改成纵向 flex：
   头部与页签行固定高度，「事件脉络」的证据区与「其他证据」等页签各自内部滚动 */
.event-detail {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
  padding: 0 16px 12px;
}
.event-detail .detail-header { flex: none; margin: 0 -16px; }
.detail-mode .event-detail { flex: 1 1 0%; min-height: 0; }

/* 结论条 */
.tl-summary { flex: none; }
.tl-summary :deep(.review-summary) { margin: 0; }

/* 页签行：左边是页签，右边（仅"事件脉络"页）是图例、（"其他证据"页）是重新获取证据 */
.tl-tabbar {
  display: flex;
  flex: none;
  align-items: center;
  border-bottom: 1px solid var(--border-2);
}

.tl-tabs {
  display: flex;
  flex: none;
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
  font-size: var(--text-size-sm, 13px);
  white-space: nowrap;
  cursor: pointer;
}

.tl-tab:hover { color: var(--color-primary); }

.tl-tab.is-active {
  color: var(--color-primary);
  font-weight: var(--font-weight-semibold, 600);
  box-shadow: inset 0 -2px 0 var(--color-primary);
}

.tl-tab em {
  margin-left: 5px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--bg-muted);
  color: var(--text-3);
  font-size: 12px;
  font-style: normal;
  font-weight: 400;
  white-space: nowrap;
}

.tl-tab em.is-alert {
  background: var(--color-warning-bg, #fff7e6);
  color: var(--color-warning-text, #ad6800);
}

.tl-source-refresh {
  flex: none;
  height: 26px;
  margin-left: auto;
  padding: 0 11px;
  border: 1px solid #91caff;
  border-radius: 5px;
  background: #f0f7ff;
  color: #0958d9;
  font: 12px var(--font-family);
  cursor: pointer;
}
.tl-source-refresh:hover:not(:disabled) { border-color: #1677ff; background: #e6f4ff; }
.tl-source-refresh:disabled { opacity: 0.65; cursor: wait; }

.tl-legend {
  display: inline-flex;
  flex: 1 1 0%;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  min-width: 0;
  padding-right: 8px;
  color: var(--text-3);
  font-size: 12px;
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
.tl-legend .tone-clue { --tone: var(--color-danger, #cf1322); }
.tl-legend .tone-judge { --tone: #1677ff; }
.tl-legend .tone-process { --tone: #2563c4; }
.tl-legend .tone-exclude { --tone: #d4380d; }
.tl-legend .tone-uncertain { --tone: #d48806; }
.tl-legend .tone-keep { --tone: #389e0d; }

/* 图例是锦上添花（节点面板的色条已标注类别）；视口不够宽时整段让位，页签行保持一行 */
@media (max-width: 1599px) {
  .tl-legend { display: none; }
}

.tl-evidence {
  display: grid;
  flex: 1 1 0%;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 34%);
  min-height: 0;
  overflow: hidden;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md, 8px);
  background: var(--bg-container);
}

/* 时间线带按"放得下所有行"向详情区要高度，空间不够时被压缩到每侧一行加折叠入口，余下都给曲线 */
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
  font-size: 12px;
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
  font-family: var(--font-mono, Consolas, monospace);
  font-weight: 600;
}
.tl-slice .is-missing dd { color: var(--color-danger); }
.tl-slice.is-empty { color: var(--text-3); }
/* 证据区较矮时收起气象这类背景数据，切片保持一行不换行：
   各项不压缩，放不下时只让最长的"同区均值"省略，右侧的展开入口始终可见 */
.tl-slice.is-collapsed { flex-wrap: nowrap; }
.tl-slice.is-collapsed > .is-secondary { display: none; }
.tl-slice.is-collapsed > div { flex: none; white-space: nowrap; }
.tl-slice.is-collapsed > .is-nearby { flex: 0 1 auto; min-width: 0; }
.tl-slice.is-collapsed > .is-nearby dd { overflow: hidden; text-overflow: ellipsis; }
/* 矮屏下展开气象：展开后的两行盖在曲线底部的横轴上，不把证据区撑出滚动条 */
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
  font-size: 12px;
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
.tl-node-head.tone-fail,
.tl-node-head.tone-clue { --tone: var(--color-danger, #cf1322); }
.tl-node-head.tone-unknown { --tone: #94a3b8; }
.tl-node-head.tone-judge { --tone: #1677ff; }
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
.tl-node-kind { color: var(--text-3); font-size: 12px; white-space: nowrap; }
.tl-node-head strong { color: var(--text-1); font-size: 13px; font-weight: var(--font-weight-semibold, 600); }
.tl-node-head time { color: var(--text-2); font-family: var(--font-mono, Consolas, monospace); font-size: 12px; text-align: right; }

.tl-kv {
  display: grid;
  /* 标签列随最长的标签撑开（不少于 72px），不折成两行 */
  grid-template-columns: minmax(72px, max-content) minmax(0, 1fr);
  gap: 8px 10px;
  margin: 0;
  padding: 10px 14px;
}

.tl-kv dt { color: var(--text-3); font-size: 12px; }
.tl-kv dd {
  margin: 0;
  color: var(--text-1);
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.tl-pre { white-space: pre-wrap; }

.tl-list { margin: 0; padding-left: 18px; }
.tl-list li + li { margin-top: 3px; }

.tl-node-block {
  display: grid;
  gap: 6px;
  padding: 10px 14px;
  border-top: 1px solid var(--border-1);
}
.tl-node-block h5 { margin: 0; color: var(--text-2); font-size: 12px; font-weight: 600; }
.tl-node-block p { margin: 0; color: var(--text-2); font-size: 12px; line-height: 1.6; }
.tl-node-block .link-btn { justify-self: start; }

.link-btn {
  align-self: flex-start;
  border: 0;
  background: transparent;
  color: var(--color-primary);
  cursor: pointer;
  padding: 0;
  font-size: 12px;
  font-family: inherit;
}

.link-btn:hover { text-decoration: underline; }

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
  font-size: 12px;
}
.tl-source-list em { margin-left: auto; color: var(--text-3); font-size: 12px; font-style: normal; }
.tl-source-dot,
.tl-source-nav i {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--text-disabled, #c0c8d4);
}
.tl-source-dot.st-ok,
.tl-source-nav .st-ok i { background: var(--color-success); }
.tl-source-dot.st-warn,
.tl-source-nav .st-warn i { background: var(--color-warning, #d7a84e); }

/* 时间线以外的页签（核验项 / AI 梳理 / 处置 / 其他证据）：占满剩余高度，各自滚动 */
.tl-page {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
  overflow: auto;
  padding-right: 4px;
}

.tl-page-lead { flex: none; margin: 0; color: var(--text-3); font-size: 12px; }

.tl-page-card {
  flex: none;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md, 8px);
  background: var(--bg-container);
  padding: 12px 16px;
}
.tl-page-card .section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin: 0 0 8px;
}
.tl-page-card .section-head h4 { margin: 0; color: var(--text-1); font-size: 13px; font-weight: 600; }

/* 核验项分组：左侧色条给出该组的结论色（不通过红、待补证橙、通过绿） */
.tl-check-group {
  flex: none;
  border: 1px solid var(--border-2);
  border-left: 3px solid var(--border-3, #d9d9d9);
  border-radius: var(--radius-md, 8px);
  background: var(--bg-container);
}
.tl-check-group.is-fail { border-left-color: var(--color-danger); }
.tl-check-group.is-uncertain { border-left-color: #d48806; }
.tl-check-group.is-pass { border-left-color: var(--color-success); }

.tl-check-group > summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  color: var(--text-1);
  cursor: pointer;
  list-style: none;
}
.tl-check-group > summary::-webkit-details-marker { display: none; }
.tl-check-group > summary h4 { margin: 0; font-size: 13px; font-weight: var(--font-weight-semibold, 600); }
.tl-check-group > summary span { color: var(--text-3); font-size: 12px; }

.tl-check { padding: 8px 12px; border-top: 1px solid var(--border-1); }
.tl-check header { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.tl-check header strong { color: var(--text-1); font-size: 12px; }
.tl-check-scope { margin-left: auto; color: var(--text-3); font-size: 12px; }
.tl-check p {
  margin: 5px 0 0;
  color: var(--text-2);
  font-size: 12px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.tl-check-missing { padding: 5px 8px; border-radius: 4px; background: var(--color-warning-bg, #fffbe6); color: var(--color-warning-text, #ad6800) !important; }
.tl-check-missing b { margin-right: 8px; font-weight: 600; }

/* 事件脉络页小时曲线的污染物切换器（与气象图/对比图右上角切换同款），色标与曲线同色 */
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
  border-radius: var(--radius-md, 8px);
  background: var(--bg-container);
}

.tl-source-nav button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--border-3);
  border-radius: 999px;
  background: var(--bg-container);
  color: var(--text-2);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.tl-source-nav button:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

/* 来源卡片沿用原证据工作台的样式（workbench-section），只是放进 tl-sources 页内滚动 */
.tl-sources .workbench-section { scroll-margin-top: 46px; }
.workbench-section {
  flex: none;
  margin: 0;
  border: 1px solid var(--border-2);
  border-radius: var(--radius-md, 8px);
  background: var(--bg-container);
  padding: 12px 16px 16px;
}
.workbench-section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 36px;
  margin: 0 0 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-1);
}
.workbench-section-header h3 { margin: 0; color: var(--text-1); font-size: 14px; font-weight: 600; }
.source-status { border-radius: 4px; padding: 2px 8px; font-size: 12px; line-height: 20px; }
.source-status.ok { color: #389e0d; background: var(--color-success-bg); }
.source-status.empty { color: var(--text-2); background: var(--bg-muted); }
.source-status.bad { color: var(--color-danger); background: var(--color-danger-bg); }
.source-summary { margin: 0 0 8px; color: var(--text-2); font-size: 12px; line-height: 1.6; }
.source-meta { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 0 0 10px; color: var(--text-3); font-size: 12px; }

/* ========== 9b. 事件信息网格 / 告警内容 / 线索标签 ========== */
.event-grid { display: grid; grid-template-columns: repeat(2, minmax(240px, 1fr)); }
.event-grid-item { display: grid; grid-template-columns: 90px minmax(0, 1fr); min-width: 0; border-bottom: 1px solid var(--border-1); }
.event-grid-item span, .event-grid-item strong {
  display: flex;
  align-items: center;
  min-height: 42px;
  padding: 8px 10px;
  box-sizing: border-box;
  overflow-wrap: anywhere;
  font-size: 12px;
}
.event-grid-item span { background: var(--bg-muted); color: var(--text-2); font-weight: 400; }
.event-grid-item strong { color: var(--text-1); font-weight: 400; }
.merged-alarm-content { margin-top: 12px; border-radius: 6px; padding: 12px 16px; background: var(--bg-muted); }
.merged-alarm-content h4 { margin: 0 0 10px; color: var(--text-1); font-size: 14px; font-weight: 600; line-height: 20px; }
.merged-alarm-content h4 .alarm-count { color: var(--text-3); font-weight: 400; font-size: 12px; }
.merged-alarm-content ol { margin: 0; padding-left: 18px; }
.merged-alarm-content li { margin-bottom: 10px; color: var(--text-2); font-size: 12px; line-height: 1.7; }
.merged-alarm-content li:last-child { margin-bottom: 0; }
.merged-alarm-content .alarm-meta { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.merged-alarm-content .alarm-meta time { color: var(--text-3); font-size: 11px; }
.merged-alarm-content .alarm-meta strong { color: var(--color-primary); font-size: 12px; font-weight: 500; }
.merged-alarm-content p { margin: 0; color: var(--text-2); font-size: 12px; line-height: 1.7; overflow-wrap: anywhere; }
.merged-alarm-content .alarm-group-badge { border-radius: 4px; padding: 1px 6px; background: var(--color-primary-bg); color: #0958d9; font-size: 11px; line-height: 16px; }
.merged-alarm-content .alarm-group-summary { margin: 2px 0 0; color: var(--text-1); }
.merged-alarm-content .alarm-group-raw { margin-top: 6px; }
.merged-alarm-content .alarm-group-raw summary { cursor: pointer; color: var(--color-primary); font-size: 11px; user-select: none; }
.merged-alarm-content .alarm-group-raw summary:hover { text-decoration: underline; }
.merged-alarm-content .alarm-group-raw ol { margin: 8px 0 0; padding-left: 16px; }
.merged-alarm-content .alarm-group-raw li { margin-bottom: 8px; border-left: 2px solid var(--border-2); padding-left: 8px; }
.merged-alarm-content .source-empty { min-height: auto; margin: 0; color: var(--text-3); font-size: 12px; }
.detail-tag-row { display: flex; align-items: flex-start; gap: 10px; margin-top: 12px; border-radius: 6px; padding: 10px 12px; background: var(--bg-muted); }
.detail-tag-title { flex: none; color: var(--text-2); font-size: 12px; line-height: 22px; }
.detail-tag-row .tag-chip-wrap { flex: 1; }
.detail-tag-row .clue-chip { max-width: none; font-size: 12px; }

/* ========== 11. AI 研判面板 ========== */
.j-note { margin: 0 0 10px; color: var(--text-1); font-size: 13px; line-height: 1.7; }
.judgment-details { margin-top: 16px; border-top: 1px solid var(--border-1); padding-top: 12px; }
.judgment-details summary { cursor: pointer; color: var(--text-1); font-size: 13px; font-weight: 600; user-select: none; }
.judgment-details summary:hover { color: var(--color-primary); }
.judgment-details section { margin-top: 14px; overflow-wrap: anywhere; }
.judgment-details h4 { margin: 0 0 6px; color: var(--text-1); font-size: 13px; font-weight: 600; }
.judgment-actions { display: flex; gap: 10px; padding: 4px 0 8px; }
.judgment-done-note { margin: 0; color: var(--text-3); font-size: 12px; line-height: 1.6; }
.delta-note { margin-top: 10px; border-left: 3px solid var(--color-warning); border-radius: 0 4px 4px 0; padding: 8px 10px; background: var(--color-warning-bg); color: var(--color-warning-text); font-size: 12px; }
.judgment-history { margin-top: 12px; border-top: 1px dashed var(--border-1); padding-top: 10px; }
.judgment-history h4 { margin: 0 0 8px; color: var(--text-2); font-size: 12px; font-weight: 600; }
.judgment-history ol { margin: 0; padding-left: 18px; }
.judgment-history li { margin-bottom: 8px; color: var(--text-2); font-size: 12px; }
.judgment-history li strong { margin-right: 8px; color: var(--text-1); }
.judgment-history li span { color: var(--text-3); font-size: 11px; }

/* ========== 12. 处置操作 / 操作历史 / 任务卡片 ========== */
.disposal-actions { display: flex; gap: 10px; padding: 6px 0; }
.disposal-button { min-width: 112px; border: 1px solid var(--color-primary); background: var(--bg-container); color: var(--color-primary); }
.disposal-button:hover:not(:disabled) { border-color: var(--color-primary-hover); color: var(--color-primary-hover); }
.disposal-button.primary { background: var(--color-primary); color: var(--bg-container); }
.disposal-button.primary:hover:not(:disabled) { border-color: var(--color-primary-hover); background: var(--color-primary-hover); color: var(--bg-container); }
.disposal-button:disabled { border-color: var(--border-2); background: var(--bg-muted); color: var(--text-disabled); cursor: not-allowed; }
.operation-history-block { margin-top: 14px; border-top: 1px dashed var(--border-1); padding-top: 10px; }
.operation-history-block h4 { margin: 0 0 8px; color: var(--text-2); font-size: 12px; font-weight: 600; }
.operation-list { margin: 0; padding-left: 18px; }
.operation-list li { margin-bottom: 8px; color: var(--text-2); font-size: 12px; }
.operation-list li strong { display: inline-block; margin-right: 8px; color: var(--text-1); }
.operation-list li span { display: block; color: var(--text-2); line-height: 1.6; overflow-wrap: anywhere; }
.operation-list li small { display: block; margin-top: 2px; color: var(--text-3); font-size: 11px; }
.task-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  margin-top: 8px;
  border: 1px solid var(--border-2);
  border-radius: 6px;
  background: var(--bg-container);
  color: var(--text-1);
  cursor: pointer;
  padding: 10px 12px;
  text-align: left;
  font-family: inherit;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.task-card:hover { border-color: var(--color-primary); box-shadow: 0 1px 2px rgba(31, 42, 68, 0.06); }
/* 工作台内的只读卡片：不响应悬停，也不像可点击的样子 */
.task-card.is-static { cursor: default; }
.task-card.is-static:hover { border-color: var(--border-2); box-shadow: none; }
.task-card span:first-child { display: grid; gap: 4px; }
.task-card small { color: var(--text-3); font-size: 12px; }
.task-arrow { white-space: nowrap; color: var(--color-primary); font-size: 12px; }

/* ========== 13. 数据源表格 / 图表 / 对比 / 视频 ========== */
.source-table-wrap { width: 100%; overflow: auto; border: 1px solid var(--table-row-line); border-radius: 4px; }
.source-table { width: 100%; min-width: 720px; border-collapse: collapse; table-layout: auto; }
.source-table th, .source-table td { border-right: 1px solid var(--table-row-line); border-bottom: 1px solid var(--table-row-line); padding: 8px 10px; text-align: left; font-size: 12px; }
.source-table th { position: sticky; top: 0; z-index: 1; color: var(--table-header-text); background: var(--table-header-bg); font-weight: var(--font-weight-semibold); white-space: nowrap; }
.source-table td { max-width: 360px; color: var(--text-1); line-height: 1.55; white-space: normal; word-break: break-word; vertical-align: top; }
.source-table tbody tr:nth-child(2n) { background: var(--table-zebra); }
.source-table tbody tr:hover { background: var(--color-primary-bg); }
.source-table tr:last-child td { border-bottom: 0; }
.source-table th:last-child, .source-table td:last-child { border-right: 0; }
.source-empty { min-height: 88px; display: flex; align-items: center; justify-content: center; margin: 0; color: var(--text-3); font-size: 12px; }
.minute-line-chart { margin-bottom: 16px; }
.chart-canvas { width: 100%; height: 300px; }
.weather-chart-canvas { height: 580px; }
.delta-canvas { height: 260px; }
.regional-delta-block { margin-top: 16px; border-top: 1px dashed var(--border-1); padding-top: 12px; }
.regional-delta-block h4 { margin: 0 0 8px; color: var(--text-1); font-size: 14px; font-weight: 600; line-height: 20px; }
.delta-legend { margin: 8px 0 0; color: var(--text-3); font-size: 12px; line-height: 1.6; }
.comparison-overview { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 10px; }
.comparison-overview > div { border-radius: 6px; padding: 9px 12px; background: var(--bg-muted); }
.comparison-overview span, .comparison-overview small { color: var(--text-3); font-size: 12px; }
.comparison-overview strong { display: block; margin-top: 4px; color: var(--text-1); font-size: 13px; }
.comparison-overview small { margin-left: 3px; }
.comparison-analysis-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-top: 14px; }
.comparison-analysis-panel { min-width: 0; overflow-x: auto; }
.comparison-analysis-panel h4, .comparison-records-wrap h4 { margin: 0 0 6px; color: var(--text-1); font-size: 13px; font-weight: 600; }
.comparison-delta-table { min-width: 100%; }
.comparison-delta-table th, .comparison-delta-table td { text-align: right; white-space: nowrap; }
.comparison-delta-table th:first-child, .comparison-delta-table td:first-child { text-align: left; }
.comparison-records-wrap { margin-top: 14px; }
.comparison-chart-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.comparison-pollutant-switch { display: flex; flex-wrap: wrap; gap: 2px; border-radius: 4px; padding: 2px; background: #f5f7fa; }
.comparison-pollutant-switch button {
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
.comparison-pollutant-switch button:hover { color: var(--color-primary); }
.comparison-pollutant-switch button.active { background: var(--bg-container); color: var(--color-primary); box-shadow: 0 1px 3px rgba(31, 42, 68, 0.14); font-weight: 600; }
.weather-pollutant-switch { justify-content: flex-end; margin-bottom: 6px; }
.comparison-chart-canvas { height: 360px; }
.video-evidence-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 12px; }
.video-evidence-card { margin: 0; border: 1px solid var(--border-2); border-radius: 6px; overflow: hidden; background: var(--bg-container); }
.video-evidence-card img { display: block; width: 100%; height: 130px; object-fit: cover; cursor: zoom-in; }
.video-evidence-missing { display: flex; align-items: center; justify-content: center; height: 130px; border: 1px dashed var(--border-3); border-radius: 6px 6px 0 0; color: var(--text-3); font-size: 12px; background: var(--bg-muted); }
.video-evidence-card figcaption { display: grid; gap: 2px; padding: 8px 10px; }
.video-evidence-card figcaption strong { color: var(--text-1); font-size: 12px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.video-evidence-card figcaption span { color: var(--text-3); font-size: 11px; }

/* ========== 14. 对话框与图片预览 ========== */
.archive-overlay { position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; background: rgba(0, 0, 0, 0.45); }
.archive-dialog {
  width: min(560px, calc(100vw - 32px));
  box-sizing: border-box;
  border-radius: 8px;
  padding: 0 20px 18px;
  background: var(--bg-container);
  box-shadow: 0 8px 24px rgba(31, 42, 68, 0.16);
}
.archive-dialog > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 48px;
  margin: 0 -20px 16px;
  padding: 0 20px;
  border-bottom: 1px solid var(--border-1);
}
.archive-dialog > header strong { color: var(--text-1); font-size: 15px; font-weight: 600; }
.archive-dialog > header button { border: 0; background: transparent; color: var(--text-3); cursor: pointer; font-size: 22px; }
.archive-dialog > header button:hover { color: var(--text-1); }
.dialog-note { margin: -4px 0 12px; color: var(--text-3); font-size: 12px; }
.dispatch-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); margin: 0 0 12px; }
.dispatch-facts div { display: grid; grid-template-columns: 90px minmax(0, 1fr); min-width: 0; border-bottom: 1px solid var(--border-1); }
.dispatch-facts div:nth-last-child(-n+2) { border-bottom: 0; }
.dispatch-facts dt, .dispatch-facts dd { margin: 0; padding: 8px 10px; font-size: 12px; overflow-wrap: anywhere; }
.dispatch-facts dt { background: var(--bg-muted); color: var(--text-2); }
.dispatch-facts dd { color: var(--text-1); }
.dispatch-form { display: grid; gap: 10px; margin-bottom: 12px; }
.dispatch-form label { display: grid; gap: 5px; color: var(--text-2); font-size: 12px; }
.dispatch-form input, .dispatch-form select, .dispatch-form textarea {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  padding: 7px 10px;
  font: inherit;
  font-size: 12px;
  color: var(--text-1);
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.dispatch-form input:hover, .dispatch-form select:hover, .dispatch-form textarea:hover { border-color: var(--color-primary-hover); }
.dispatch-form input:focus, .dispatch-form select:focus, .dispatch-form textarea:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
  outline: 0;
}
.dispatch-description { display: block; color: var(--text-2); font-size: 12px; }
.dispatch-description span { display: block; margin-bottom: 6px; }
.dispatch-description textarea { width: 100%; box-sizing: border-box; resize: vertical; }
.dispatch-attachment input { padding: 5px; }
.attachment-names { margin: -4px 0 10px; color: var(--text-3); font-size: 11px; }
.confirmation-actions { display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-top: 8px; }
.dispatch-dialog { width: min(680px, calc(100vw - 32px)); }
.dispatch-body { max-height: calc(100vh - 220px); overflow-y: auto; }
.dispatch-field { display: grid; gap: 5px; color: var(--text-2); font-size: 12px; }
.dispatch-field input, .dispatch-field select, .dispatch-field textarea { font-size: 13px; }
.required { color: var(--color-danger); font-style: normal; }
.radio-group, .checkbox-group { display: flex; flex-wrap: wrap; gap: 8px 16px; }
.radio-option, .checkbox-option { display: flex; align-items: center; gap: 6px; color: var(--text-1); font-size: 13px; cursor: pointer; }
.radio-option input, .checkbox-option input { width: 14px; height: 14px; margin: 0; accent-color: var(--color-primary); cursor: pointer; }
.image-preview-overlay { position: fixed; inset: 0; z-index: 60; display: flex; align-items: center; justify-content: center; background: rgba(0, 0, 0, 0.6); }
.image-preview-image { max-width: 90vw; max-height: 90vh; border-radius: 8px; box-shadow: 0 8px 24px rgba(31, 42, 68, 0.16); }
.image-preview-close { position: fixed; top: 24px; right: 32px; border: 0; background: transparent; color: var(--bg-container); cursor: pointer; font-size: 32px; }
.image-preview-close:hover { color: var(--border-3); }

/* ========== 15. 配置页 ========== */
.config-page { padding: 16px; }
.config-header { margin-bottom: 16px; }
.config-header h3 { margin: 0 0 4px; color: var(--text-1); font-size: 15px; font-weight: 600; }
.config-header p { margin: 0; color: var(--text-3); font-size: 12px; }
.config-body { border: 1px solid var(--border-2); border-radius: 8px; background: var(--bg-container); padding: 16px; box-shadow: 0 1px 2px rgba(31, 42, 68, 0.06); }
.config-section { margin-bottom: 18px; }
.config-section h4 { margin: 0 0 10px; color: var(--text-1); font-size: 13px; font-weight: 600; }
.config-row { display: flex; flex-wrap: wrap; gap: 12px; }
.config-row label { display: flex; flex: 1; flex-direction: column; gap: 4px; min-width: 140px; color: var(--text-2); font-size: 12px; }
.config-row input, .config-row select {
  width: 100%;
  box-sizing: border-box;
  height: 32px;
  border: 1px solid var(--border-3);
  border-radius: 4px;
  padding: 6px 8px;
  font-size: 12px;
  font-family: inherit;
  color: var(--text-1);
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.config-row input:hover, .config-row select:hover { border-color: var(--color-primary-hover); }
.config-row input:focus, .config-row select:focus { border-color: var(--color-primary); box-shadow: 0 0 0 3px var(--color-primary-ring); outline: 0; }
.full-width-label { width: 100%; flex-basis: 100%; }
.dictionary-input { width: 100%; box-sizing: border-box; border: 1px solid var(--border-3); border-radius: 4px; padding: 6px 8px; font-size: 12px; color: var(--text-1); font-family: monospace; resize: vertical; }
.dictionary-input:focus { border-color: var(--color-primary); box-shadow: 0 0 0 3px var(--color-primary-ring); outline: 0; }
.config-actions { display: flex; align-items: center; gap: 10px; margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--border-1); }
.config-save-msg { font-size: 12px; }
.config-save-msg.ok { color: var(--color-success); }
.config-save-msg.err { color: var(--color-danger); }

/* ========== 16. 事件对比 / 操作历史视图 ========== */
.compare-view { padding: 0 16px 16px; }
.history-view { padding: 0 16px 16px; }
.compare-card { display: grid; gap: 6px; margin-top: 10px; border: 1px solid var(--border-2); border-radius: 8px; padding: 12px 16px; background: var(--bg-container); box-shadow: 0 1px 2px rgba(31, 42, 68, 0.06); }
.compare-card strong { color: var(--text-1); font-size: 14px; font-weight: 600; }
.compare-card span { color: var(--text-2); font-size: 12px; }
.compare-card em { color: var(--color-warning-text); font-size: 12px; font-style: normal; }
.history-list { margin: 12px 0 0; padding-left: 18px; }
.history-list li { display: grid; gap: 4px; margin-bottom: 12px; border-left: 2px solid var(--border-2); padding-left: 12px; }
.history-list li strong { color: var(--text-1); font-size: 13px; font-weight: 600; }
.history-list li span { color: var(--text-2); font-size: 12px; line-height: 1.6; }
.history-list li small { color: var(--text-3); font-size: 11px; }

/* ========== 17. 工作台纵向撑满（workbench-fit） ========== */
/* 工作台主工作面（hosted）里根节点不再自己滚动，详情页纵向撑满：页签区固定，
   事件脉络与其他页签各自内部滚动。骨架没有外层 16px 内边距可供 detail-mode 的
   负 margin 抵消，先归零，否则标题会被顶出滚动区裁掉 */
.smart-event-center.workbench-fit {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  margin: 0;
  overflow: hidden;
}
.workbench-fit .event-detail { display: flex; flex-direction: column; flex: 1; min-height: 0; }
.workbench-fit .detail-header { flex: none; }

/* ========== 18. 滚动条（对齐参考产品） ========== */
.smart-event-center::-webkit-scrollbar,
.event-table-wrap::-webkit-scrollbar,
.tl-time::-webkit-scrollbar,
.tl-node::-webkit-scrollbar,
.tl-page::-webkit-scrollbar,
.source-table-wrap::-webkit-scrollbar,
.type-menu::-webkit-scrollbar { width: 8px; height: 8px; }
.smart-event-center::-webkit-scrollbar-thumb,
.event-table-wrap::-webkit-scrollbar-thumb,
.tl-time::-webkit-scrollbar-thumb,
.tl-node::-webkit-scrollbar-thumb,
.tl-page::-webkit-scrollbar-thumb,
.source-table-wrap::-webkit-scrollbar-thumb,
.type-menu::-webkit-scrollbar-thumb { background: var(--scrollbar-thumb); border: 1px solid var(--border-2); border-radius: 8px; }
.smart-event-center::-webkit-scrollbar-thumb:hover,
.event-table-wrap::-webkit-scrollbar-thumb:hover,
.tl-time::-webkit-scrollbar-thumb:hover,
.tl-node::-webkit-scrollbar-thumb:hover,
.tl-page::-webkit-scrollbar-thumb:hover,
.source-table-wrap::-webkit-scrollbar-thumb:hover { background: #a3b4cd; }

/* ========== 19. 响应式 ========== */
@media (max-width: 860px) {
  .smart-event-center { padding: 8px; }
  .smart-event-center.detail-mode { width: calc(100% + 16px); height: calc(100% + 16px); margin: -8px; }
  .panel-header { margin: -8px -8px 8px; }
  .list-toolbar { align-items: stretch; flex-direction: column; }
  .filter-row label, .filter-row .keyword-filter { width: 100%; min-width: 0; }
  .filter-row input, .filter-row select, .filter-row .keyword-filter input { flex: 1; width: auto; }
  .list-metrics { flex-wrap: wrap; }
  .list-metrics div { min-width: 50%; box-sizing: border-box; }
  .list-metrics > b { width: 100%; padding-bottom: 10px; }
  .workbench-layout { display: block; height: auto; min-height: 0; }
  .workbench-index { position: sticky; top: 0; z-index: 2; display: flex; width: 100%; height: auto; margin: 0 0 8px; overflow-x: auto; border-radius: 0; padding: 8px; }
  .workbench-index-title { display: none; }
  .workbench-index-item { flex: 0 0 150px; border-left: 0; border-bottom: 2px solid transparent; border-radius: 4px 4px 0 0; }
  .workbench-index-item.active { border-bottom-color: var(--color-primary); border-left: 0; }
  .workbench-content { height: 620px; padding: 0 8px 16px; }
  .workbench-section { padding-right: 10px; padding-left: 10px; }
  .workbench-section-header { margin-right: -10px; margin-left: -10px; padding-right: 10px; padding-left: 10px; }
  .event-grid { grid-template-columns: 1fr; }
  .comparison-analysis-grid { grid-template-columns: 1fr; }
  .tl-evidence { display: block; overflow: visible; }
  .tl-node { border-top: 1px solid var(--border-2); }
  .smart-event-center.workbench-fit { display: block; overflow: auto; }
  .workbench-fit .event-detail { display: block; flex: none; }
  .tl-page { overflow: visible; }
}
</style>
