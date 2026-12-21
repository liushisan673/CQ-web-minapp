import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发态：控制台 dev server 把 /api 代理到产品服务 BFF（8101）。
// 产品服务已聚合 /api/* 全部入口，SSE（/api/runs/*、团队运行 stream）走同一路径。
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@cangqing/ui-core': fileURLToPath(
        new URL('../../../packages/ui-core/src', import.meta.url),
      ),
      // ui-core 源码在应用 root 之外，裸依赖必须显式指回应用这份安装，
      // 否则 Rollup 会从 packages/ui-core 向上找不到 node_modules。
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
    // ui-core 源码在应用 root 之外，强制共用应用这份 React/AntD，避免双实例。
    dedupe: ['react', 'react-dom', 'antd', '@ant-design/icons'],
  },
  server: {
    port: 5175,
    proxy: {
      '/api': {
        target: process.env.CQ_PRODUCT_DEV_URL || 'http://127.0.0.1:8101',
        changeOrigin: true,
        // 产品服务只接受网关注入的身份（CQ_TRUST_GATEWAY_HEADERS=1）。
        // 本机绕过 gateway 直连 BFF 时，由 dev server 模拟网关身份；
        // 未设置 CQ_DEV_USER 时不注入，保持与生产一致。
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
