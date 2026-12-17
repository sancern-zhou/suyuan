<template>
  <div class="input-area">
    <!-- 入口切换只保留在新建对话页的居中胶囊（ReActMessageList 欢迎区），输入框顶部不再展示 -->
    <div class="input-container" :class="{ 'has-quick-prompts': showQuickPrompts }">
      <!-- 待发送队列（ZCode 式面板）：拖拽排序 / 编辑 / 删除 / 立发 / 暂停继续 -->
      <PendingQueuePanel
        :items="pendingQueue"
        :paused="queuePaused"
        :pause-reason="queuePauseReason"
        :can-steer-now="isAnalyzing && canSteerWhileRunning"
        @move="(id, beforeId) => emit('queue-move', { clientMessageId: id, beforeClientMessageId: beforeId })"
        @remove="id => emit('queue-remove', id)"
        @send-now="id => emit('queue-send-now', id)"
        @edit="id => beginQueueEdit(id)"
        @resume="emit('queue-resume')"
      />
      <div v-if="editingQueueItem" class="queue-editing-bar" role="status">
        <span>正在编辑排队消息</span>
        <button type="button" class="queue-editing-cancel" @click="cancelQueueEdit">取消</button>
      </div>
      <!-- 推荐问题直接显示完整问题文本，点击即发送（不再只回填输入框） -->
      <div v-if="showQuickPrompts" class="input-quick-prompts" aria-label="常用问题">
        <span class="input-quick-prompts-title">为你推荐</span>
        <div class="input-quick-prompts-list">
          <button
            v-for="prompt in quickPrompts"
            :key="prompt.id || prompt.prompt"
            type="button"
            :title="prompt.prompt"
            :disabled="disabled || isAnalyzing || Boolean(editingQueueItem)"
            @click="sendQuickPrompt(prompt.prompt)"
          >{{ prompt.prompt }}</button>
        </div>
      </div>
      <div v-if="selectedSkill || selectedFileRefs.length" class="composer-selection-bar">
        <button
          v-if="selectedSkill"
          type="button"
          class="composer-chip skill-chip"
          :class="{ invalid: !selectedSkill.compatible }"
          :title="selectedSkill.compatible ? selectedSkill.description : `当前模式缺少：${selectedSkill.missingTools.join('、')}`"
          @click="clearSelectedSkill"
        >
          /{{ selectedSkill.name }} <span aria-hidden="true">×</span>
        </button>
        <div
          v-for="file in selectedFileRefs"
          :key="file.resourceRefId"
          class="composer-chip file-chip"
          :class="{ 'active-policy-chip': file.pinnedPolicy }"
        >
          <button
            type="button"
            class="chip-policy-toggle"
            :disabled="!canPinAsPolicy(file)"
            :title="canPinAsPolicy(file) ? (file.pinnedPolicy ? '取消固定规范' : '固定为会话规范') : '仅文本类文档可固定为规范'"
            @click="togglePolicyPin(file.resourceRefId)"
          >
            {{ file.pinnedPolicy ? '已固定' : '固定' }}
          </button>
          <span :title="file.title || file.name">@{{ file.name }}</span>
          <button
            type="button"
            class="chip-remove"
            :title="`移除 ${file.name}`"
            @click="removeSelectedFile(file.resourceRefId)"
          >×</button>
        </div>
      </div>

      <!-- 附件预览区域 -->
      <div v-if="visibleAttachments.length > 0" class="attachments-preview">
        <div
          v-for="(attachment, index) in visibleAttachments"
          :key="attachment.id || attachment.file_id || index"
          class="attachment-item"
          :class="{ 'context-attachment': attachment.readonlySource === 'drawio_board_selection' }"
          :title="attachment.title || attachment.name"
        >
          <AuthenticatedImage
            v-if="attachment.type === 'image' && attachment.preview"
            :source="attachment.preview"
            :title="attachment.name"
            class="attachment-preview-image"
            @click="previewImage(attachment)"
          />
          <div v-else class="attachment-file-icon">
            <svg viewBox="0 0 24 24" class="file-icon-svg">
              <path d="M6 3.5h8l4 4v13H6v-17Z"/>
              <path d="M14 3.5v4h4"/>
              <path d="M9 12h6"/>
              <path d="M9 15.5h5"/>
            </svg>
            <span class="attachment-file-name">{{ attachment.name }}</span>
          </div>
          <button
            v-if="attachment.readonlySource !== 'drawio_board_selection'"
            class="attachment-remove"
            @click="removeVisibleAttachment(index)"
            :disabled="attachment.uploading"
          >
            <svg viewBox="0 0 24 24" class="remove-icon">
              <line x1="18" y1="6" x2="6" y2="18" stroke="currentColor" stroke-width="2"/>
              <line x1="6" y1="6" x2="18" y2="18" stroke="currentColor" stroke-width="2"/>
            </svg>
          </button>
          <div v-if="attachment.uploading" class="attachment-uploading" title="上传中"></div>
        </div>
      </div>

      <div
        class="input-wrapper"
        :class="{ 'drag-over': isDragOver }"
        @dragover.prevent="handleDragOver"
        @dragleave.prevent="handleDragLeave"
        @drop.prevent="handleDrop"
      >
        <div v-if="showCommandPalette" class="workflow-tools-hint" role="listbox">
          <div class="palette-header">
            {{ activeTrigger?.type === 'skill' ? '选择技能' : '引用对话文件' }}
          </div>
          <div v-if="paletteLoading" class="palette-empty">加载中…</div>
          <div v-else-if="paletteError" class="palette-empty error">{{ paletteError }}</div>
          <div v-else-if="paletteItems.length === 0" class="palette-empty">没有匹配项</div>
          <template v-else>
            <button
              v-for="(item, index) in paletteItems"
              :key="item.id"
              type="button"
              class="workflow-tool-item"
              :class="{ active: highlightedPaletteIndex === index, disabled: item.compatible === false }"
              :disabled="item.compatible === false"
              @mousedown="selectPaletteItem(item, $event)"
              @mouseenter="highlightedPaletteIndex = index"
            >
              <span class="palette-item-name">{{ item.name }}</span>
              <small>{{ item.description || item.group }}</small>
              <small v-if="item.compatible === false">当前模式缺少：{{ item.missingTools.join('、') }}</small>
            </button>
          </template>
        </div>

        <div
          v-if="pendingSteeringInputs.length > 0"
          class="pending-steering-indicator"
          role="status"
          aria-label="等待 Agent 接收"
        >
          <div class="pending-steering-icon" aria-hidden="true">
            <span></span>
            <span></span>
            <span></span>
          </div>
          <div
            v-if="pendingSteeringDisplay.text"
            class="pending-steering-text"
            :title="pendingSteeringDisplay.text"
          >
            <span class="pending-steering-content">{{ pendingSteeringDisplay.text }}</span>
            <span v-if="pendingSteeringDisplay.extraCount > 0" class="pending-steering-count">
              +{{ pendingSteeringDisplay.extraCount }}
            </span>
          </div>
        </div>

        <div v-if="directThroughRun" class="direct-through-indicator" role="status">
          <span class="direct-through-text" :title="directThroughLabel">
            将追加给运行中的任务：{{ directThroughLabel }}
          </span>
          <button
            type="button"
            class="direct-through-switch"
            title="忽略运行中的任务，作为新任务发送"
            @click="suppressDirectThrough"
          >作为新任务</button>
        </div>

        <textarea
          ref="textareaRef"
          v-model="localValue"
          class="input-field"
          :placeholder="placeholder"
          :disabled="disabled"
          @keydown="handleKeydown"
          @keydown.ctrl="syncModifier"
          @keydown.meta="syncModifier"
          @keyup="resetModifier"
          @input="handleInput"
          @focus="handleFocus"
          @blur="handleBlur"
          @paste="handlePaste"
          @compositionstart="isComposing = true"
          @compositionend="handleCompositionEnd"
          rows="1"
        />

        <div v-if="boardSyncMessage" class="board-sync-message" :class="{ error: boardSyncError }" role="status">
          {{ boardSyncMessage }}
        </div>

        <div class="input-footer">
          <div ref="plusMenuRootRef" class="footer-group footer-left">
            <button
              type="button"
              class="plus-menu-trigger"
              :class="{ active: plusMenuOpen }"
              :disabled="disabled || isAnalyzing"
              title="添加文件、插件与技能"
              aria-label="添加文件、插件与技能"
              :aria-expanded="plusMenuOpen"
              aria-haspopup="menu"
              @click="togglePlusMenu"
            >
              <svg viewBox="0 0 24 24" class="plus-menu-icon" aria-hidden="true">
                <template v-if="!plusMenuOpen">
                  <path d="M12 5v14" />
                  <path d="M5 12h14" />
                </template>
                <template v-else>
                  <path d="m6 6 12 12" />
                  <path d="m18 6-12 12" />
                </template>
              </svg>
            </button>

            <!-- "+" 菜单（ZCode 式：触发按钮 + 向上浮层 + 二级子面板）；duration 用定时器收尾，
                 避免 APP 内核/后台标签页节流 transitionend 导致菜单卡在过渡态无法关闭 -->
            <transition name="plus-menu-fade" :duration="150">
              <div v-if="plusMenuOpen" class="plus-menu" role="menu" aria-label="添加文件、插件与技能">
                <template v-if="plusMenuSection === 'main'">
                  <button type="button" class="plus-menu-item" role="menuitem" @click="handlePlusUpload">
                    <svg class="plus-item-icon" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
                    </svg>
                    <span>上传文件</span>
                  </button>
                  <button
                    v-if="showPlusPluginsItem"
                    type="button"
                    class="plus-menu-item"
                    role="menuitem"
                    @click="openPlusSection('plugins')"
                  >
                    <svg class="plus-item-icon" viewBox="0 0 24 24" aria-hidden="true">
                      <rect x="3" y="3" width="7" height="7" rx="1.5" />
                      <rect x="14" y="3" width="7" height="7" rx="1.5" />
                      <rect x="3" y="14" width="7" height="7" rx="1.5" />
                      <rect x="14" y="14" width="7" height="7" rx="1.5" />
                    </svg>
                    <span>启用插件</span>
                    <svg class="plus-item-caret" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m9 18 6-6-6-6" />
                    </svg>
                  </button>
                  <button type="button" class="plus-menu-item" role="menuitem" @click="openPlusSection('skills')">
                    <svg class="plus-item-icon" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z" />
                    </svg>
                    <span>选择技能</span>
                    <svg class="plus-item-caret" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m9 18 6-6-6-6" />
                    </svg>
                  </button>
                  <button type="button" class="plus-menu-item" role="menuitem" @click="openPlusSection('interaction')">
                    <svg class="plus-item-icon" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M4 7h10M18 7h2M4 17h4M12 17h8M8 4v6M16 14v6" />
                    </svg>
                    <span>运行中发送方式</span>
                    <span class="plus-item-value">{{ followupPreferenceLabel }}</span>
                    <svg class="plus-item-caret" viewBox="0 0 24 24" aria-hidden="true">
                      <path d="m9 18 6-6-6-6" />
                    </svg>
                  </button>
                </template>

                <div v-else-if="plusMenuSection === 'plugins'" class="plus-submenu">
                  <div class="plus-submenu-header">
                    <button type="button" class="plus-back" aria-label="返回主菜单" @click="backToPlusMain">
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="m15 18-6-6 6-6" />
                      </svg>
                    </button>
                    <span class="plus-submenu-title">启用插件 · {{ plusEntryLabel }}</span>
                  </div>
                  <div class="plus-submenu-body">
                    <div v-if="plusPluginsLoading" class="plus-submenu-tip">加载中…</div>
                    <div v-else-if="plusPluginsError" class="plus-submenu-tip error">{{ plusPluginsError }}</div>
                    <template v-else>
                      <div v-if="!plusPlugins.length" class="plus-submenu-tip">当前入口没有可用插件</div>
                      <div v-for="plugin in plusPlugins" :key="plugin.id" class="plus-plugin-row">
                        <div class="plus-plugin-info">
                          <span class="plus-plugin-name" :title="plugin.name">{{ plugin.name }}</span>
                          <span class="plus-plugin-desc" :title="plugin.description">{{ plugin.description }}</span>
                        </div>
                        <label
                          class="plus-switch"
                          :title="plugin.disabledReason?.detail || '切换后下一轮对话生效'"
                        >
                          <input
                            type="checkbox"
                            :checked="plugin.enabled"
                            @change="togglePlusPlugin(plugin, $event)"
                          />
                          <span class="plus-switch-track" aria-hidden="true"></span>
                        </label>
                      </div>
                      <div v-if="plusPluginActionError" class="plus-plugin-error" role="alert">
                        {{ plusPluginActionError }}
                      </div>
                    </template>
                  </div>
                  <div class="plus-submenu-footer">插件开关对下一轮对话生效</div>
                </div>

                <div v-else-if="plusMenuSection === 'interaction'" class="plus-submenu">
                  <div class="plus-submenu-header">
                    <button type="button" class="plus-back" aria-label="返回主菜单" @click="backToPlusMain">
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="m15 18-6-6 6-6" />
                      </svg>
                    </button>
                    <span class="plus-submenu-title">运行中发送方式</span>
                  </div>
                  <div class="plus-submenu-body">
                    <div class="plus-submenu-tip">
                      在 Agent 运行时把后续操作加入队列，或引导至下一轮工具调用后运行。
                    </div>
                    <button
                      v-for="option in followupPreferenceOptions"
                      :key="option.value"
                      type="button"
                      class="plus-interaction-row"
                      :class="{ active: option.active, disabled: option.disabled }"
                      :disabled="option.disabled"
                      :title="option.disabled ? '当前模式不支持引导，只能排队' : ''"
                      @click="setFollowupPreference(option.value)"
                    >
                      <span class="plus-interaction-radio" aria-hidden="true"></span>
                      <span class="plus-interaction-info">
                        <span class="plus-interaction-name">{{ option.label }}</span>
                        <span class="plus-interaction-desc">{{ option.description }}</span>
                      </span>
                    </button>
                  </div>
                  <div class="plus-submenu-footer">
                    当前模式：{{ activeComposerModeLabel }}；Ctrl + Enter 可临时切换另一种方式
                  </div>
                </div>

                <div v-else class="plus-submenu">
                  <div class="plus-submenu-header">
                    <button type="button" class="plus-back" aria-label="返回主菜单" @click="backToPlusMain">
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="m15 18-6-6 6-6" />
                      </svg>
                    </button>
                    <span class="plus-submenu-title">选择技能</span>
                  </div>
                  <div class="plus-submenu-body">
                    <div v-if="plusSkillsLoading" class="plus-submenu-tip">加载中…</div>
                    <div v-else-if="plusSkillsError" class="plus-submenu-tip error">{{ plusSkillsError }}</div>
                    <template v-else>
                      <div v-if="!plusSkills.length" class="plus-submenu-tip">当前模式没有可用技能</div>
                      <button
                        v-for="skill in plusSkills"
                        :key="skill.id"
                        type="button"
                        class="plus-skill-row"
                        :disabled="!skill.compatible"
                        :title="skill.disabledTitle"
                        @click="choosePlusSkill(skill)"
                      >
                        <span class="plus-skill-name">{{ skill.name }}</span>
                        <span class="plus-skill-desc">{{ skill.description }}</span>
                      </button>
                    </template>
                  </div>
                  <div class="plus-submenu-footer">也可以在输入框输入 / 直接调用</div>
                </div>
              </div>
            </transition>
          </div>

          <div class="action-group">
            <div
              v-if="contextUsagePercent !== null"
              class="context-usage-wrap"
              :class="contextUsageLevel"
            >
              <div class="context-usage-indicator" :title="`上下文占用：${contextUsageDetail}`">
                <svg class="context-usage-ring" viewBox="0 0 24 24" aria-hidden="true">
                  <circle
                    cx="12"
                    cy="12"
                    r="10"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="4"
                    opacity="0.25"
                  />
                  <circle
                    cx="12"
                    cy="12"
                    r="10"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="4"
                    opacity="0.7"
                    stroke-linecap="round"
                    :stroke-dasharray="contextRingCircumference"
                    :stroke-dashoffset="contextRingDashOffset"
                    transform="rotate(-90 12 12)"
                  />
                </svg>
              </div>
              <div v-if="contextSegments.length" class="context-usage-panel">
                <div class="context-panel-header">
                  <span class="context-panel-title">上下文</span>
                  <span class="context-panel-summary">{{ contextUsageSummary }}</span>
                </div>
                <div class="context-panel-bar">
                  <span
                    v-for="segment in contextSegments"
                    :key="segment.source"
                    class="context-panel-segment"
                    :style="{ width: `${segment.percent * 100}%`, background: segment.color }"
                  ></span>
                </div>
                <div class="context-panel-rows">
                  <div
                    v-for="segment in contextSegments"
                    :key="segment.source"
                    class="context-panel-row"
                  >
                    <span class="context-panel-dot" :style="{ background: segment.color }"></span>
                    <span class="context-panel-label">{{ segment.label }}</span>
                    <span class="context-panel-percent">{{ Math.round(segment.percent * 100) }}%</span>
                  </div>
                  <div v-if="contextCacheHitRateText" class="context-panel-row cache">
                    <span class="context-panel-label">缓存命中率</span>
                    <span class="context-panel-percent">{{ contextCacheHitRateText }}</span>
                  </div>
                  <div v-if="contextUsageEstimated" class="context-panel-row estimated">
                    <span class="context-panel-label">估算值（网关未回传精确用量）</span>
                  </div>
                </div>
              </div>
            </div>
            <div v-if="showModelTierSelector" class="model-tier-wrapper">
              <select
                v-model="modelTier"
                class="model-tier-select"
                :disabled="disabled || isAnalyzing"
                title="选择本次对话使用的模型"
              >
                <option value="auto">自动</option>
                <option value="flash">快速模式</option>
                <option value="pro">深度思考</option>
              </select>
              <div class="model-tier-tooltip">
                <span v-if="modelTier === 'flash'" class="tooltip-text">快速模式：关闭深度思考，响应快，适合日常问数、数据查询和简单对话</span>
                <span v-if="modelTier === 'pro'" class="tooltip-text">深度思考：开启逐步推理，更严谨，适合报告生成、深度分析和复杂研判</span>
                <span v-if="modelTier === 'auto'" class="tooltip-text">自动：主对话默认深度思考，子任务自动使用快速模式，无需手动选择</span>
              </div>
            </div>

            <button
              v-if="showKnowledgeBaseToggle"
              class="kb-toggle-button"
              :class="{ 'kb-active': showKnowledgeBaseSelector }"
              @click="toggleKnowledgeBase"
              title="选择知识库"
            >
              <svg viewBox="0 0 24 24" class="kb-icon">
                <path d="M5 5.5C5 4.67 5.67 4 6.5 4h11c.83 0 1.5.67 1.5 1.5v13c0 .83-.67 1.5-1.5 1.5h-11A1.5 1.5 0 0 1 5 18.5v-13Z"/>
                <path d="M8 8h8"/>
                <path d="M8 11.5h8"/>
                <path d="M8 15h5"/>
              </svg>
            </button>

            <button
              v-if="showVoiceControls"
              class="voice-button"
              :class="{ active: voiceOutputEnabled }"
              @click="toggleVoiceOutput"
              title="切换AI回复语音播报"
            >
              <svg viewBox="0 0 24 24" class="voice-icon">
                <path d="M4 9v6h4l5 4V5L8 9H4Z"/>
                <path d="M16 9.5a4 4 0 0 1 0 5"/>
                <path d="M18.5 7a7 7 0 0 1 0 10"/>
              </svg>
            </button>

            <button
              v-if="showVoiceInput"
              class="voice-button"
              :class="{ recording: isRecording, processing: isTranscribing }"
              @click="toggleRecording"
              :disabled="props.disabled || isTranscribing"
              :title="voiceButtonTitle"
            >
              <svg viewBox="0 0 24 24" class="voice-icon">
                <path d="M12 14a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v5a3 3 0 0 0 3 3Z"/>
                <path d="M19 11a7 7 0 0 1-14 0"/>
                <path d="M12 18v3"/>
                <path d="M8 21h8"/>
              </svg>
            </button>

            <input
              ref="fileInputRef"
              type="file"
              class="upload-input"
              @change="handleFileSelect"
              accept="image/*,.pdf,.txt,.md,.html,.htm,.json,.csv,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.zip"
            />

            <button
              class="action-button"
              :class="{ 'send-button': !isAnalyzing, 'steer-button': isAnalyzing }"
              @click="handleSend()"
              :disabled="actionButtonDisabled"
              :title="sendActionTitle"
            >
              <svg v-if="!isAnalyzing" viewBox="0 0 24 24" class="send-icon">
                <path d="M12 19V5" />
                <path d="m5 12 7-7 7 7" />
              </svg>
              <span v-else>{{ followupPresentation.label }}</span>
            </button>
            <button
              v-if="isAnalyzing"
              class="action-button pause-button"
              @click="handlePause"
              title="暂停分析 (Esc)"
            >
              <span>暂停</span>
            </button>
          </div>
        </div>
      </div>

      <!-- 知识库选择器 -->
      <KnowledgeBaseSelector v-if="showKnowledgeBaseSelector" />
    </div>
  </div>
