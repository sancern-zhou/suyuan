/**
 * 常量定义
 * 集中管理应用中的各种常量
 */

export const CHUNK_TYPE_NAMES = {
  text: '文本',
  code: '代码',
  table: '表格',
  image: '图片',
  metadata: '元数据'
}

// 知识库默认配置
export const KB_DEFAULTS = {
  CHUNK_SIZE: 800,
  CHUNK_OVERLAP: 100,
  MIN_CHUNK_SIZE: 64,
  MAX_CHUNK_SIZE: 2048,
  MAX_CHUNK_OVERLAP: 512,
  MAX_NAME_LENGTH: 100,
  MAX_DESCRIPTION_LENGTH: 500
}

// ========== 面板尺寸相关 ==========
export const PANEL_SIZES = {
  DEFAULT_VIZ_WIDTH: 30, // 默认宽度（%）
  COLLAPSED_VIZ_WIDTH: 45, // 左侧折叠时默认宽度（%）
  MIN_VIZ_WIDTH: 20, // 最小宽度（%）
  MAX_VIZ_WIDTH: 60, // 最大宽度（%）
  DEFAULT_SIDEBAR_WIDTH: 60 // 默认侧边栏宽度（px）
}

// ========== 抓取器相关 ==========
export const FETCHER_STATUS = {
  IDLE: 'idle',
  RUNNING: 'running',
  PAUSED: 'paused',
  DISABLED: 'disabled',
  ERROR: 'error'
}

export const FETCHER_ACTIONS = {
  START: 'start',
  PAUSE: 'pause',
  RESUME: 'resume',
  STOP: 'stop',
  STATUS: 'status'
}
