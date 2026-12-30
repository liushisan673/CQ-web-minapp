import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowUpOutlined,
  CloseOutlined,
  CopyOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EyeOutlined,
  FileOutlined,
  FolderOpenOutlined,
  PaperClipOutlined,
  PlusOutlined,
  ReloadOutlined,
  StopOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { App, Button, Drawer, Modal, Select, Spin, Tooltip } from 'antd'
import { Markdown, WelcomeMark } from '@cangqing/ui-core'
import {
  ApiError,
  api,
  forgetRun,
  readRun,
  rememberRun,
  streamRunEvents,
} from '../api'
import FilePreviewModal, {
  CodeBlock,
  CopyAction,
  fileExt,
  fileSize,
  previewKind,
} from '../components/FilePreviewModal'
import ProcessBlock, {
  PROCESS_EVENT_TYPES,
  humanConfirmEvent,
  toolEventKey,
  toolLabel,
  type LiveTool,
} from '../ProcessBlock'
import { navigate } from '../router'
import type {
  AuditEvent,
  ChatResult,
  MeResponse,
  ModelStatus,
  ProcessSection,
  ProjectFile,
  ProjectSession,
  SessionMessage,
  SessionMessageMeta,
} from '../types'
import { findSessionProject, useWorkspace } from '../workspace'

const HISTORY_EVENT_TYPES = [
  'message_in', 'message_out', 'model_call', 'tool_call', 'model_thought',
  'delegation', 'permission_denied', 'human_confirm',
].join(',')
// 运行中增量轮询：过程事件 + message_out 作为回合终态信号。
const LIVE_EVENT_TYPES = [
  'model_call', 'tool_call', 'model_thought', 'delegation',
  'permission_denied', 'human_confirm', 'message_out',
].join(',')
// 回合结束收尾拉取：只取过程事件。
const PROCESS_ONLY_EVENT_TYPES = [
  'model_call', 'tool_call', 'model_thought', 'delegation',
  'permission_denied', 'human_confirm',
].join(',')

const FINAL_DOC_EXT = new Set(['docx', 'xlsx', 'pptx', 'pdf'])
const MENTIONED_FILE_RE = /[\w\u4e00-\u9fa5（）()\-./]+\.(?:docx|xlsx|pptx|pdf|md|png|jpe?g|txt|csv|py|json|svg|sh|sql|ts|tsx|js|jsx|html|css|yaml|yml)/gi

const REASONING_OPTIONS = [
  { value: 'auto', label: '推理：自动' },
  { value: 'off', label: '推理：关闭' },
  { value: 'low', label: '推理：低' },
  { value: 'medium', label: '推理：中' },
  { value: 'high', label: '推理：高' },
]

interface UiMessage {
  id: string
  role: 'user' | 'assistant' | 'system' | 'notice'
  content: string
  attachments?: string[]
  artifacts?: ProjectFile[]
  process?: AuditEvent[]
  sections?: ProcessSection[]
  streaming?: boolean
  delivery?: 'steered'
  local?: boolean
  createdAt?: string
  meta?: SessionMessageMeta
  /** 运行中流式消息所属模型轮次（1-based）；落库完成后清空。 */
  streamingTurn?: number
  startedAt?: string
  result?: ChatResult
}

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function isRoundFinished(events: AuditEvent[], messages: SessionMessage[], startedAt: string): boolean {
  if (events.some((event) => event.event_type === 'message_out' && event.ts >= startedAt)) return true
  return messages.some((item) => (
    item.role === 'assistant' && Boolean(item.created_at) && item.created_at! >= startedAt
  ))
}

function interruptText(interrupt: Record<string, any> | null): string {
  if (!interrupt) return ''
  return String(
    interrupt.question
    || interrupt.message
    || (interrupt.tool ? `工具 ${String(interrupt.tool)} 需要确认后执行` : '')
    || '该操作需要你的确认后继续',
  )
}

function groupProcessByTurn(events: AuditEvent[]): Map<number, AuditEvent[]> {
  const sorted = events
    .map((event, index) => ({ event, index }))
    .sort((a, b) => {
      const diff = String(a.event.ts || '').localeCompare(String(b.event.ts || ''))
      return diff !== 0 ? diff : a.index - b.index
    })
  const groups = new Map<number, AuditEvent[]>()
  let currentTurn = 1
  for (const { event } of sorted) {
    if (!PROCESS_EVENT_TYPES.has(event.event_type)) continue
    const rawTurn = event.payload?.turn
    const hasTurn = rawTurn !== null && rawTurn !== undefined
      && String(rawTurn).trim() !== '' && Number.isFinite(Number(rawTurn))
    const turn = hasTurn ? Number(rawTurn) + 1 : currentTurn
    if (hasTurn) currentTurn = turn
    const list = groups.get(turn)
    if (list) list.push(event)
    else groups.set(turn, [event])
  }
  return groups
}

function dedupeEvents(events: AuditEvent[]): AuditEvent[] {
  const seen = new Set<string>()
  const output: AuditEvent[] = []
  for (const event of events) {
    const key = String(event.event_id || `${event.event_type}:${event.ts}`)
    if (seen.has(key)) continue
    seen.add(key)
    output.push(event)
  }
  return output.sort((a, b) => String(a.ts || '').localeCompare(String(b.ts || '')))
}

function mergeSections(prior: ProcessSection[], next: ProcessSection[]): ProcessSection[] {
  return [...prior, ...next].map((section, index) => ({
    ...section,
    key: `${index}-${section.key}`,
  }))
}

function buildRoundSections(
  events: AuditEvent[],
  segments: Array<{ turn: number; text: string }>,
): ProcessSection[] | undefined {
  const useful = segments.filter((item) => String(item.text || '').trim())
  if (!useful.length) return undefined
  const byTurn = groupProcessByTurn(events)
  const covered = new Set<number>()
  const sections: ProcessSection[] = []
  for (const segment of [...useful].sort((a, b) => a.turn - b.turn)) {
    const turn = Number(segment.turn)
    const validTurn = Number.isFinite(turn) && turn > 0
    if (validTurn) covered.add(turn)
    sections.push({
      key: `turn-${validTurn ? turn : 'x'}-${sections.length}`,
      title: String(segment.text).trim(),
      events: validTurn ? (byTurn.get(turn) || []) : [],
    })
  }
  const leftover: AuditEvent[] = []
  for (const [turn, list] of [...byTurn.entries()].sort((a, b) => a[0] - b[0])) {
    if (!covered.has(turn)) leftover.push(...list)
  }
  leftover.sort((a, b) => String(a.ts || '').localeCompare(String(b.ts || '')))
  if (leftover.length) sections.push({ key: 'final', title: '最终输出', events: leftover })
  return sections.length ? sections : undefined
}

