import { authFetch } from '../auth/http.js'
/**
 * 文件上传API服务
 * 用于对话中的文件和图片上传
 */

// 使用相对路径，通过vite proxy转发到后端
// 开发环境: /api -> http://localhost:8000 (vite proxy)
// 生产环境: 需要配置反向代理将 /api 转发到后端

/**
 * 上传文件用于对话
 * @param {File} file - 要上传的文件
 * @param {string} sessionId - 当前会话ID
 * @param {string} mode - 当前 Agent 模式
 * @returns {Promise<Object>} 上传结果
 */
export async function uploadChatFile(file, sessionId, mode = 'assistant') {
  if (!sessionId) throw new Error('上传前必须创建会话')
  const formData = new FormData();
  formData.append('file', file);
  formData.append('session_id', sessionId);
  formData.append('mode', mode);

  try {
    console.log('[uploadChatFile] 上传文件:', file.name, '大小:', file.size, '类型:', file.type);
    console.log('[uploadChatFile] sessionId:', sessionId);

    const response = await authFetch('/api/upload/chat', {
      method: 'POST',
      body: formData,
      // 不设置Content-Type，让浏览器自动处理multipart/form-data边界
    });

    console.log('[uploadChatFile] 响应状态:', response.status, response.statusText);

    if (!response.ok) {
      // 尝试解析JSON错误响应
      let errorMessage = '文件上传失败';
      try {
        const contentType = response.headers.get('content-type');
        console.log('[uploadChatFile] 错误响应 Content-Type:', contentType);

        const responseText = await response.text();
        console.log('[uploadChatFile] 错误响应内容:', responseText);

        if (contentType && contentType.includes('application/json')) {
          try {
            const errorData = JSON.parse(responseText);
            errorMessage = errorData.detail || errorData.message || responseText;
          } catch (e) {
            errorMessage = responseText;
          }
        } else {
          errorMessage = responseText || `HTTP ${response.status}: ${response.statusText}`;
        }
      } catch (parseError) {
        // 读取响应失败
        errorMessage = `HTTP ${response.status}: ${response.statusText}`;
        console.error('[uploadChatFile] 解析错误响应失败:', parseError);
      }
      throw new Error(errorMessage);
    }

    return await response.json();
  } catch (error) {
    console.error('Upload error:', error);
    throw error;
  }
}

/**
 * 获取文件URL
 * @param {string} fileId - 文件ID
 * @returns {string} 文件访问URL
 */
export function getFileUrl(fileId) {
  return `/api/upload/${fileId}`;
}

/**
 * 验证文件类型
 * @param {File} file - 要验证的文件
 * @returns {Object} 验证结果 {valid: boolean, message: string, category: string}
 */
export function validateFile(file) {
  if (!file || !Number.isFinite(file.size) || file.size <= 0) {
    return {
      valid: false,
      message: '文件内容为空，请重新截图、复制或选择文件后再上传'
    };
  }

  const maxSize = {
    image: 5 * 1024 * 1024, // 5MB
    document: 50 * 1024 * 1024, // 50MB
  };

  const imageTypes = ['image/png', 'image/jpeg', 'image/jpg', 'image/gif', 'image/bmp', 'image/webp', 'image/svg+xml'];
  const documentTypes = [
    'application/pdf',
    'text/plain',
    'text/markdown',
    'text/html',
    'application/json',
    'text/csv',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',  // .docx
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',  // .xlsx
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',  // .pptx
    'application/msword',  // .doc
    'application/vnd.ms-excel',  // .xls
    'application/vnd.ms-powerpoint',  // .ppt
  ];

  // 文件扩展名映射（备用检查，因为MIME类型在不同系统上可能不一致）
  const extensionMap = {
    // 图片
    '.png': 'image',
    '.jpg': 'image',
    '.jpeg': 'image',
    '.gif': 'image',
    '.bmp': 'image',
    '.webp': 'image',
    '.svg': 'image',
    // 文档
    '.pdf': 'document',
    '.txt': 'document',
    '.md': 'document',
    '.markdown': 'document',
    '.html': 'document',
    '.htm': 'document',
    '.json': 'document',
    '.csv': 'document',
    // Office（新旧格式都支持）
    '.docx': 'document',
    '.xlsx': 'document',
    '.pptx': 'document',
    '.doc': 'document',
    '.xls': 'document',
    '.ppt': 'document',
  };

  // 首先通过 MIME 类型检查
  const isImage = imageTypes.includes(file.type);
  const isDocument = documentTypes.includes(file.type);

  let category = null;

  if (isImage) {
    category = 'image';
  } else if (isDocument) {
    category = 'document';
  } else {
    // MIME 类型检查失败，尝试通过文件扩展名检查
    const fileName = file.name.toLowerCase();
    const ext = Object.keys(extensionMap).find(e => fileName.endsWith(e));

    if (!ext) {
      return {
        valid: false,
        message: `不支持的文件类型: ${file.type || '未知'}`
      };
    }
    category = extensionMap[ext];
  }

  const limit = maxSize[category];

  if (file.size > limit) {
    const limitMB = limit / 1024 / 1024;
    return {
      valid: false,
      message: `文件过大。${category === 'image' ? '图片' : '文档'}最大允许 ${limitMB}MB`
    };
  }

  return {
    valid: true,
    category
  };
}

/**
 * 创建图片预览URL
 * @param {File} file - 图片文件
 * @returns {Promise<string>} Data URL
 */
export function createImagePreview(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = (e) => resolve(e.target.result);
    reader.onerror = (e) => reject(e);
    reader.readAsDataURL(file);
  });
}

/**
 * 从图片 Data URL 还原独立 File。
 *
 * 剪贴板粘贴得到的 File 在部分浏览器里是延迟绑定的（剪贴板释放后可能变空），
 * 预览阶段已同步读出的 data URL 是稳定快照，用它构造上传用的 File 可以避免上传时变成 0 字节。
 * 空图片数据返回 null。
 *
 * @param {string} dataUrl - FileReader 生成的图片 Data URL
 * @param {string} filename - 上传文件名
 * @param {string} fallbackType - Data URL 未带 MIME 时的兜底类型
 * @returns {File|null}
 */
export function imageFileFromDataUrl(dataUrl, filename = 'image.png', fallbackType = 'image/png') {
  if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:')) return null;
  const commaIndex = dataUrl.indexOf(',');
  if (commaIndex < 0) return null;
  const header = dataUrl.slice(5, commaIndex);
  const payload = dataUrl.slice(commaIndex + 1);
  if (!payload) return null;

  const [mimePart, ...flags] = header.split(';');
  const mimeType = (mimePart || fallbackType || 'image/png').trim() || 'image/png';
  if (!mimeType.toLowerCase().startsWith('image/')) return null;

  let bytes;
  try {
    if (flags.includes('base64')) {
      const binary = atob(payload);
      bytes = new Uint8Array(binary.length);
      for (let index = 0; index < binary.length; index += 1) {
        bytes[index] = binary.charCodeAt(index);
      }
    } else {
      bytes = new TextEncoder().encode(decodeURIComponent(payload));
    }
  } catch {
    return null;
  }
  if (!bytes.length) return null;

  return new File([bytes], filename || 'image.png', { type: mimeType });
}
