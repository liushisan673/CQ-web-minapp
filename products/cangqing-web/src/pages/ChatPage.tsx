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
  type RunStreamHandlers,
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
  toolEventKey,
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
} from '../types'
import { findSessionProject, useWorkspace } from '../workspace'

const HISTORY_EVENT_TYPES = [
  'message_in', 'message_out', 'model_call', 'tool_call', 'model_thought',
  'delegation', 'permission_denied', 'human_confirm',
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
      return diff || a.index - b.index
    })
  const result = new Map<number, AuditEvent[]>()
  for (const { event } of sorted) {
    if (!PROCESS_EVENT_TYPES.has(event.event_type)) continue
    const rawTurn = event.payload?.turn
    const turn = rawTurn !== undefined && rawTurn !== null && Number.isFinite(Number(rawTurn))
      ? Math.max(0, Number(rawTurn))
      : 0
    const list = result.get(turn)
    if (list) list.push(event)
    else result.set(turn, [event])
  }
  return result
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
  if (leftover.length) sections.push({ key: 'final', title: '输出过程', events: leftover })
  return sections.length ? sections : undefined
}

function restoreMessageProcesses(items: SessionMessage[], events: AuditEvent[]): SessionMessage[] {
  const byRound = new Map<string, AuditEvent[]>()
  for (const event of events) {
    if (!PROCESS_EVENT_TYPES.has(event.event_type)) continue
    const roundId = String(event.payload?.round_id || '')
    if (!roundId) continue
    const list = byRound.get(roundId)
    if (list) list.push(event)
    else byRound.set(roundId, [event])
  }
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
      const sections = buildRoundSections(item.process || [], segmentsByRound.get(roundId) || [])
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
  const [streamingMessageId, setStreamingMessageId] = useState<string | null>(null)
  const streamingMessageIdRef = useRef<string | null>(null)
  const streamOwnerRef = useRef<Record<string, string>>({})
  const startedAtRef = useRef<string>('')
  const [elapsed, setElapsed] = useState(0)
  /** 流式增量按动画帧合批：delta 先入缓冲，rAF 回调一次性追加，避免逐 token 重渲染。 */
  const deltaBufferRef = useRef('')
  const deltaFrameRef = useRef<number | null>(null)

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
      process: item.process,
      sections: item.sections,
      attachments: (item.meta?.attachments || [])
        .map((att) => String(att?.name || '').trim())
        .filter(Boolean),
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

  function createStreamingMessage(): string {
    if (streamingMessageIdRef.current) return streamingMessageIdRef.current
    const mid = newId()
    streamingMessageIdRef.current = mid
    setStreamingMessageId(mid)
    setMessages((prev) => [
      ...prev,
      { id: mid, role: 'assistant', content: '', streaming: true, local: true },
    ])
    return mid
  }

  /** 把缓冲中的增量一次性追加到当前流式消息（rAF 回调或终态前手动调用）。 */
  function flushDeltaBuffer() {
    deltaFrameRef.current = null
    const mid = streamingMessageIdRef.current
    const chunk = deltaBufferRef.current
    deltaBufferRef.current = ''
    if (!mid || !chunk) return
    setMessages((prev) => prev.map((item) => (
      item.id === mid ? { ...item, content: item.content + chunk } : item
    )))
  }

  function appendDelta(delta: string) {
    deltaBufferRef.current += delta
    if (deltaFrameRef.current === null) {
      deltaFrameRef.current = window.requestAnimationFrame(flushDeltaBuffer)
    }
  }

  /** 取消挂起的 rAF 并丢弃缓冲（终态后会重新拉取落库消息，无需保留）。 */
  function cancelDeltaBuffer() {
    if (deltaFrameRef.current !== null) {
      window.cancelAnimationFrame(deltaFrameRef.current)
      deltaFrameRef.current = null
    }
    deltaBufferRef.current = ''
  }

  function applyLiveToolEvent(phase: 'started' | 'finished', data: Record<string, any>) {
    const callId = toolEventKey(data)
    if (!callId) return
    const tool = String(data.tool || '')
    const argsPreview = data.args_preview ? String(data.args_preview) : ''
    const rawTurn = Number(data.turn)
    const turn = Number.isFinite(rawTurn) && rawTurn > 0 ? rawTurn : undefined
    createStreamingMessage()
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

  function buildHandlers(
    sid: string,
    token: string,
  ): RunStreamHandlers {
    return {
      onDelta: (delta) => {
        if (sessionIdRef.current !== sid || streamOwnerRef.current[sid] !== token) return
        createStreamingMessage()
        appendDelta(delta)
      },
      onToolEvent: (phase, data) => {
        if (sessionIdRef.current !== sid || streamOwnerRef.current[sid] !== token) return
        applyLiveToolEvent(phase, data)
      },
    }
  }

  function clearRunUi() {
    cancelDeltaBuffer()
    sendingRef.current = false
    setSending(false)
    setActiveRunId('')
    activeRunIdRef.current = ''
    setLiveTools([])
    streamingMessageIdRef.current = null
    setStreamingMessageId(null)
  }

  async function finalizeRun(
    sid: string,
    pid: string,
    result: ChatResult,
    token: string,
  ) {
    // 终态前先同步刷出缓冲增量；随后整段消息会被落库数据覆盖。
    if (deltaFrameRef.current !== null) {
      window.cancelAnimationFrame(deltaFrameRef.current)
      deltaFrameRef.current = null
    }
    flushDeltaBuffer()
    if (sessionIdRef.current !== sid || streamOwnerRef.current[sid] !== token) {
      if (pid) void refreshSessions(pid)
      return
    }
    if (result.status === 'interrupted') {
      const interrupt = result.interrupts?.[0] || {}
      const state = readRun(sid)
      const approvalId = String(interrupt.approval_id || state?.approvalId || '')
      if (state) rememberRun(sid, { ...state, approvalId })
      await reloadSessionMessages(sid, pid)
      if (sessionIdRef.current === sid) {
        setPendingInterrupt({ ...interrupt, approval_id: approvalId })
      }
      return
    }
    if (result.status === 'cancelled') {
      await reloadSessionMessages(sid, pid)
      if (sessionIdRef.current === sid) {
        setMessages((prev) => [...prev, { id: newId(), role: 'notice', content: '已停止本轮生成' }])
      }
      return
    }
    const artifacts = ((result.meta?.core_artifacts as Array<Record<string, any>> | undefined) || [])
      .map(toProjectFile)
      .filter((item): item is ProjectFile => Boolean(item))
    await reloadSessionMessages(sid, pid)
    if (sessionIdRef.current === sid) {
      setLastRunArtifacts(artifacts)
    }
    if (pid) {
      void refreshSessions(pid)
      void refreshProjectFiles(pid)
    }
  }

  async function runStreamWithUI(sid: string, pid: string, runId: string, fromStart = false) {
    const token = newId()
    streamOwnerRef.current[sid] = token
    sendingRef.current = true
    setSending(true)
    setActiveRunId(runId)
    activeRunIdRef.current = runId
    if (!startedAtRef.current) startedAtRef.current = new Date().toISOString()
    try {
      const result = await streamRunEvents(
        sid,
        runId,
        buildHandlers(sid, token),
        fromStart ? { fromStart: true } : undefined,
      )
      await finalizeRun(sid, pid, result, token)
    } catch (caught) {
      if (sessionIdRef.current === sid && streamOwnerRef.current[sid] === token) {
        const detail = (caught as Error).message || '运行失败，请重试'
        message.error(detail)
        await reloadSessionMessages(sid, pid)
        if (sessionIdRef.current === sid) {
          setMessages((prev) => [...prev, {
            id: newId(), role: 'system', content: `执行失败：${detail}`,
          }])
        }
      }
    } finally {
      if (streamOwnerRef.current[sid] === token) {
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
      await runStreamWithUI(sid, pid, saved.runId, true)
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
    setLiveTools([])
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

  // 卸载时取消挂起的 rAF 回调，避免操作已卸载组件。
  useEffect(() => () => {
    if (deltaFrameRef.current !== null) {
      window.cancelAnimationFrame(deltaFrameRef.current)
      deltaFrameRef.current = null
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
    setLiveTools([])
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
    if (!sid || !pendingInterrupt) return
    const state = readRun(sid)
    const runId = activeRunIdRef.current || state?.runId || ''
    const approvalId = String(pendingInterrupt.approval_id || state?.approvalId || '')
    if (!runId || !approvalId) {
      message.error('未找到当前确认信息，请刷新后重试')
      return
    }
    const pid = sessionProjectIdRef.current || findSessionProject(sessionsByProject, sid)?.projectId || ''
    setPendingInterrupt(null)
    startedAtRef.current = new Date().toISOString()
    try {
      await api.resumeRun(runId, approvalId, approved ? 'approved' : 'rejected')
    } catch (caught) {
      message.error((caught as Error).message || '提交确认失败')
      setPendingInterrupt((prev) => prev || { approval_id: approvalId })
      return
    }
    await runStreamWithUI(sid, pid, runId)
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
                const isStreaming = Boolean(item.streaming)
                const isLastAssistant = item.id === lastAssistantId
                const hasProcess = Boolean(
                  (item.process && item.process.length > 0)
                  || (isStreaming && sending && streamingMessageId === item.id),
                )
                return (
                  <div className="cq-msg-row is-assistant" key={item.id}>
                    {hasProcess && (
                      <ProcessBlock
                        events={item.process || []}
                        sections={item.sections}
                        liveTools={isStreaming ? liveTools : undefined}
                        running={isStreaming && sending}
                        elapsed={isStreaming ? elapsed : undefined}
                        answering={Boolean(isStreaming && item.content)}
                      />
                    )}
                    {(item.content || isStreaming) && (
                      <div className="cq-markdown">
                        <Markdown components={{ pre: CodeBlock }}>{item.content}</Markdown>
                        {isStreaming && <span className="cq-stream-cursor" />}
                      </div>
                    )}
                    {renderMessageFileCards(item, isLastAssistant)}
                    {!isStreaming && item.content && (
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
                              disabled={sending || messageActionBusy}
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

              {sending && !streamingMessageId && (
                <div className="cq-running-dock">
                  <ProcessBlock
                    events={[]}
                    liveTools={liveTools}
                    running
                    elapsed={elapsed}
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
    </>
  )
}
