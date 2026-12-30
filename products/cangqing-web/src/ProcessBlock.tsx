import { useEffect, useMemo, useRef, useState } from 'react'
import { CheckCircleFilled, ExclamationCircleFilled } from '@ant-design/icons'
import type { AuditEvent, ProcessSection } from './types'

const TOOL_LABELS: Record<string, string> = {
  read_file: '读取文件',
  'project.read_file': '读取项目文件',
  write_file: '写入文件',
  'project.write_file': '写入项目文件（待审查）',
  'project.delete_file': '删除项目文件（待审查）',
  'project.rename_file': '重命名项目文件（待审查）',
  list_files: '浏览项目文件',
  'project.list_files': '浏览项目文件',
  run_command: '运行命令',
  web_search: '搜索网页',
  search_web: '搜索网页',
  kb_search: '检索知识库',
  http_request: '调用接口',
  spawn_subagent: '委派子智能体',
}

export function toolLabel(tool: unknown): string {
  const key = String(tool || '')
  if (!key) return ''
  return TOOL_LABELS[key] || `工具调用 · ${key}`
}

export const PROCESS_EVENT_TYPES = new Set([
  'model_call', 'tool_call', 'permission_denied', 'model_thought', 'delegation',
  'human_confirm',
])

/** 实时工具步骤（来自 Run SSE 的 tool_call_started / tool_result）。 */
export interface LiveTool {
  callId: string
  tool: string
  argsPreview?: string
  status: 'running' | 'done' | 'failed'
  durationMs?: number
  error?: string
  resultPreview?: string
  /** 所属模型轮次（1-based，与 SSE model_delta 的 turn 对齐）。 */
  turn?: number
}

export function toolEventKey(data: Record<string, any>): string {
  const callId = String(data.call_id || '')
  if (callId) return callId
  return `${String(data.tool || '')}:${String(data.args_preview || '')}`
}

