import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 苍擎智能体平台 · 平台运营后台（跨租户运营；独立入口与独立运营身份）。
// dev 态把 /api 代理到产品服务 BFF（8101）；生产应使用独立域名/入口，不与租户控制台共用会话。
export default defineConfig({
  plugins: [react()],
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
      'react-markdown': fileURLToPath(
        new URL('./node_modules/react-markdown', import.meta.url),
      ),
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