</template>

<script setup>
import { ref, watch, nextTick, computed, onMounted, onBeforeUnmount } from 'vue'
import { useKnowledgeBaseStore } from '@/stores/knowledgeBaseStore'
import { useReactStore } from '@/stores/reactStore'
import { AGENT_MODES, AGENT_MODE_IDS } from '@/config/agentModes.js'
import { projectConfig } from '@/config/projectConfig.js'
import KnowledgeBaseSelector from '@/components/knowledge/KnowledgeBaseSelector.vue'
import AuthenticatedImage from '@/components/AuthenticatedImage.vue'
import { uploadChatFile, validateFile, createImagePreview, getFileUrl, imageFileFromDataUrl } from '@/services/uploadApi'
import { transcribeVoice } from '@/services/voiceApi.js'
import { getPlugins, setPluginEnabled } from '@/api/pluginManagement.js'
import { getPendingSteeringDisplay } from '@/components/inputBoxPendingSteering.js'
import PendingQueuePanel from '@/components/reactAnalysis/PendingQueuePanel.vue'
import {
  FOLLOWUP_DELIVERY,
  isSteerableMode,
  readFollowupPreference,
  sendButtonPresentation,
  writeFollowupPreference
} from '@/components/followupDelivery.js'
import {
  buildPlusMenuSkillRows,
  extractAssistantEntryLabel,
  extractPluginToggleMessage,
  normalizePlusMenuPlugins,
  resolvePlusMenuSection
} from '@/components/inputBoxPlusMenu.js'
import {
  CONTEXT_RING_CIRCUMFERENCE,
  buildContextUsageSegments,
  contextUsagePercent as contextUsagePercentOf,
  formatContextCacheHitRate,
  formatContextTokens,
  ringDashOffset
} from './contextUsagePresentation.js'
import { getSkillsList } from '@/api/skillsManagement.js'
import { getInputQuickPrompts } from '@/api/coordinatorConfig.js'
import { getSession, getSessionResources } from '@/api/session.js'
import { withComposerShortcutGuide } from '@/components/inputBoxPlaceholder.js'
import {
  buildComposerPayload,
  filterPaletteItems,
  findComposerTrigger,
  normalizeConversationResources,
  normalizeSkills,
  removeComposerTrigger,
  resolveAcceptedActiveContextState,
  shouldApplyActiveContextRestore
} from '@/components/inputBoxCommandPalette.js'
import {
  createSelectionRestoreGuard,
  readSelectionDraft,
  reconcileSelectionDraft,
  writeSelectionDraft
} from '@/components/inputBoxSelectionDraft.js'
import { completeUploadedAttachment } from '@/components/inputBoxAttachments.js'
import {
  createVoiceFilename,
  getPreferredRecordingMimeType,
  getVoiceRecordingAvailability,
  shouldShowVoiceControls,
  supportsVoiceInput
} from '@/components/voiceMode.js'
import {
  getEffectiveModelTier,
  shouldShowModelTierSelector
} from '@/components/inputBoxModelTier.js'