/** 人工确认记录：点击确认卡后折叠进执行链路。 */
export function humanConfirmEvent(answer: string, question?: string): AuditEvent {
  const cancelled = answer === '取消' || answer === 'cancel' || answer === 'rejected'
  return {
    event_id: `human-confirm-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    ts: new Date().toISOString(),
    tenant_id: '',
    employee_id: '',
    session_id: null,
    channel: null,
    actor: 'human:console-user',
    event_type: 'human_confirm',
    payload_schema_ver: '1',
    payload: {
      decision: cancelled ? 'cancel' : 'confirm',
      answer,
      question: question || '',
    },
    redactions: [],
  }
}

type StepKind = 'thought' | 'model' | 'tool' | 'delegation' | 'permission' | 'confirm' | 'text'
type StepStatus = 'running' | 'done' | 'failed' | 'cancelled'

interface ProcessStep {
  id: string
  kind: StepKind
  status: StepStatus
  label: string
  summary?: string
  detail?: string
  result?: string
  durationMs?: number
  turn?: number
  callId?: string
  childSessionId?: string
  taskPreview?: string
}

function eventToStep(event: AuditEvent): ProcessStep | null {
  const payload = event.payload || {}
  switch (event.event_type) {
    case 'model_text':
      return {
        id: event.event_id,
        kind: 'text',
        status: 'done',
        label: '',
        detail: String(payload.text || ''),
        turn: payload.turn != null ? Number(payload.turn) : undefined,
      }
    case 'model_thought':
      return {
        id: event.event_id,
        kind: 'thought',
        status: 'done',
        label: `思考${payload.turn != null ? ` · 第 ${payload.turn} 轮` : ''}${payload.truncated ? '（已截断）' : ''}`,
        detail: String(payload.text || ''),
        summary: `${String(payload.text || '').length} 字`,
        turn: payload.turn != null ? Number(payload.turn) : undefined,
      }
    case 'model_call':
      return {
        id: event.event_id,
        kind: 'model',
        status: payload.error ? 'failed' : 'done',
        label: `模型调用${payload.turn ? ` · 第 ${payload.turn} 轮` : ''}`,
        summary: payload.usage?.total_tokens
          ? `${payload.usage.total_tokens} tokens`
          : (payload.error ? '调用失败' : ''),
        detail: payload.reply_preview ? String(payload.reply_preview) : '',
        result: payload.error ? String(payload.error) : '',
        durationMs: payload.duration_ms ? Number(payload.duration_ms) : undefined,
        turn: payload.turn != null ? Number(payload.turn) : undefined,
      }
    case 'tool_call':
      return {
        id: event.event_id,
        kind: 'tool',
        status: payload.error ? 'failed' : 'done',
        label: toolLabel(payload.tool) || '工具调用',
        summary: String(payload.args_preview || '').slice(0, 220),
        detail: String(payload.args_preview || ''),
        result: payload.result_preview
          ? String(payload.result_preview)
          : (payload.error ? String(payload.error) : ''),
        durationMs: payload.duration_ms ? Number(payload.duration_ms) : undefined,
        callId: payload.call_id ? String(payload.call_id) : undefined,
      }
    case 'delegation': {
      const status = String(payload.status || '')
      const specialist = String(payload.specialist_id || '')
      const statusText = status === 'started'
        ? '开始委派'
        : status === 'finished' ? '委派完成' : '委派失败'
      return {
        id: event.event_id,
        kind: 'delegation',
        status: status === 'failed' ? 'failed' : 'done',
        label: `${statusText} · ${specialist}`,
        summary: payload.error ? `失败原因：${payload.error}` : '',
        taskPreview: payload.task_preview ? String(payload.task_preview).slice(0, 220) : '',
        childSessionId: status === 'finished' && payload.child_session_id
          ? String(payload.child_session_id)
          : undefined,
      }
    }
    case 'permission_denied':
      return {
        id: event.event_id,
        kind: 'permission',
        status: 'failed',
        label: '权限拦截',
        summary: payload.tool ? `工具 · ${String(payload.tool)}` : '',
        detail: payload.args_preview ? String(payload.args_preview) : '',
      }
    case 'human_confirm': {
      const cancelled = String(payload.decision || '') === 'cancel'
      return {
        id: event.event_id,
        kind: 'confirm',
        status: cancelled ? 'cancelled' : 'done',
        label: `人工确认 · ${cancelled ? '已取消' : '已确认'}`,
        summary: payload.answer ? String(payload.answer) : '',
        detail: payload.question ? String(payload.question).slice(0, 220) : '',
      }
    }
    default:
      return null
  }
}

function liveToStep(tool: LiveTool): ProcessStep {
  return {
    id: `live-${tool.callId}`,
    kind: 'tool',
    status: tool.status === 'running' ? 'running' : tool.status === 'failed' ? 'failed' : 'done',
    label: toolLabel(tool.tool) || '工具调用',
    summary: String(tool.argsPreview || '').slice(0, 220),
    detail: tool.argsPreview ? String(tool.argsPreview) : '',
    result: tool.error
      ? String(tool.error)
      : (tool.resultPreview ? String(tool.resultPreview) : ''),
    durationMs: tool.durationMs,
    callId: tool.callId,
  }
}

/** 任务耗时格式化：0.2s / 45s / 3m 12s / 1h 05m。 */
function formatTaskDuration(ms: number): string {
  if (ms < 1000) return `${(Math.max(0, ms) / 1000).toFixed(1)}s`
  const total = Math.max(0, Math.round(ms / 1000))
  if (total < 60) return `${total}s`
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  if (hours > 0) return `${hours}h ${String(minutes).padStart(2, '0')}m`
  return `${minutes}m ${String(seconds).padStart(2, '0')}s`
}

/**
 * 由事件还原执行链路耗时：事件的 ts 是操作结束时间，操作自身耗时在
 * payload.duration_ms 里（模型调用/工具调用）。仅看 ts 跨度会把耗时算成 0，
 * 这里按「每个事件的起点 = ts - duration_ms」求最早上班与最晚结束的跨度。
 */
function processSpanMs(events: AuditEvent[]): number | undefined {
  let start = Number.POSITIVE_INFINITY
  let end = Number.NEGATIVE_INFINITY
  for (const event of events) {
    const ts = Date.parse(event.ts || '')
    if (!Number.isFinite(ts)) continue
    const duration = Number(event.payload?.duration_ms)
    const span = Number.isFinite(duration) && duration > 0 ? duration : 0
    start = Math.min(start, ts - span)
    end = Math.max(end, ts)
  }
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return undefined
  return end - start
}

function StepIcon({ status }: { status: StepStatus }) {
  if (status === 'running') return <span className="cq-dot-spin cq-run-spinner" />
  if (status === 'failed') return <ExclamationCircleFilled className="cq-run-fail" />
  return <span className={`cq-run-dot${status === 'cancelled' ? ' is-cancelled' : ''}`} />
}

function buildProcessSteps(events: AuditEvent[], liveTools?: LiveTool[]): ProcessStep[] {
  const built: ProcessStep[] = []
  const knownCalls = new Set<string>()
  for (const event of events) {
    const step = eventToStep(event)
    if (!step) continue
    if (step.kind === 'tool' && step.callId) knownCalls.add(step.callId)
    built.push(step)
  }
  for (const tool of liveTools || []) {
    if (knownCalls.has(tool.callId)) continue
    built.push(liveToStep(tool))
  }
  return built
}

/** 执行链路面板（与主工作区会话共用视觉与交互）。 */
export default function ProcessBlock({
  events,
  running,
  answering,
  elapsed,
  activeTool,
  autoCollapse,
  liveTools,
  sections,
  onOpenSession,
}: {
  events: AuditEvent[]
  running?: boolean
  /** 最终回复文本已开始流式输出：步骤区不再显示「正在处理」，改为已处理态。 */
  answering?: boolean
  elapsed?: number
  activeTool?: string
  autoCollapse?: boolean
  liveTools?: LiveTool[]
  /** 二级分段：传入时一级展开后按分段展示（每段可单独展开看步骤）。 */
  sections?: ProcessSection[]
  onOpenSession?: (sessionId: string, title: string) => void
}) {
  const [open, setOpen] = useState(() => Boolean(running) && !autoCollapse)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [openSections, setOpenSections] = useState<Record<string, boolean>>({})
  const wasRunningRef = useRef(Boolean(running))
  useEffect(() => {
    // 一轮任务全部输出结束（running 由 true 变为 false）后默认收起。
    if (wasRunningRef.current && !running) setOpen(false)
    wasRunningRef.current = Boolean(running)
  }, [running])
  useEffect(() => {
    // 流式正文出现时执行链路已结束，自动收起；用户手动展开后不再强制收起。
    if (autoCollapse) setOpen(false)
  }, [autoCollapse])

  const steps = useMemo(() => buildProcessSteps(events, liveTools), [events, liveTools])

  const currentStep = useMemo(() => {
    const active = [...steps].reverse().find((step) => step.status === 'running')
    return active?.label || activeTool || ''
  }, [steps, activeTool])

  // 任务结束（running=false）之前始终显示执行中状态与转圈；流式输出正文不代表任务完成。
  const showRunning = Boolean(running)
  const stepSummary = useMemo(() => {
    const toolCounts = new Map<string, number>()
    let modelCount = 0
    let thoughtCount = 0
    for (const step of steps) {
      if (step.kind === 'tool') {
        toolCounts.set(step.label, (toolCounts.get(step.label) || 0) + 1)
      } else if (step.kind === 'model') {
        modelCount += 1
      } else if (step.kind === 'thought') {
        thoughtCount += 1
      }
    }
    const parts: string[] = []
    for (const [label, count] of toolCounts) {
      parts.push(`${label}${count > 1 ? ` ×${count}` : ''}`)
    }
    if (parts.length === 0 && modelCount > 0) {
      parts.push(`模型调用${modelCount > 1 ? ` ×${modelCount}` : ''}`)
    }
    if (parts.length === 0 && thoughtCount > 0) parts.push('思考')
    return parts.slice(0, 3).join('，')
  }, [steps])
  const durationMs = useMemo(() => {
    const span = processSpanMs(events)
    if (!showRunning) return span
    const live = elapsed != null ? elapsed * 1000 : undefined
    // 运行中：本段步骤事件与实时计时取较大值，完成前后耗时保持一致不回跳。
    if (live != null && span != null) return Math.max(live, span)
    if (live != null) return live
    return span
  }, [showRunning, elapsed, events])
  const durationText = durationMs != null ? formatTaskDuration(durationMs) : ''
  if (steps.length === 0 && !showRunning) return null

  const anyFailed = steps.some((step) => step.status === 'failed')
  const toggle = (id: string) => setExpanded((prev) => ({ ...prev, [id]: !prev[id] }))
  const toggleSection = (key: string) =>
    setOpenSections((prev) => ({ ...prev, [key]: !prev[key] }))

  const renderStepList = (list: ProcessStep[]) => list.map((step) => {
    const hasMore = Boolean(step.detail || step.result || step.taskPreview)
    const isOpen = Boolean(expanded[step.id])
    if (step.kind === 'text') {
      return (
        <div className="cq-run-step-text" key={step.id}>
          {step.detail}
        </div>
      )
    }
    return (
      <div
        className={`cq-run-step cq-run-kind-${step.kind} is-${step.status}`}
        key={step.id}
      >
        <StepIcon status={step.status} />
        <div className="cq-run-step-main">
          <div className="cq-run-step-title">
            <span>{step.label}</span>
            {hasMore && (
              <button
                type="button"
                className="cq-run-expand-btn"
                onClick={() => toggle(step.id)}
              >
                {isOpen ? '收起' : '详情'}
              </button>
            )}
          </div>
          {step.summary && !isOpen && (
            <div className="cq-run-detail">{step.summary}</div>
          )}
          {step.kind === 'delegation' && step.taskPreview && (
            <div className="cq-run-detail">{step.taskPreview}</div>
          )}
          {isOpen && (
            <div className="cq-run-expand">
              {step.detail && (
                <div className="cq-run-expand-row">
                  <span className="cq-run-expand-label">
                    {step.kind === 'thought' ? '思考内容' : '参数'}
                  </span>
                  <div className="cq-run-expand-text">{step.detail}</div>
                </div>
              )}
              {step.result && (
                <div className="cq-run-expand-row">
                  <span className="cq-run-expand-label">
                    {step.kind === 'model' && step.status === 'failed'
                      ? '错误'
                      : step.kind === 'tool' && step.status === 'failed'
                        ? '错误'
                        : '结果'}
                  </span>
                  <div className="cq-run-expand-text">{step.result}</div>
                </div>
              )}
            </div>
          )}
          {step.kind === 'delegation' && step.childSessionId && onOpenSession && (
            <button
              className="cq-run-open-child"
              onClick={() => onOpenSession(step.childSessionId!, '子智能体会话')}
            >
              查看子智能体的思考与工具调用 →
            </button>
          )}
        </div>
        <span className="cq-run-duration">
          {step.durationMs ? `${(step.durationMs / 1000).toFixed(1)}s` : ''}
        </span>
      </div>
    )
  })

  const sectionList = (sections || []).filter((section) => section.events.length > 0 || Boolean(section.title))

  return (
    <div className="cq-run-block">
      <button className="cq-run-head" onClick={() => setOpen((value) => !value)}>
        <span className="cq-run-head-left">
          {showRunning ? (
            <span className="cq-dot-spin" />
          ) : anyFailed ? (
            <ExclamationCircleFilled className="cq-run-fail" />
          ) : (
            <CheckCircleFilled className="cq-run-done" />
          )}
          <span>
            {showRunning ? '正在处理' : anyFailed ? '已处理（含失败步骤）' : '已处理'}
            {steps.length > 0 ? ` · ${steps.length} 步` : ''}
            {durationText && (
              <span className="cq-run-elapsed">
                {showRunning ? ` · ${durationText}` : ` · 任务耗时 ${durationText}`}
              </span>
            )}
            {!showRunning && stepSummary && (
              <span className="cq-run-elapsed"> · {stepSummary}</span>
            )}
          </span>
          {showRunning && currentStep && <span className="cq-run-current">{currentStep}</span>}
        </span>
        <span className="cq-run-toggle">{open ? '收起' : '展开'}</span>
      </button>
      {open && (
        sectionList.length > 0 ? (
          <div className="cq-run-sections">
            {sectionList.map((section) => {
              const sectionSteps = buildProcessSteps(section.events)
              const sectionFailed = sectionSteps.some((step) => step.status === 'failed')
              const sectionRunning = sectionSteps.some((step) => step.status === 'running')
              const sectionSpan = processSpanMs(section.events)
              const sectionOpen = Boolean(openSections[section.key])
              return (
                <div className="cq-run-section" key={section.key}>
                  <button
                    type="button"
                    className="cq-run-section-head"
                    onClick={() => toggleSection(section.key)}
                  >
                    <span className="cq-run-section-icon">
                      {sectionRunning ? (
                        <span className="cq-dot-spin cq-run-spinner" />
                      ) : sectionFailed ? (
                        <ExclamationCircleFilled className="cq-run-fail" />
                      ) : (
                        <CheckCircleFilled className="cq-run-done" />
                      )}
                    </span>
                    <span className="cq-run-section-title" title={section.title || undefined}>
                      {section.title || '执行步骤'}
                    </span>
                    <span className="cq-run-section-meta">
                      {sectionRunning ? '正在处理' : `已处理 · ${sectionSteps.length} 步`}
                      {sectionSpan != null ? ` · ${formatTaskDuration(sectionSpan)}` : ''}
                    </span>
                    <span className="cq-run-toggle">{sectionOpen ? '收起' : '展开'}</span>
                  </button>
                  {sectionOpen && (
                    <div className="cq-run-section-body">
                      {section.title && (
                        <div className="cq-run-section-text">{section.title}</div>
                      )}
                      <div className="cq-run-steps cq-run-section-steps">
                        {sectionSteps.length === 0 && (
                          <div className="cq-run-empty">本段没有可展示的步骤</div>
                        )}
                        {renderStepList(sectionSteps)}
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        ) : (
          <div className="cq-run-steps">
            {steps.length === 0 && showRunning && (
              <div className="cq-run-empty">正在思考，产生步骤后会显示在这里…</div>
            )}
            {renderStepList(steps)}
          </div>
        )
      )}
    </div>
  )
}
