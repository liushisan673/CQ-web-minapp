import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 知题 AI · 运营管理端（独立平台运营身份；独立入口）。
// dev 态把 /api 代理到产品服务 BFF（8101）；不再注入租户/控制台开发身份头。
// 仅显式设置 CQ_OPS_DEV_MODE=1 时允许本地只读壳预览（默认关闭，生产必须真实登录）。
export default defineConfig({
  plugins: [react()],
  define: {
    __CQ_OPS_DEV_MODE__: JSON.stringify(process.env.CQ_OPS_DEV_MODE === '1'),
  },
  resolve: {
    alias: {
      '@cangqing/ui-core': fileURLToPath(
        new URL('../../packages/ui-core/src', import.meta.url),
      ),
      react: fileURLToPath(new URL('./node_modules/react', import.meta.url)),
      'react-dom': fileURLToPath(new URL('./node_modules/react-dom', import.meta.url)),
      antd: fileURLToPath(new URL('./node_modules/antd', import.meta.url)),
      '@ant-design/icons': fileURLToPath(
        new URL('./node_modules/@ant-design/icons', import.meta.url),
      ),
      'react-markdown': fileURLToPath(new URL('./node_modules/react-markdown', import.meta.url)),
      'remark-gfm': fileURLToPath(new URL('./node_modules/remark-gfm', import.meta.url)),
    },
    dedupe: ['react', 'react-dom', 'antd', '@ant-design/icons'],
  },
  server: {
    port: 5177,
    proxy: {
      '/api': {
        target: process.env.CQ_PRODUCT_DEV_URL || 'http://127.0.0.1:8101',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