const kbStore = useKnowledgeBaseStore()
const reactStore = useReactStore()

const props = defineProps({
  modelValue: {
    type: String,
    default: ''
  },
  placeholder: {
    type: String,
    default: withComposerShortcutGuide('输入您的问题')
  },
  disabled: {
    type: Boolean,
    default: false
  },
  isAnalyzing: {
    type: Boolean,
    default: false
  },
  pendingSteeringInputs: {
    type: Array,
    default: () => []
  },
  // 待发送队列（面板渲染用）；空数组时不显示面板
  pendingQueue: {
    type: Array,
    default: () => []
  },
  queuePaused: {
    type: Boolean,
    default: false
  },
  queuePauseReason: {
    type: String,
    default: ''
  },
  backgroundRuns: {
    type: Array,
    default: () => []
  },
  // 会话已有消息（或已发送）后隐藏推荐问题，新建对话时重新显示
  hideQuickPrompts: {
    type: Boolean,
    default: false
  },
  assistantMode: {
    type: String,
    default: 'general-agent'
  },
  agentMode: {
    type: String,
    default: 'assistant'
  },
  useReranker: {
    type: Boolean,
    default: false
  },
  sessionId: {
    type: String,
    default: ''
  }
})

const emit = defineEmits([
  'update:modelValue',
  'send',
  'pause',
  'update:useReranker',
  'queue-move',
  'queue-remove',
  'queue-send-now',
  'queue-edit',
  'queue-resume'
])

const textareaRef = ref(null)
const fileInputRef = ref(null)
const localValue = ref(props.modelValue)
// 输入框左上方推荐问题：运行时接口（后台可维护）优先，加载失败时回退到内置默认。
const BUILTIN_QUICK_PROMPTS = {
  smart_event_external: ['今日识别结果', '每周事件统计', '待办统计', '数据影响诊断'],
  smart_event_instrument: ['今日故障识别结果', '故障原因研判', '历史故障查询', '故障响应跟踪'],
  ops: [
    '查询本周的故障工单审核情况',
    '对今天的待审核故障工单进行审核',
    '对上周的例行工单进行审核'
  ],
  smart_inspection: ['执行全网巡检', '对高淳淳溪站点巡检'],
  operations_analysis: ['运维风险监管分析', '日常运维监管分析'],
  jiangsu_query: [
    '南京有哪些省控站点',
    '站点的运维单位和运维负责人',
    '苏力有运维哪些站点',
    '苏力的运维人员信息'
  ]
}
const runtimeQuickPrompts = ref(null)
const quickPrompts = computed(() => {
  const mode = props.agentMode || props.assistantMode
  const items = Array.isArray(runtimeQuickPrompts.value)
    ? runtimeQuickPrompts.value
        .filter(item => item.mode === mode && item.enabled !== false)
        .map(item => ({
          id: item.id,
          label: item.label,
          prompt: item.prompt || item.label
        }))
    : (BUILTIN_QUICK_PROMPTS[mode] || []).map(text => ({ label: text, prompt: text }))
  return items.filter(item => item.prompt)
})
// 用户发送过消息后当前输入实例不再显示推荐问题；parent 传 hideQuickPrompts
// 覆盖已有会话（含恢复历史会话），新建对话时重置。
const quickPromptsDismissed = ref(false)
const showQuickPrompts = computed(() => (
  quickPrompts.value.length > 0 && !props.hideQuickPrompts && !quickPromptsDismissed.value
))
watch(
  () => [props.hideQuickPrompts, props.sessionId],
  ([hidden]) => {
    if (!hidden) quickPromptsDismissed.value = false
  }
)
// 推荐问题直接发送：不改动输入框草稿，也不消耗已选附件/技能；
// 发送被拒且输入框为空时把问题回填，方便用户直接重试。
const sendQuickPrompt = prompt => {
  if (!prompt || props.disabled || props.isAnalyzing) return
  const activeAgentMode = validAgentModes.includes(reactStore.currentMode)
    ? reactStore.currentMode
    : 'assistant'
  quickPromptsDismissed.value = true
  emit('send', {
    ...buildComposerPayload({
      query: prompt,
      skill: null,
      files: [],
      knowledgeBaseIds: kbStore.selectedIds,
      agentMode: activeAgentMode,
      modelTier: getEffectiveModelTier(modelTier.value, activeAgentMode),
      activeContextsLoaded: false,
      activeContextsDirty: false
    }),
    followupModifier: false,
    onRejected: () => {
      quickPromptsDismissed.value = false
      if (localValue.value.trim()) return
      localValue.value = prompt
      emit('update:modelValue', prompt)
      nextTick(() => {
        autoResize()
        textareaRef.value?.focus()
      })
    }
  })
}
getInputQuickPrompts()
  .then(data => {
    if (Array.isArray(data?.items)) runtimeQuickPrompts.value = data.items
  })
  .catch(error => {
    console.warn('[InputBox] quick prompts fetch failed, keep built-in list:', error)
  })
const showKnowledgeBaseSelector = ref(false)
const activeTrigger = ref(null)
const highlightedPaletteIndex = ref(0)
const paletteLoading = ref(false)
const paletteError = ref('')
const availableSkills = ref([])
const conversationResources = ref([])
const selectedSkill = ref(null)
const selectionRestoreGuard = createSelectionRestoreGuard()
let restoringSelection = false
const isComposing = ref(false)
const useReranker = ref(props.useReranker)  // 精准检索开关状态
const validAgentModes = [...new Set([...AGENT_MODE_IDS, ...projectConfig.agentModeIds, 'graph'])]
const validModelTiers = ['auto', 'flash', 'pro']
const defaultModelTier = 'auto'
// v1 键位里的值是旧默认档位 flash 被自动回填的结果，不能当作用户选择，升版键位让默认值切换真正生效
const draftModelTierKey = 'llm-model-tier:v2:draft'

const getSessionModelTierKey = (sessionId) => `llm-model-tier:v2:${sessionId}`

const readStoredModelTier = (sessionId) => {
  const sessionKey = sessionId ? getSessionModelTierKey(sessionId) : null
  const sessionValue = sessionKey ? localStorage.getItem(sessionKey) : null
  if (sessionValue && validModelTiers.includes(sessionValue)) {
    return sessionValue
  }

  const draftValue = localStorage.getItem(draftModelTierKey)
  if (draftValue && validModelTiers.includes(draftValue)) {
    return draftValue
  }

  return defaultModelTier
}

const modelTier = ref(readStoredModelTier(props.sessionId))
const attachments = ref([])  // 附件列表
const previewedImage = ref(null)  // 当前预览的图片
const isDragOver = ref(false)  // 拖拽状态
const isRecording = ref(false)
const isTranscribing = ref(false)
const mediaRecorder = ref(null)
const recordedChunks = ref([])
const voiceOutputEnabled = ref(
  typeof localStorage !== 'undefined' &&
  localStorage.getItem('query-voice-output-enabled') === 'true'
)
const pendingBoardSnapshotAttachment = computed(() => {
  if (reactStore.currentMode !== 'board') return null
  const attachment = reactStore.currentState?.board?.pendingSnapshotAttachment
  if (!attachment) return null
  return {
    ...attachment,
    id: attachment.id || attachment.file_id || 'drawio-board-snapshot',
    name: attachment.name || attachment.filename || '画板截图.png',
    type: attachment.type || attachment.file_type || 'image',
    preview: attachment.preview || attachment.url || null,
    uploading: false,
    resourceRefId: attachment.resourceRefId || attachment.resource_ref?.ref_id || null,
    readonlySource: 'drawio_board_snapshot'
  }
})

const getSelectedCellLabel = (cell = {}) => {
  return String(cell.value || cell.label || cell.id || cell.cell_id || '选中项').trim() || '选中项'
}

const boardSelectionContextAttachment = computed(() => {
  if (reactStore.currentMode !== 'board') return null
  const selectedCells = reactStore.currentState?.board?.selectedCells || []
  if (!Array.isArray(selectedCells) || selectedCells.length === 0) return null

  const firstLabel = getSelectedCellLabel(selectedCells[0])
  const name = selectedCells.length === 1
    ? `当前选中：${firstLabel}`
    : `当前选中：${selectedCells.length} 项`
  const detail = selectedCells
    .map(cell => getSelectedCellLabel(cell))
    .filter(Boolean)
    .slice(0, 6)
    .join('、')

  return {
    id: 'drawio-board-selection-context',
    name,
    type: 'context',
    uploading: false,
    readonlySource: 'drawio_board_selection',
    title: detail ? `当前选中：${detail}` : name
  }
})

const visibleAttachments = computed(() => [
  ...attachments.value,
  ...(boardSelectionContextAttachment.value ? [boardSelectionContextAttachment.value] : []),
  ...(pendingBoardSnapshotAttachment.value ? [pendingBoardSnapshotAttachment.value] : [])
])
const selectedFileRefs = computed(() => [
  ...attachments.value.filter(item => item.resourceRefId),
  ...(pendingBoardSnapshotAttachment.value?.resourceRefId ? [pendingBoardSnapshotAttachment.value] : [])
])
const activeContextsLoaded = ref(!props.sessionId)
const activeContextsDirty = ref(false)
const activeContextsEditVersion = ref(0)
const activeContextsSessionId = ref(props.sessionId || null)
const activeContextSignature = computed(() => JSON.stringify({
  skillId: selectedSkill.value?.id || null,
  policyFileIds: selectedFileRefs.value
    .filter(file => file.pinnedPolicy)
    .map(file => file.resourceRefId)
    .sort()
}))
const hasActiveContextUpdate = computed(() => activeContextsDirty.value)

const markActiveContextsDirty = () => {
  activeContextsDirty.value = true
  activeContextsEditVersion.value += 1
}

const resourceToAttachment = (item) => ({
  id: item.id,
  resourceRefId: item.id,
  file_id: item.metadata?.file_id || null,
  name: item.name,
  type: item.metadata?.mime_type?.startsWith('image/') ? 'image' : 'file',
  mime_type: item.metadata?.mime_type || null,
  url: item.metadata?.file_id ? getFileUrl(item.metadata.file_id) : null,
  preview: item.metadata?.file_id && item.metadata?.mime_type?.startsWith('image/')
    ? getFileUrl(item.metadata.file_id)
    : null,
  uploading: false,
  source: item.source,
  pinnedPolicy: item.pinnedPolicy === true,
  title: `${item.group}${item.turnSequence !== null ? ` · 第 ${item.turnSequence} 轮` : ''}`
})

const POLICY_FILE_PATTERN = /\.(md|markdown|qmd|txt|json|ya?ml)$/i
const canPinAsPolicy = (file) => POLICY_FILE_PATTERN.test(String(file?.name || ''))
const togglePolicyPin = (resourceRefId) => {
  const file = attachments.value.find(item => item.resourceRefId === resourceRefId)
  if (!file || !canPinAsPolicy(file)) return
  file.pinnedPolicy = !file.pinnedPolicy
  markActiveContextsDirty()
}

const persistSelectionDraft = (sessionId = props.sessionId) => {
  if (restoringSelection) return
  writeSelectionDraft(sessionId, {
    skillId: selectedSkill.value?.id || null,
    fileIds: selectedFileRefs.value.map(file => file.resourceRefId),
    policyFileIds: selectedFileRefs.value
      .filter(file => file.pinnedPolicy)
      .map(file => file.resourceRefId)
  })
}

