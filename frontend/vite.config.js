import { defineConfig, loadEnv } from 'vite'
import { existsSync } from 'node:fs'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'
import { loadProjectBuildConfig } from './scripts/projectManifest.mjs'

// 基础入口所有项目一致；项目专属入口按 PROJECT 条件加入（其他项目构建产物零变化）。
// guangdong/widget.html：运维平台浮球 widget（frontend/guangdong/，广东项目专属）。
function buildInputs(env) {
  const inputs = { main: resolve(__dirname, 'index.html'), chart: resolve(__dirname, 'chart.html') }
  if (env.PROJECT === 'guangdong') inputs.widget = resolve(__dirname, 'guangdong', 'widget.html')
  return inputs
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const projectConfig = loadProjectBuildConfig({
    projectId: env.PROJECT || 'default',
    repoRoot: resolve(__dirname, '..')
  })
  const management = resolve(__dirname, 'src/projects', projectConfig.project, 'management.js')
  return {
    base: env.VITE_APP_BASE_PATH || '/',
    build: {
      // Project deployments must never overwrite another project's static assets.
      outDir: env.VITE_BUILD_OUT_DIR || 'dist',
      manifest: true,
      rollupOptions: { input: buildInputs(env) }
    },
    define: {
      __SUYUAN_PROJECT_CONFIG__: JSON.stringify(projectConfig)
    },
    plugins: [
      vue(),
      {
        name: 'set-project-title',
        transformIndexHtml(html) {
          const brandName = projectConfig.frontend.brandName
          return html.replace(/<title>[\s\S]*?<\/title>/, `<title>${brandName}</title>`)
        }
      }
    ],
    resolve: {
      alias: {
        '#project-management': existsSync(management) ? management : resolve(__dirname, 'src/config/noProjectPanels.js'),
        '@': resolve(__dirname, 'src')
      }
    },
    server: {
      port: 5174,
      host: '0.0.0.0',
      proxy: {
        '/api/auth': {
          target: env.VITE_AUTH_PROXY_TARGET || 'http://10.10.204.80:8025',
          changeOrigin: true,
          secure: false
        },
        '/api/suyuan/ws': {
          target: 'http://localhost:8000',
          changeOrigin: true,
          ws: true,
          rewrite: path => path.replace(/^\/api\/suyuan/, '')
        },
        '/api/suyuan': {
          target: 'http://localhost:8000',
          changeOrigin: true,
          secure: false,
          rewrite: path => path.replace(/^\/api\/suyuan/, '/api')
        },
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: true,
          secure: false
        }
      }
    }
  }
})
