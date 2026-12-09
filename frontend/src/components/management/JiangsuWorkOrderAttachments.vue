<template>
  <div class="attachment-grid">
    <figure v-for="att in attachments" :key="att.index" :class="{ failed: att.status !== 'success' }">
      <button
        v-if="att.isImage && att.url"
        type="button"
        class="attachment-thumb"
        :title="att.name"
        @click="emit('preview', att.url)"
      >
        <img :src="att.url" :alt="att.name" loading="lazy" />
      </button>
      <a v-else-if="att.status === 'success' && att.url" class="attachment-file" :href="att.url" :download="att.name">{{ att.name }}</a>
      <span v-else class="attachment-file is-muted">{{ att.name }}（{{ stateLabel(att) }}）</span>
      <figcaption>
        {{ att.name }}
        <em v-if="att.size">{{ Math.round(att.size / 1024) }} KB</em>
      </figcaption>
    </figure>
  </div>
</template>

<script setup>
// 工单附件缩略图：图片点开看大图（大图由调用方展示），其余给下载链接。
// 时间线视图的节点面板与「其他证据」页共用，入参是主工作面整理好的附件列表。
defineProps({ attachments: { type: Array, default: () => [] } })
const emit = defineEmits(['preview'])

// 状态用中文说明，不露枚举原值；已下载但文件还在取的写"加载中"
const STATUS_LABELS = { pending: '待下载', failed: '下载失败', load_failed: '加载失败' }
const stateLabel = att => (att.status === 'success' ? '加载中' : (STATUS_LABELS[att.status] || '未就绪'))
</script>

<style scoped>
.attachment-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(132px, 1fr));
  gap: var(--space-3, 12px);
}

.attachment-grid figure {
  display: grid;
  min-width: 0;
  margin: 0;
  gap: 4px;
  color: var(--text-3);
  font-size: 11px;
}

.attachment-grid figure.failed {
  opacity: 0.6;
}

.attachment-thumb {
  display: block;
  width: 100%;
  height: 96px;
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--border-1, #e2e8f1);
  border-radius: 4px;
  background: #f6f8fb;
  cursor: zoom-in;
}

.attachment-thumb img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.attachment-file {
  overflow-wrap: anywhere;
  color: #2563c4;
  font-size: 12px;
  text-decoration: none;
}

.attachment-file.is-muted {
  color: var(--text-3);
}

.attachment-grid figcaption {
  display: flex;
  justify-content: space-between;
  min-width: 0;
  gap: 6px;
  overflow-wrap: anywhere;
}

.attachment-grid figcaption em {
  flex: none;
  font-style: normal;
}
</style>
