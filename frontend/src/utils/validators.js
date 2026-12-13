/**
 * 验证工具函数
 * 提供各种数据验证功能
 */

/**
 * 验证知识库名称
 * @param {string} name - 知识库名称
 * @returns {object} 验证结果 {valid: boolean, message: string}
 */
export function validateKbName(name) {
  if (!name || name.trim() === '') {
    return { valid: false, message: '知识库名称不能为空' }
  }
  if (name.length > 100) {
    return { valid: false, message: '知识库名称不能超过100个字符' }
  }
  if (!/^[\u4e00-\u9fa5a-zA-Z0-9_\-\s]+$/.test(name)) {
    return { valid: false, message: '知识库名称只能包含中文、字母、数字、下划线和连字符' }
  }
  return { valid: true, message: '' }
}

/**
 * 验证知识库描述
 * @param {string} description - 知识库描述
 * @returns {object} 验证结果
 */
export function validateKbDescription(description) {
  if (description && description.length > 500) {
    return { valid: false, message: '知识库描述不能超过500个字符' }
  }
  return { valid: true, message: '' }
}

/**
 * 验证分块大小
 * @param {number} size - 分块大小
 * @returns {object} 验证结果
 */
export function validateChunkSize(size) {
  if (!size || size < 64 || size > 2048) {
    return { valid: false, message: '分块大小必须在64-2048之间' }
  }
  return { valid: true, message: '' }
}

/**
 * 验证分块重叠
 * @param {number} overlap - 分块重叠
 * @param {number} chunkSize - 分块大小
 * @returns {object} 验证结果
 */
export function validateChunkOverlap(overlap, chunkSize) {
  if (overlap < 0 || overlap > 512) {
    return { valid: false, message: '分块重叠必须在0-512之间' }
  }
  if (overlap >= chunkSize) {
    return { valid: false, message: '分块重叠必须小于分块大小' }
  }
  return { valid: true, message: '' }
}
