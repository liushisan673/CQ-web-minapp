/** 状态/枚举中文映射集中入口（未知值统一兜底展示）。 */

export const BILLING_MODE_MAP: Record<string, string> = {
  off: '计费关闭',
  shadow: '影子计费',
  enforce: '正式计费',
}

export const LISTING_STATUS_MAP: Record<string, string> = {
  draft: '草稿',
  pending_review: '待审核',
  listed: '已上架',
  paused: '已暂停',
  delisted: '已下架',
}

export const SAFETY_STATUS_MAP: Record<string, string> = {
  normal: '正常',
  emergency_suspended: '紧急停用',
}

export const AGENT_STATUS_MAP: Record<string, string> = {
  active: '已上岗',
  offboarded: '已下岗',
  suspended: '已暂停',
}

export const SKILL_SCOPE_MAP: Record<string, string> = {
  official: '官方',
  custom: '自定义',
  user: '用户',
}

export const SKILL_EXECUTION_TYPE_MAP: Record<string, string> = {
  instruction: '指令型（提示词）',
  code: '代码型（沙箱代码）',
}

export const ACCOUNT_STATUS_MAP: Record<string, string> = {
  active: '正常',
  disabled: '已封禁',
  pending_deletion: '注销处理中',
  deleted: '已注销',
  frozen: '已冻结',
  closed: '已关闭',
}

export const ANNOUNCEMENT_STATUS_MAP: Record<string, string> = {
  draft: '草稿',
  scheduled: '排期中',
  published: '展示中',
  offline: '已下线',
  expired: '已过期',
  archived: '已归档',
}

export const BATCH_STATUS_MAP: Record<string, string> = {
  draft: '草稿',
  pending: '待发送',
  processing: '投递中',
  succeeded: '发送成功',
  partial_failed: '部分失败',
  failed: '发送失败',
  cancelled: '已取消',
}

export const JOB_STATUS_MAP: Record<string, string> = {
  pending: '待执行',
  running: '执行中',
  succeeded: '已完成',
  failed: '重试中',
  dead_letter: '死信',
}

export const ANNOUNCEMENT_LEVEL_MAP: Record<string, string> = {
  info: '普通',
  notice: '提示',
  warning: '重要',
}

// ------------------------------------------------------------------ O2 用户运营
export const USER_STATUS_MAP: Record<string, string> = {
  active: '正常',
  disabled: '已封禁',
  pending_deletion: '注销冷静期',
  deleted: '已注销',
}

export const FEEDBACK_STATUS_MAP: Record<string, string> = {
  pending: '待处理',
  in_progress: '处理中',
  resolved: '已解决',
  rejected: '已驳回',
}

export const FEEDBACK_CATEGORY_MAP: Record<string, string> = {
  other: '其他',
  bug: '功能异常',
  suggestion: '建议',
  complaint: '投诉',
  content: '内容问题',
  account: '账号问题',
}

export const FEEDBACK_CLIENT_MAP: Record<string, string> = {
  web: '网页版',
  miniapp: '小程序',
  wechat_channel: '微信渠道',
}

export const CLEANUP_JOB_STATUS_MAP: Record<string, string> = {
  pending: '待执行',
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
}

// ------------------------------------------------------------------ O3 计费运营
export const BILLING_PACKAGE_STATUS_MAP: Record<string, string> = {
  draft: '草稿',
  on_sale: '在售',
  off_sale: '已下架',
}

export const BILLING_ORDER_STATUS_MAP: Record<string, string> = {
  created: '已创建（待支付）',
  pending_payment: '待支付',
  paid: '已支付（待履约到账）',
  fulfilled: '已履约（积分已到账）',
  closed: '已关闭',
  partially_refunded: '部分退款',
  refunded: '已退款',
}

export const BILLING_PAYMENT_STATUS_MAP: Record<string, string> = {
  created: '已创建',
  pending: '待支付',
  success: '支付成功',
  failed: '支付失败',
  closed: '已关闭',
}

export const BILLING_REFUND_STATUS_MAP: Record<string, string> = {
  pending_review: '待审核',
  approved: '已通过',
  rejected: '已驳回',
  processing: '处理中',
  completed: '已完成',
  failed: '失败',
}

export const BILLING_AXIS_STATUS_MAP: Record<string, string> = {
  pending: '待处理',
  succeeded: '成功',
  skipped: '已跳过（无剩余可回收）',
  failed: '失败',
}

export const RECONCILIATION_STATUS_MAP: Record<string, string> = {
  open: '进行中',
  closed: '已关闭',
}

export const RECON_DIFF_TYPE_MAP: Record<string, string> = {
  amount_mismatch: '金额不一致',
  missing_transaction: '缺少支付交易',
  missing_order: '缺少对应订单',
  status_mismatch: '状态不一致',
}

export const RECON_DIFF_STATUS_MAP: Record<string, string> = {
  open: '待处置',
  resolved: '已处置',
}

export const BILLING_TX_TYPE_MAP: Record<string, string> = {
  GRANT: '发放',
  DEDUCT: '扣除',
  RESERVE: '预扣（冻结）',
  RELEASE: '释放预扣',
  SETTLE: '结算消费',
  REFUND_RECLAIM: '退款积分回收',
}

export const BILLING_LOT_SOURCE_MAP: Record<string, string> = {
  PACKAGE: '套餐购买',
  CHECKIN: '每日签到',
  REGISTER: '注册赠送',
  ADJUST_GRANT: '运营发放',
  ADJUST_COMPENSATION: '运营补偿',
  TEST: '测试',
}

export const BILLING_WALLET_STATUS_MAP: Record<string, string> = {
  active: '正常',
  frozen: '已冻结',
  closed: '已关闭',
  disabled: '已停用',
}

export const BILLING_ACCOUNT_STATUS_MAP: Record<string, string> = {
  active: '正常',
  frozen: '已冻结',
  closed: '已关闭',
  disabled: '已停用',
}

export const BILLING_RESERVATION_STATUS_MAP: Record<string, string> = {
  reserved: '预扣中',
  released: '已释放',
  settled: '已结算',
  expired: '已过期',
  reserved_partial: '部分结算',
}

export function statusLabel(
  map: Record<string, string>,
  value?: string | null,
  emptyLabel = '—',
): string {
  if (!value) return emptyLabel
  return map[value] ?? `未知状态（${value}）`
}
