/** 运营端跨页面跳转链接构造：统一拼接 hash 路由查询参数，避免页面自行拼接与参数丢失。 */

export type LinkQueryValue = string | number | boolean | null | undefined

export type LinkQuery = Record<string, LinkQueryValue>

export function buildQueryString(params?: LinkQuery): string {
  if (!params) return ''
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === '' || value === false) continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** 生成可直接传入 navigate() 的站内路径（如 opsLink('/billing/refunds', { order_id: 'x' })）。 */
export function opsLink(path: string, params?: LinkQuery): string {
  const normalized = path.startsWith('/') ? path : `/${path}`
  return `${normalized}${buildQueryString(params)}`
}

/** 记住列表页筛选/分页 query，供详情页返回列表时恢复上下文（仅当前会话）。 */
export function rememberListQuery(scope: string, query: URLSearchParams | string): void {
  try {
    const text = typeof query === 'string' ? query : query.toString()
    if (text) sessionStorage.setItem(`cq-ops:list:${scope}`, text)
    else sessionStorage.removeItem(`cq-ops:list:${scope}`)
  } catch {
    // sessionStorage 不可用时忽略，不影响页面功能
  }
}

/** 读取列表页记忆的 query 字符串（不含问号）。 */
export function recallListQuery(scope: string): string {
  try {
    return sessionStorage.getItem(`cq-ops:list:${scope}`) || ''
  } catch {
    return ''
  }
}

/** 返回列表页并恢复该列表上次筛选/分页 query。 */
export function listBackLink(path: string, scope: string): string {
  const q = recallListQuery(scope)
  return q ? `${path}?${q}` : path
}