function restoreMessageProcesses(items: SessionMessage[], events: AuditEvent[]): SessionMessage[] {
  // 1) 新数据：按事件 payload.round_id 与 assistant 消息 meta.round_id 精确匹配。
  const byRound = new Map<string, AuditEvent[]>()
  for (const event of events) {
    if (!PROCESS_EVENT_TYPES.has(event.event_type)) continue
    const roundId = String(event.payload?.round_id || '')
    if (!roundId) continue
    const list = byRound.get(roundId)
    if (list) list.push(event)
    else byRound.set(roundId, [event])
  }
  const roundTurnGroups = new Map<string, Map<number, AuditEvent[]>>()
  // 2) 旧数据兜底：无 round_id 的事件仍按 message_in/message_out 时间分段匹配。
  const legacyEvents = events.filter((event) => !event.payload?.round_id)
  const completed: { endedAt: string; process: AuditEvent[] }[] = []
  let current: AuditEvent[] = []
  for (const event of legacyEvents) {
    if (event.event_type === 'message_in' && !event.payload?.steer) current = []
    if (PROCESS_EVENT_TYPES.has(event.event_type)) current.push(event)
    if (event.event_type === 'message_out') {
      completed.push({ endedAt: event.ts, process: current })
      current = []
    }
  }
  const used = new Set<number>()
  const restored = items.map((item) => {
    if (item.role !== 'assistant') return item
    const roundId = String(item.meta?.round_id || '')
    if (roundId) {
      const roundProcess = byRound.get(roundId)
      if (roundProcess && roundProcess.length > 0) {
        const turn = Number(item.meta?.turn)
        if (item.meta?.intermediate && Number.isFinite(turn) && turn > 0) {
          let groups = roundTurnGroups.get(roundId)
          if (!groups) {
            groups = groupProcessByTurn(roundProcess)
            roundTurnGroups.set(roundId, groups)
          }
          const turnProcess = groups.get(turn)
          if (turnProcess && turnProcess.length > 0) {
            return { ...item, process: turnProcess }
          }
          return item
        }
        return { ...item, process: roundProcess }
      }
    }
    if (!item.created_at) return item
    let matched = -1
    for (let index = 0; index < completed.length; index += 1) {
      if (used.has(index) || completed[index].endedAt > item.created_at) continue
      if (matched < 0 || completed[index].endedAt > completed[matched].endedAt) matched = index
    }
    if (matched < 0) return item
    used.add(matched)
    return { ...item, process: completed[matched].process }
  })
  // 3) 同一轮次的中间输出段收进该轮最终消息：隐藏中间气泡，转成一级链路里的二级分段。
  const segmentsByRound = new Map<string, Array<{ turn: number; text: string }>>()
  for (const item of restored) {
    if (item.role !== 'assistant' || !item.meta?.intermediate) continue
    const roundId = String(item.meta?.round_id || '')
    const turn = Number(item.meta?.turn)
    if (!roundId || !Number.isFinite(turn) || turn <= 0) continue
    const list = segmentsByRound.get(roundId) || []
    list.push({ turn, text: String(item.content || '') })
    segmentsByRound.set(roundId, list)
  }
  const collapsedRounds = new Set<string>()
  for (const item of restored) {
    if (item.role !== 'assistant' || item.meta?.intermediate) continue
    const roundId = String(item.meta?.round_id || '')
    if (roundId && segmentsByRound.has(roundId)) collapsedRounds.add(roundId)
  }
  const result: SessionMessage[] = []
  for (const item of restored) {
    const roundId = String(item.meta?.round_id || '')
    if (item.role === 'assistant' && item.meta?.intermediate && roundId && collapsedRounds.has(roundId)) {
      continue
    }
    if (item.role === 'assistant' && roundId && !item.meta?.intermediate && collapsedRounds.has(roundId)) {
      const sections = buildRoundSections(
        item.process || [], segmentsByRound.get(roundId) || [],
      )
      result.push(sections ? { ...item, sections } : item)
      continue
    }
    result.push(item)
  }
  return result
}

function toProjectFile(raw: Record<string, any>): ProjectFile | null {
  const path = String(raw.path || raw.name || '').trim()
  if (!path) return null
  return {
    path,
    size: Number(raw.size) || 0,
    sha256: String(raw.sha256 || ''),
    content_type: String(raw.content_type || ''),
  }
}

function producedFiles(content: string, files: ProjectFile[], artifacts: ProjectFile[] = []): ProjectFile[] {
  const resolve = (raw: string) => {
    const match = (item: ProjectFile) => (
      item.path === raw || item.path.endsWith(`/${raw}`) || raw.endsWith(`/${item.path}`)
    )
    return files.find(match) || artifacts.find(match)
  }
  const found: ProjectFile[] = []
  const seen = new Set<string>()
  const push = (file?: ProjectFile) => {
    if (!file || seen.has(file.path)) return
    seen.add(file.path)
    found.push(file)
  }
  const matches = content.match(MENTIONED_FILE_RE) || []
  for (const raw of matches) push(resolve(raw.replace(/^[./]+/, '')))
  for (const file of artifacts) {
    if (FINAL_DOC_EXT.has(fileExt(file.path))) push(file)
  }
  return found
}

function formatTitleDate(value?: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })
}

