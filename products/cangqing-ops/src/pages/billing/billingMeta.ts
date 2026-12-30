/** 计费运营页共享的枚举中文映射（避免通道/订单/退款/对账各自维护文案）。 */

export const CHANNEL_LABEL: Record<string, string> = {
  wechat_web: '微信支付（Web）',
  alipay_web: '支付宝（Web）',
  wechat_miniapp: '微信支付（小程序）',
  mock: '测试替身（仅非生产验证）',
}

export const CHANNEL_OPTIONS = Object.entries(CHANNEL_LABEL).map(([value, label]) => ({
  value,
  label,
}))

export function channelLabel(value?: string | null): string {
  if (!value) return '—'
  return CHANNEL_LABEL[value] ?? value
}

export const CLIENT_LABEL: Record<string, string> = {
  web: 'Web 网页端',
  miniapp: '微信小程序',
}

export function clientLabel(value?: string | null): string {
  if (!value) return '—'
  return CLIENT_LABEL[value] ?? value
}
