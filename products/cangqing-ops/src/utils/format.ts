/** 金额、积分、时长、时间与脱敏格式化集中入口（页面不散落格式化逻辑）。 */

export function formatDateTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

export function formatDate(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleDateString('zh-CN')
}

/** 分 → 元（CNY）。 */
export function formatCentsToYuan(cents?: number | null): string {
  if (cents === null || cents === undefined) return '—'
  return `¥${(cents / 100).toFixed(2)}`
}

/** 积分 micro → 展示口径（1 积分 = 1_000_000 micro）。 */
export function formatCredits(micro?: number | null): string {
  if (micro === null || micro === undefined) return '—'
  return (micro / 1_000_000).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

/** 积分展示（带单位，统一运营主口径）。 */
export function formatCreditsUnit(micro?: number | null): string {
  if (micro === null || micro === undefined) return '—'
  return `${formatCredits(micro)} 积分`
}

/** 积分展示附带 micro 辅助值：用于定价/账务等技术核对场景。 */
export function formatCreditsWithMicro(micro?: number | null): string {
  if (micro === null || micro === undefined) return '—'
  return `${formatCredits(micro)} 积分（${formatNumber(micro)} micro）`
}

/** Token 数量展示。 */
export function formatTokens(value?: number | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${formatNumber(value)} Token`
}

/** 人民币展示（带元单位，统一运营主口径）。 */
export function formatYuan(cents?: number | null): string {
  return formatCentsToYuan(cents)
}

export function formatPercent(value?: number | null): string {
  if (value === null || value === undefined) return '—'
  return `${(value * 100).toFixed(1)}%`
}

/** 数字千分位展示（无数据返回「—」，不填假 0）。 */
export function formatNumber(value?: number | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

/** 秒 → 中文可读时长。 */
export function formatDuration(seconds?: number | null): string {
  if (seconds === null || seconds === undefined) return '—'
  if (seconds < 60) return `${Math.round(seconds)} 秒`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分钟`
  const hours = Math.floor(minutes / 60)
  const remainMinutes = minutes % 60
  return remainMinutes ? `${hours} 小时 ${remainMinutes} 分钟` : `${hours} 小时`
}

export function maskPhone(phone?: string | null): string {
  if (!phone) return '—'
  const value = String(phone)
  if (value.length < 7) return '***'
  return `${value.slice(0, 3)}****${value.slice(-4)}`
}

export function maskIdentifier(value?: string | null): string {
  if (!value) return '—'
  const text = String(value)
  if (text.length <= 8) return '***'
  return `${text.slice(0, 4)}****${text.slice(-4)}`
}