const restoreSelectionDraft = async (sessionId) => {
  const mode = reactStore.currentMode
  const token = selectionRestoreGuard.begin(sessionId, mode)
  restoringSelection = true
  const targetSessionId = sessionId || null
  if (activeContextsSessionId.value !== targetSessionId) {
    activeContextsSessionId.value = targetSessionId
    activeContextsDirty.value = false
    activeContextsEditVersion.value += 1
  }
  activeContextsLoaded.value = !sessionId
  const restoreEditVersion = activeContextsEditVersion.value
  let restoreSucceeded = true
  const recoverRestoreDependency = async (promise, fallback) => {
    try {
      return await promise
    } catch {
      restoreSucceeded = false
      return fallback
    }
  }
  try {
    const [skillsResponse, resourcesResponse, sessionResponse] = await Promise.all([
      recoverRestoreDependency(
        getSkillsList(null, reactStore.currentMode),
        { data: { skills: [] } }
      ),
      sessionId
        ? recoverRestoreDependency(getSessionResources(sessionId), { resources: [] })
        : Promise.resolve({ resources: [] }),
      sessionId
        ? recoverRestoreDependency(getSession(sessionId), null)
        : Promise.resolve(null)
    ])
    if (!selectionRestoreGuard.isCurrent(token, props.sessionId, reactStore.currentMode)) return
    availableSkills.value = normalizeSkills(skillsResponse)
    conversationResources.value = normalizeConversationResources(resourcesResponse)
    const localDraft = readSelectionDraft(sessionId)
    const serverPayload = sessionResponse?.metadata?.active_contexts
    const serverItems = serverPayload?.version === 1 && Array.isArray(serverPayload.items)
      ? serverPayload.items
      : null
    const activeSkill = serverItems?.find(item => item.type === 'skill')
    const activePolicyIds = serverItems
      ?.filter(item => item.type === 'fixed_policy')
      .map(item => item.id) || []
    const restored = reconcileSelectionDraft(
      serverItems === null
        ? localDraft
        : {
            skillId: activeSkill?.id || null,
            fileIds: Array.from(new Set([...localDraft.fileIds, ...activePolicyIds])),
            policyFileIds: activePolicyIds
          },
      availableSkills.value,
      conversationResources.value
    )
    const shouldApplyRestore = shouldApplyActiveContextRestore({
      restoreEditVersion,
      currentEditVersion: activeContextsEditVersion.value,
      dirty: activeContextsDirty.value
    })
    if (shouldApplyRestore) {
      selectedSkill.value = restored.skill
      attachments.value = restored.files.map(resourceToAttachment)
      writeSelectionDraft(sessionId, {
        skillId: restored.skill?.id || null,
        fileIds: restored.files.map(file => file.id),
        policyFileIds: restored.files.filter(file => file.pinnedPolicy).map(file => file.id)
      })
    }
    if (restoreEditVersion === activeContextsEditVersion.value) {
      activeContextsLoaded.value = !sessionId || restoreSucceeded
    }
  } finally {
    if (selectionRestoreGuard.isCurrent(token, props.sessionId, reactStore.currentMode)) {
      restoringSelection = false
    }
  }
}
const paletteItems = computed(() => {
  if (!activeTrigger.value) return []
  const source = activeTrigger.value.type === 'skill'
    ? availableSkills.value
    : conversationResources.value.filter(item => (
      !selectedFileRefs.value.some(selected => selected.resourceRefId === item.id)
    ))
  return filterPaletteItems(source, activeTrigger.value.search)
})
const showCommandPalette = computed(() => activeTrigger.value !== null)
// 优先使用宿主显式传入的 agentMode（浮窗固定 assistant），避免全局当前模式影响输入区控件显隐
const composerAgentMode = computed(() => (
  validAgentModes.includes(props.agentMode) ? props.agentMode : reactStore.currentMode
))
const activeModelTierMode = computed(() => (
  validAgentModes.includes(composerAgentMode.value) ? composerAgentMode.value : 'assistant'
))
const showModelTierSelector = computed(() => shouldShowModelTierSelector(activeModelTierMode.value))
const showVoiceControls = computed(() => shouldShowVoiceControls(composerAgentMode.value))
// 语音输入（录音转文字）：问数与助手模式都可用，复用同一条转写链路
const showVoiceInput = computed(() => supportsVoiceInput(composerAgentMode.value))
// 知识库选择仅知识问答模式需要；其他模式（含浮窗助手）不显示入口
const showKnowledgeBaseToggle = computed(() => composerAgentMode.value === 'knowledge')
// 插件开关只对 Web 助手模式有意义（host_modes=assistant）
const showPlusPluginsItem = computed(() => composerAgentMode.value === 'assistant')

// ===== 「+」菜单（ZCode 式下拉：外点/Esc 关闭 + 二级子面板） =====
const plusMenuRootRef = ref(null)
const plusMenuOpen = ref(false)
const plusMenuSection = ref('main')
const plusPlugins = ref([])
const plusPluginsLoading = ref(false)
const plusPluginsError = ref('')
const plusPluginActionError = ref('')
const plusEntryLabel = ref('综合')
const plusSkills = ref([])
const plusSkillsLoading = ref(false)
const plusSkillsError = ref('')
let plusMenuOutsideHandler = null
let plusMenuKeydownHandler = null

const attachPlusMenuDismiss = () => {
  plusMenuOutsideHandler = (event) => {
    if (plusMenuRootRef.value && !plusMenuRootRef.value.contains(event.target)) closePlusMenu()
  }
  plusMenuKeydownHandler = (event) => {
    if (event.key === 'Escape') closePlusMenu()
  }
  document.addEventListener('mousedown', plusMenuOutsideHandler)
  document.addEventListener('keydown', plusMenuKeydownHandler)
}

const detachPlusMenuDismiss = () => {
  if (plusMenuOutsideHandler) {
    document.removeEventListener('mousedown', plusMenuOutsideHandler)
    plusMenuOutsideHandler = null
  }
  if (plusMenuKeydownHandler) {
    document.removeEventListener('keydown', plusMenuKeydownHandler)
    plusMenuKeydownHandler = null
  }
}

const togglePlusMenu = () => {
  if (plusMenuOpen.value) {
    closePlusMenu()
    return
  }
  plusMenuOpen.value = true
  plusMenuSection.value = 'main'
  plusPluginActionError.value = ''
  attachPlusMenuDismiss()
}

const closePlusMenu = () => {
  plusMenuOpen.value = false
  plusMenuSection.value = 'main'
  detachPlusMenuDismiss()
}

const openPlusSection = (section) => {
  plusMenuSection.value = resolvePlusMenuSection(section)
  if (plusMenuSection.value === 'plugins') loadPlusPlugins()
  if (plusMenuSection.value === 'skills') loadPlusSkills()
}

const backToPlusMain = () => {
  plusMenuSection.value = 'main'
}

onBeforeUnmount(() => {
  detachPlusMenuDismiss()
})

const handlePlusUpload = () => {
  closePlusMenu()
  fileInputRef.value?.click()
}

const loadPlusPlugins = async () => {
  plusPluginsLoading.value = true
  plusPluginsError.value = ''
  plusPluginActionError.value = ''
  try {
    const payload = await getPlugins()
    plusPlugins.value = normalizePlusMenuPlugins(payload)
    plusEntryLabel.value = extractAssistantEntryLabel(payload)
  } catch (error) {
    plusPluginsError.value = '插件加载失败，请稍后重试'
    console.error('[InputBox] plus menu plugins load failed:', error)
  } finally {
    plusPluginsLoading.value = false
  }
}

const togglePlusPlugin = async (plugin, event) => {
  const enabled = event.target.checked
  const previous = plugin.enabled
  plugin.enabled = enabled
  try {
    await setPluginEnabled(plugin.id, enabled)
    plusPluginActionError.value = ''
  } catch (error) {
    plugin.enabled = previous
    event.target.checked = previous
    plusPluginActionError.value = extractPluginToggleMessage(error)
    console.error('[InputBox] plus menu plugin toggle failed:', error)
  }
}

const loadPlusSkills = async () => {
  plusSkillsLoading.value = true
  plusSkillsError.value = ''
  try {
    plusSkills.value = buildPlusMenuSkillRows(
      normalizeSkills(await getSkillsList(null, composerAgentMode.value))
    )
  } catch (error) {
    plusSkillsError.value = '技能加载失败，请稍后重试'
    console.error('[InputBox] plus menu skills load failed:', error)
  } finally {
    plusSkillsLoading.value = false
  }
}

const choosePlusSkill = (skill) => {
  if (skill.compatible === false) return
  selectedSkill.value = { ...skill }
  markActiveContextsDirty()
  closePlusMenu()
  nextTick(() => textareaRef.value?.focus())
}
const contextUsage = computed(() => reactStore.currentState?.contextUsage || null)
const contextUsagePercent = computed(() => contextUsagePercentOf(
  contextUsage.value?.contextTokens,
  contextUsage.value?.contextWindow
))
const contextRingCircumference = CONTEXT_RING_CIRCUMFERENCE
const contextRingDashOffset = computed(() => ringDashOffset(contextUsagePercent.value))
const contextSegments = computed(() => buildContextUsageSegments(contextUsage.value?.breakdown))
const contextCacheHitRateText = computed(() =>
  formatContextCacheHitRate(contextUsage.value?.cacheHitRate)
)
const contextUsageEstimated = computed(() => contextUsage.value?.estimated === true)
const contextUsageLevel = computed(() => {
  const usage = contextUsage.value
  const percent = contextUsagePercent.value
  if (percent === null) return ''
  if (percent >= 95) return 'danger'
  // 警示线与后端压缩触发线一致（compact_threshold_tokens）；旧快照无阈值时回退 80%
  if (usage?.compactThresholdTokens
    ? usage.contextTokens >= usage.compactThresholdTokens
    : percent >= 80) {
    return 'warning'
  }
  return ''
})
const contextUsageDetail = computed(() => {
  const usage = contextUsage.value
  if (!usage) return ''
  const base = `${Number(usage.contextTokens).toLocaleString()} / ${Number(usage.contextWindow).toLocaleString()} tokens`
  return contextCacheHitRateText.value
    ? `${base} · 缓存命中 ${contextCacheHitRateText.value}`
    : base
})
const contextUsageSummary = computed(() => {
  const usage = contextUsage.value
  if (!usage || contextUsagePercent.value === null) return ''
  return `${formatContextTokens(usage.contextTokens)} / ${formatContextTokens(usage.contextWindow)} (${contextUsagePercent.value}%)`
})
const activeComposerMode = computed(() => props.agentMode || reactStore.currentMode || 'assistant')
// 运行中追加消息的投递偏好（localStorage，账号级）：undefined → 按模式默认。
const followupPreference = ref(readFollowupPreference(activeComposerMode.value))
watch(activeComposerMode, (mode) => {
  followupPreference.value = readFollowupPreference(mode)
})
// Ctrl/Cmd 按住时按钮文案实时反映「本次会变成另一种投递方式」。
const followupModifierPressed = ref(false)
const followupPresentation = computed(() => sendButtonPresentation({
  running: props.isAnalyzing,
  mode: activeComposerMode.value,
  preference: followupPreference.value,
  modifierPressed: followupModifierPressed.value,
  isApplePlatform: typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || '')
}))
const canSteerWhileRunning = computed(() => (
  props.isAnalyzing && isSteerableMode(activeComposerMode.value)
))
// 阶段 B 追问直通：非分析态且会话只有一个活跃子委派时，发送即转交给该任务。
// 用户点"作为新任务"后对同一 run 抑制提示（按 run_id 记忆，新任务自动恢复）。
const directThroughRun = computed(() => {
  if (props.isAnalyzing || reactStore.currentMode !== 'assistant') return null
  const runs = (props.backgroundRuns || []).filter(
    run => run && run.run_id && run.kind === 'child' &&
      (run.status === 'running' || !run.status)
  )
  if (runs.length !== 1) return null
  const state = reactStore.currentState
  if (state?.directThroughSuppressedRunId === runs[0].run_id) return null
  return runs[0]
})
const suppressDirectThrough = () => {
  const state = reactStore.currentState
  if (state && directThroughRun.value) {
    state.directThroughSuppressedRunId = directThroughRun.value.run_id
  }
}
const directThroughLabel = computed(() => {
  const run = directThroughRun.value
  if (!run) return ''
  const goal = String(run.goal || '').trim()
  return goal ? goal.slice(0, 40) : (run.target_mode || '后台任务')
})
const sendActionTitle = computed(() => {
  if (props.isAnalyzing) return followupPresentation.value.title
  if (directThroughRun.value) return '转交给运行中的任务 (Enter)'
  return '发送 (Enter)'
})
const boardSyncStatus = computed(() => (
  reactStore.currentMode === 'board'
    ? reactStore.currentState?.board?.syncStatus || 'idle'
    : 'idle'
))
const boardSyncError = computed(() => reactStore.currentMode === 'board' ? reactStore.currentState?.board?.syncError : null)
const boardSyncMessage = computed(() => {
  if (reactStore.currentMode !== 'board') return ''
  const status = boardSyncStatus.value
  if (status === 'syncing') return '正在同步画板…'
  if (status === 'error') {
    const labels = {
      board_editor_not_ready: '画板编辑器尚未就绪，请稍后重试',
      board_sync_timeout: '同步画板超时，消息未发送',
      board_sync_invalid_xml: '画板 XML 无效，消息未发送',
      board_version_conflict: '画板版本已更新，请重新加载后再发送',
      board_manual_commit_failed: '保存手工画板版本失败，消息未发送'
    }
    return labels[boardSyncError.value] || '同步画板失败，消息未发送'
  }
  return ''
})
const pendingSteeringDisplay = computed(() => getPendingSteeringDisplay(props.pendingSteeringInputs))
const voiceButtonTitle = computed(() => {
  if (isTranscribing.value) return '语音转文字中'
  return isRecording.value ? '停止录音并转文字' : '语音输入'
})

