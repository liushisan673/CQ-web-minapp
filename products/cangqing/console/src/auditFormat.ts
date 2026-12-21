/** 留痕事件的业务化文案（控制台对最终用户展示用，避免直接暴露原始字段）。 */
import type { AuditEvent } from './types'

export interface EventMeta {
  label: string
  color: string
  description: string
}

export const EVENT_META: Record<string, EventMeta> = {
  message_in: { label: '收到消息', color: 'blue', description: '用户或渠道发来的消息' },
  message_out: { label: '员工回复', color: 'green', description: '数字员工回复给用户的消息' },
  model_call: { label: '模型调用', color: 'purple', description: '调用大模型生成回复' },
  tool_call: { label: '工具调用', color: 'cyan', description: '员工调用工具或连接器查询数据' },
  permission_denied: { label: '权限拦截', color: 'red', description: '无权限的数据访问被拦截并留痕' },
  admin_action: { label: '管理操作', color: 'magenta', description: '管理员在控制台执行的管理动作' },
  handoff: { label: '员工交接', color: 'gold', description: '任务交接给其他数字员工（矩阵档）' },
  approval: { label: '审批', color: 'orange', description: '审批事件（中台治理）' },
}

export function eventMeta(type: string): EventMeta {
  return EVENT_META[type] ?? { label: type, color: 'default', description: '扩展事件类型' }
}

const CHANNEL_LABELS: Record<string, string> = {
  web: '控制台',
  console: '控制台',
  feishu: '飞书',
  wecom: '企业微信',
  scheduler: '定时任务',
}

export function channelLabel(channel?: string | null): string {
  if (!channel) return '—'
  return CHANNEL_LABELS[channel] ?? channel
}

/** 清洗后端摘要截断标记与轻量 markdown 标记，避免业务页面出现工程字样。 */
export function cleanPreview(value: unknown): string {
  return String(value ?? '')
    .replace(/…?\[truncated\]/g, '…')
    .replace(/\*\*(.*?)\*\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .trim()
}

const TOOL_LABELS: Record<string, string> = {
  'kb.search': '知识库检索',
  'crm.customer_search': '客户信息查询',
  'contract.confirm': '合同风险人工确认',
  contract_risk_scan: '合同风险扫描',
}

export function toolLabel(name?: string | null): string {
  if (!name) return '工具'
  return TOOL_LABELS[name] ?? name
}

export function employeeDisplay(
  employeeId: string | undefined | null,
  employeeNames: Record<string, string>,
): string {
  if (!employeeId) return '—'
  if (employeeId === 'system') return '系统'
  return employeeNames[employeeId] ?? employeeId
}

export function actorLabel(actor: string, employeeNames: Record<string, string>): string {
  if (!actor) return '—'
  if (actor === 'system') return '系统'
  if (actor.startsWith('human:')) return `用户 ${actor.slice('human:'.length)}`
  if (actor.startsWith('employee:')) {
    return '员工'
  }
  return actor
}

export function actorTooltip(actor: string, employeeNames: Record<string, string>): string {
  if (!actor) return ''
  if (actor === 'system') return '系统事件'
  if (actor.startsWith('human:')) return `用户：${actor.slice('human:'.length)}`
  if (actor.startsWith('employee:')) {
    const id = actor.slice('employee:'.length)
    return employeeNames[id] ? `数字员工：${employeeNames[id]}` : `数字员工：${id}`
  }
  return actor
}

function duration(ms: unknown): string {
  const value = Number(ms)
  if (!Number.isFinite(value) || value <= 0) return ''
  return value >= 1000 ? `${(value / 1000).toFixed(1)} 秒` : `${Math.round(value)} 毫秒`
}

function usageText(usage: unknown): string {
  if (!usage || typeof usage !== 'object') return ''
  const total = (usage as Record<string, unknown>).total_tokens
  return typeof total === 'number' && total > 0 ? `${total} tokens` : ''
}

function toolNames(payload: Record<string, any>): string {
  const list = payload.tool_calls
  if (!Array.isArray(list) || list.length === 0) return ''
  return list.map((name: unknown) => toolLabel(String(name))).join('、')
}

/** 表格里的“内容摘要”：一行业务语言，不再直接显示 JSON。 */
const ADMIN_ACTIONS: Record<string, string> = {
  pack_import: '导入场景包',
  employee_onboard: '员工上岗',
  employee_offboard: '员工下岗',
  channel_config: '修改渠道配置',
  login: '登录控制台',
  logout: '退出控制台',
}

export function summarizeEvent(event: AuditEvent): string {
  const payload = (event.payload ?? {}) as Record<string, any>
  switch (event.event_type) {
    case 'message_in':
      return payload.text_preview ? `用户：${cleanPreview(payload.text_preview)}` : '收到一条消息'
    case 'message_out':
      return payload.text_preview ? `员工：${cleanPreview(payload.text_preview)}` : '员工回复了一条消息'
    case 'admin_action': {
      const action = ADMIN_ACTIONS[String(payload.action)] ?? String(payload.action ?? '管理操作')
      const target = payload.target ? `：${String(payload.target)}` : ''
      return `${action}${target}`
    }
    case 'model_call': {
      const parts = [
        payload.reply_model ? String(payload.reply_model) : '大模型',
        usageText(payload.usage),
        duration(payload.duration_ms),
      ].filter(Boolean)
      const tools = toolNames(payload)
      if (tools) parts.push(`调用工具：${tools}`)
      if (payload.error) parts.push(`调用失败：${String(payload.error)}`)
      return parts.join(' · ') || '模型调用'
    }
    case 'tool_call': {
      const tool = toolLabel(payload.tool)
      const args = payload.args_preview ? `（${String(payload.args_preview).slice(0, 80)}）` : ''
      const status = payload.error ? `失败：${String(payload.error)}` : '完成'
      const cost = duration(payload.duration_ms)
      return `${tool}${args} · ${status}${cost ? ` · ${cost}` : ''}`
    }
    case 'permission_denied':
      return payload.detail
        ? String(payload.detail)
        : `无权限访问：${toolLabel(payload.tool ?? payload.resource)}`
    case 'handoff':
      return payload.to ? `交接给：${employeeDisplay(String(payload.to), {})}` : '员工交接'
    case 'approval':
      return payload.status ? `审批状态：${String(payload.status)}` : '审批事件'
    default: {
      const first = Object.entries(payload)
        .slice(0, 3)
        .map(([key, value]) => `${key}=${String(value).slice(0, 40)}`)
        .join('；')
      return first || '—'
    }
  }
}

export function fullActorHint(actor: string): string {
  return actor ? `原始标识：${actor}` : ''
}
