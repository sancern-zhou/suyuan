<template>
  <div class="management-panel kb-panel">
    <div class="panel-header">
      <h3>知识库管理</h3>
      <div class="panel-actions">
        <button class="panel-btn" @click="$emit('show-create-dialog')">+ 新建知识库</button>
      </div>
    </div>

    <div v-if="!kbStore.currentKb" class="kb-content">
      <!-- 共享知识库 -->
      <div v-if="showSharedKnowledge" class="kb-section">
        <div class="kb-section-title">共享知识库</div>
        <div
          v-for="kb in kbStore.sharedKbs"
          :key="kb.id"
          class="kb-item"
          @click="selectKb(kb)"
        >
          <div class="kb-item-header">
            <span class="kb-name">{{ kb.name }}</span>
            <span class="kb-badge shared">共享</span>
          </div>
          <div class="kb-meta">{{ kb.document_count }} 文档 / {{ kb.chunk_count }} 分块</div>
        </div>
        <div v-if="kbStore.sharedKbs.length === 0" class="kb-empty">暂无共享知识库</div>
      </div>

      <!-- 本地公共知识库 -->
      <div class="kb-section">
        <div class="kb-section-title">本地知识库</div>
        <div
          v-for="kb in kbStore.localKbs"
          :key="kb.id"
          class="kb-item"
          @click="selectKb(kb)"
        >
          <div class="kb-item-header">
            <span class="kb-name">{{ kb.name }}</span>
            <span class="kb-badge local">本地</span>
          </div>
          <div class="kb-meta">{{ kb.document_count }} 文档 / {{ kb.chunk_count }} 分块</div>
        </div>
        <div v-if="kbStore.localKbs.length === 0" class="kb-empty">暂无本地公共知识库</div>
      </div>

      <!-- 个人知识库 -->
      <div class="kb-section">
        <div class="kb-section-title">我的知识库</div>
        <div
          v-for="kb in kbStore.privateKbs"
          :key="kb.id"
          class="kb-item"
          @click="selectKb(kb)"
        >
          <div class="kb-item-header">
            <span class="kb-name">{{ kb.name }}</span>
            <span class="kb-badge private">个人</span>
          </div>
          <div class="kb-meta">{{ kb.document_count }} 文档 / {{ kb.chunk_count }} 分块</div>
        </div>
        <div v-if="kbStore.privateKbs.length === 0" class="kb-empty">暂无个人知识库</div>
      </div>
    </div>

    <!-- 知识库详情 -->
    <div v-else class="kb-detail-full">
      <div class="kb-detail-header">
        <div class="kb-detail-title">
          <h4>{{ kbStore.currentKb.name }}</h4>
          <span class="kb-badge" :class="kbStore.currentKb.vector_store_scope === 'shared' ? 'shared' : kbStore.currentKb.kb_type">
            {{ kbStore.currentKb.vector_store_scope === 'shared' ? '共享' : (kbStore.currentKb.kb_type === 'public' ? '本地' : '个人') }}
          </span>
        </div>
        <div class="kb-detail-actions">
          <button class="panel-btn small" @click="$emit('show-edit-dialog')">编辑</button>
          <button class="panel-btn small" @click="handleKbBack">返回</button>
        </div>
      </div>

      <div v-if="kbStore.currentKb.description" class="kb-detail-desc">{{ kbStore.currentKb.description }}</div>

      <div class="kb-detail-info">
        <span>分块策略: {{ getKbStrategyName(kbStore.currentKb.chunking_strategy) }}</span>
        <span>分块大小: {{ kbStore.currentKb.chunk_size }} 字符</span>
        <span>文档数: {{ kbStore.currentKb.document_count }}</span>
        <span>分块数: {{ kbStore.currentKb.chunk_count }}</span>
      </div>

      <div class="kb-tabs">
        <button v-for="tab in tabs" :key="tab.value" :class="{ active: activeTab === tab.value }" @click="activeTab = tab.value">{{ tab.label }}</button>
      </div>

      <!-- 文档上传 -->
      <div v-show="activeTab === 'documents'" class="kb-upload-section">
        <div class="kb-section-title">上传文档</div>

        <!-- 分块策略选择 -->
        <div class="chunking-options">
          <div class="option-row">
            <div class="option-group">
              <label>分块策略</label>
              <select v-model="kbUploadOptions.chunking_strategy">
                <option value="llm">LLM智能分块（默认，质量最高）</option>
                <option value="sentence">句子分块（速度快）</option>
                <option value="semantic">语义分块（基于Embedding）</option>
                <option value="markdown">Markdown分块</option>
                <option value="hybrid">混合分块</option>
              </select>
            </div>
            <div class="option-group" v-if="kbUploadOptions.chunking_strategy === 'llm'">
              <label>LLM模式</label>
              <select v-model="kbUploadOptions.llm_mode">
                <option value="online">线上API（长文档，60K字符阈值）</option>
              </select>
            </div>
            <div class="option-group" v-if="kbUploadOptions.chunking_strategy !== 'llm'">
              <label>分块大小</label>
              <input type="number" v-model.number="kbUploadOptions.chunk_size" min="64" max="2048" />
            </div>
            <div class="option-group" v-if="kbUploadOptions.chunking_strategy !== 'llm' && kbUploadOptions.chunking_strategy !== 'markdown'">
              <label>分块重叠</label>
              <input type="number" v-model.number="kbUploadOptions.chunk_overlap" min="0" max="512" />
            </div>
          </div>
        </div>

        <div
          class="upload-area"
          :class="{ dragging: kbIsDragging, uploading: kbIsUploading }"
          @dragover.prevent="kbIsDragging = true"
          @dragleave="kbIsDragging = false"
          @drop.prevent="handleKbFileDrop"
          @click="triggerKbFileInput"
        >
          <input
            ref="kbFileInput"
            type="file"
            multiple
            accept=".pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.html,.htm,.txt,.md,.csv,.json"
            @change="handleKbFileSelect"
            style="display: none"
          />
          <div v-if="kbIsUploading" class="upload-progress">
            <div class="spinner"></div>
            <p>正在上传 {{ kbUploadProgress.current }}/{{ kbUploadProgress.total }}...</p>
            <p v-if="kbUploadOptions.chunking_strategy === 'llm'" class="upload-note">LLM分块处理中，请耐心等待...</p>
          </div>
          <div v-else>
            <p>点击或拖拽文件到此处上传</p>
            <p class="upload-hint">支持 PDF、Word、Excel、HTML、TXT、Markdown 等格式</p>
          </div>
        </div>
      </div>

      <!-- 文档列表 -->
      <div v-show="activeTab === 'documents'" class="kb-documents-section">
        <div class="kb-section-title">文档列表 ({{ kbStore.documents.length }})</div>
        <div v-if="kbStore.documents.length === 0" class="kb-empty-docs">暂无文档</div>
        <div v-else class="kb-doc-list">
          <div
            v-for="doc in kbStore.documents"
            :key="doc.id || doc.filename"
            class="kb-doc-item"
            :class="{ clickable: doc.status === 'completed' && doc.id && doc.id !== 'undefined' }"
            @click="doc.status === 'completed' && doc.id && doc.id !== 'undefined' && $emit('view-chunks', doc)"
          >
            <div class="kb-doc-info">
              <span class="kb-doc-name">{{ doc.filename }}</span>
              <span class="kb-doc-meta">
                {{ formatFileSize(doc.file_size) }} |
                {{ doc.chunk_count }} 分块 |
                <span :class="'status-' + doc.status">{{ getKbStatusText(doc.status) }}</span>
                <span v-if="doc.status === 'completed'" class="view-hint">点击查看分段</span>
              </span>
            </div>
            <div class="kb-doc-actions" @click.stop>
              <label class="kb-btn-text replace-button">
                替换
                <input type="file" hidden @change="replaceDocument(doc, $event)" />
              </label>
              <button
                v-if="doc.status === 'failed'"
                class="kb-btn-text"
                @click="doc.id && doc.id !== 'undefined' && $emit('retry-doc', doc.id)"
                :disabled="!doc.id || doc.id === 'undefined'"
              >
                重试
              </button>
              <button
                class="kb-btn-text danger"
                @click="doc.id && doc.id !== 'undefined' && $emit('delete-doc', doc.id)"
                :disabled="!doc.id || doc.id === 'undefined'"
              >删除</button>
            </div>
          </div>
        </div>
      </div>
      <div v-if="activeTab === 'retrieval'" class="kb-tab-placeholder">检索默认融合普通分块召回与可信图谱路径。</div>
      <KnowledgeGraphTab
        v-if="activeTab === 'graph'"
        :kb-id="kbStore.currentKb.id"
        @open-document-chunk="$emit('view-chunks', { id: $event.documentId, targetChunkId: $event.chunkId })"
      />
      <div v-if="activeTab === 'schema'" class="kb-tab-placeholder">图谱 schema 与抽取配置由当前知识库独立维护。</div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useKnowledgeBaseStore } from '@/stores/knowledgeBaseStore'
