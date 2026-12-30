import type { OpsAuthUser } from '../api/types'

/**
 * 本地开发只读壳开关：由 vite.config.ts 按环境变量 CQ_OPS_DEV_MODE=1 注入。
 * 默认关闭；开启后免密进入只读壳，页面显著标识「本地开发身份」，且不展示任何业务数据。
 */
export const IS_DEV_SHELL: boolean =
  typeof __CQ_OPS_DEV_MODE__ !== 'undefined' && __CQ_OPS_DEV_MODE__ === true

/** 开发只读壳仅在本地界面预览时授予权限码（不含预留的 ops.private_access.*）。 */
export const DEV_PERMISSIONS: string[] = [
  'ops.agent.read',
  'ops.agent.manage',
  'ops.agent.emergency_manage',
  'ops.routing.read',
  'ops.routing.manage',
  'ops.mcp.read',
  'ops.mcp.manage',
  'ops.mcp.emergency_manage',
  'ops.model.read',
  'ops.model.manage',
  'ops.endconfig.read',
  'ops.endconfig.manage',
  'ops.endconfig.publish',
  'ops.announcement.read',
  'ops.announcement.manage',
  'ops.notification.read',
  'ops.notification.manage',
  'ops.channel.read',
  'ops.channel.manage',
  'ops.analytics.read',
  'ops.analytics.export',
  'ops.user.read',
  'ops.user.manage',
  'ops.user.pii.read',
  'ops.user.erase',
  'ops.privacy.read',
  'ops.privacy.manage',
  'ops.feedback.read',
  'ops.feedback.manage',
  'ops.compliance.read',
  'ops.compliance.manage',
  'ops.audit.read',
  'ops.account.manage',
  'ops.role.manage',
  'billing.read',
  'billing.pricing.manage',
  'billing.product.manage',
  'billing.payment.manage',
  'billing.account.adjust',
  'billing.refund.review',
  'billing.refund.execute',
  'billing.refund.deadletter',
  'billing.refund.manage',
  'billing.reconciliation.manage',
  'billing.report.read',
  'billing.audit.read',
]

export const DEV_USER: OpsAuthUser = {
  account_id: 'dev-shell',
  username: 'dev-shell',
  display_name: '本地开发身份',
  role_label: '只读壳预览（未连接运营后端）',
  permissions: DEV_PERMISSIONS,
  must_change_password: false,
  status: 'active',
}
