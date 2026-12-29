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

export function statusLabel(
  map: Record<string, string>,
  value?: string | null,
  emptyLabel = '—',
): string {
  if (!value) return emptyLabel
  return map[value] ?? `未知状态（${value}）`
}
