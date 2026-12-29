import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 苍擎智能体平台 · 消费端 Web 工程（豆包式网页版）。
// dev 态把 /api 代理到产品服务 BFF（8101）；生产由 gateway 统一托管与反代。
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@cangqing/ui-core': fileURLToPath(
        new URL('../../packages/ui-core/src', import.meta.url),
      ),
      // ui-core 源码在本工程 root 之外，裸依赖必须显式指回本工程安装，
      // 避免 Rollup 从 packages/ui-core 向上找不到 node_modules。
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
    port: 5176,
    proxy: {
      '/api': {
        // 两种 dev 形态：
        // 1) 真实注册/登录（默认）：走控制台网关 8000，Cookie 会话由网关
        //    验证后注入身份转发给产品服务（/api/{path} 通用代理）。
        // 2) 免登录注入（设置 CQ_DEV_USER）：直连产品服务 8101，由 dev server
        //    模拟网关身份头（后端需 CQ_TRUST_GATEWAY_HEADERS=1）。
        target:
          process.env.CQ_PRODUCT_DEV_URL
          || (process.env.CQ_DEV_USER
            ? 'http://127.0.0.1:8101'
            : 'http://127.0.0.1:8000'),
        changeOrigin: true,
        configure: (proxy) => {
          const actor = process.env.CQ_DEV_USER
          if (!actor) return
          const role = process.env.CQ_DEV_ROLE || 'member'
          const tenant = process.env.CQ_DEV_TENANT || 'default'
          proxy.on('proxyReq', (proxyReq) => {
            proxyReq.setHeader('x-cq-user', actor)
            proxyReq.setHeader('x-cq-role', role)
            proxyReq.setHeader('x-cq-tenant-id', tenant)
          })
        },
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