import { projectConfig } from '@/config/projectConfig'
import KnowledgeGraphTab from './knowledge-base/KnowledgeGraphTab.vue'

const showSharedKnowledge = projectConfig.isFeatureEnabled('sharedKnowledgeBase', true)

const kbStore = useKnowledgeBaseStore()
const activeTab = ref('documents')
const tabs = [
  { value: 'documents', label: '文档' },
  { value: 'retrieval', label: '检索' },
  { value: 'graph', label: '图谱' },
  { value: 'schema', label: 'Schema' }
]

// State
const kbUploadOptions = ref({
  chunking_strategy: 'llm',
  llm_mode: 'online',
  chunk_size: 512,
  chunk_overlap: 50
})

const kbIsDragging = ref(false)
const kbIsUploading = ref(false)
const kbUploadProgress = ref({ current: 0, total: 0 })
const kbFileInput = ref(null)

// Methods
const formatFileSize = (bytes) => {
  if (!bytes) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i]
}

const selectKb = (kb) => {
  kbStore.selectKnowledgeBase(kb)
}

const handleKbBack = () => {
  kbStore.currentKb = null
}

const triggerKbFileInput = () => {
  kbFileInput.value?.click()
}

const handleKbFileSelect = async (event) => {
  const files = Array.from(event.target.files)
  if (files.length > 0) {
    await uploadDocuments(files)
  }
}