const actionButtonDisabled = computed(() => {
  if (boardSyncStatus.value === 'syncing') return true
  const hasContent = Boolean(
    localValue.value.trim() || hasActiveContextUpdate.value || selectedFileRefs.value.some(file => !file.pinnedPolicy)
  )
  if (attachments.value.some(item => item.uploading)) return true
  if (selectedSkill.value?.compatible === false) return true
  if (props.isAnalyzing) {
    if (!canSteerWhileRunning.value) return false
    return !hasContent || props.disabled
  }
  return !hasContent || props.disabled
})

const toggleKnowledgeBase = () => {
  showKnowledgeBaseSelector.value = !showKnowledgeBaseSelector.value
}

// ---- 排队消息编辑（ZCode composerEdit 语义）----
// 点「编辑」把待发送内容取回输入框，原件暂存；保存时由父级回写队列，取消时还原。
const editingQueueItem = ref(null)

const findQueuedItem = (clientMessageId) => (
  (props.pendingQueue || []).find(item => item?.clientMessageId === clientMessageId) || null
)

const beginQueueEdit = (clientMessageId) => {
  const item = findQueuedItem(clientMessageId)
  if (!item) return
  editingQueueItem.value = { clientMessageId, originalText: String(item.query || '') }
  localValue.value = String(item.query || '')
  nextTick(() => {
    autoResize()
    textareaRef.value?.focus()
  })
}

const cancelQueueEdit = () => {
  editingQueueItem.value = null
}

const setFollowupPreference = (value) => {
  const mode = activeComposerMode.value
  if (!writeFollowupPreference(mode, value)) return
  followupPreference.value = value
  closePlusMenu()
}

// 未设置偏好时显示模式默认（不是空值），让用户知道当前实际行为。
const effectiveFollowupValue = computed(() => (
  followupPreference.value || (isSteerableMode(activeComposerMode.value)
    ? FOLLOWUP_DELIVERY.GUIDE
    : FOLLOWUP_DELIVERY.QUEUE)
))
const followupPreferenceLabel = computed(() => (
  effectiveFollowupValue.value === FOLLOWUP_DELIVERY.GUIDE ? '引导当前任务' : '排队'
))
const followupPreferenceOptions = computed(() => ([
  {
    value: FOLLOWUP_DELIVERY.GUIDE,
    label: '引导',
    description: '把输入注入正在运行的一轮，在下一个工具调用边界生效（仅助手/办公模式支持）。',
    active: effectiveFollowupValue.value === FOLLOWUP_DELIVERY.GUIDE,
    disabled: !isSteerableMode(activeComposerMode.value)
  },
  {
    value: FOLLOWUP_DELIVERY.QUEUE,
    label: '队列',
    description: '把输入加入发送队列，等当前回复结束后按顺序自动继续。',
    active: effectiveFollowupValue.value === FOLLOWUP_DELIVERY.QUEUE,
    disabled: false
  }
]))
const activeComposerModeLabel = computed(() => AGENT_MODES.find(
  mode => mode.id === activeComposerMode.value
)?.name || activeComposerMode.value)

