<template>
  <div class="conversation-message-list">
    <div
      v-for="(view, index) in views"
      :key="index"
      class="message-row"
      :class="view.role"
    >
      <span class="message-avatar" :class="view.role">{{ view.role === 'user' ? '问' : '答' }}</span>
      <div class="message-main">
        <div class="message-content">
          <template v-if="view.role === 'user'">{{ view.text }}</template>
          <template v-else>
            <MarkdownRenderer :content="view.text" :chart-resources="chartResources" />
            <div
              v-for="attachment in view.images"
              :key="attachment.url"
              class="board-chart"
              @click="openImageLightbox(view, attachment)"
            >
              <img
                v-if="images[attachment.url]"
                :src="images[attachment.url]"
                :alt="imageLabel(attachment)"
              />
              <span v-else-if="failedImages[attachment.url]" class="message-hint">图片加载失败</span>
              <span v-else class="message-hint">图片加载中…</span>
            </div>
            <div v-if="view.files.length" class="message-files">
              <a
                v-for="attachment in view.files"
                :key="attachment.resource_id || attachment.url"
                href="#"
                @click.prevent="download(attachment)"
              >📎 {{ attachment.filename || '附件' }}</a>
            </div>
          </template>
        </div>
      </div>
    </div>

    <p v-if="error" class="message-hint" role="alert">{{ error }}</p>

    <ImageLightbox
      v-model:visible="lightboxVisible"
      :images="lightboxImages"
      v-model:start-index="lightboxStartIndex"
    />
  </div>
</template>

<script setup>
// 只读对话消息列表：用户提问 + 助手回答（Markdown、内联图表、鉴权图片、附件）。
// 共享对话面板与工作台的"对话记录"页签共用这一份渲染，避免两套实现漂移。
// 消息本身由调用方取好并转成 views；这里只负责呈现与图片/附件的鉴权取回。
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import ImageLightbox from '@/components/ImageLightbox.vue'
import { authFetch } from '@/auth/http.js'

const props = defineProps({
  // [{ role: 'user' | 'assistant', text, images: [{url, filename, ...}], files: [...] }]
  views: { type: Array, default: () => [] },
  // 内联图表资源索引（indexInlineChartResources 的返回值），供 MarkdownRenderer 解析 [[chart:...]]
  chartResources: { type: Map, default: () => new Map() }
})

// 图片/附件接口需要认证头，<img>/<a> 无法携带，改为 authFetch 取回字节。
const images = reactive({})
const failedImages = reactive({})
let token = 0

const imageUrls = computed(() => [...new Set(props.views.flatMap(view => (view.images || []).map(item => item.url)))])

async function loadImages(urls) {
  const current = token
  for (const url of urls) {
    if (images[url] || failedImages[url]) continue
    try {
      const response = await authFetch(url)
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const blob = await response.blob()
      if (current !== token) return
      images[url] = URL.createObjectURL(blob)
    } catch {
      if (current !== token) return
      failedImages[url] = true
    }
  }
}

function releaseImages() {
  token += 1
  for (const url of Object.keys(images)) {
    URL.revokeObjectURL(images[url])
    delete images[url]
  }
  for (const url of Object.keys(failedImages)) delete failedImages[url]
}

watch(imageUrls, urls => {
  releaseImages()
  if (urls.length) loadImages(urls)
}, { immediate: true })

onBeforeUnmount(releaseImages)

const lightboxVisible = ref(false)
const lightboxImages = ref([])
const lightboxStartIndex = ref(0)
const error = ref('')

function imageLabel(attachment) {
  return attachment.filename || '图片'
}

function openImageLightbox(view, attachment) {
  const src = images[attachment.url]
  if (!src) return
  const list = (view.images || [])
    .filter(image => images[image.url])
    .map(image => ({ src: images[image.url], alt: imageLabel(image) }))
  if (!list.length) return
  lightboxImages.value = list
  lightboxStartIndex.value = Math.max(0, list.findIndex(item => item.src === src))
  lightboxVisible.value = true
}

async function download(attachment) {
  if (!attachment?.url) return
  error.value = ''
  try {
    const response = await authFetch(attachment.url)
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const blob = await response.blob()
    const href = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = href
    link.download = attachment.filename || '附件'
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(href)
  } catch (cause) {
    error.value = cause?.message || '附件下载失败'
  }
}
</script>

<style scoped>
.conversation-message-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.message-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.message-avatar {
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: 600;
  color: white;
  margin-top: 2px;
}

.message-avatar.user {
  background: #4c8bf5;
}

.message-avatar.assistant {
  background: linear-gradient(135deg, #00b8a9, #2dc3a5);
}

.message-main {
  min-width: 0;
  border-radius: 14px;
  padding: 12px 14px;
}

.message-row.user {
  justify-content: flex-end;
}

.message-row.user .message-main {
  max-width: 78%;
  background: #e8f1fc;
  border: 1px solid #d3e5fa;
  border-radius: 14px 14px 4px 14px;
}

.message-row.user .message-avatar {
  order: 2;
}

.message-row.assistant .message-main {
  flex: 1;
  background: white;
  border: 1px solid var(--border-2, #e9edf4);
  box-shadow: 0 1px 4px rgba(31, 45, 61, 0.06);
  border-radius: 4px 14px 14px 14px;
}

.message-content {
  font-size: 14px;
  line-height: 1.75;
  color: var(--text-1, #2f3a4c);
  word-break: break-word;
}

/* 内联图表：与历史对话 MarkdownRenderer 的 img 样式保持一致 */
.board-chart {
  margin: 12px auto;
  max-width: min(100%, 760px);
}

.board-chart img {
  max-width: 100%;
  max-height: 58vh;
  width: auto;
  height: auto;
  display: block;
  margin: 0 auto;
  object-fit: contain;
  border-radius: 6px;
  cursor: zoom-in;
  transition: transform 0.2s;
}

.board-chart img:hover {
  transform: scale(1.02);
}

.message-files {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 8px;
  font-size: 13px;
}

.message-hint {
  margin: 8px 0 0;
  color: var(--text-3, #8a94a6);
  font-size: 12px;
}
</style>