const handleKbFileDrop = async (event) => {
  kbIsDragging.value = false
  const files = Array.from(event.dataTransfer.files).filter(file => {
    const validTypes = ['.pdf', '.docx', '.doc', '.xlsx', '.xls', '.pptx', '.ppt', '.html', '.htm', '.txt', '.md', '.csv', '.json']
    return validTypes.some(type => file.name.toLowerCase().endsWith(type))
  })

  if (files.length > 0) {
    await uploadDocuments(files)
  }
}

const uploadDocuments = async (files) => {
  if (!kbStore.currentKb) {
    alert('请先选择知识库')
    return
  }

  kbIsUploading.value = true
  kbUploadProgress.value = { current: 0, total: files.length }

  try {
    for (let i = 0; i < files.length; i++) {
      kbUploadProgress.value.current = i + 1
      await kbStore.uploadDocument(kbStore.currentKb.id, files[i], kbUploadOptions.value)
    }
  } finally {
    kbIsUploading.value = false
    kbUploadProgress.value = { current: 0, total: 0 }
    if (kbFileInput.value) {
      kbFileInput.value.value = ''
    }
  }
}

const replaceDocument = async (doc, event) => {
  const file = event.target.files?.[0]
  if (!file || !kbStore.currentKb) return
  await kbStore.replaceDocument(kbStore.currentKb.id, doc.id, file)
  event.target.value = ''
}

const getKbStrategyName = (strategy) => {
  const names = {
    llm: 'LLM智能分块',
    sentence: '句子分块',
    semantic: '语义分块',
    markdown: 'Markdown分块',
    hybrid: '混合分块'
  }
  return names[strategy] || strategy
}

const getKbStatusText = (status) => {
  const statusMap = {
    pending: '等待中',
    processing: '处理中',
    completed: '已完成',
    failed: '失败'
  }
  return statusMap[status] || status
}

// Emit events
defineEmits(['show-create-dialog', 'show-edit-dialog', 'close', 'view-chunks', 'retry-doc', 'delete-doc'])
</script>

<style scoped>
.management-panel {
  height: 100%;
  overflow-y: auto;
  padding: 20px;
  background: white;
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 20px;
  padding-bottom: 15px;
  border-bottom: 1px solid var(--border-2);
}

.panel-header h3 {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--text-1);
}

.panel-actions {
  display: flex;
  gap: 10px;
}

.panel-btn {
  padding: 6px 12px;
  border: 1px solid var(--color-primary);
  background: white;
  color: var(--color-primary);
  border-radius: 4px;
  cursor: pointer;
  font-size: 13px;
  transition: all 0.2s;
}

.panel-btn:hover {
  background: var(--color-primary);
  color: white;
}

.panel-btn.small {
  padding: 4px 8px;
  font-size: 12px;
}