const autoResize = () => {
  const textarea = textareaRef.value
  if (textarea) {
    const maxHeight = 120
    textarea.style.height = 'auto'
    textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`
    textarea.style.overflowY = textarea.scrollHeight > maxHeight ? 'auto' : 'hidden'
  }
}

const loadPaletteSource = async (type) => {
  paletteLoading.value = true
  paletteError.value = ''
  try {
    if (type === 'skill') {
      availableSkills.value = normalizeSkills(await getSkillsList(null, reactStore.currentMode))
    } else if (props.sessionId) {
      conversationResources.value = normalizeConversationResources(await getSessionResources(props.sessionId))
    } else {
      conversationResources.value = []
    }
  } catch (error) {
    if (type === 'skill' || conversationResources.value.length === 0) {
      paletteError.value = type === 'skill' ? '技能加载失败' : '对话文件加载失败'
    }
    console.error('[InputBox] palette load failed:', error)
  } finally {
    paletteLoading.value = false
  }
}

const updateActiveTrigger = () => {
  if (isComposing.value || !textareaRef.value) return
  const nextTrigger = findComposerTrigger(localValue.value, textareaRef.value.selectionStart)
  const typeChanged = nextTrigger?.type && nextTrigger.type !== activeTrigger.value?.type
  activeTrigger.value = nextTrigger
  highlightedPaletteIndex.value = 0
  if (typeChanged || (
    nextTrigger?.type === 'skill' && availableSkills.value.length === 0
  ) || (
    nextTrigger?.type === 'file' && conversationResources.value.length === 0
  )) {
    void loadPaletteSource(nextTrigger.type)
  }
}

const handleInput = () => {
  autoResize()
  updateActiveTrigger()
}

const selectPaletteItem = (item, event) => {
  if (item.compatible === false) return
  if (event) {
    event.preventDefault()
    event.stopPropagation()
  }
  const cursorPosition = textareaRef.value?.selectionStart ?? localValue.value.length
  const removed = removeComposerTrigger(localValue.value, activeTrigger.value, cursorPosition)
  localValue.value = removed.value
  if (activeTrigger.value?.type === 'skill') {
    selectedSkill.value = item
    markActiveContextsDirty()
  } else if (!attachments.value.some(file => file.resourceRefId === item.id)) {
    attachments.value.push(resourceToAttachment(item))
  }
  activeTrigger.value = null
  nextTick(() => {
    if (textareaRef.value) {
      textareaRef.value.setSelectionRange(removed.cursor, removed.cursor)
      textareaRef.value.focus()
    }
  })
}

const removeSelectedFile = (resourceRefId) => {
  const index = attachments.value.findIndex(file => file.resourceRefId === resourceRefId)
  if (index >= 0) {
    const [removed] = attachments.value.splice(index, 1)
    if (removed?.pinnedPolicy) markActiveContextsDirty()
  }
  if (pendingBoardSnapshotAttachment.value?.resourceRefId === resourceRefId) {
    reactStore.setDrawioBoardSnapshotAttachment(null)
  }
}

const clearSelectedSkill = () => {
  if (!selectedSkill.value) return
  selectedSkill.value = null
  markActiveContextsDirty()
}

const handleCompositionEnd = () => {
  isComposing.value = false
  nextTick(updateActiveTrigger)
}

watch(() => props.modelValue, (newValue) => {
  localValue.value = newValue
})

watch(localValue, async (newValue) => {
  emit('update:modelValue', newValue)
  await nextTick()
  autoResize()
})

watch(
  () => props.sessionId,
  (newSessionId, oldSessionId) => {
    if (oldSessionId && oldSessionId !== newSessionId) persistSelectionDraft(oldSessionId)
    modelTier.value = readStoredModelTier(newSessionId)
    activeTrigger.value = null
    if (
      !oldSessionId &&
      newSessionId &&
      (attachments.value.length > 0 || selectedSkill.value)
    ) {
      selectionRestoreGuard.invalidate()
      restoringSelection = false
      persistSelectionDraft(newSessionId)
      return
    }
    void restoreSelectionDraft(newSessionId)
  },
  { immediate: true }
)

watch(
  () => reactStore.currentMode,
  (newMode, oldMode) => {
    persistSelectionDraft()
    void restoreSelectionDraft(props.sessionId)
    if (newMode === 'knowledge' && oldMode !== 'knowledge') {
      showKnowledgeBaseSelector.value = true
    }
  }
)

watch(
  [
    () => selectedSkill.value?.id || null,
    () => selectedFileRefs.value
      .map(file => `${file.resourceRefId}:${file.pinnedPolicy ? 'pinned' : 'turn'}`)
      .join('\n')
  ],
  () => persistSelectionDraft()
)

watch([modelTier, () => props.sessionId], ([newTier, newSessionId]) => {
  if (!validModelTiers.includes(newTier)) return
  if (!showModelTierSelector.value) return
  if (newSessionId) {
    localStorage.setItem(getSessionModelTierKey(newSessionId), newTier)
    return
  }
  localStorage.setItem(draftModelTierKey, newTier)
})

const handleKeydown = (e) => {
  if (isComposing.value || e.isComposing) return
  if (showCommandPalette.value) {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      highlightedPaletteIndex.value = paletteItems.value.length
        ? (highlightedPaletteIndex.value + 1) % paletteItems.value.length
        : 0
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      highlightedPaletteIndex.value = paletteItems.value.length
        ? (highlightedPaletteIndex.value - 1 + paletteItems.value.length) % paletteItems.value.length
        : 0
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      const item = paletteItems.value[highlightedPaletteIndex.value]
      if (item) selectPaletteItem(item)
      return
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      activeTrigger.value = null
      return
    }
  }

  if (
    (e.key === 'Backspace' || e.key === 'Delete') &&
    localValue.value.length === 0 &&
    (selectedFileRefs.value.length > 0 || selectedSkill.value)
  ) {
    e.preventDefault()
    const lastFile = selectedFileRefs.value.at(-1)
    if (lastFile) removeSelectedFile(lastFile.resourceRefId)
    else clearSelectedSkill()
    return
  }

  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    // Ctrl/Cmd+Enter 运行时反转默认投递方式（引导 ↔ 排队），与 ZCode 一致。
    followupModifierPressed.value = props.isAnalyzing && (e.ctrlKey || e.metaKey)
    handleSend()
  } else if (e.key === 'Escape' && props.isAnalyzing) {
    e.preventDefault()
    handlePause()
  }
}

// 按住 Ctrl/Cmd 时按钮文案即时切换；keydown/keyup 同步，发送后重置。
const syncModifier = (event) => {
  followupModifierPressed.value = Boolean(event?.ctrlKey || event?.metaKey)
}

const resetModifier = () => {
  followupModifierPressed.value = false
}

const handleFocus = () => {
  // 输入框获得焦点时的处理
}

const handleBlur = () => {
  setTimeout(() => {
    activeTrigger.value = null
  }, 200)
}

const handleSend = async () => {
  if (
    (!localValue.value.trim() && !hasActiveContextUpdate.value && !selectedFileRefs.value.some(file => !file.pinnedPolicy)) ||
    props.disabled ||
    boardSyncStatus.value === 'syncing'
  ) return

  // 检查是否有附件还在上传中
  const uploadingAttachments = attachments.value.filter(a => a.uploading)
  if (uploadingAttachments.length > 0) {
    alert('文件正在上传中，请稍候...')
    return
  }

  activeTrigger.value = null

  // 获取选中的知识库ID列表
  const knowledgeBaseIds = kbStore.selectedIds

  // 编辑排队消息时 Enter 即保存：回写队列项并退出编辑态，不发新一轮。
  if (editingQueueItem.value) {
    const { clientMessageId } = editingQueueItem.value
    const text = localValue.value
    editingQueueItem.value = null
    localValue.value = ''
    emit('queue-edit', { clientMessageId, text })
    return
  }

  const activeAgentMode = validAgentModes.includes(reactStore.currentMode)
    ? reactStore.currentMode
    : 'assistant'

  if (activeAgentMode === 'board' && reactStore.currentState?.board?.currentXml) {
    try {
      await reactStore.prepareDrawioBoardForSend(activeAgentMode)
    } catch (error) {
      console.error('[drawio-board] pre-send synchronization blocked send', error)
      return
    }
  }

  const sentSnapshot = {
    query: localValue.value,
    skillId: selectedSkill.value?.id || null,
    fileIds: selectedFileRefs.value.map(file => `${file.resourceRefId}:${file.pinnedPolicy ? 'pinned' : 'turn'}`),
    activeContextsExplicit: activeContextsLoaded.value || activeContextsDirty.value,
    activeContextSignature: activeContextSignature.value
  }
  const sentTurnAttachments = attachments.value.filter(file => !file.pinnedPolicy)
  const sentBoardSnapshot = reactStore.currentMode === 'board'
    ? reactStore.currentState?.board?.pendingSnapshotAttachment || null
    : null

  const reconcileAcceptedActiveContexts = () => {
    const acceptedActiveContextState = resolveAcceptedActiveContextState({
      explicit: sentSnapshot.activeContextsExplicit,
      sentSignature: sentSnapshot.activeContextSignature,
      currentSignature: activeContextSignature.value,
      dirty: activeContextsDirty.value,
      currentEditVersion: activeContextsEditVersion.value
    })
    if (!acceptedActiveContextState) return
    activeContextsLoaded.value = acceptedActiveContextState.loaded
    activeContextsDirty.value = acceptedActiveContextState.dirty
    activeContextsEditVersion.value = acceptedActiveContextState.editVersion
  }

  // 请求被拒（未受理/失败）时还原草稿；用户已重新输入或重新选择附件则保留新草稿。
  const restoreRejectedDraft = () => {
    quickPromptsDismissed.value = false
    const board = reactStore.currentMode === 'board' ? reactStore.currentState?.board : null
    if (sentBoardSnapshot && board && !board.pendingSnapshotAttachment) {
      reactStore.setDrawioBoardSnapshotAttachment(sentBoardSnapshot)
    }
    if (localValue.value || attachments.value.some(file => !file.pinnedPolicy)) return
    localValue.value = sentSnapshot.query
    if (sentTurnAttachments.length > 0) {
      attachments.value = [...sentTurnAttachments, ...attachments.value]
    }
    nextTick(() => {
      autoResize()
      textareaRef.value?.focus()
    })
  }

  const payload = {
    ...buildComposerPayload({
      query: localValue.value,
      skill: selectedSkill.value,
      files: selectedFileRefs.value.map(file => ({
        id: file.resourceRefId,
        fileId: file.file_id || null,
        name: file.name,
        type: file.type,
        mimeType: file.mime_type || null,
        url: file.url || (file.file_id ? getFileUrl(file.file_id) : null),
        pinnedPolicy: file.pinnedPolicy === true
      })),
      knowledgeBaseIds,
      agentMode: activeAgentMode,
      modelTier: getEffectiveModelTier(modelTier.value, activeAgentMode),
      activeContextsLoaded: activeContextsLoaded.value,
      activeContextsDirty: activeContextsDirty.value
    }),
    // Ctrl/Cmd+Enter 运行时反转默认投递方式；普通 Enter 由偏好/模式默认决定。
    followupModifier: followupModifierPressed.value,
    onAccepted: reconcileAcceptedActiveContexts,
    onRejected: restoreRejectedDraft
  }

  // 发送即清空输入区，不等服务端受理（受理回调可能晚于首字节/首个 AI 事件）；
  // 发送后推荐问题随之隐藏，不再显示。
  quickPromptsDismissed.value = true
  localValue.value = ''
  attachments.value = attachments.value.filter(file => file.pinnedPolicy)
  if (sentBoardSnapshot) reactStore.setDrawioBoardSnapshotAttachment(null)
  nextTick(() => {
    if (textareaRef.value) {
      textareaRef.value.style.height = 'auto'
      textareaRef.value.style.overflowY = 'hidden'
    }
  })

  emit('send', payload)
}

const focus = () => {
  nextTick(() => {
    textareaRef.value?.focus()
  })
}

const handlePause = () => {
  if (!props.isAnalyzing) return

  emit('pause')
}

const toggleVoiceOutput = () => {
  voiceOutputEnabled.value = !voiceOutputEnabled.value
  if (typeof localStorage !== 'undefined') {
    localStorage.setItem('query-voice-output-enabled', voiceOutputEnabled.value ? 'true' : 'false')
  }
}

const toggleRecording = async () => {
  if (isRecording.value) {
    stopRecording()
    return
  }
  await startRecording()
}

const startRecording = async () => {
  const availability = getVoiceRecordingAvailability()
  if (!availability.available) {
    alert(availability.message)
    return
  }

  try {
    reactStore.stopQueryVoiceOutput()
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    const mimeType = getPreferredRecordingMimeType()
    const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
    recordedChunks.value = []
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size > 0) {
        recordedChunks.value.push(event.data)
      }
    }
    recorder.onstop = async () => {
      stream.getTracks().forEach(track => track.stop())
      await submitRecordedAudio(mimeType || recorder.mimeType || 'audio/webm')
    }
    mediaRecorder.value = recorder
    recorder.start()
    isRecording.value = true
  } catch (error) {
    console.error('[InputBox] Failed to start recording:', error)
    alert(`无法开始录音: ${error.message}`)
  }
}

const stopRecording = () => {
  if (!mediaRecorder.value || mediaRecorder.value.state === 'inactive') return
  mediaRecorder.value.stop()
  isRecording.value = false
}

const submitRecordedAudio = async (mimeType) => {
  if (recordedChunks.value.length === 0) return
  isTranscribing.value = true
  try {
    const audioBlob = new Blob(recordedChunks.value, { type: mimeType || 'audio/webm' })
    const result = await transcribeVoice(audioBlob, {
      filename: createVoiceFilename(mimeType),
      language: 'zh'
    })
    const transcript = (result?.text || '').trim()
    if (transcript) {
      localValue.value = localValue.value.trim()
        ? `${localValue.value.trim()}\n${transcript}`
        : transcript
      await nextTick()
      textareaRef.value?.focus()
    }
  } catch (error) {
    console.error('[InputBox] Voice transcription failed:', error)
    alert(`语音转文字失败: ${error.message}`)
  } finally {
    isTranscribing.value = false
    recordedChunks.value = []
    mediaRecorder.value = null
  }
}

const handleFileSelect = async (event) => {
  const files = event.target.files
  if (!files || files.length === 0) return

  await processFiles(Array.from(files))

  // 清空文件选择
  if (fileInputRef.value) {
    fileInputRef.value.value = ''
  }
}

// 从剪贴板的其他表示（HTML / 纯文本 / image/* 字符串项）里找回图片数据。
// 部分浏览器粘贴截图时会给页面一个 0 字节的 image.png 文件，但剪贴板里仍保留
// data:image/... 表示；这里只在文件项为空时作为兜底，且必须在 paste 事件同步阶段读取。
const collectPastedImageFiles = (clipboardData) => {
  const sources = []
  const push = (value) => {
    const text = String(value || '').trim()
    if (text && !sources.includes(text)) sources.push(text)
  }

  try {
    const html = clipboardData.getData?.('text/html') || ''
    if (html) {
      const doc = new DOMParser().parseFromString(html, 'text/html')
      const image = doc.querySelector('img[src]')
      if (image) push(image.getAttribute('src'))
    }
  } catch (error) {
    console.warn('[InputBox] Failed to parse pasted html:', error)
  }

  const plainText = clipboardData.getData?.('text/plain') || ''
  if (/^data:image\//i.test(plainText.trim())) push(plainText.trim())

  for (let i = 0; i < (clipboardData.items?.length || 0); i++) {
    const item = clipboardData.items[i]
    if (item?.kind === 'string' && String(item.type || '').startsWith('image/')) {
      push(clipboardData.getData?.(item.type))
    }
  }

  const files = []
  for (const source of sources) {
    if (!/^data:image\//i.test(source)) continue
    const file = imageFileFromDataUrl(source, 'image.png')
    if (file) files.push(file)
  }
  return files
}

// 处理粘贴板粘贴事件
const handlePaste = async (event) => {
  const clipboardData = event.clipboardData || window.clipboardData
  if (!clipboardData) return

  const items = clipboardData.items
  if (!items || items.length === 0) return

  // 收集粘贴的文件
  const pastedFiles = []

  for (let i = 0; i < items.length; i++) {
    const item = items[i]

    // 检查是否是文件类型
    if (item.kind === 'file') {
      const file = item.getAsFile()
      if (file) {
        // 如果文件没有类型（粘贴的图片可能没有扩展名），尝试根据 MIME 类型推断
        if (!file.name && file.type) {
          const extension = getFileExtensionFromMimeType(file.type)
          file.name = `pasted-${Date.now()}${extension}`
        }
        pastedFiles.push(file)
      }
    }
  }

  // 如果有粘贴的文件，处理它们
  if (pastedFiles.length > 0) {
    // 阻止默认的粘贴行为（避免将图片URL粘贴到文本框）
    event.preventDefault()
    const usableFiles = pastedFiles.some(file => file && file.size > 0)
      ? pastedFiles
      : collectPastedImageFiles(clipboardData)
    await processFiles(usableFiles.length > 0 ? usableFiles : pastedFiles)
  }
}

// 根据 MIME 类型获取文件扩展名
const getFileExtensionFromMimeType = (mimeType) => {
  const mimeToExt = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/gif': '.gif',
    'image/webp': '.webp',
    'image/svg+xml': '.svg',
    'image/bmp': '.bmp',
    'application/pdf': '.pdf',
    'text/plain': '.txt',
    'text/markdown': '.md',
    'text/html': '.html',
    'application/json': '.json',
    'text/csv': '.csv',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation': '.pptx'
  }
  return mimeToExt[mimeType] || ''
}

// 拖拽相关事件处理
const handleDragOver = (e) => {
  isDragOver.value = true
  e.dataTransfer.dropEffect = 'copy'
}

const handleDragLeave = (e) => {
  // 只有真正离开 input-wrapper 时才移除高亮
  const rect = e.currentTarget.getBoundingClientRect()
  const x = e.clientX
  const y = e.clientY

  // 检查鼠标是否还在元素范围内（避免子元素触发 dragleave）
  if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom) {
    isDragOver.value = false
  }
}

const handleDrop = async (e) => {
  isDragOver.value = false

  const files = e.dataTransfer.files
  if (!files || files.length === 0) return

  await processFiles(Array.from(files))
}

const removeAttachment = (index) => {
  const attachment = attachments.value[index]
  if (attachment && attachment.uploading) {
    // 上传中不允许移除
    return
  }
  attachments.value.splice(index, 1)
}

const removeVisibleAttachment = (index) => {
  const attachment = visibleAttachments.value[index]
  if (!attachment) return
  if (attachment.readonlySource === 'drawio_board_selection') return
  if (attachment.readonlySource === 'drawio_board_snapshot') {
    reactStore.setDrawioBoardSnapshotAttachment(null)
    return
  }
  removeAttachment(index)
}

const previewImage = (attachment) => {
  if (attachment.type === 'image') {
    previewedImage.value = attachment
  }
}

// 处理文件列表的通用方法（用于拖放和选择）
const processFiles = async (files) => {
  if (!files || files.length === 0) return

  for (const file of files) {
    // 验证文件（含 0 字节拦截）
    const validation = validateFile(file)
    if (!validation.valid) {
      alert(`${file.name}: ${validation.message}`)
      continue
    }

    // 图片先从预览 data URL 还原一份独立快照再上传：
    // 剪贴板粘贴得到的 File 在个别浏览器里会随剪贴板释放变空，预览快照不受影响。
    let uploadFile = file
    let preview = null
    if (validation.category === 'image') {
      try {
        preview = await createImagePreview(file)
        const stableFile = imageFileFromDataUrl(preview, file.name, file.type)
        if (stableFile) uploadFile = stableFile
      } catch (err) {
        console.error('Failed to create image preview:', err)
      }
    }

    // 创建附件对象
    const attachment = {
      file: uploadFile,
      name: file.name,
      type: validation.category,
      size: uploadFile.size,
      preview,
      uploading: true,
      file_id: null,
      url: null
    }

    // 添加到附件列表
    attachments.value.push(attachment)

    // 上传文件（挂到当前输入框所属模式的会话：浮窗助手等场景不切换全局模式，
    // 全局 currentState 可能停在其他模式的会话，跨会话引用会被后端 409 拒绝）
    try {
      const uploadMode = props.agentMode || props.assistantMode || reactStore.currentMode
      let uploadSessionId = props.sessionId
      if (!uploadSessionId) {
        selectionRestoreGuard.invalidate()
        restoringSelection = false
        uploadSessionId = reactStore.ensureModeSessionId(uploadMode)
      }
      const result = await uploadChatFile(
        uploadFile,
        uploadSessionId,
        uploadMode
      )
      completeUploadedAttachment(attachments.value, attachment, result)
      const [resource] = normalizeConversationResources({ resources: [result.resource_ref] })
      if (resource && !conversationResources.value.some(item => item.id === resource.id)) {
        conversationResources.value.push(resource)
      }

      console.log('[InputBox] File uploaded:', result)
    } catch (error) {
      console.error('[InputBox] Upload failed:', error)
      alert(`文件上传失败: ${error.message}`)
      // 移除失败的附件
      const index = attachments.value.indexOf(attachment)
      if (index > -1) {
        attachments.value.splice(index, 1)
      }
    }
  }
}

// 外部调用接口：处理拖放的文件
const handleFilesDrop = async (files) => {
  await processFiles(files)
}

// 暴露方法给父组件
// 新建对话时清空输入区草稿与技能选择（已上传附件绑定会话，不在此清理）
const clearDraft = () => {
  localValue.value = ''
  emit('update:modelValue', '')
  if (selectedSkill.value) {
    selectedSkill.value = null
    markActiveContextsDirty()
  }
  closePlusMenu()
  autoResize()
}

defineExpose({
  focus,
  handleFilesDrop,
  clearDraft
})
</script>

<style lang="scss" scoped>
.input-area {
  padding: 16px 20px;
  background: var(--bg-container);
  border-top: 1px solid var(--border-1);
  flex-shrink: 0;
}

.input-container {
  max-width: 1200px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.input-container.has-quick-prompts {
  gap: 8px;
}

.input-quick-prompts {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
  max-width: 100%;
  padding: 0 2px 2px;
}

.input-quick-prompts-title {
  color: #9aa3b2;
  font-size: 12px;
  line-height: 1.2;
}

.input-quick-prompts-list {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  min-width: 0;
}

.input-quick-prompts-list button {
  max-width: 100%;
  padding: 9px 16px;
  border: 1px solid #e1e5ec;
  border-radius: 10px;
  background: #fff;
  color: #2c3440;
  font: inherit;
  font-size: 13px;
  line-height: 1.45;
  text-align: left;
  white-space: normal;
  word-break: break-word;
  cursor: pointer;
  transition: border-color 0.16s ease, background 0.16s ease, color 0.16s ease;
}

.input-quick-prompts-list button:hover:not(:disabled) {
  border-color: #1976d2;
  background: #f5f9ff;
  color: #145ea8;
}

.input-quick-prompts-list button:disabled {
  cursor: not-allowed;
  opacity: .55;
}

.composer-selection-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.composer-chip {
  border: 1px solid #c9d8ee;
  border-radius: 999px;
  padding: 4px 9px;
  background: #f4f8ff;
  color: #28517a;
  cursor: pointer;
  font: inherit;
  font-size: 12px;
}

.composer-chip.skill-chip {
  border-color: #d4c3ee;
  background: #f8f3ff;
  color: #68429a;
}

.composer-chip.file-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: default;
}

.composer-chip.active-policy-chip {
  border-color: #75a789;
  background: #f1faf4;
  color: #245c38;
}

.chip-policy-toggle,
.chip-remove {
  border: 0;
  padding: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.chip-policy-toggle {
  border-right: 1px solid currentColor;
  padding-right: 5px;
  opacity: 0.8;
}

.chip-policy-toggle:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.chip-remove {
  font-size: 14px;
  line-height: 1;
}

.composer-chip.invalid {
  border-color: #ef9a9a;
  background: #fff4f4;
  color: var(--color-danger);
}

.input-wrapper {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-2);
  border-radius: 8px;
  background: var(--bg-container);
  transition: border-color 0.2s, box-shadow 0.2s, background-color 0.2s;
  position: relative;

  &:focus-within {
    border-color: var(--color-primary);
    box-shadow: 0 0 0 3px var(--color-primary-ring);
  }

  &.drag-over {
    border-color: var(--color-primary);
    background: var(--color-primary-bg);
    box-shadow: 0 0 0 3px var(--color-primary-ring);
  }
}

.workflow-tools-hint {
  position: absolute;
  bottom: 100%;
  left: 0;
  margin-bottom: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px;
  background: var(--bg-container);
  border: 1px solid var(--border-2);
  border-radius: 8px;
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.1);
  z-index: 10;
  width: min(420px, 100%);
  max-height: 320px;
  overflow-y: auto;
}

.palette-header {
  padding: 4px 8px;
  color: #344054;
  font-size: 12px;
  font-weight: 600;
}

.palette-empty {
  padding: 10px 12px;
  color: var(--text-2);
  font-size: 13px;
}

.palette-empty.error {
  color: var(--color-danger);
}

.workflow-tool-item {
  padding: 8px 12px;
  font-size: 14px;
  color: #6b7a99;
  background: transparent;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  transition: all 0.2s;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 2px;

  small {
    color: #7b879b;
    font-weight: 400;
  }

  &:hover {
    background: var(--bg-hover);
    color: var(--color-primary);
  }

  &.active {
    background: var(--color-primary-bg);
    color: var(--color-primary);
    font-weight: 500;
  }

  &.disabled {
    cursor: not-allowed;
    opacity: 0.55;
  }
}

.input-field {
  width: 100%;
  min-width: 0;
  min-height: 44px;
  max-height: 120px;
  padding: 12px 16px 8px;
  border: none;
  border-radius: 8px 8px 0 0;
  font-size: 15px;
  font-family: inherit;
  line-height: 1.5;
  resize: none;
  overflow-y: auto;

  &:focus {
    outline: none;
  }

  &:disabled {
    background: var(--bg-hover);
    cursor: not-allowed;
    color: var(--text-3);
  }
}

.direct-through-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 6px;
  padding: 6px 10px;
  border: 1px solid rgba(40, 120, 255, 0.45);
  border-radius: 8px;
  background: rgba(40, 120, 255, 0.06);
  font-size: 12px;
}

.direct-through-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.direct-through-switch {
  flex-shrink: 0;
  border: none;
  background: transparent;
  color: #2878ff;
  font-size: 12px;
  cursor: pointer;
  padding: 2px 4px;
}

.direct-through-switch:hover {
  text-decoration: underline;
}

.pending-steering-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px 0;
  min-height: 18px;
  min-width: 0;
}

.pending-steering-icon {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 14px;

  span {
    width: 5px;
    height: 5px;
    border-radius: 50%;
    background: var(--text-2);
    opacity: 0.42;
    animation: pending-steering-pulse 1.2s ease-in-out infinite;

    &:nth-child(2) {
      animation-delay: 0.16s;
    }

    &:nth-child(3) {
      animation-delay: 0.32s;
    }
  }
}

.pending-steering-text {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
  color: var(--text-2);
  font-size: 13px;
  line-height: 18px;
}

.pending-steering-content {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pending-steering-count {
  flex: 0 0 auto;
  color: var(--text-2);
  font-size: 12px;
}

@keyframes pending-steering-pulse {
  0%,
  80%,
  100% {
    transform: translateY(0);
    opacity: 0.35;
  }

  40% {
    transform: translateY(-3px);
    opacity: 0.9;
  }
}

.input-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 42px;
  padding: 4px 8px 8px 12px;
  border-top: 1px solid #f2f4f8;
}

.footer-left {
  flex-shrink: 0;
}

.action-group {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 6px 8px;
}

.context-usage-wrap {
  position: relative;
  margin-right: 6px;
  display: inline-flex;
  align-items: center;
}

.context-usage-indicator {
  display: inline-flex;
  align-items: center;
  color: #8a94a6;
  cursor: default;
  user-select: none;
}

.context-usage-wrap.warning .context-usage-indicator {
  color: #d97706;
}

.context-usage-wrap.danger .context-usage-indicator {
  color: #dc2626;
}

.context-usage-ring {
  width: 14px;
  height: 14px;
}

.context-usage-panel {
  display: none;
  position: absolute;
  bottom: calc(100% + 8px);
  left: 0;
  z-index: 60;
  width: 264px;
  padding: 12px;
  border: 1px solid #e0e7f0;
  border-radius: 10px;
  background: #fff;
  box-shadow: 0 12px 30px rgba(31, 42, 68, 0.14);
  cursor: default;
}

.context-usage-wrap:hover .context-usage-panel,
.context-usage-wrap:focus-within .context-usage-panel {
  display: block;
}

.context-panel-header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.context-panel-title {
  font-size: 13px;
  font-weight: 500;
  color: #333;
}

.context-panel-summary {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  color: #64748b;
}

.context-panel-bar {
  display: flex;
  gap: 2px;
  height: 8px;
  border-radius: 4px;
  overflow: hidden;
  background: #edf1f7;
  margin-bottom: 10px;
}

.context-panel-segment {
  height: 100%;
  min-width: 2px;
}

.context-panel-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.context-panel-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #526173;
}

.context-panel-row.cache {
  margin-top: 2px;
  padding-top: 8px;
  border-top: 1px solid #eef2f8;
}

.context-panel-row.estimated .context-panel-label {
  color: #98a2b3;
  font-size: 11px;
}

.context-panel-dot {
  width: 8px;
  height: 8px;
  border-radius: 2px;
  flex-shrink: 0;
}

.context-panel-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.context-panel-percent {
  margin-left: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-variant-numeric: tabular-nums;
  color: #333;
}

.model-tier-select {
  height: 30px;
  padding: 0 24px 0 10px;
  border: 1px solid var(--border-2);
  border-radius: 999px;
  color: var(--text-2);
  background: var(--bg-container);
  font-size: 12px;
  line-height: 1;
  cursor: pointer;
  outline: none;
  appearance: none;
  background-image:
    linear-gradient(45deg, transparent 50%, currentColor 50%),
    linear-gradient(135deg, currentColor 50%, transparent 50%);
  background-position:
    calc(100% - 13px) 12px,
    calc(100% - 8px) 12px;
  background-size: 5px 5px, 5px 5px;
  background-repeat: no-repeat;
  transition: color 0.16s ease, border-color 0.16s ease, background-color 0.16s ease;

  &:hover:not(:disabled),
  &:focus:not(:disabled) {
    color: var(--color-primary);
    border-color: var(--color-primary-hover);
    background-color: var(--color-primary-bg);
  }

  &:disabled {
    color: var(--text-disabled);
    background: #f5f7fb;
    cursor: not-allowed;
  }
}

.model-tier-wrapper {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.model-tier-tooltip {
  position: absolute;
  bottom: -28px;
  left: 50%;
  transform: translateX(-50%);
  white-space: nowrap;
  z-index: 1000;
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.2s ease;
}

.model-tier-wrapper:hover .model-tier-tooltip {
  opacity: 1;
}

.model-tier-tooltip .tooltip-text {
  font-size: 11px;
  color: var(--text-2);
  background: var(--bg-container);
  padding: 4px 8px;
  border-radius: 4px;
  border: 1px solid var(--border-2);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
}

/* 上传入口收进「+」菜单后，file input 仅作隐藏载体 */
.upload-input {
  display: none;
}

/* ===== 「+」菜单（ZCode 式） ===== */
.footer-group {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.plus-menu-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 8px;
  color: #7c8db5;
  background: transparent;
  cursor: pointer;
  transition: background 0.2s, color 0.2s;

  &:hover:not(:disabled) {
    background: #f5f5f5;
    color: #1976D2;
  }

  &:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }

  &.active {
    background: #eef2f8;
    color: #24324a;
  }
}

.plus-menu-icon {
  width: 20px;
  height: 20px;
  stroke: currentColor;
  fill: none;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.plus-menu {
  position: absolute;
  bottom: calc(100% + 10px);
  left: 0;
  z-index: 80;
  min-width: 208px;
  padding: 6px;
  border: 1px solid #e4e9f2;
  border-radius: 14px;
  background: #fff;
  box-shadow: 0 16px 40px rgba(31, 42, 68, 0.16);
}

.plus-menu-fade-enter-active,
.plus-menu-fade-leave-active {
  transition: opacity 0.14s ease, transform 0.14s ease;
}

.plus-menu-fade-enter-from,
.plus-menu-fade-leave-to {
  opacity: 0;
  transform: translateY(6px) scale(0.98);
}

.plus-menu-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 10px 12px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: #24324a;
  font-size: 14px;
  line-height: 20px;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease;

  &:hover:not(:disabled) {
    background: #f2f5f9;
  }

  &:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }
}

.plus-item-icon {
  width: 18px;
  height: 18px;
  flex-shrink: 0;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.plus-item-caret {
  width: 15px;
  height: 15px;
  margin-left: auto;
  flex-shrink: 0;
  stroke: #9aa7bd;
  fill: none;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.plus-item-value {
  margin-left: auto;
  font-size: 12px;
  color: #8b95a5;
}

/* 「运行中发送方式」二级面板：单选行 */
.plus-interaction-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.plus-interaction-row:hover {
  background: #f2f5f9;
}

.plus-interaction-row.active {
  border-color: #c9d8ee;
  background: #f5f9ff;
}

.plus-interaction-row.disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.plus-interaction-row.disabled:hover {
  background: transparent;
}

.plus-interaction-radio {
  flex-shrink: 0;
  width: 14px;
  height: 14px;
  margin-top: 3px;
  border: 1.5px solid #b6c1cf;
  border-radius: 50%;
  background: #fff;
}

.plus-interaction-row.active .plus-interaction-radio {
  border-color: #3f7fdb;
  box-shadow: inset 0 0 0 3px #fff, inset 0 0 0 8px #3f7fdb;
}

.plus-interaction-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.plus-interaction-name {
  font-size: 13px;
  color: #24324a;
}

.plus-interaction-desc {
  font-size: 12px;
  line-height: 17px;
  color: #7d8899;
}

/* 正在编辑排队消息提示条 */
.queue-editing-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-radius: 8px;
  background: #eef4ff;
  border: 1px solid #cfe0fb;
  font-size: 12px;
  color: #2f6fd0;
}

.queue-editing-bar span {
  flex: 1;
  min-width: 0;
}

.queue-editing-cancel {
  flex-shrink: 0;
  padding: 2px 9px;
  border: 1px solid #c5d8f5;
  border-radius: 6px;
  background: #fff;
  color: #2f6fd0;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

/* 二级子面板：与主菜单同宽（菜单宽度随内容放大），列表区滚动 */
.plus-submenu {
  display: flex;
  flex-direction: column;
  min-width: 264px;
  max-width: 320px;
}

.plus-submenu-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 6px 8px;
  border-bottom: 1px solid #eef1f6;
}

.plus-back {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #7c8db5;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;

  &:hover {
    background: #f2f5f9;
    color: #24324a;
  }

  svg {
    width: 16px;
    height: 16px;
    stroke: currentColor;
    fill: none;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
}

.plus-submenu-title {
  font-size: 13px;
  font-weight: 600;
  color: #24324a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plus-submenu-body {
  max-height: 280px;
  overflow-y: auto;
  padding: 6px 2px;
}

.plus-submenu-tip {
  padding: 14px 8px;
  font-size: 13px;
  color: #7c8db5;
  text-align: center;

  &.error {
    color: #d32f2f;
  }
}

.plus-submenu-footer {
  padding: 8px 10px 2px;
  border-top: 1px solid #eef1f6;
  font-size: 12px;
  color: #8a94a6;
}

.plus-plugin-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 10px;
  border-radius: 10px;

  &:hover {
    background: #f7f9fc;
  }
}

.plus-plugin-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.plus-plugin-name {
  font-size: 13px;
  font-weight: 500;
  color: #24324a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plus-plugin-desc {
  font-size: 12px;
  line-height: 1.5;
  color: #8a94a6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.plus-plugin-error {
  margin: 6px 8px 2px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff5f5;
  color: #d32f2f;
  font-size: 12px;
  line-height: 1.5;
}

/* 开关样式（对齐 PluginManagementPanel 的 switch） */
.plus-switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  cursor: pointer;

  input {
    position: absolute;
    opacity: 0;
    width: 0;
    height: 0;
  }

  .plus-switch-track {
    width: 36px;
    height: 20px;
    border-radius: 999px;
    background: #cdd6e4;
    transition: background 0.2s ease;
    position: relative;

    &::after {
      content: '';
      position: absolute;
      top: 2px;
      left: 2px;
      width: 16px;
      height: 16px;
      border-radius: 50%;
      background: #fff;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.25);
      transition: transform 0.2s ease;
    }
  }

  input:checked + .plus-switch-track {
    background: #1976D2;

    &::after {
      transform: translateX(16px);
    }
  }

  input:focus-visible + .plus-switch-track {
    outline: 2px solid #1976D2;
    outline-offset: 2px;
  }
}

.plus-skill-row {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 2px;
  width: 100%;
  padding: 8px 10px;
  border: none;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease;

  &:hover:not(:disabled) {
    background: #f7f9fc;
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.55;
  }
}

.plus-skill-name {
  font-size: 13px;
  font-weight: 500;
  color: #24324a;
}

.plus-skill-desc {
  font-size: 12px;
  line-height: 1.5;
  color: #8a94a6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.kb-toggle-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 6px;
  color: #7c8db5;
  background: transparent;
  cursor: pointer;
  transition: all 0.2s;
}

.kb-toggle-button:hover {
  background: var(--bg-hover);
  color: var(--color-primary);
}

.kb-toggle-button.kb-active {
  background: var(--color-primary-bg);
  color: var(--color-primary);
}

.kb-icon {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.action-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.2s;

  &:disabled {
    cursor: not-allowed;
  }
}

/* 语音输入/播报：与"+"一致的 ghost 圆角风格，无独立边框 */
.voice-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #7c8db5;
  cursor: pointer;
  transition: background 0.2s, color 0.2s;

  &:hover:not(:disabled) {
    background: #f5f5f5;
    color: #1976D2;
  }

  &:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }

  &.recording {
    color: #d32f2f;
    background: #fff5f5;
  }

  &.processing {
    color: var(--color-primary);
    background: #eef6ff;
  }

  &.active {
    color: #1976D2;
    background: #e3f2fd;
  }
}

.voice-icon {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.send-icon {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2.2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

/* 右下角圆形发送键（ZCode 式）：空输入为浅灰待命态，可发送时深色实心 */
.send-button {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: #24324a;
  color: #fff;

  &:hover:not(:disabled) {
    background: #16223a;
  }

  &:disabled {
    background: #eef0f4;
    color: #b6bfd0;
  }
}

.steer-button {
  width: auto;
  padding: 0 12px;
  border-radius: 18px;
  background: #1976D2;
  color: white;

  &:hover:not(:disabled) {
    background: var(--color-primary-active);
  }

  &:disabled {
    background: #eef0f4;
    color: #b6bfd0;
  }
}

.pause-button {
  width: auto;
  padding: 0 12px;
  border-radius: 18px;
  background: #FF5722;
  color: white;

  &:hover:not(:disabled) {
    background: #E64A19;
  }

  &:disabled {
    background: #eef0f4;
    color: #b6bfd0;
  }
}

@media (max-width: 768px) {
  .input-area {
    padding: 12px;
  }

  .input-field {
    padding: 10px 12px 8px;
  }

  .input-footer {
    align-items: stretch;
    flex-direction: column;
    gap: 8px;
    padding: 6px 8px 8px;
  }

  .footer-left {
    align-self: flex-start;
  }

  .plus-menu {
    bottom: calc(100% + 14px);
  }

  .action-group {
    width: 100%;
    justify-content: flex-end;
    padding: 4px;
  }

  .context-usage-wrap {
    display: none;
  }
}

.attachments-preview {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 2px 0 8px;
}

.attachment-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  min-height: 32px;
  padding: 3px 6px;
  background: var(--bg-container);
  border: 1px solid var(--border-2);
  border-radius: 999px;
  position: relative;
  color: #5f6f89;
}

.attachment-item.context-attachment {
  border-color: #b7d6ff;
  background: #f4f9ff;
  color: #23527c;
}

.board-sync-message {
  padding: 2px 14px 0;
  color: var(--text-2);
  font-size: 12px;
}

.board-sync-message.error {
  color: #c62828;
}

.attachment-item.context-attachment .attachment-file-name {
  color: #23527c;
}

.attachment-preview-image {
  width: 42px;
  height: 30px;
  object-fit: cover;
  border-radius: 999px;
  cursor: pointer;
  transition: opacity 0.16s ease;

  &:hover {
    opacity: 0.8;
  }
}

.attachment-file-icon {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.file-icon-svg {
  width: 15px;
  height: 15px;
  color: currentColor;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex: 0 0 auto;
}

.attachment-file-name {
  min-width: 0;
  max-width: 136px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  line-height: 1;
  color: var(--text-2);
}

.attachment-remove {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: none;
  background: transparent;
  color: #8a96a8;
  cursor: pointer;
  border-radius: 50%;
  transition: all 0.2s;

  &:hover:not(:disabled) {
    background: #eef2f7;
    color: var(--text-1);
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }
}

.remove-icon {
  width: 14px;
  height: 14px;
}

.attachment-uploading {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--color-primary);
  animation: pulse 1.5s infinite;
}

@keyframes pulse {
  0%, 100% {
    opacity: 1;
  }
  50% {
    opacity: 0.5;
  }
}
</style>