export default function ChatPage({
  me: _me,
  model,
  sessionId: routeSessionId,
}: {
  me: MeResponse | null
  model: ModelStatus | null
  sessionId?: string
}) {
  const { message, modal } = App.useApp()
  const {
    projects,
    sessionsByProject,
    createSession,
    patchSession,
    refreshSessions,
  } = useWorkspace()

  const [sessionId, setSessionId] = useState<string | undefined>(routeSessionId)
  const sessionIdRef = useRef<string | undefined>(routeSessionId)
  const [sessionProjectId, setSessionProjectId] = useState<string | undefined>(undefined)
  const sessionProjectIdRef = useRef<string | undefined>(undefined)

  const [messages, setMessages] = useState<UiMessage[]>([])
  const [loadingMessages, setLoadingMessages] = useState(false)
  /** 会话加载失败（不存在/无权限/网络错误）：非空时消息区展示错误面板与重试/返回首页。 */
  const [sessionError, setSessionError] = useState('')

  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const sendingRef = useRef(false)
  const [activeRunId, setActiveRunId] = useState('')
  const activeRunIdRef = useRef('')
  const [pendingInterrupt, setPendingInterrupt] = useState<Record<string, any> | null>(null)
  const [liveTools, setLiveTools] = useState<LiveTool[]>([])
  const streamOwnerRef = useRef<Record<string, string>>({})
  const startedAtRef = useRef<string>('')
  const [elapsed, setElapsed] = useState(0)
  const [processEvents, setProcessEvents] = useState<AuditEvent[]>([])
  const [liveRoundFinished, setLiveRoundFinished] = useState(false)
  const processEventsRef = useRef<AuditEvent[]>([])
  const rawProcessEventsRef = useRef<AuditEvent[]>([])
  const processSeenRef = useRef<Set<string>>(new Set())
  const processCursorRef = useRef<string | null>(null)
  const confirmEventsRef = useRef<AuditEvent[]>([])
  const processTimerRef = useRef<number | null>(null)
  const childSessionTimerRef = useRef<number | null>(null)
  const [delegationSession, setDelegationSession] = useState<{ id: string; title: string } | null>(null)
  const [delegationMessages, setDelegationMessages] = useState<SessionMessage[]>([])
  const [delegationEvents, setDelegationEvents] = useState<AuditEvent[]>([])
  const [delegationLoading, setDelegationLoading] = useState(false)

  const [attachments, setAttachments] = useState<ProjectFile[]>([])
  const [uploading, setUploading] = useState(false)
  const [reasoningEffort, setReasoningEffort] = useState(
    () => localStorage.getItem('cq:web:reasoning') || 'auto',
  )
  const [messageActionBusy, setMessageActionBusy] = useState(false)
  const [lastRunArtifacts, setLastRunArtifacts] = useState<ProjectFile[]>([])

  const [projectFiles, setProjectFiles] = useState<ProjectFile[]>([])
  const [filesOpen, setFilesOpen] = useState(false)
  const [filesLoading, setFilesLoading] = useState(false)
  const [filesError, setFilesError] = useState('')
  const [previewFile, setPreviewFile] = useState<ProjectFile | null>(null)
  const [drawerUploading, setDrawerUploading] = useState(false)

  const [renameOpen, setRenameOpen] = useState(false)
  const [renameValue, setRenameValue] = useState('')

  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const attachInputRef = useRef<HTMLInputElement | null>(null)
  const drawerInputRef = useRef<HTMLInputElement | null>(null)
  const timerRef = useRef<number | null>(null)

  const currentSession = findSessionProject(sessionsByProject, sessionId)?.session || null
  const sessionTitle = currentSession?.title || '新对话'
  const currentProject = projects.find((item) => item.id === sessionProjectId)
  const archived = currentProject?.status === 'archived'

  const activeToolLabel = useMemo(() => {
    if (!sending) return ''
    const runningTool = [...liveTools].reverse().find((item) => item.status === 'running')
    if (runningTool) {
      const preview = String(runningTool.argsPreview || '').replace(/\s+/g, ' ').slice(0, 44)
      return [toolLabel(runningTool.tool), preview].filter(Boolean).join(' · ')
    }
    const last = [...processEvents].reverse().find((event) => event.event_type === 'tool_call')
    if (!last) return ''
    const payload = last.payload || {}
    const preview = String(payload.args_preview || '').replace(/\s+/g, ' ').slice(0, 44)
    return [toolLabel(payload.tool), preview].filter(Boolean).join(' · ')
  }, [processEvents, liveTools, sending])

  const liveStreaming = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const item = messages[index]
      if (item.role === 'assistant' && item.streamingTurn) return item
    }
    return undefined
  }, [messages])
  const liveTurnSegments = useMemo(() => groupProcessByTurn(processEvents), [processEvents])
  const liveTextStarted = Boolean(liveStreaming?.content?.trim())

  useEffect(() => {
    processEventsRef.current = processEvents
  }, [processEvents])

  useEffect(() => {
    sessionProjectIdRef.current = sessionProjectId
  }, [sessionProjectId])

  useEffect(() => {
    try {
      localStorage.setItem('cq:web:reasoning', reasoningEffort)
    } catch {
      // ignore
    }
  }, [reasoningEffort])

  // 自动聚焦输入框（新建对话 / 跳转事件）
  useEffect(() => {
    const focus = () => textareaRef.current?.focus()
    window.addEventListener('cq:focus-composer', focus)
    return () => window.removeEventListener('cq:focus-composer', focus)
  }, [])

  // 运行计时
  useEffect(() => {
    if (!sending) {
      if (timerRef.current !== null) {
        window.clearInterval(timerRef.current)
        timerRef.current = null
      }
      return
    }
    const tick = () => {
      const started = Date.parse(startedAtRef.current || '')
      if (!Number.isFinite(started)) {
        setElapsed(0)
        return
      }
      setElapsed(Math.max(0, Math.floor((Date.now() - started) / 1000)))
    }
    tick()
    timerRef.current = window.setInterval(tick, 1000)
    return () => {
      if (timerRef.current !== null) {
        window.clearInterval(timerRef.current)
        timerRef.current = null
      }
    }
  }, [sending])

  // 输入框高度自适应
  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`
  }, [input])

  function applyLoadedMessages(items: SessionMessage[], events: AuditEvent[]) {
    const restored = restoreMessageProcesses(items, events).map((item, index) => ({
      id: item.id || `history-${index}-${newId()}`,
      role: (item.role === 'assistant' ? 'assistant' : item.role === 'user' ? 'user' : 'system') as UiMessage['role'],
      content: item.content || '',
      meta: item.meta,
      process: item.process,
      sections: item.sections,
      attachments: (item.meta?.attachments || [])
        .map((att) => String(att?.name || '').trim())
        .filter(Boolean),
      artifacts: ((item.meta?.artifacts || []) as Array<Record<string, any>>)
        .map((raw) => toProjectFile(raw))
        .filter((file): file is ProjectFile => Boolean(file)),
      createdAt: item.created_at,
    }))
    setMessages(restored)
  }

  async function loadSessionEvents(id: string): Promise<AuditEvent[]> {
    const first = await api.auditEvents({
      session_id: id,
      event_types: HISTORY_EVENT_TYPES,
      order: 'asc',
      limit: 500,
    })
    if (first.total <= first.items.length) return first.items
    const offsets = Array.from(
      { length: Math.ceil(first.total / 500) - 1 },
      (_, index) => (index + 1) * 500,
    )
    const rest = await Promise.all(offsets.map((offset) => api.auditEvents({
      session_id: id,
      event_types: HISTORY_EVENT_TYPES,
      order: 'asc',
      limit: 500,
      offset,
    })))
    return [first, ...rest].flatMap((page) => page.items)
  }

  async function refreshProjectFiles(projectId: string, silent = true) {
    if (!projectId) return
    if (!silent) setFilesLoading(true)
    setFilesError('')
    try {
      const result = await api.projectFiles(projectId)
      setProjectFiles(result.items || [])
    } catch (caught) {
      if (!silent) setFilesError((caught as Error).message || '文件列表加载失败')
    } finally {
      if (!silent) setFilesLoading(false)
    }
  }

  async function reloadSessionMessages(id: string, projectId?: string) {
    try {
      const [result, events] = await Promise.all([
        api.sessionMessages(id),
        loadSessionEvents(id).catch(() => [] as AuditEvent[]),
      ])
      if (sessionIdRef.current !== id) return
      applyLoadedMessages(result.items || [], events)
      const pid = result.project_id || projectId || ''
      if (pid) {
        setSessionProjectId(pid)
        sessionProjectIdRef.current = pid
        void refreshProjectFiles(pid)
      }
    } catch {
      // 重载失败保留现有本地消息
    }
  }

  function applyLiveToolEvent(phase: 'started' | 'finished', data: Record<string, any>) {
    const callId = toolEventKey(data)
    if (!callId) return
    const tool = String(data.tool || '')
    const argsPreview = data.args_preview ? String(data.args_preview) : ''
    const rawTurn = Number(data.turn)
    const turn = Number.isFinite(rawTurn) && rawTurn > 0 ? rawTurn : undefined
    setLiveTools((prev) => {
      const index = prev.findIndex((item) => item.callId === callId)
      const next = [...prev]
      if (phase === 'started') {
        const entry: LiveTool = {
          callId,
          tool,
          argsPreview,
          status: 'running',
          ...(turn ? { turn } : {}),
        }
        if (index >= 0) next[index] = { ...next[index], ...entry }
        else next.push(entry)
        return next
      }
      const finished: Partial<LiveTool> = {
        tool: tool || (index >= 0 ? prev[index].tool : ''),
        argsPreview: argsPreview || (index >= 0 ? prev[index].argsPreview : ''),
        status: data.error ? 'failed' : 'done',
        durationMs: Number(data.duration_ms) || 0,
        error: data.error ? String(data.error) : undefined,
        resultPreview: data.result_preview ? String(data.result_preview) : undefined,
        ...(turn ? { turn } : {}),
      }
      if (index >= 0) next[index] = { ...next[index], ...finished }
      else next.push({ callId, tool: finished.tool || '', ...finished } as LiveTool)
      return next
    })
  }

  /** 重置当前回合的执行链路跟踪状态。 */
  function resetProcessTracking() {
    rawProcessEventsRef.current = []
    processSeenRef.current = new Set()
    processCursorRef.current = null
    confirmEventsRef.current = []
    setLiveTools([])
    setLiveRoundFinished(false)
    processEventsRef.current = []
    setProcessEvents([])
  }

  /** 后端落库的确认事件到达后，去掉前端乐观节点，避免重复展示。 */
  function withLocalConfirms(events: AuditEvent[]): AuditEvent[] {
    const hasPersisted = events.some((event) => event.event_type === 'human_confirm')
    if (hasPersisted) {
      confirmEventsRef.current = []
      return events
    }
    const locals = confirmEventsRef.current
    if (!locals.length) return events
    return [...events, ...locals].sort((a, b) => a.ts.localeCompare(b.ts))
  }

  async function fetchProcessDelta(sessionId: string, startedAt: string): Promise<AuditEvent[]> {
    const cursor = processCursorRef.current
    // 审计接口 ts_from 为开区间，回退 1ms 以包含同一时间戳的后续事件。
    const tsFrom = cursor
      ? new Date(Math.max(0, Date.parse(cursor) - 1)).toISOString()
      : startedAt
    const page = await api.auditEvents({
      session_id: sessionId,
      event_types: LIVE_EVENT_TYPES,
      ts_from: tsFrom,
      order: 'asc',
      limit: 200,
    })
    if (page.items.length) {
      processCursorRef.current = page.items[page.items.length - 1].ts
    }
    return page.items
  }

  async function fetchProcessEventsSince(sessionId: string, startedAt: string): Promise<AuditEvent[]> {
    const items: AuditEvent[] = []
    let offset = 0
    while (true) {
      const page = await api.auditEvents({
        session_id: sessionId,
        event_types: PROCESS_ONLY_EVENT_TYPES,
        ts_from: startedAt,
        order: 'asc',
        limit: 500,
        offset,
      })
      items.push(...page.items.filter((event) => PROCESS_EVENT_TYPES.has(event.event_type)))
      if (page.items.length < 500 || offset + page.items.length >= page.total) break
      offset += page.items.length
      if (offset >= 5000) break
    }
    return items
  }

  /** 过程事件合并：按 event_id 去重后追加到当前回合执行链路。 */
  function handleProcessEvents(page: AuditEvent[]) {
    const fresh = page.filter(
      (event) => PROCESS_EVENT_TYPES.has(event.event_type) && !processSeenRef.current.has(event.event_id),
    )
    if (!fresh.length) return
    for (const event of fresh) processSeenRef.current.add(event.event_id)
    const merged = [...rawProcessEventsRef.current, ...fresh]
      .sort((a, b) => a.ts.localeCompare(b.ts))
    rawProcessEventsRef.current = merged
    const display = withLocalConfirms(merged)
    processEventsRef.current = display
    setProcessEvents(display)
  }

  function stopProcessWatch() {
    if (processTimerRef.current !== null) {
      window.clearInterval(processTimerRef.current)
      processTimerRef.current = null
    }
  }

  /** 运行中每秒增量拉取过程事件，实时展示当前模型轮次执行链路。 */
  function startProcessWatch(sessionId: string, startedAt?: string) {
    stopProcessWatch()
    const started = startedAt || new Date().toISOString()
    const tick = async () => {
      try {
        const items = await fetchProcessDelta(sessionId, started)
        handleProcessEvents(items)
      } catch {
        // 过程日志失败不影响对话
      }
    }
    void tick()
    processTimerRef.current = window.setInterval(() => void tick(), 1000)
  }

  /**
   * 一轮任务按模型轮次拆分过程：
   * 中间输出文本各自保留消息并挂对应轮次的执行链路，最后一条挂整轮完整链路。
   */
  function buildRoundProcess(
    baseEvents: AuditEvent[],
    turnMessageIds: Map<number, string>,
    lastStreamingId: string | undefined,
  ): { events: AuditEvent[]; segments: Map<string, AuditEvent[]>; finalEvents: AuditEvent[] } {
    const sorted = [...baseEvents].sort((a, b) => String(a.ts || '').localeCompare(String(b.ts || '')))
    const byTurn = groupProcessByTurn(sorted)
    const segments = new Map<string, AuditEvent[]>()
    for (const [turn, id] of turnMessageIds) {
      const segment = byTurn.get(turn)
      if (segment && segment.length) segments.set(id, segment)
    }
    // 最终回答下方展示整轮完整链路（全量事件）；中间输出段各自展示所属轮次的子链路。
    const finalId = lastStreamingId || [...turnMessageIds.values()].at(-1)
    const finalEvents = sorted
    if (finalId) segments.set(finalId, finalEvents)
    return { events: sorted, segments, finalEvents }
  }

  function renderMessageProcess(item: UiMessage) {
    if (item.process && item.process.length > 0) {
      return (
        <ProcessBlock
          events={item.process}
          sections={item.sections}
          onOpenSession={(id, title) => void openDelegationSession(id, title)}
        />
      )
    }
    if (sending && !liveRoundFinished && item.streamingTurn) {
      const isLatestLive = item.id === liveStreaming?.id
      const turn = item.streamingTurn
      const turnEvents = liveTurnSegments.get(turn) || []
      const turnTools = liveTools.filter((tool) => (
        tool.turn != null ? tool.turn === turn : isLatestLive
      ))
      const turnStartedMs = item.startedAt ? Date.parse(item.startedAt) : NaN
      const turnElapsed = Number.isFinite(turnStartedMs)
        ? Math.max(0, Math.floor((Date.now() - turnStartedMs) / 1000))
        : (isLatestLive ? elapsed : undefined)
      return (
        <ProcessBlock
          events={turnEvents}
          liveTools={turnTools}
          running={isLatestLive}
          answering={isLatestLive && liveTextStarted}
          elapsed={isLatestLive ? turnElapsed : undefined}
          activeTool={isLatestLive ? activeToolLabel : undefined}
          onOpenSession={(id, title) => void openDelegationSession(id, title)}
        />
      )
    }
    return null
  }

  function clearRunUi() {
    stopProcessWatch()
    sendingRef.current = false
    setSending(false)
    setActiveRunId('')
    activeRunIdRef.current = ''
  }

  /**
   * 消费 Run 事件流并还原执行链路：流式按模型轮次分气泡展示，完成后把整轮链路
   * （含二级分段）挂到最终回答消息上，中间气泡收进分段。
   */
  async function runStreamWithUI(
    sid: string,
    pid: string,
    runId: string,
    options: { fromStart?: boolean; resume?: boolean } = {},
  ) {
    const token = newId()
    streamOwnerRef.current[sid] = token
    const ownsStream = () => streamOwnerRef.current[sid] === token
    sendingRef.current = true
    setSending(true)
    setActiveRunId(runId)
    activeRunIdRef.current = runId
    const startedAt = startedAtRef.current || new Date().toISOString()
    startedAtRef.current = startedAt
    if (!options.resume) {
      resetProcessTracking()
      rawProcessEventsRef.current = []
      processSeenRef.current = new Set()
    }
    startProcessWatch(sid, startedAt)
    const turnMessageIds = new Map<number, string>()
    const turnTexts = new Map<number, { text: string; ts: string }>()
    let lastStreamingId: string | undefined
    try {
      const result = await streamRunEvents(
        sid,
        runId,
        {
          onDelta: (delta, turn) => {
            if (sessionIdRef.current !== sid || !ownsStream()) return
            const turnKey = turn || 1
            const prevText = turnTexts.get(turnKey)
            if (prevText) prevText.text += delta
            else turnTexts.set(turnKey, { text: delta, ts: new Date().toISOString() })
            setMessages((prev) => {
              const next = [...prev]
              const messageId = turnMessageIds.get(turnKey)
              const index = messageId ? next.findIndex((item) => item.id === messageId) : -1
              if (index < 0) {
                const newMessageId = newId()
                turnMessageIds.set(turnKey, newMessageId)
                lastStreamingId = newMessageId
                next.push({
                  id: newMessageId, role: 'assistant', content: delta,
                  streamingTurn: turnKey, startedAt: new Date().toISOString(), local: true,
                })
                return next
              }
              next[index] = { ...next[index], content: next[index].content + delta }
              return next
            })
          },
          onToolEvent: (phase, data) => {
            if (sessionIdRef.current !== sid || !ownsStream()) return
            applyLiveToolEvent(phase, data)
          },
        },
        options.fromStart ? { fromStart: true } : undefined,
      )
      const stillViewingRound = sessionIdRef.current === sid && ownsStream()
      if (!stillViewingRound) {
        if (pid) void refreshSessions(pid)
        return
      }
      if (result.status === 'cancelled' || result.cancelled) {
        // 停止当前回合：已完成步骤保留，不生成空助手回复。
        setMessages((prev) => {
          const streamingIds = new Set(turnMessageIds.values())
          const next = prev.filter((item) => !streamingIds.has(item.id))
          next.push({
            id: newId(), role: 'notice', content: '已停止本轮处理（已完成步骤保留）',
          })
          return next
        })
        setLiveRoundFinished(true)
        stopProcessWatch()
        if (pid) void refreshSessions(pid)
        return
      }
      let finalProcess: AuditEvent[] = []
      try {
        const fetched = await fetchProcessEventsSince(sid, startedAt)
        const built = buildRoundProcess(
          withLocalConfirms(fetched), turnMessageIds, lastStreamingId,
        )
        finalProcess = built.finalEvents
        if (sessionIdRef.current === sid) {
          processEventsRef.current = finalProcess
          setProcessEvents(finalProcess)
        }
      } catch {
        // 过程日志失败不影响最终回复
      }
      if (sessionIdRef.current !== sid) return
      const roundInterrupted = result.status === 'interrupted'
      const finalAssistantId = lastStreamingId || newId()
      const intermediateSegments = [...turnMessageIds.entries()]
        .filter(([, id]) => id !== finalAssistantId)
        .sort((a, b) => a[0] - b[0])
        .map(([turn, id]) => ({ turn, id, text: turnTexts.get(turn)?.text || '' }))
        .filter((segment) => segment.text.trim())
      const intermediateIds = new Set(intermediateSegments.map((segment) => segment.id))
      const roundSections = buildRoundSections(
        finalProcess,
        intermediateSegments.map(({ turn, text }) => ({ turn, text })),
      ) || []
      const finalContent = result.final_text || (
        roundInterrupted ? '已暂停，等待人工确认。' : '（本轮未返回文本）'
      )
      const artifacts = ((result.meta?.core_artifacts as Array<Record<string, any>> | undefined) || [])
        .map(toProjectFile)
        .filter((item): item is ProjectFile => Boolean(item))
      setMessages((prev) => {
        const next = [...prev]
        let priorEvents: AuditEvent[] = []
        let priorSections: ProcessSection[] = []
        if (options.resume) {
          const waitingIndex = [...next].reverse().findIndex(
            (item) => item.role === 'assistant' && item.result?.status === 'interrupted',
          )
          if (waitingIndex >= 0) {
            const index = next.length - 1 - waitingIndex
            const waiting = next[index]
            priorEvents = waiting.process || []
            priorSections = waiting.sections?.length
              ? waiting.sections
              : (priorEvents.length
                ? [{ key: 'pre-confirm', title: '确认前执行过程', events: priorEvents }]
                : [])
            next.splice(index, 1)
          }
        }
        const sections = mergeSections(priorSections, roundSections)
        const combinedEvents = dedupeEvents([...priorEvents, ...finalProcess])
        const cleaned = next.filter((item) => !intermediateIds.has(item.id))
        const streamingIndex = cleaned.findIndex((item) => item.id === finalAssistantId)
        if (streamingIndex >= 0) {
          cleaned[streamingIndex] = {
            ...cleaned[streamingIndex],
            content: finalContent,
            result,
            process: combinedEvents,
            streamingTurn: undefined,
            ...(sections.length ? { sections } : { sections: undefined }),
          }
          return cleaned
        }
        cleaned.push({
          id: finalAssistantId, role: 'assistant', content: finalContent, result,
          process: combinedEvents, local: true,
          ...(sections.length ? { sections } : {}),
        })
        return cleaned
      })
      // 过程链路已挂到最终消息上，底部运行中块立即退场，避免收尾阶段重复闪现。
      setLiveRoundFinished(true)
      stopProcessWatch()
      if (roundInterrupted) {
        const interrupt = result.interrupts?.[0] || {}
        const state = readRun(sid)
        const approvalId = String(interrupt.approval_id || state?.approvalId || '')
        if (state) rememberRun(sid, { ...state, approvalId })
        setPendingInterrupt({ ...interrupt, approval_id: approvalId })
      } else {
        setPendingInterrupt(null)
        if (artifacts.length) setLastRunArtifacts(artifacts)
      }
      if (pid) {
        void refreshSessions(pid)
        void refreshProjectFiles(pid)
      }
    } catch (caught) {
      if (sessionIdRef.current === sid && ownsStream()) {
        const detail = (caught as Error).message || '运行失败，请重试'
        message.error(detail)
        setLiveRoundFinished(true)
        stopProcessWatch()
        await reloadSessionMessages(sid, pid)
        if (sessionIdRef.current === sid) {
          setMessages((prev) => [...prev, {
            id: newId(), role: 'system', content: `执行失败：${detail}`,
          }])
        }
      }
    } finally {
      if (ownsStream()) {
        delete streamOwnerRef.current[sid]
        if (sessionIdRef.current === sid) clearRunUi()
      }
    }
  }

  async function attachSavedRun(sid: string, pid: string) {
    const saved = readRun(sid)
    if (!saved?.runId) return
    try {
      const run = await api.getRun(saved.runId)
      if (['completed', 'cancelled', 'failed'].includes(String(run.status))) {
        forgetRun(sid)
        return
      }
      if (run.status === 'waiting_approval') {
        setPendingInterrupt({ approval_id: saved.approvalId || '' })
        return
      }
      if (sendingRef.current || sessionIdRef.current !== sid) return
      startedAtRef.current = saved.startedAt || new Date().toISOString()
      activeRunIdRef.current = saved.runId
      setActiveRunId(saved.runId)
      await runStreamWithUI(sid, pid, saved.runId, { fromStart: true })
    } catch {
      forgetRun(sid)
    }
  }

  async function loadSession(id: string) {
    setLoadingMessages(true)
    setSessionError('')
    setPendingInterrupt(null)
    setLiveTools([])
    setLastRunArtifacts([])
    try {
      const [result, events] = await Promise.all([
        api.sessionMessages(id),
        loadSessionEvents(id).catch(() => [] as AuditEvent[]),
      ])
      if (sessionIdRef.current !== id) return
      applyLoadedMessages(result.items || [], events)
      const pid = result.project_id || findSessionProject(sessionsByProject, id)?.projectId || ''
      setSessionProjectId(pid || undefined)
      sessionProjectIdRef.current = pid || undefined
      if (pid) void refreshProjectFiles(pid)
      void attachSavedRun(id, pid)
    } catch (caught) {
      if (sessionIdRef.current !== id) return
      const detail = (caught as Error).message || '会话加载失败'
      setSessionError(detail)
      setMessages([])
      // 401 已由 api 层派发统一事件回登录页；此处覆盖 404/403/网络错误等可恢复场景。
      if (caught instanceof ApiError && caught.status === 401) return
      message.error(detail)
    } finally {
      if (sessionIdRef.current === id) setLoadingMessages(false)
    }
  }

  // 路由会话切换：同一路由不重置；created→navigate 时 sessionIdRef 已同步，不重复加载。
  // 首次挂载（含刷新/直接打开带 sessionId 的链接）必须真实加载历史消息，
  // 不能因初始 sessionIdRef 已等于路由 sessionId 而跳过。
  const routeInitializedRef = useRef(false)
  useEffect(() => {
    const firstMount = !routeInitializedRef.current
    routeInitializedRef.current = true
    if (!firstMount && routeSessionId === sessionIdRef.current) return
    sessionIdRef.current = routeSessionId
    setSessionId(routeSessionId)
    setInput('')
    setAttachments([])
    setPendingInterrupt(null)
    resetProcessTracking()
    setLastRunArtifacts([])
    setSessionError('')
    clearRunUi()
    if (!routeSessionId) {
      setMessages([])
      setSessionProjectId(undefined)
      sessionProjectIdRef.current = undefined
      setLoadingMessages(false)
      return
    }
    void loadSession(routeSessionId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeSessionId])

  // 卸载时停止过程轮询与子会话轮询，避免定时器泄漏。
  useEffect(() => () => {
    if (processTimerRef.current !== null) {
      window.clearInterval(processTimerRef.current)
      processTimerRef.current = null
    }
    if (childSessionTimerRef.current !== null) {
      window.clearInterval(childSessionTimerRef.current)
      childSessionTimerRef.current = null
    }
  }, [])

  // 跨端会话同步：订阅当前会话 SSE，另一端写入/更新消息时自动重载，不打断本端发送。
  useEffect(() => {
    if (!routeSessionId || typeof EventSource === 'undefined') return undefined
    const sid = routeSessionId
    let disposed = false
    let reloadTimer: number | null = null
    let stream: EventSource | null = null

    const reloadFromServer = () => {
      if (disposed || sendingRef.current || sessionIdRef.current !== sid) return
      void reloadSessionMessages(sid, sessionProjectIdRef.current)
      const pid = sessionProjectIdRef.current
      if (pid) void refreshSessions(pid)
    }
    const scheduleReload = () => {
      if (disposed || sendingRef.current) return
      if (reloadTimer !== null) return
      reloadTimer = window.setTimeout(() => {
        reloadTimer = null
        reloadFromServer()
      }, 350)
    }
    stream = new EventSource(`/api/sessions/${encodeURIComponent(sid)}/stream`, {
      withCredentials: true,
    })
    stream.addEventListener('message', scheduleReload)
    const onVisible = () => {
      if (document.visibilityState === 'visible') reloadFromServer()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      disposed = true
      if (reloadTimer !== null) {
        window.clearTimeout(reloadTimer)
        reloadTimer = null
      }
      document.removeEventListener('visibilitychange', onVisible)
      stream?.close()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeSessionId, refreshSessions])

  async function resolveProjectId(allowCreate = true): Promise<string | null> {
    if (sessionProjectIdRef.current) return sessionProjectIdRef.current
    const current = sessionIdRef.current
    if (current) {
      const found = findSessionProject(sessionsByProject, current)
      if (found) return found.projectId
    }
    const active = projects.find((item) => item.status !== 'archived')
    if (active) return active.id
    if (!allowCreate) return null
    try {
      // 服务端懒创建默认工作区（T-12：唯一、不可删、可归档恢复）
      const ensured = await api.defaultProject()
      return ensured.project.id
    } catch (caught) {
      message.error((caught as Error).message || '创建默认工作区失败')
      return null
    }
  }

  async function send(textArg?: string) {
    const text = (textArg ?? input).trim()
    if (!text || sendingRef.current) return
    const pid = await resolveProjectId(true)
    if (!pid) return
    const project = projects.find((item) => item.id === pid)
    if (project?.status === 'archived') {
      message.warning('项目已归档，请先在项目页恢复后再继续对话')
      return
    }
    let sid = sessionIdRef.current
    if (!sid) {
      try {
        const session = await createSession(pid)
        sid = session.session_id
        sessionIdRef.current = sid
        setSessionId(sid)
        setSessionProjectId(pid)
        sessionProjectIdRef.current = pid
        setMessages([])
        navigate(`/chat/${encodeURIComponent(sid)}`, true)
      } catch (caught) {
        message.error((caught as Error).message || '创建对话失败')
        return
      }
    }
    const paths = attachments.map((item) => item.path)
    setInput('')
    setAttachments([])
    setPendingInterrupt(null)
    resetProcessTracking()
    setLastRunArtifacts([])
    setMessages((prev) => [
      ...prev,
      { id: newId(), role: 'user', content: text, attachments: paths, local: true },
    ])
    const startedAt = new Date().toISOString()
    startedAtRef.current = startedAt
    let runId = ''
    try {
      const run = await api.createRun({
        project_id: pid,
        session_id: sid,
        message: text,
        reasoning_effort: reasoningEffort === 'off' ? undefined : reasoningEffort,
        attachments: paths.length ? paths : undefined,
      })
      if (run.status === 'clarify' || run.status === 'no_match') {
        // 自动路由澄清/无可用能力：展示自然提示（不暴露内部路由/配置），不创建 Run、不扣费
        setMessages((prev) => [...prev, {
          id: newId(), role: 'notice',
          content: run.reply || '请补充说明你的需求后重试。',
        }])
        return
      }
      runId = String((run as Record<string, any>).run_id || (run as Record<string, any>).id || '')
      if (!runId) throw new Error('后端未返回运行标识')
      rememberRun(sid, { runId, startedAt })
      activeRunIdRef.current = runId
      setActiveRunId(runId)
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === 'quota_exhausted') {
        // 额度不足：展示充值引导提示，不把业务拒绝显示为系统故障，不自动下单/重复提交
        message.warning('积分不足，暂时无法继续对话')
        setMessages((prev) => [...prev, {
          id: newId(), role: 'notice',
          content: '积分不足，本次请求未创建运行任务。请前往「消费记录」充值或查看积分明细后重试。',
        }])
        return
      }
      message.error((caught as Error).message || '发送失败')
      setMessages((prev) => [...prev, {
        id: newId(), role: 'system', content: `发送失败：${(caught as Error).message || '请稍后重试'}`,
      }])
      return
    }
    await runStreamWithUI(sid, pid, runId)
  }

  async function steer(text: string) {
    const sid = sessionIdRef.current
    const runId = activeRunIdRef.current
    if (!sid || !runId) {
      void send(text)
      return
    }
    setInput('')
    try {
      const result = await api.steerRun(runId, text)
      if (result.status === 'idle') {
        void send(text)
        return
      }
      setMessages((prev) => [
        ...prev,
        { id: newId(), role: 'user', content: text, delivery: 'steered', local: true },
      ])
    } catch (caught) {
      message.error((caught as Error).message || '插话失败')
      setInput(text)
    }
  }

  function handleSend() {
    const text = input.trim()
    if (!text) return
    if (sendingRef.current) void steer(text)
    else void send(text)
  }

  async function stop() {
    const runId = activeRunIdRef.current || (sessionIdRef.current ? readRun(sessionIdRef.current)?.runId : '')
    if (!runId) return
    try {
      await api.cancelRun(runId)
    } catch (caught) {
      message.error((caught as Error).message || '停止失败，请稍后重试')
    }
  }

  async function resume(approved: boolean) {
    const sid = sessionIdRef.current
    if (!sid || !pendingInterrupt || sendingRef.current) return
    const state = readRun(sid)
    const runId = activeRunIdRef.current || state?.runId || ''
    const approvalId = String(pendingInterrupt.approval_id || state?.approvalId || '')
    if (!runId || !approvalId) {
      message.error('未找到当前确认信息，请刷新后重试')
      return
    }
    const pid = sessionProjectIdRef.current || findSessionProject(sessionsByProject, sid)?.projectId || ''
    const question = interruptText(pendingInterrupt)
    const confirmEvent = humanConfirmEvent(approved ? '确认' : '取消', question)
    // 点击确认后立即收起确认卡，把确认动作折叠进执行链路。
    setPendingInterrupt(null)
    resetProcessTracking()
    confirmEventsRef.current = [confirmEvent]
    processEventsRef.current = [confirmEvent]
    setProcessEvents([confirmEvent])
    startedAtRef.current = new Date().toISOString()
    try {
      await api.resumeRun(runId, approvalId, approved ? 'approved' : 'rejected')
    } catch (caught) {
      message.error((caught as Error).message || '提交确认失败')
      confirmEventsRef.current = []
      processEventsRef.current = []
      setProcessEvents([])
      setPendingInterrupt((prev) => prev || { approval_id: approvalId })
      return
    }
    await runStreamWithUI(sid, pid, runId, { resume: true })
  }

  async function regenerate(messageId: string) {
    const sid = sessionIdRef.current
    if (!sid || sendingRef.current || messageActionBusy) return
    const targetIndex = messages.findIndex((item) => item.id === messageId)
    if (targetIndex < 0) return
    const persisted = messages.filter((item) => item.role === 'user' || item.role === 'assistant')
    const targetPersistedIndex = persisted.findIndex((item) => item.id === messageId)
    if (targetPersistedIndex <= 0) return
    // 找到该回复对应的用户消息
    let userIndex = targetPersistedIndex - 1
    while (userIndex >= 0 && persisted[userIndex].role !== 'user') userIndex -= 1
    if (userIndex < 0) return
    const userText = persisted[userIndex].content
    setMessageActionBusy(true)
    try {
      await api.rewindSession(sid, userIndex)
      await reloadSessionMessages(sid, sessionProjectIdRef.current)
      setMessageActionBusy(false)
      await send(userText)
    } catch (caught) {
      setMessageActionBusy(false)
      message.error((caught as Error).message || '重新生成失败')
    }
  }

  async function uploadAttachFiles(fileList: FileList | null) {
    if (!fileList || !fileList.length) return
    const pid = await resolveProjectId(true)
    if (!pid) return
    setUploading(true)
    const uploaded: ProjectFile[] = []
    let failedCount = 0
    let autoIngest = false
    try {
      // 逐文件上传并逐个报错：单个失败不中断其余文件。
      for (const file of Array.from(fileList)) {
        try {
          const result = await api.uploadProjectFile(pid, file, file.name)
          if (result.file) uploaded.push(result.file)
          if (result.auto_kb) autoIngest = true
        } catch (caught) {
          failedCount += 1
          message.error(`${file.name}：${(caught as Error).message || '上传失败'}`)
        }
      }
      if (uploaded.length) {
        setAttachments((prev) => {
          const seen = new Set(prev.map((item) => item.path))
          return [...prev, ...uploaded.filter((item) => !seen.has(item.path))]
        })
        message.success(
          failedCount
            ? `已添加 ${uploaded.length} 个附件（${failedCount} 个失败）`
            : `已添加 ${uploaded.length} 个附件`,
        )
        if (autoIngest) {
          message.info('大文件已提交自动切片入库，完成后可在对话中被检索引用')
        }
        void refreshProjectFiles(pid)
      }
    } finally {
      setUploading(false)
      if (attachInputRef.current) attachInputRef.current.value = ''
    }
  }

  async function uploadToDrawer(fileList: FileList | null) {
    if (!fileList || !fileList.length) return
    const pid = sessionProjectIdRef.current
    if (!pid) return
    if (archived) {
      message.warning('项目已归档，请先恢复后再上传文件')
      return
    }
    setDrawerUploading(true)
    let okCount = 0
    let failCount = 0
    let autoIngest = false
    try {
      // 逐文件上传：单个失败不中断其余文件。
      for (const file of Array.from(fileList)) {
        try {
          const result = await api.uploadProjectFile(pid, file, file.name)
          okCount += 1
          if (result.auto_kb) autoIngest = true
        } catch (caught) {
          failCount += 1
          message.error(`${file.name}：${(caught as Error).message || '上传失败'}`)
        }
      }
      if (okCount) message.success(`已上传 ${okCount} 个文件`)
      if (autoIngest) {
        message.info('大文件已提交自动切片入库，完成后可在对话中被检索引用')
      }
      if (failCount) {
        message.warning(`${failCount} 个文件上传失败，请重试`)
      }
      await refreshProjectFiles(pid)
    } finally {
      setDrawerUploading(false)
      if (drawerInputRef.current) drawerInputRef.current.value = ''
    }
  }

  function deleteProjectFile(file: ProjectFile) {
    const pid = sessionProjectIdRef.current
    if (!pid) return
    modal.confirm({
      title: `删除文件「${file.path}」？`,
      content: '文件将移入回收站，保留期内可恢复；到期后由系统清理消费端自身数据，Core 执行记录按现有机制保留。',
      okText: '移入回收站',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteProjectFile(pid, file.path)
          message.success('文件已移入回收站')
          setAttachments((prev) => prev.filter((item) => item.path !== file.path))
          await refreshProjectFiles(pid)
        } catch (caught) {
          message.error((caught as Error).message || '删除失败')
        }
      },
    })
  }

  function openFilesDrawer() {
    setFilesOpen(true)
    const pid = sessionProjectIdRef.current
    if (pid) void refreshProjectFiles(pid, false)
  }

  function openRename() {
    if (!sessionId || !currentSession) {
      message.info('发送第一条消息后即可命名对话')
      return
    }
    setRenameValue(currentSession.title || '')
    setRenameOpen(true)
  }

  async function saveRename() {
    const sid = sessionIdRef.current
    const pid = sessionProjectIdRef.current || findSessionProject(sessionsByProject, sid || '')?.projectId
    const value = renameValue.trim()
    if (!sid || !pid) return
    if (!value) {
      message.warning('标题不能为空')
      return
    }
    try {
      await patchSession(pid, sid, { title: value })
      message.success('标题已修改')
      setRenameOpen(false)
    } catch (caught) {
      message.error((caught as Error).message || '修改失败')
    }
  }

  function openCreatedFile(file: ProjectFile) {
    const pid = sessionProjectIdRef.current
    if (!pid) return
    if (previewKind(file.path) !== 'none') setPreviewFile(file)
    else window.open(api.projectFileUrl(pid, file.path), '_blank', 'noopener,noreferrer')
  }

  function stopChildSessionWatch() {
    if (childSessionTimerRef.current !== null) {
      window.clearInterval(childSessionTimerRef.current)
      childSessionTimerRef.current = null
    }
  }

  async function loadChildSession(sessionId: string) {
    try {
      const [result, events] = await Promise.all([
        api.sessionMessages(sessionId),
        loadSessionEvents(sessionId).catch(() => [] as AuditEvent[]),
      ])
      setDelegationMessages(result.items || [])
      setDelegationEvents(events.filter((event) => PROCESS_EVENT_TYPES.has(event.event_type)))
      return events
    } catch (error) {
      message.error((error as Error).message)
      return []
    }
  }

  /** 打开 spawn_subagent 子会话；运行中每秒刷新，出现 message_out 后停止。 */
  async function openDelegationSession(sessionId: string, title: string) {
    stopChildSessionWatch()
    setDelegationSession({ id: sessionId, title })
    setDelegationMessages([])
    setDelegationEvents([])
    setDelegationLoading(true)
    const events = await loadChildSession(sessionId)
    setDelegationLoading(false)
    let finished = events.some((event) => event.event_type === 'message_out')
    if (!finished) {
      childSessionTimerRef.current = window.setInterval(() => {
        void (async () => {
          const next = await loadChildSession(sessionId)
          if (next.some((event) => event.event_type === 'message_out')) {
            finished = true
            stopChildSessionWatch()
          }
        })()
      }, 1000)
    }
  }

  const recentConversations = useMemo(() => {
    const all: Array<{ session: ProjectSession; projectId: string }> = []
    for (const [projectId, sessions] of Object.entries(sessionsByProject)) {
      for (const session of sessions) all.push({ session, projectId })
    }
    all.sort((a, b) => String(b.session.updated_at || '').localeCompare(String(a.session.updated_at || '')))
    return all.slice(0, 3)
  }, [sessionsByProject])

  const lastAssistantId = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index].role === 'assistant') return messages[index].id
    }
    return ''
  }, [messages])

  function renderComposer(hero: boolean) {
    const canSend = input.trim().length > 0 && !uploading
    return (
      <div className={hero ? 'cq-home-composer' : 'cq-composer-wrap'}>
        <div className="cq-composer">
          {attachments.length > 0 && (
            <div className="cq-composer-attachments">
              {attachments.map((file) => (
                <span className="cq-attach-chip" key={file.path} title={file.path}>
                  <PaperClipOutlined />
                  <span className="cq-attach-chip-name">{file.path.split('/').pop() || file.path}</span>
                  <CloseOutlined
                    style={{ cursor: 'pointer' }}
                    onClick={() => setAttachments((prev) => prev.filter((item) => item.path !== file.path))}
                  />
                </span>
              ))}
            </div>
          )}
          <textarea
            ref={textareaRef}
            className="cq-composer-input"
            value={input}
            rows={hero ? 3 : 1}
            placeholder={sending ? '输入内容将作为插话发送到当前任务…' : '描述你的学习问题或任务，例如：帮我讲解这道二次函数题…'}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                handleSend()
              }
            }}
          />
          <div className="cq-composer-toolbar">
            <div className="cq-composer-left">
              <Tooltip title="添加附件（上传到当前项目）">
                <button
                  type="button"
                  className="cq-composer-icon-btn"
                  disabled={uploading}
                  onClick={() => attachInputRef.current?.click()}
                >
                  <PaperClipOutlined />
                  {uploading ? '上传中…' : '附件'}
                </button>
              </Tooltip>
              <input
                ref={attachInputRef}
                type="file"
                multiple
                style={{ display: 'none' }}
                onChange={(event) => void uploadAttachFiles(event.target.files)}
              />
              <Select
                size="small"
                variant="borderless"
                value={reasoningEffort}
                options={REASONING_OPTIONS}
                onChange={(value) => setReasoningEffort(value)}
                style={{ width: 128 }}
                popupMatchSelectWidth={false}
              />
              {model?.model && (
                <Tooltip title={`平台当前模型：${model.model}`}>
                  <span className="cq-pill is-muted">自动匹配能力</span>
                </Tooltip>
              )}
            </div>
            <div className="cq-composer-right">
              {sending && (
                <button type="button" className="cq-stop-btn" onClick={() => void stop()}>
                  <StopOutlined />
                  &nbsp;停止
                </button>
              )}
              <button
                type="button"
                className="cq-send-btn"
                title={sending ? '插话发送' : '发送（Enter）'}
                aria-label={sending ? '插话发送' : '发送'}
                disabled={!canSend}
                onClick={handleSend}
              >
                <ArrowUpOutlined />
              </button>
            </div>
          </div>
        </div>
        {!hero && (
          <div className="cq-composer-hint">
            Enter 发送 · Shift + Enter 换行{sending ? ' · 运行中发送将插话到当前任务' : ''}
          </div>
        )}
      </div>
    )
  }

  function renderMessageFileCards(item: UiMessage, isLastAssistant: boolean) {
    const pid = sessionProjectId
    if (!pid || item.role !== 'assistant') return null
    const cards = producedFiles(
      item.content,
      projectFiles,
      isLastAssistant ? lastRunArtifacts : (item.artifacts || []),
    )
    if (!cards.length) return null
    return (
      <div className="cq-artifact-list">
        {cards.map((file) => (
          <button
            type="button"
            className="cq-artifact-card"
            key={file.path}
            title={file.path}
            onClick={() => openCreatedFile(file)}
          >
            <FileOutlined />
            <span>{file.path.split('/').pop() || file.path}</span>
            {file.size > 0 && <span className="cq-artifact-size">{fileSize(file.size)}</span>}
          </button>
        ))}
      </div>
    )
  }

  const isHome = !sessionId

  return (
    <>
      {isHome ? (
        <div className="cq-home">
          <div className="cq-home-mark-layer">
            <WelcomeMark />
          </div>
          <div className="cq-home-inner">
            <h1 className="cq-home-title">今天想学点什么？</h1>
            <p className="cq-home-sub">
              直接描述你的问题或学习任务，知题 AI 会按你的年级自动匹配合适的讲解与资料。
            </p>
            {renderComposer(true)}
          </div>
          {recentConversations.length > 0 && (
            <div className="cq-home-recent">
              <div className="cq-home-recent-title">最近对话</div>
              <div className="cq-home-recent-list">
                {recentConversations.map(({ session }) => (
                  <button
                    type="button"
                    key={session.session_id}
                    className="cq-home-recent-item"
                    onClick={() => navigate(`/chat/${encodeURIComponent(session.session_id)}`)}
                  >
                    <span>{session.title || '未命名对话'}</span>
                    <span className="cq-artifact-size" style={{ marginLeft: 'auto' }}>
                      {formatTitleDate(session.updated_at)}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="cq-chat-page">
          <header className="cq-chat-header">
            <div className="cq-chat-header-left">
              <h1 className="cq-chat-header-title" title="点击修改标题" onClick={openRename}>
                {sessionTitle}
              </h1>
              {archived && <span className="cq-pill is-warning">项目已归档</span>}
            </div>
            <div className="cq-chat-header-actions">
              <Tooltip title="查看当前项目文件">
                <Button
                  type="text"
                  icon={<FolderOpenOutlined />}
                  disabled={!sessionProjectId}
                  onClick={openFilesDrawer}
                >
                  项目文件
                </Button>
              </Tooltip>
              <Button type="text" icon={<PlusOutlined />} onClick={() => navigate('/')}>
                新建对话
              </Button>
            </div>
          </header>

          <div className="cq-chat-body">
            <div className="cq-chat-scroll">
              {loadingMessages ? (
                <div className="cq-chat-loading"><Spin description="正在加载对话…" /></div>
              ) : sessionError ? (
                <div className="cq-empty-box">
                  <div className="cq-empty-title">无法加载对话</div>
                  <div className="cq-empty-desc">
                    {sessionError}
                    <br />
                    会话可能已被删除、无权访问或网络暂时不可用。
                  </div>
                  <div className="cq-row">
                    <Button onClick={() => sessionIdRef.current && void loadSession(sessionIdRef.current)}>
                      重试
                    </Button>
                    <Button type="primary" onClick={() => navigate('/')}>返回首页</Button>
                  </div>
                </div>
              ) : messages.length === 0 && !sending ? (
                <div className="cq-chat-empty">
                  <WelcomeMark />
                  <div className="cq-empty-title">开始你的第一轮提问</div>
                  <div className="cq-empty-desc">在下方输入问题，知题 AI 会按你的年级匹配讲解方式。</div>
                </div>
              ) : messages.map((item) => {
                if (item.role === 'notice') {
                  return <div className="cq-msg-notice" key={item.id}>{item.content}</div>
                }
                if (item.role === 'system') {
                  return <div className="cq-msg-system" key={item.id}>{item.content}</div>
                }
                if (item.role === 'user') {
                  return (
                    <div className="cq-msg-row is-user" key={item.id}>
                      <div className={`cq-msg-user-bubble${item.delivery === 'steered' ? ' is-steered' : ''}`}>
                        {item.content}
                      </div>
                      {item.attachments && item.attachments.length > 0 && (
                        <div className="cq-msg-attachments">
                          {item.attachments.map((name) => (
                            <span className="cq-attach-chip" key={name}>
                              <PaperClipOutlined />
                              <span className="cq-attach-chip-name">{name.split('/').pop() || name}</span>
                            </span>
                          ))}
                        </div>
                      )}
                      <div className="cq-msg-meta-actions">
                        <CopyAction text={item.content} />
                      </div>
                    </div>
                  )
                }
                const isStreaming = Boolean(item.streamingTurn)
                const isLastAssistant = item.id === lastAssistantId
                const processBlock = renderMessageProcess(item)
                return (
                  <div className="cq-msg-row is-assistant" key={item.id}>
                    {processBlock}
                    {(item.content || isStreaming) && (
                      <div className="cq-markdown">
                        <Markdown components={{ pre: CodeBlock }}>{item.content}</Markdown>
                        {isStreaming && <span className="cq-stream-cursor" />}
                      </div>
                    )}
                    {renderMessageFileCards(item, isLastAssistant)}
                    {!isStreaming && item.content && !item.meta?.intermediate && (
                      <div className="cq-msg-meta-actions">
                        <CopyAction text={item.content} />
                        {isLastAssistant && (
                          <Tooltip title="回退到该轮提问并重新生成">
                            <Button
                              type="text"
                              size="small"
                              className="cq-copy-action"
                              icon={<ReloadOutlined />}
                              loading={messageActionBusy}
                              disabled={sending || messageActionBusy || item.result?.status === 'interrupted'}
                              onClick={() => void regenerate(item.id)}
                            >
                              重新生成
                            </Button>
                          </Tooltip>
                        )}
                      </div>
                    )}
                  </div>
                )
              })}

              {sending && !liveRoundFinished && !liveStreaming && (
                <div className="cq-running-dock">
                  <ProcessBlock
                    events={processEvents}
                    liveTools={liveTools}
                    running
                    elapsed={elapsed}
                    activeTool={activeToolLabel}
                    onOpenSession={(id, title) => void openDelegationSession(id, title)}
                  />
                </div>
              )}

              {pendingInterrupt && (
                <div className="cq-approval-card">
                  <div className="cq-approval-title">需要你的确认</div>
                  <div className="cq-approval-desc">{interruptText(pendingInterrupt)}</div>
                  <div className="cq-approval-actions">
                    <Button type="primary" onClick={() => void resume(true)}>确认执行</Button>
                    <Button onClick={() => void resume(false)}>取消</Button>
                  </div>
                </div>
              )}
            </div>
          </div>

          {renderComposer(false)}
        </div>
      )}

      <Drawer
        title="项目文件"
        open={filesOpen}
        onClose={() => setFilesOpen(false)}
        width={420}
        destroyOnHidden
      >
        <div className="cq-row-between" style={{ marginBottom: 12 }}>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={filesLoading}
            onClick={() => sessionProjectId && void refreshProjectFiles(sessionProjectId, false)}
          >
            刷新
          </Button>
          <Button
            size="small"
            type="primary"
            icon={<UploadOutlined />}
            loading={drawerUploading}
            disabled={!sessionProjectId || archived}
            onClick={() => drawerInputRef.current?.click()}
          >
            上传文件
          </Button>
          <input
            ref={drawerInputRef}
            type="file"
            multiple
            style={{ display: 'none' }}
            onChange={(event) => void uploadToDrawer(event.target.files)}
          />
        </div>
        {!sessionProjectId ? (
          <div className="cq-empty-box"><div className="cq-empty-desc">当前对话尚未关联项目</div></div>
        ) : filesLoading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : filesError ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">文件加载失败</div>
            <div className="cq-empty-desc">{filesError}</div>
            <Button onClick={() => void refreshProjectFiles(sessionProjectId, false)}>重试</Button>
          </div>
        ) : projectFiles.length === 0 ? (
          <div className="cq-empty-box">
            <FileOutlined className="cq-empty-icon" />
            <div className="cq-empty-title">暂无文件</div>
            <div className="cq-empty-desc">上传资料或在对话中让 AI 生成文档。</div>
          </div>
        ) : (
          <div className="cq-file-list">
            {projectFiles.map((file) => (
              <div className="cq-file-row" key={file.path}>
                <FileOutlined className="cq-file-icon" />
                <div className="cq-file-main">
                  <div className="cq-file-name" title={file.path}>{file.path}</div>
                  <div className="cq-file-meta">{fileSize(file.size)}</div>
                </div>
                <div className="cq-file-actions">
                  {previewKind(file.path) !== 'none' && (
                    <Tooltip title="预览">
                      <Button
                        type="text"
                        size="small"
                        icon={<EyeOutlined />}
                        aria-label={`预览 ${file.path}`}
                        onClick={() => setPreviewFile(file)}
                      />
                    </Tooltip>
                  )}
                  <Tooltip title="下载">
                    <Button
                      type="text"
                      size="small"
                      icon={<DownloadOutlined />}
                      aria-label={`下载 ${file.path}`}
                      href={api.projectFileUrl(sessionProjectId, file.path)}
                    />
                  </Tooltip>
                  <Tooltip title="删除">
                    <Button
                      type="text"
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      aria-label={`删除 ${file.path}`}
                      onClick={() => deleteProjectFile(file)}
                    />
                  </Tooltip>
                </div>
              </div>
            ))}
          </div>
        )}
      </Drawer>

      {previewFile && sessionProjectId && (
        <FilePreviewModal
          projectId={sessionProjectId}
          file={previewFile}
          onClose={() => setPreviewFile(null)}
        />
      )}

      <Modal
        title="修改对话标题"
        open={renameOpen}
        onCancel={() => setRenameOpen(false)}
        onOk={() => void saveRename()}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
      >
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-session-title-input">标题</label>
          <div className="cq-login-input">
            <input
              id="cq-session-title-input"
              autoFocus
              value={renameValue}
              maxLength={60}
              onChange={(event) => setRenameValue(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') void saveRename()
              }}
            />
          </div>
        </div>
      </Modal>

      <Modal
        title={delegationSession?.title || '子智能体会话'}
        open={Boolean(delegationSession)}
        onCancel={() => {
          stopChildSessionWatch()
          setDelegationSession(null)
        }}
        footer={null}
        width={720}
        destroyOnHidden
      >
        {delegationLoading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : delegationMessages.length === 0 && delegationEvents.length === 0 ? (
          <div className="cq-empty-box">
            <div className="cq-empty-desc">暂无子会话内容</div>
          </div>
        ) : (
          <div className="cq-delegation">
            {delegationEvents.length > 0 && (
              <ProcessBlock events={delegationEvents} sections={undefined} />
            )}
            {delegationMessages.map((item, index) => (
              <div
                className={`cq-msg-row${item.role === 'user' ? ' is-user' : ' is-assistant'}`}
                key={item.id || `child-${index}`}
              >
                {item.role === 'user' ? (
                  <div className="cq-msg-user-bubble">{item.content}</div>
                ) : (
                  <div className="cq-markdown">
                    <Markdown components={{ pre: CodeBlock }}>{item.content}</Markdown>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Modal>
    </>
  )
}