.kb-content {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.kb-section {
  background: var(--bg-muted);
  border-radius: 8px;
  padding: 15px;
}

.kb-section-title {
  font-weight: 600;
  color: var(--text-2);
  margin-bottom: 12px;
  font-size: 14px;
}

.kb-item {
  background: white;
  border: 1px solid var(--border-2);
  border-radius: 6px;
  padding: 12px;
  margin-bottom: 8px;
  cursor: pointer;
  transition: all 0.2s;
}

.kb-item:hover {
  border-color: var(--color-primary);
  box-shadow: var(--shadow-2);
}

.kb-item-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.kb-name {
  font-weight: 500;
  color: #212529;
}

.kb-badge {
  padding: 2px 8px;
  border-radius: 12px;
  font-size: 11px;
  font-weight: 500;
  text-transform: uppercase;
}

.kb-badge.public {
  background: var(--color-primary-bg);
  color: var(--color-primary);
}

.kb-badge.shared {
  background: #e6f4ff;
  color: var(--color-primary);
}

.kb-badge.local {
  background: #f0f9eb;
  color: #389e0d;
}

.kb-badge.private {
  background: #f3e5f5;
  color: #7b1fa2;
}

.kb-meta {
  font-size: 12px;
  color: var(--text-2);
}

.kb-empty {
  text-align: center;
  padding: 40px 20px;
  color: var(--text-2);
  font-style: italic;
}

.kb-detail-full {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.kb-detail-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: 15px;
  border-bottom: 1px solid var(--border-2);
}

.kb-detail-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.kb-detail-title h4 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-1);
}

.kb-detail-actions {
  display: flex;
  gap: 8px;
}

.kb-detail-desc {
  padding: 12px;
  background: var(--bg-muted);
  border-radius: 6px;
  color: var(--text-2);
  font-size: 14px;
  line-height: 1.6;
}

.kb-detail-info {
  display: flex;
  flex-wrap: wrap;
  gap: 15px;
  padding: 12px;
  background: var(--color-primary-bg);
  border-radius: 6px;
  font-size: 13px;
  color: var(--color-primary-active);
}

.kb-upload-section {
  background: var(--bg-muted);
  border-radius: 8px;
  padding: 15px;
}

.chunking-options {
  margin-bottom: 15px;
}

.option-row {
  display: flex;
  flex-wrap: wrap;
  gap: 15px;
}

.option-group {
  flex: 1;
  min-width: 200px;
}

.option-group label {
  display: block;
  margin-bottom: 5px;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-2);
}

.option-group select,
.option-group input {
  width: 100%;
  padding: 6px 10px;
  border: 1px solid #ced4da;
  border-radius: 4px;
  font-size: 13px;
}

.upload-area {
  border: 2px dashed #ced4da;
  border-radius: 8px;
  padding: 30px;
  text-align: center;
  cursor: pointer;
  transition: all 0.2s;
  background: white;
}

.upload-area:hover,
.upload-area.dragging {
  border-color: var(--color-primary);
  background: var(--color-primary-bg);
}

.upload-area.uploading {
  pointer-events: none;
  opacity: 0.7;
}

.upload-progress {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.spinner {
  width: 30px;
  height: 30px;
  border: 3px solid #f3f3f3;
  border-top: 3px solid var(--color-primary);
  border-radius: 50%;
  animation: spin 1s linear infinite;
}

@keyframes spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}

.upload-area p {
  margin: 5px 0;
  color: var(--text-2);
  font-size: 14px;
}

.upload-hint {
  font-size: 12px;
  color: var(--text-2);
}

.upload-note {
  font-size: 12px;
  color: var(--color-warning);
  font-style: italic;
}

.kb-documents-section {
  background: var(--bg-muted);
  border-radius: 8px;
  padding: 15px;
}

.kb-empty-docs {
  text-align: center;
  padding: 20px;
  color: var(--text-2);
  font-style: italic;
}

.kb-doc-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.kb-doc-item {
  background: white;
  border: 1px solid var(--border-2);
  border-radius: 6px;
  padding: 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.kb-doc-item.clickable {
  cursor: pointer;
}

.kb-doc-item.clickable:hover {
  border-color: var(--color-primary);
  box-shadow: var(--shadow-2);
}

.kb-doc-info {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.kb-doc-name {
  font-weight: 500;
  color: #212529;
  font-size: 14px;
}

.kb-doc-meta {
  font-size: 12px;
  color: var(--text-2);
}

.status-completed {
  color: #28a745;
  font-weight: 500;
}

.status-processing {
  color: #ffc107;
  font-weight: 500;
}

.status-failed {
  color: var(--color-danger);
  font-weight: 500;
}

.view-hint {
  color: var(--color-primary);
  font-size: 11px;
}

.kb-doc-actions {
  display: flex;
  gap: 8px;
}

.kb-btn-text {
  background: none;
  border: none;
  color: var(--color-primary);
  cursor: pointer;
  font-size: 12px;
  padding: 4px 8px;
  border-radius: 4px;
  transition: all 0.2s;
}

.kb-btn-text:hover {
  background: var(--color-primary-bg);
}

.kb-btn-text.danger {
  color: var(--color-danger);
}

.kb-btn-text.danger:hover {
  background: #f8d7da;
}

.kb-btn-text:disabled {
  color: var(--border-3);
  cursor: not-allowed;
  opacity: 0.6;
}

.kb-btn-text:disabled:hover {
  background: none;
}
</style>
