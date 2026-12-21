import { Fragment, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { Markdown, WelcomeMark } from '@cangqing/ui-core'
import {
  AppstoreOutlined,
  ArrowUpOutlined,
  AuditOutlined,
  BranchesOutlined,
  CaretDownOutlined,
  CaretRightOutlined,
  CheckSquareOutlined,
  ClockCircleOutlined,
  CloseOutlined,
  CopyOutlined,
  DeleteOutlined,
  DesktopOutlined,
  DownloadOutlined,
  DownOutlined,
  CaretUpOutlined,
  EditOutlined,
  ExclamationCircleOutlined,
  EyeOutlined,
  DiffOutlined,
  FileOutlined,
  FolderOpenOutlined,
  FolderOutlined,
  FormOutlined,
  HistoryOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  MessageOutlined,
  MoonOutlined,
  MoreOutlined,
  PaperClipOutlined,
  PlusOutlined,
  PushpinOutlined,
  ReloadOutlined,
  RobotOutlined,
  SearchOutlined,
  SettingOutlined,
  StopOutlined,
  SunOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  UploadOutlined,
  UserOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import {
  Alert,
  App,
  AutoComplete,
  Button,
  Drawer,
  Dropdown,
  Form,
  Input,
  Modal,
  Popover,
  Progress,
  Select,
  Slider,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Typography,
  Upload,
} from 'antd'
import type { MenuProps } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { api } from '../api'
import type {
  AuditEvent,
  ChannelSessionItem,
  ChatResult,
  DirectoryUser,
  Employee,
  LicenseStatus,
  MeResponse,
  ModelProvider,
  ModelStatus,
  ProjectChangeItem,
  ProjectChangeSet,
  ProjectDiff,
  ProjectFile,
  ProjectFileHistoryItem,
  ProjectFileVersion,
  ProjectInfo,
  ProjectRevision,
  ProjectRevisionItem,
  ProjectTimelineEvent,
  RestorePreview,
  ProjectMember,
  ProjectSession,
  ProcessSection,
  SessionMessage,
  SessionMessageMeta,
  TeamRun,
  TeamTask,
  UsageSummary,
} from '../types'
import MyBotsModal from '../MyBotsModal'
import DiffView from '../DiffView'
import ProcessBlock, {
  PROCESS_EVENT_TYPES,
  humanConfirmEvent,
  toolEventKey,
  toolLabel,
} from '../ProcessBlock'
import type { LiveTool } from '../ProcessBlock'

// 项目未选默认智能体时，后端回落到内置通用助手（员工管理「导入内置演示包」）。
const DEFAULT_EMPLOYEE_ID = 'general-assistant'
// 文件树单层默认展示数量：超出后折叠为「显示全部」，避免项目文件多时一次性渲染过长
const FILE_TREE_PAGE_SIZE = 20
// 历史记录弹窗按文件列表每页条数
const FILE_HISTORY_PAGE_SIZE = 10

// 主工作区外部会话（P1 只读镜像）：分页大小、侧栏轮询间隔与已读标记前缀。
const EXTERNAL_PAGE_SIZE = 50
const EXTERNAL_REFRESH_MS = 15000
const EXTERNAL_READ_PREFIX = 'cq:ext-read:'

interface UiMessage {
  id: string
  role: 'user' | 'assistant' | 'system' | 'notice'
  content: string
  attachments?: string[]
  result?: ChatResult
  process?: AuditEvent[]
  /** 中间输出段：执行链路展示在文字下方（最终回答仍在文字上方）。 */
  chainBelow?: boolean
  delivery?: 'steered'  // steer 注入：已送达，等待当前回合消费
  streamingTurn?: number
  /** 当前流式段（轮次）开始时间：用于按段显示耗时，避免后续轮次沿用整轮计时。 */
  startedAt?: string
  /** 一级执行链路内折叠的二级分段（每段对应一段中间输出及其步骤）。 */
  sections?: ProcessSection[]
  meta?: SessionMessageMeta
  createdAt?: string
  local?: boolean
}

/** 外部渠道会话标题：有标题用标题，否则回退「平台 · 单聊/群聊 · chat_id 短码」。 */
function externalSessionTitle(
  session: ChannelSessionItem,
  platformLabel: string,
): string {
  const title = String(session.title || '').trim()
  if (title) return title
  const chatType = session.chat_type === 'group' ? '群聊' : '单聊'
  const short = String(session.chat_id || '').slice(0, 8)
  return [platformLabel, chatType, short].filter(Boolean).join(' · ')
}

const INTERNAL_SESSION_CHANNELS = new Set(['subagent', 'team'])

/** 是否为渠道来源会话（来源只是会话标签；内部 team/subagent 不参与用户会话列表）。 */
function isChannelSession(session: { channel?: string | null }): boolean {
  const channel = String(session.channel || '').trim().toLowerCase()
  return Boolean(channel) && channel !== 'web' && !INTERNAL_SESSION_CHANNELS.has(channel)
}

function channelItemFromSession(session: ProjectSession): ChannelSessionItem {
  return {
    id: session.session_id,
    employee_id: session.employee_id,
    channel: session.channel || '',
    chat_id: session.chat_id || '',
    user_id: session.user_id || '',
    project_id: session.project_id || '',
    title: session.title,
    account_id: session.account_id || '',
    chat_type: session.chat_type || '',
    created_at: session.created_at,
    updated_at: session.updated_at,
  }
}

interface ActiveChat {
  projectId: string
  sessionId: string
  startedAt: string
  /** 回合 id（当前以 startedAt 作为幂等键，文档 4.7 R5） */
  roundId?: string
}

/**
 * 运行终态判定（docs/42 §4.7 R1）：message_out 是一轮结束的权威信号。
 * 兼容旧数据：没有 message_out 时，用 startedAt 之后出现 assistant 消息兜底。
 */
function isRoundFinished(
  events: AuditEvent[],
  messages: SessionMessage[],
  startedAt: string,
): boolean {
  if (events.some((event) => event.event_type === 'message_out' && event.ts >= startedAt)) {
    return true
  }
  return messages.some((item) => (
    item.role === 'assistant' && Boolean(item.created_at) && item.created_at! >= startedAt
  ))
}

function readActiveChat(): ActiveChat | null {
  try {
    const raw = localStorage.getItem('cq:active-chat')
    return raw ? JSON.parse(raw) as ActiveChat : null
  } catch {
    return null
  }
}

interface LastWorkspaceView {
  projectId: string
  sessionId?: string
  updatedAt?: string
}

/** 上次选中的项目/会话（刷新后恢复现场，运行中回合仍由 cq:active-chat 优先）。 */
function readLastView(): LastWorkspaceView | null {
  try {
    const raw = localStorage.getItem('cq:last-view')
    return raw ? JSON.parse(raw) as LastWorkspaceView : null
  } catch {
    return null
  }
}

function writeLastView(view: LastWorkspaceView) {
  try {
    localStorage.setItem('cq:last-view', JSON.stringify(view))
  } catch {
    // localStorage 不可用时不做记忆，仅影响刷新恢复
  }
}

function externalReadMark(id: string): string {
  try {
    return localStorage.getItem(`${EXTERNAL_READ_PREFIX}${id}`) || ''
  } catch {
    return ''
  }
}

function markExternalSessionRead(id: string, timestamp: string) {
  try {
    localStorage.setItem(`${EXTERNAL_READ_PREFIX}${id}`, timestamp)
  } catch {
    // localStorage 不可用时仅不记录已读标记
  }
}

function isExternalUnread(item: ChannelSessionItem): boolean {
  const updated = Date.parse(item.updated_at || '')
  if (!Number.isFinite(updated)) return false
  const read = Date.parse(externalReadMark(item.id))
  return !Number.isFinite(read) || updated > read
}

function readDraft(key: string): string {
  if (!key) return ''
  try {
    return localStorage.getItem(key) || ''
  } catch {
    return ''
  }
}

function saveDraft(key: string, value: string) {
  if (!key) return
  try {
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch {
    // localStorage 不可用时草稿仅本会话生效
  }
}

function newId() {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function interruptText(interrupt: Record<string, any> | null): string {
  if (!interrupt) return ''
  return interrupt.question || interrupt.message || `员工请求人工确认`
}

function fileSize(size: number) {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

const FINAL_DOC_EXT = new Set(['docx', 'xlsx', 'pptx', 'pdf'])
const MENTIONED_FILE_RE = /[\w\u4e00-\u9fa5（）()\-./]+\.(?:docx|xlsx|pptx|pdf|md|png|jpe?g|txt|csv|py|json|svg|sh|sql|ts|tsx|js|jsx|html|css|yaml|yml)/gi

function fileExt(path: string) {
  const name = path.split('/').pop() || path
  const index = name.lastIndexOf('.')
  return index > 0 ? name.slice(index + 1).toLowerCase() : ''
}

function producedFiles(content: string, files: ProjectFile[], artifacts: any[] = []): ProjectFile[] {
  const artifactFiles: ProjectFile[] = artifacts
    .filter((item) => item?.path)
    .map((item) => ({
      path: String(item.path), size: Number(item.size) || 0,
      sha256: item.sha256 || '', content_type: item.content_type || '',
    }))
  const resolve = (raw: string) => {
    const match = (item: ProjectFile) =>
      item.path === raw || item.path.endsWith(`/${raw}`) || raw.endsWith(`/${item.path}`)
    return files.find(match) || artifactFiles.find(match)
  }
  const found: ProjectFile[] = []
  const seen = new Set<string>()
  const push = (file?: ProjectFile) => {
    if (!file || seen.has(file.path)) return
    seen.add(file.path)
    found.push(file)
  }
  // 1) 正文明确提到的文件全部保留（用户直接要脚本时也能看到）。
  const matches = content.match(MENTIONED_FILE_RE) || []
  for (const raw of matches) push(resolve(raw.replace(/^[./]+/, '')))
  // 2) 正文没提到的只兜底展示 Office/PDF 交付格式，隐藏脚本、SVG、JSON 等中间产物。
  for (const file of artifactFiles) {
    if (FINAL_DOC_EXT.has(fileExt(file.path))) push(file)
  }
  return found
}

// 会话执行链路加载：过程事件 + 历史兜底匹配所需的起止边界事件。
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

/**
 * 按审计事件 payload.turn（0-based）归组，返回 1-based 轮次 → 事件列表
 * （与 SSE model_delta 的 turn 口径对齐）。缺 turn 的旧事件/辅助事件
 * 归入最近出现的轮次，避免位置切片导致的整体错位。
 */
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

/** 一级执行链路内的二级分段：每段以某段中间输出为标题，挂该轮次步骤。 */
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

const TEXT_PREVIEW_EXT = new Set([
  'md', 'markdown', 'txt', 'log', 'csv', 'json', 'yaml', 'yml',
  'py', 'ts', 'tsx', 'js', 'jsx', 'html', 'css', 'sql', 'ini',
  'toml', 'xml', 'sh',
])
const IMAGE_PREVIEW_EXT = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg'])

function previewKind(path: string): 'pdf' | 'markdown' | 'text' | 'image' | 'none' {
  const ext = path.split('.').pop()?.toLowerCase() || ''
  if (ext === 'pdf') return 'pdf'
  if (ext === 'md' || ext === 'markdown') return 'markdown'
  if (IMAGE_PREVIEW_EXT.has(ext)) return 'image'
  if (TEXT_PREVIEW_EXT.has(ext)) return 'text'
  return 'none'
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // 非安全上下文继续走 execCommand 兜底
  }
  try {
    const el = document.createElement('textarea')
    el.value = text
    el.style.position = 'fixed'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(el)
    return ok
  } catch {
    return false
  }
}

function extractText(node: unknown): string {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractText).join('')
  if (typeof node === 'object' && 'props' in (node as Record<string, any>)) {
    return extractText((node as any).props?.children)
  }
  return ''
}

function CopyAction({ text, label = '复制' }: { text: string; label?: string }) {
  const { message } = App.useApp()
  return (
    <Button
      type="text"
      size="small"
      className="cq-copy-action"
      icon={<CopyOutlined />}
      onClick={() => {
        void copyText(text).then((ok) =>
          ok ? message.success('已复制') : message.error('复制失败'),
        )
      }}
    >
      {label}
    </Button>
  )
}

/** 助手 markdown 代码块：语言标签 + 独立复制按钮（docs/41）。 */
function CodeBlock({ children }: { children?: ReactNode }) {
  const code = extractText(children)
  const first = Array.isArray(children) ? children[0] : children
  const className = first && typeof first === 'object' && 'props' in (first as Record<string, any>)
    ? String((first as any).props?.className || '')
    : ''
  const language = className.match(/language-([\w-]+)/)?.[1] || ''
  return (
    <div className="cq-code-block">
      <div className="cq-code-head">
        <span>{language || 'code'}</span>
        <CopyAction text={code} label="复制代码" />
      </div>
      <pre>{children}</pre>
    </div>
  )
}

/** 工作区文件预览弹层：md/pdf/txt/图片；docx/xlsx/pptx 提示下载（docs/41）。 */
function FilePreviewModal({
  projectId,
  file,
  onClose,
}: {
  projectId: string
  file: ProjectFile | null
  onClose: () => void
}) {
  const { message } = App.useApp()
  const [text, setText] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const kind = file ? previewKind(file.path) : 'none'

  useEffect(() => {
    if (!file || (kind !== 'markdown' && kind !== 'text')) {
      setText('')
      setError('')
      return
    }
    let cancelled = false
    setLoading(true)
    setError('')
    void api
      .projectFileText(projectId, file.path)
      .then((result) => {
        if (!cancelled) setText(result.text)
      })
      .catch((err) => {
        if (cancelled) return
        const detail = (err as Error).message
        setError(detail)
        message.error(detail)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [projectId, file, kind])

  return (
    <Modal
      title={file ? `${file.path.split('/').pop()} · ${fileSize(file.size)}` : '文件预览'}
      open={Boolean(file)}
      onCancel={onClose}
      footer={null}
      width={880}
      destroyOnHidden
    >
      {!file ? null : kind === 'pdf' ? (
        <iframe
          className="cq-preview-frame"
          src={api.projectFileUrl(projectId, file.path, true)}
          title={file.path}
        />
      ) : kind === 'image' ? (
        <div className="cq-preview-image">
          <img src={api.projectFileUrl(projectId, file.path, true)} alt={file.path} />
        </div>
      ) : kind === 'markdown' || kind === 'text' ? (
        loading ? (
          <div className="cq-preview-loading">
            <Spin size="small" />
            <span>正在读取…</span>
          </div>
        ) : error ? (
          <Alert type="error" showIcon message="无法预览" description={error} />
        ) : kind === 'markdown' ? (
          <div className="cq-markdown cq-preview-body">
            <Markdown components={{ pre: CodeBlock }}>
              {text}
            </Markdown>
          </div>
        ) : (
          <pre className="cq-preview-text">{text}</pre>
        )
      ) : (
        <div className="cq-preview-unsupported">
          <FileOutlined />
          <p>该类型暂不支持在线预览，请下载后查看。</p>
          <Button href={api.projectFileUrl(projectId, file.path)} icon={<DownloadOutlined />}>
            下载文件
          </Button>
        </div>
      )}
    </Modal>
  )
}

/** 历史版本预览弹层：支持 md/txt/pdf/图片，其他类型提示下载。 */
function VersionPreviewModal({
  projectId,
  target,
  onClose,
  onCleaned,
}: {
  projectId: string
  target: { versionId: string; path: string; revisionNo?: number | null } | null
  onClose: () => void
  onCleaned?: (target: { versionId: string; path: string; revisionNo?: number | null }) => void
}) {
  const { message } = App.useApp()
  const [text, setText] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const kind = target ? previewKind(target.path) : 'none'

  useEffect(() => {
    if (!target || (kind !== 'markdown' && kind !== 'text')) {
      setText('')
      setError('')
      return
    }
    let cancelled = false
    setLoading(true)
    setError('')
    void api
      .projectFileVersionText(projectId, target.versionId)
      .then((result) => {
        if (!cancelled) setText(result.text)
      })
      .catch((err) => {
        if (cancelled) return
        const detail = (err as Error).message
        if (detail.includes('已被清理') || detail.includes('版本不存在')) {
          setError('版本文件已被清理')
          onClose()
          onCleaned?.(target)
          return
        }
        setError(detail)
        message.error(detail)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [projectId, target, kind])

  const inlineUrl = target ? api.projectFileVersionInlineUrl(projectId, target.versionId) : ''
  const title = target
    ? `${target.path.split('/').pop()}${target.revisionNo ? ` · V${target.revisionNo}` : ' · 历史版本'}`
    : '版本预览'

  return (
    <Modal
      title={title}
      open={Boolean(target)}
      onCancel={onClose}
      footer={null}
      width={860}
      destroyOnHidden
    >
      {!target ? null : kind === 'pdf' ? (
        <iframe className="cq-preview-frame" src={inlineUrl} title={target.path} />
      ) : kind === 'image' ? (
        <div className="cq-preview-image">
          <img src={inlineUrl} alt={target.path} />
        </div>
      ) : kind === 'markdown' || kind === 'text' ? (
        loading ? (
          <div className="cq-preview-loading">
            <Spin size="small" />
            <span>正在读取…</span>
          </div>
        ) : error ? (
          <Alert type="error" showIcon message="无法预览" description={error} />
        ) : kind === 'markdown' ? (
          <div className="cq-markdown cq-preview-body">
            <Markdown components={{ pre: CodeBlock }}>{text}</Markdown>
          </div>
        ) : (
          <pre className="cq-preview-text">{text}</pre>
        )
      ) : (
        <div className="cq-preview-unsupported">
          <FileOutlined />
          <p>该类型暂不支持在线预览，请下载后查看。</p>
          <Button href={api.projectFileVersionUrl(projectId, target.versionId)} icon={<DownloadOutlined />}>
            下载版本
          </Button>
        </div>
      )}
    </Modal>
  )
}

interface FsNode {
  name: string
  path: string
  isDir: boolean
  children: FsNode[]
  size?: number
}

function buildFileTree(files: ProjectFile[]): FsNode {
  const root: FsNode = { name: '', path: '', isDir: true, children: [] }
  for (const file of files) {
    const parts = file.path.split('/').filter(Boolean)
    let node = root
    parts.forEach((part, index) => {
      const isFile = index === parts.length - 1
      let child = node.children.find((item) => item.name === part && item.isDir !== isFile)
      if (!child) {
        child = {
          name: part,
          path: parts.slice(0, index + 1).join('/'),
          isDir: !isFile,
          children: [],
          size: isFile ? file.size : undefined,
        }
        node.children.push(child)
      }
      node = child
    })
  }
  const sort = (node: FsNode) => {
    node.children.sort((a, b) => Number(b.isDir) - Number(a.isDir) || a.name.localeCompare(b.name))
    node.children.forEach(sort)
  }
  sort(root)
  return root
}

function countTreeFiles(node: FsNode): number {
  if (!node.isDir) return 1
  return node.children.reduce((total, child) => total + countTreeFiles(child), 0)
}

function collectDirPaths(node: FsNode, acc: string[] = []): string[] {
  if (node.isDir && node.path) acc.push(node.path)
  node.children.forEach((child) => collectDirPaths(child, acc))
  return acc
}

function filterFileTree(node: FsNode, query: string): FsNode | null {
  const needle = query.trim().toLowerCase()
  if (!needle) return node
  if (node.isDir && node.path && node.name.toLowerCase().includes(needle)) {
    return node
  }
  if (!node.isDir) {
    return node.name.toLowerCase().includes(needle) || node.path.toLowerCase().includes(needle)
      ? node
      : null
  }
  const children = node.children
    .map((child) => filterFileTree(child, needle))
    .filter((child): child is FsNode => Boolean(child))
  if (children.length === 0) return null
  return { ...node, children }
}

const REASONING_OPTIONS = [
  { value: 'auto', label: '自动' },
  { value: 'off', label: '关闭' },
  { value: 'low', label: '低' },
  { value: 'medium', label: '中' },
  { value: 'high', label: '高' },
  { value: 'max', label: '最高' },
]

const REASONING_LABELS: Record<string, string> = Object.fromEntries(
  REASONING_OPTIONS.map((item) => [item.value, item.label]),
)

export default function ChatPage({
  onViewAudit,
  me,
  license,
  model,
  theme,
  onToggleTheme,
  onEnterAdmin,
  onOpenSchedules,
  onOpenSessions,
  onLogout,
}: {
  onViewAudit: (sessionId?: string) => void
  me: MeResponse | null
  license: LicenseStatus | null
  model: ModelStatus | null
  theme: 'light' | 'dark'
  onToggleTheme: () => void
  onEnterAdmin: () => void
  onOpenSchedules: () => void
  onOpenSessions: () => void
  onLogout: () => void
}) {
  const { message, modal } = App.useApp()
  const [employees, setEmployees] = useState<Employee[]>([])
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [showArchived, setShowArchived] = useState(false)
  const [projectId, setProjectId] = useState<string | undefined>()
  const [sessionsByProject, setSessionsByProject] = useState<Record<string, ProjectSession[]>>({})
  const [externalSessions, setExternalSessions] = useState<ChannelSessionItem[]>([])
  const [externalTotal, setExternalTotal] = useState(0)
  const externalLimitRef = useRef(EXTERNAL_PAGE_SIZE)
  const [externalLoading, setExternalLoading] = useState(false)
  const [externalGroupOpen, setExternalGroupOpen] = useState(true)
  const [activeExternalSession, setActiveExternalSession] = useState<ChannelSessionItem | null>(null)
  const [channelLabels, setChannelLabels] = useState<Record<string, string>>({})
  const [expanded, setExpanded] = useState<Record<string, boolean>>(() => {
    try {
      const raw = localStorage.getItem('cq:tree-expanded')
      const parsed = raw ? JSON.parse(raw) : null
      return parsed && typeof parsed === 'object' ? parsed as Record<string, boolean> : {}
    } catch {
      return {}
    }
  })
  const [sideCollapsed, setSideCollapsed] = useState(
    () => localStorage.getItem('cq:side-collapsed') === '1',
  )
  // docs/38 阶段 A：运行中的会话可继续输入，消息先进待发送队列（按会话隔离）
  const [queueBySession, setQueueBySession] = useState<Record<string, string[]>>(() => {
    const out: Record<string, string[]> = {}
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i)
        if (key && key.startsWith('cq:pending:')) {
          const sid = key.slice('cq:pending:'.length)
          const raw = JSON.parse(localStorage.getItem(key) || '[]')
          if (Array.isArray(raw)) out[sid] = raw.filter((x) => typeof x === 'string')
        }
      }
    } catch {
      // 损坏的队列数据直接忽略
    }
    return out
  })
  const sessionIdRef = useRef<string | undefined>(undefined)
  const deepLinkRef = useRef<{ projectId?: string; sessionId?: string }>({})
  const preferWebSessionRef = useRef(false)
  const coreRecoveryRef = useRef<Map<string, Promise<void>>>(new Map())
  const toggleSide = (collapsed: boolean) => {
    setSideCollapsed(collapsed)
    try {
      localStorage.setItem('cq:side-collapsed', collapsed ? '1' : '0')
    } catch {
      // localStorage 不可用时仅本会话生效
    }
  }
  useEffect(() => {
    try {
      localStorage.setItem('cq:tree-expanded', JSON.stringify(expanded))
    } catch {
      // localStorage 不可用时展开状态仅本会话生效
    }
  }, [expanded])
  const [sessionId, setSessionId] = useState<string | undefined>()
  const [messages, setMessages] = useState<UiMessage[]>([])
  const messagesRef = useRef<UiMessage[]>([])
  useEffect(() => {
    messagesRef.current = messages
  }, [messages])
  const [files, setFiles] = useState<ProjectFile[]>([])
  const [input, setInput] = useState('')
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null)
  const [editingContent, setEditingContent] = useState('')
  const [messageActionBusy, setMessageActionBusy] = useState(false)
  const [sendingSessionId, setSendingSessionId] = useState<string | undefined>()
  const [runningSessionIds, setRunningSessionIds] = useState<Set<string>>(() => new Set())
  const sending = Boolean(sessionId && sendingSessionId === sessionId)
  const sendingRef = useRef(false)
  const sendingSessionIdRef = useRef<string | undefined>(undefined)
  /** 会话当前 UI 流归属：离开再进入时新恢复流接管，避免旧流与新流重复写入消息。 */
  const streamOwnerRef = useRef<Record<string, string>>({})
  /** 各运行中会话本轮的 startedAt（切走再切回时用于补全过程链路）。 */
  const runningStartedAtRef = useRef<Record<string, string>>({})
  // 本页直接发起、SSE 仍由 sendDirect/resume 持有的会话；用于区分刷新恢复，避免重复接流。
  const directSendingRef = useRef<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [booting, setBooting] = useState(true)
  const [pendingInterrupt, setPendingInterrupt] = useState<Record<string, any> | null>(null)
  const [projectOpen, setProjectOpen] = useState(false)
  const [myBotsOpen, setMyBotsOpen] = useState(false)
  const [workspaceOpen, setWorkspaceOpen] = useState(false)
  const [fileExpanded, setFileExpanded] = useState<Record<string, boolean>>({})
  const [fileShowAll, setFileShowAll] = useState<Record<string, boolean>>({})
  const [fileQuery, setFileQuery] = useState('')
  const expandDeliverablesRef = useRef(false)
  const [previewFile, setPreviewFile] = useState<ProjectFile | null>(null)
  const [versionPreview, setVersionPreview] = useState<
    { versionId: string; path: string; revisionNo?: number | null } | null
  >(null)
  const [versionDeleteBusy, setVersionDeleteBusy] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [usage, setUsage] = useState<UsageSummary | null>(null)
  const [uploading, setUploading] = useState(false)
  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [modelValue, setModelValue] = useState<string>('')
  const [modelSaving, setModelSaving] = useState(false)
  const [attachments, setAttachments] = useState<ProjectFile[]>([])
  const [dragging, setDragging] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [versionsOpen, setVersionsOpen] = useState(false)
  const [versions, setVersions] = useState<ProjectFileVersion[]>([])
  const [legacyVersions, setLegacyVersions] = useState<ProjectFileVersion[]>([])
  const [versionFile, setVersionFile] = useState('')
  const [versionFileMeta, setVersionFileMeta] = useState<ProjectFile | null>(null)
  const [openChanges, setOpenChanges] = useState<ProjectChangeSet[]>([])
  const [changeDockOpen, setChangeDockOpen] = useState(false)
  const [changeSetDetails, setChangeSetDetails] = useState<Record<string, ProjectChangeSet>>({})
  const [reviewChange, setReviewChange] = useState<ProjectChangeSet | null>(null)
  const [reviewFileId, setReviewFileId] = useState('')
  const [reviewDiff, setReviewDiff] = useState<ProjectDiff | null>(null)
  const [reviewBusy, setReviewBusy] = useState(false)
  const [historyChanges, setHistoryChanges] = useState<ProjectChangeSet[]>([])
  const [historyOpen, setHistoryOpen] = useState(false)
  const [historyLoading, setHistoryLoading] = useState(false)
  const [historyTab, setHistoryTab] = useState<'files' | 'revisions' | 'timeline'>('files')
  const [historyView, setHistoryView] = useState<
    { type: 'list' } | { type: 'file'; fileId: string; path: string }
  >({ type: 'list' })
  const [historyFilter, setHistoryFilter] = useState('all')
  const [historyTimeline, setHistoryTimeline] = useState<ProjectTimelineEvent[]>([])
  const [historyTimelineCursor, setHistoryTimelineCursor] = useState<string | null>(null)
  const [historyTimelineHasMore, setHistoryTimelineHasMore] = useState(false)
  const [historyTimelineLoading, setHistoryTimelineLoading] = useState(false)
  const [fileHistoryItems, setFileHistoryItems] = useState<ProjectFileHistoryItem[]>([])
  const [fileHistoryTotal, setFileHistoryTotal] = useState(0)
  const [fileHistoryPage, setFileHistoryPage] = useState(1)
  const [fileHistoryQuery, setFileHistoryQuery] = useState('')
  const [fileHistoryLoading, setFileHistoryLoading] = useState(false)
  const [fileHistoryExpanded, setFileHistoryExpanded] = useState<Record<string, boolean>>({})
  const [fileHistoryVersions, setFileHistoryVersions] = useState<Record<string, ProjectFileVersion[]>>({})
  const [compareFrom, setCompareFrom] = useState('')
  const [compareTo, setCompareTo] = useState('')
  const [versionDiff, setVersionDiff] = useState<ProjectDiff | null>(null)
  const [compareBusy, setCompareBusy] = useState(false)
  const [tagFilter, setTagFilter] = useState('')
  const [tagEditVersion, setTagEditVersion] = useState('')
  const [newTagName, setNewTagName] = useState('')
  const [tagBusy, setTagBusy] = useState(false)
  const [timeline, setTimeline] = useState<ProjectTimelineEvent[]>([])
  const [timelineCursor, setTimelineCursor] = useState<string | null>(null)
  const [timelineHasMore, setTimelineHasMore] = useState(false)
  const [revisions, setRevisions] = useState<ProjectRevision[]>([])
  const [revisionsCursor, setRevisionsCursor] = useState<string | null>(null)
  const [revisionItems, setRevisionItems] = useState<Record<string, ProjectRevisionItem[]>>({})
  const [restoreTarget, setRestoreTarget] = useState<{
    revision: ProjectRevision; preview: RestorePreview;
  } | null>(null)
  const [restoreDetail, setRestoreDetail] = useState<{
    action: string; items: ProjectRevisionItem[]; cursor: string | null; hasMore: boolean;
  } | null>(null)
  const [restoreBusy, setRestoreBusy] = useState(false)
  const [settingsProjectId, setSettingsProjectId] = useState<string | undefined>()
  const [members, setMembers] = useState<ProjectMember[]>([])
  const [directoryUsers, setDirectoryUsers] = useState<DirectoryUser[]>([])
  const [memberName, setMemberName] = useState('')
  const [memberRole, setMemberRole] = useState('member')
  const [settingsForm] = Form.useForm()
  const [teamOpen, setTeamOpen] = useState(false)
  const [teamText, setTeamText] = useState('')
  const [teamLoading, setTeamLoading] = useState(false)
  const [processEvents, setProcessEvents] = useState<AuditEvent[]>([])
  const [liveRoundFinished, setLiveRoundFinished] = useState(false)
  const [liveTools, setLiveTools] = useState<LiveTool[]>([])
  const [externalRunning, setExternalRunning] = useState(false)
  const processEventsRef = useRef<AuditEvent[]>([])
  const rawProcessEventsRef = useRef<AuditEvent[]>([])
  const processSeenRef = useRef<Set<string>>(new Set())
  const processCursorRef = useRef<string | null>(null)
  const externalRunningRef = useRef('')
  const externalFinishTimerRef = useRef<number | null>(null)
  const confirmEventsRef = useRef<AuditEvent[]>([])
  const processTimerRef = useRef<number | null>(null)
  const fileTimerRef = useRef<number | null>(null)
  const fileRefreshingRef = useRef(false)
  const fileProjectRef = useRef('')
  const fileRefreshQueuedRef = useRef(false)
  const fileEventCursorRef = useRef('')
  const childSessionTimerRef = useRef<number | null>(null)
  const [filesUpdatedAt, setFilesUpdatedAt] = useState('')
  const [activeChat, setActiveChat] = useState<ActiveChat | null>(() => readActiveChat())
  const [teamSpecIds, setTeamSpecIds] = useState<string[]>([])
  const [teamResult, setTeamResult] = useState<TeamRun | null>(null)
  const [teamProcessOpen, setTeamProcessOpen] = useState(true)
  const [taskSessionOpen, setTaskSessionOpen] = useState(false)
  const [taskSessionTask, setTaskSessionTask] = useState<TeamTask | null>(null)
  const [taskSessionMessages, setTaskSessionMessages] = useState<SessionMessage[]>([])
  const [taskSessionEvents, setTaskSessionEvents] = useState<AuditEvent[]>([])
  const [delegationSession, setDelegationSession] = useState<{ id: string; title: string } | null>(null)
  const [teamHistory, setTeamHistory] = useState<TeamRun[]>([])
  const [teamEnabled, setTeamEnabled] = useState(true)
  const [reasoningEffort, setReasoningEffort] = useState<string>(() => localStorage.getItem('cq:reasoning') || 'auto')
  const [modelPanelOpen, setModelPanelOpen] = useState(false)
  const [autoTeam, setAutoTeam] = useState(false)
  const sendLockRef = useRef(false)
  const watchRunRef = useRef('')
  const [mentionOpen, setMentionOpen] = useState(false)
  const [mentionQuery, setMentionQuery] = useState('')
  const [mentionIndex, setMentionIndex] = useState(0)
  const [mentionAt, setMentionAt] = useState(-1)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const [presetOpen, setPresetOpen] = useState(false)
  const [presetIds, setPresetIds] = useState<string[]>([])
  const [presetCaps, setPresetCaps] = useState<Record<string, string>>({})
  const [presetLoading, setPresetLoading] = useState(false)
  const [form] = Form.useForm()
  const [elapsed, setElapsed] = useState(0)
  const [sideSearchOpen, setSideSearchOpen] = useState(false)
  const [sideSearch, setSideSearch] = useState('')
  const [readerSize, setReaderSize] = useState(() => Number(localStorage.getItem('cq:reader-size')) || 15)
  const [readerLeading, setReaderLeading] = useState(() => Number(localStorage.getItem('cq:reader-leading')) || 1.75)
  const boxRef = useRef<HTMLDivElement>(null)

  const project = projects.find((item) => item.id === projectId)
  const projectRole = project?.role || (
    me?.user?.can_manage || project?.owner_id === me?.user?.username ? 'owner' : 'viewer'
  )
  const projectArchived = project?.status === 'archived'
  const projectReadOnly = projectRole === 'viewer' || projectArchived
  const projectViewer = projectRole === 'viewer'
  const projectOwner = projectRole === 'owner' || Boolean(me?.user?.can_manage)
  const employee = employees.find((item) => item.employee_id === project?.employee_id)

  function platformLabel(channel?: string | null): string {
    const name = String(channel || '').trim()
    if (!name) return '外部渠道'
    return channelLabels[name] || name
  }

  // 当前对话上下文：外部会话与项目会话共用同一套消息区与输入框，
  // 仅头部会话标签、绑定项目能力、数据来源不同。
  const isExternalChat = Boolean(activeExternalSession)
  const boundExternalProject = activeExternalSession?.project_id
    ? projects.find((item) => item.id === activeExternalSession.project_id)
    : undefined
  const chatProject = isExternalChat ? boundExternalProject : project
  const chatEmployee = isExternalChat
    ? employees.find((item) => item.employee_id === activeExternalSession?.employee_id)
    : employee
  const chatReadOnly = isExternalChat ? false : projectReadOnly
  const externalPlatformLabel = activeExternalSession
    ? platformLabel(activeExternalSession.channel)
    : ''
  const externalStreamRef = useRef<EventSource | null>(null)
  const activeExternalRef = useRef<ChannelSessionItem | null>(null)
  const externalPendingUserRef = useRef<{ id: string; content: string } | null>(null)
  const externalPendingAssistantRef = useRef<{ id: string } | null>(null)

  // 待发送队列读写（localStorage 按会话持久化，刷新不丢）。
  // 全部走函数式更新 + ref 镜像：发送中入队/回合结束补发都读最新值。
  const queueRef = useRef<Record<string, string[]>>(queueBySession)
  const persistQueue = (sid: string, items: string[]) => {
    try {
      if (items.length === 0) localStorage.removeItem(`cq:pending:${sid}`)
      else localStorage.setItem(`cq:pending:${sid}`, JSON.stringify(items))
    } catch {
      // 存储不可用时队列仅本页有效
    }
  }
  const setQueue = (sid: string, items: string[]) => {
    queueRef.current = { ...queueRef.current, [sid]: items }
    setQueueBySession(queueRef.current)
    persistQueue(sid, items)
  }
  const enqueuePending = (sid: string, text: string) => {
    const items = [...(queueRef.current[sid] || []), text]
    queueRef.current = { ...queueRef.current, [sid]: items }
    setQueueBySession(queueRef.current)
    persistQueue(sid, items)
  }
  const pendingQueue = sessionId ? queueBySession[sessionId] || [] : []

  // 追踪最新会话 id：回合结束后判断用户是否切走了会话
  useEffect(() => {
    sessionIdRef.current = sessionId
  }, [sessionId])

  // 输入草稿按会话隔离落盘：切会话各留各的，刷新不丢。
  const draftKey = sessionId
    ? `cq:draft:${sessionId}`
    : projectId
      ? `cq:draft:project:${projectId}`
      : ''
  const draftRef = useRef<{ key: string; value: string }>({ key: '', value: '' })

  // 会话切换：先保存旧会话草稿，再恢复新会话草稿。
  useEffect(() => {
    const prev = draftRef.current
    if (prev.key === draftKey) return
    saveDraft(prev.key, prev.value)
    const next = readDraft(draftKey)
    draftRef.current = { key: draftKey, value: next }
    setInput(next)
  }, [draftKey])

  // 输入变化：写入当前会话草稿（清空即删除）。
  useEffect(() => {
    const draft = draftRef.current
    if (!draft.key || draft.value === input) return
    draft.value = input
    saveDraft(draft.key, input)
  }, [input])

  // 记住上次选中的项目/会话（所有来源会话统一按 session_id 记录），刷新后回到同一处。
  useEffect(() => {
    if (!projectId) return
    // 会话尚未恢复（undefined）时不覆盖同项目的已有记录，否则刷新恢复会丢会话
    if (!sessionId && readLastView()?.projectId === projectId) return
    writeLastView({
      projectId,
      sessionId: sessionId || undefined,
      updatedAt: new Date().toISOString(),
    })
  }, [projectId, sessionId])

  function markSending(id: string | undefined, active: boolean) {
    sendingRef.current = active
    sendingSessionIdRef.current = active ? id : undefined
    setSendingSessionId(active ? id : undefined)
  }

  /** 左侧会话列表的运行中标识（独立于当前正在查看的会话）。 */
  function markSessionRunning(id: string | undefined, active: boolean) {
    if (!id) return
    setRunningSessionIds((prev) => {
      if (active && prev.has(id)) return prev
      if (!active && !prev.has(id)) return prev
      const next = new Set(prev)
      if (active) next.add(id)
      else next.delete(id)
      return next
    })
  }

  function closeExternalStream() {
    externalStreamRef.current?.close()
    externalStreamRef.current = null
  }

  function clearExternalWatch() {
    if (externalFinishTimerRef.current !== null) {
      window.clearTimeout(externalFinishTimerRef.current)
      externalFinishTimerRef.current = null
    }
    if (externalRunningRef.current) {
      externalRunningRef.current = ''
      setExternalRunning(false)
    }
  }

  function beginExternalWatch(extId: string, startedAt?: string) {
    if (externalFinishTimerRef.current !== null) {
      window.clearTimeout(externalFinishTimerRef.current)
      externalFinishTimerRef.current = null
    }
    externalRunningRef.current = extId
    setExternalRunning(true)
    resetProcessTracking()
    startProcessWatch(extId, startedAt)
  }

  function scheduleExternalFinish(extId: string) {
    if (externalRunningRef.current !== extId) return
    if (externalFinishTimerRef.current !== null) return
    // 等一次审计轮询把 message_out 收齐，再把执行链路挂到最终助手消息上。
    externalFinishTimerRef.current = window.setTimeout(() => {
      externalFinishTimerRef.current = null
      if (externalRunningRef.current !== extId) return
      stopProcessWatch()
      externalRunningRef.current = ''
      setExternalRunning(false)
      const events = processEventsRef.current
      setMessages((prev) => {
        for (let index = prev.length - 1; index >= 0; index -= 1) {
          if (prev[index].role !== 'assistant') continue
          const next = [...prev]
          const current = next[index]
          const hasProcess = Boolean(current.process && current.process.length > 0)
          next[index] = {
            ...current,
            process: hasProcess ? current.process : events,
            streamingTurn: undefined,
          }
          return next
        }
        return prev
      })
      const boundProject = activeExternalRef.current?.project_id
      if (boundProject) void refreshProjectMeta(boundProject)
    }, 1200)
  }

  function leaveExternalSession() {
    activeExternalRef.current = null
    closeExternalStream()
    clearExternalWatch()
    resetProcessTracking()
    externalPendingUserRef.current = null
    externalPendingAssistantRef.current = null
    setActiveExternalSession(null)
  }

  function activateProject(targetId: string) {
    const wasExternal = Boolean(activeExternalRef.current)
    if (wasExternal) {
      preferWebSessionRef.current = true
      leaveExternalSession()
    }
    setExpanded((prev) => ({ ...prev, [targetId]: true }))
    if (targetId === projectId) {
      if (wasExternal) void loadProject(targetId)
    } else {
      setProjectId(targetId)
    }
  }

  function mergeExternalEvent(extId: string, raw: Record<string, unknown>) {
    const content = String(raw.content ?? '')
    const createdAt = raw.created_at ? String(raw.created_at) : undefined
    const meta = raw.meta && typeof raw.meta === 'object'
      ? raw.meta as SessionMessageMeta
      : undefined
    const attachments = Array.isArray(meta?.attachments) ? meta!.attachments : []
    if (!content && attachments.length === 0) return
    const id = String(raw.id || `${createdAt || Date.now()}-${Math.random()}`)
    const role = String(raw.role || 'assistant')
    // 外部渠道入口的一轮：用户消息到达即开始轮询执行链路，助手最终消息到达收尾。
    if (role === 'user' && meta?.entry === 'channel' && !sendingRef.current) {
      beginExternalWatch(extId, createdAt)
    }
    if (role === 'assistant' && meta?.streaming !== true) {
      scheduleExternalFinish(extId)
    }
    const externalStreaming = role === 'assistant' && externalRunningRef.current === extId
    setMessages((prev) => {
      const existingIndex = prev.findIndex((each) => each.id === id)
      if (existingIndex >= 0) {
        const existing = prev[existingIndex]
        const sameMeta = JSON.stringify(existing.meta || {}) === JSON.stringify(meta || {})
        if (existing.content === content && sameMeta) return prev
        const next = [...prev]
        next[existingIndex] = {
          ...existing,
          content,
          meta: meta ?? existing.meta,
          createdAt: existing.createdAt || createdAt,
          ...(externalStreaming ? { streamingTurn: existing.streamingTurn || 1 } : {}),
        }
        return next
      }
      if (role === 'user') {
        const pending = externalPendingUserRef.current
        if (pending && meta?.entry !== 'channel' && content.trim() === pending.content.trim()) {
          const index = prev.findIndex((each) => each.id === pending.id)
          if (index >= 0) {
            externalPendingUserRef.current = null
            const next = [...prev]
            next[index] = {
              ...next[index], id, content, createdAt, meta, local: false,
            }
            return next
          }
        }
      }
      if (role === 'assistant') {
        const pending = externalPendingAssistantRef.current
        if (pending && meta?.entry !== 'channel') {
          const index = prev.findIndex((each) => each.id === pending.id)
          if (index >= 0) {
            if (sendingRef.current) return prev
            const localText = prev[index].content.trim()
            if (!localText || localText === content.trim()) {
              externalPendingAssistantRef.current = null
              const next = [...prev]
              next[index] = {
                ...next[index], id, content, createdAt, meta, local: false,
              }
              return next
            }
          }
        }
      }
      const mappedRole: UiMessage['role'] = role === 'user'
        ? 'user'
        : role === 'assistant' ? 'assistant' : 'system'
      return [...prev, {
        id, role: mappedRole, content, createdAt, meta,
        ...(externalStreaming ? { streamingTurn: 1 } : {}),
      }]
    })
    markExternalSessionRead(extId, createdAt || new Date().toISOString())
  }
  const activeEmployees = useMemo(
    () => employees.filter((item) => item.status === 'active'),
    [employees],
  )
  const mentionCandidates = useMemo(() => {
    const query = mentionQuery.trim().toLowerCase()
    return activeEmployees
      .filter((item) => item.employee_id !== chatEmployee?.employee_id)
      .filter((item) => !query
        || item.name.toLowerCase().includes(query)
        || item.employee_id.toLowerCase().includes(query))
      .slice(0, 8)
  }, [activeEmployees, mentionQuery, chatEmployee?.employee_id])
  const fileRoot = useMemo(() => buildFileTree(files), [files])
  const fileByPath = useMemo(
    () => new Map(files.map((file) => [file.path, file])),
    [files],
  )
  const displayFileRoot = useMemo(() => {
    const query = fileQuery.trim()
    if (!query) return fileRoot
    return filterFileTree(fileRoot, query) || { name: '', path: '', isDir: true, children: [] }
  }, [fileRoot, fileQuery])
  useEffect(() => {
    if (workspaceOpen) expandDeliverablesRef.current = true
  }, [workspaceOpen])
  useEffect(() => {
    if (!workspaceOpen) return
    const force = expandDeliverablesRef.current
    expandDeliverablesRef.current = false
    setFileExpanded((prev) => {
      const next = { ...prev }
      let changed = false
      const walk = (node: FsNode) => {
        if (node.isDir && node.name === '交付' && (force || next[node.path] === undefined)) {
          if (next[node.path] !== true) {
            next[node.path] = true
            changed = true
          }
        }
        node.children.forEach(walk)
      }
      walk(fileRoot)
      return changed ? next : prev
    })
  }, [workspaceOpen, fileRoot])
  useEffect(() => {
    if (!workspaceOpen) {
      setFileQuery('')
      setFileShowAll({})
    }
  }, [workspaceOpen])
  const externalProjectIds = useMemo(
    () => new Set(projects.map((item) => item.id)),
    [projects],
  )
  const externalByProject = useMemo(() => {
    const map: Record<string, ChannelSessionItem[]> = {}
    for (const item of externalSessions) {
      if (item.project_id && externalProjectIds.has(item.project_id)) {
        (map[item.project_id] ||= []).push(item)
      }
    }
    return map
  }, [externalSessions, externalProjectIds])
  const unboundExternalSessions = useMemo(
    () => externalSessions.filter(
      (item) => !item.project_id || !externalProjectIds.has(item.project_id),
    ),
    [externalSessions, externalProjectIds],
  )
  const modelOptions = useMemo(
    () =>
      providers.flatMap((provider) =>
        provider.models.map((name) => ({
          label: `${provider.name} / ${name}`,
          value: `${provider.id}::${name}`,
        })),
      ),
    [providers],
  )
  const activeToolLabel = useMemo(() => {
    if (!sending && !externalRunning) return ''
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
  }, [processEvents, liveTools, sending, externalRunning])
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

  const openChangeDetailKey = useMemo(
    () => openChanges.map((cs) => `${cs.id}:${cs.updated_at || ''}:${cs.status || ''}`).join('|'),
    [openChanges],
  )
  useEffect(() => {
    if (!changeDockOpen) return
    const targetProjectId = chatProject?.id
    if (!targetProjectId || openChanges.length === 0) return
    let cancelled = false
    void (async () => {
      const results = await Promise.all(
        openChanges.map((cs) => api.projectChangeDetail(targetProjectId, cs.id).catch(() => null)),
      )
      if (cancelled) return
      const map: Record<string, ProjectChangeSet> = {}
      for (const detail of results) {
        if (detail) map[detail.id] = detail
      }
      setChangeSetDetails(map)
    })()
    return () => {
      cancelled = true
    }
  }, [changeDockOpen, chatProject?.id, openChangeDetailKey])

  // 项目切换时收起文件变更浮层，避免残留上一个项目的展开状态
  useEffect(() => {
    setChangeDockOpen(false)
    setChangeSetDetails({})
  }, [projectId])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const params = new URLSearchParams(window.location.hash.split('?', 2)[1] || '')
        const linkedProject = params.get('project') || undefined
        const linkedSession = params.get('session') || undefined
        deepLinkRef.current = {
          projectId: linkedProject,
          sessionId: linkedSession,
        }
        const [employeeResult, projectResult] = await Promise.all([
          api.employees(),
          api.projects(Boolean(linkedProject)),
        ])
        if (cancelled) return
        setEmployees(employeeResult.items)
        setProjects(projectResult.items)
        const linkedProjectInfo = projectResult.items.find((item) => item.id === linkedProject)
        // 恢复优先级：深链 > 运行中回合的项目 > 上次查看的项目 > 列表首个
        // （具体会话选择在 loadProject 内按 projectSessions 恢复，渠道来源会话同样处理）
        const runningChat = readActiveChat()
        const lastView = readLastView()
        const rememberedProjectId = runningChat?.projectId || lastView?.projectId
        const rememberedProject = rememberedProjectId
          ? projectResult.items.find((item) => item.id === rememberedProjectId)
          : undefined
        const initialProject = linkedProjectInfo || rememberedProject || projectResult.items[0]
        if (linkedProjectInfo?.status === 'archived') setShowArchived(true)
        if (initialProject) {
          setProjectId(initialProject.id)
          // 合并已持久化的展开态，不覆盖用户上次展开的其他项目
          setExpanded((prev) => (
            prev[initialProject.id] === undefined
              ? { ...prev, [initialProject.id]: true }
              : prev
          ))
        }
      } catch (error) {
        if (!cancelled) message.error((error as Error).message)
      } finally {
        if (!cancelled) setBooting(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (activeExternalRef.current) return
    if (!projectId) {
      setSessionId(undefined)
      setMessages([])
      setFiles([])
      return
    }
    void loadProject(projectId)
  }, [projectId])

  // 外部会话：与项目会话共用消息区/输入框；历史走同一 REST，实时更新走 per-session SSE。
  useEffect(() => {
    activeExternalRef.current = activeExternalSession
    closeExternalStream()
    clearExternalWatch()
    externalPendingUserRef.current = null
    externalPendingAssistantRef.current = null
    if (!activeExternalSession) return
    const ext = activeExternalSession
    const extId = ext.id
    setSessionId(extId)
    sessionIdRef.current = extId
    setLoading(true)
    setMessages([])
    setPendingInterrupt(null)
    setProcessEvents([])
    setTeamResult(null)
    setAutoTeam(false)
    setInput('')
    setAttachments([])
    setMentionOpen(false)
    if (ext.project_id) {
      const targetProject = projects.find((item) => item.id === ext.project_id)
      if (targetProject && targetProject.id !== projectId) setProjectId(targetProject.id)
      if (targetProject) void refreshFiles(targetProject.id)
    }
    let cancelled = false
    void (async () => {
      await loadExternalMessages(extId)
      if (cancelled || activeExternalRef.current?.id !== extId) return
      const source = new EventSource(api.sessionStreamUrl(extId))
      source.onmessage = (event) => {
        if (activeExternalRef.current?.id !== extId) return
        let raw: Record<string, unknown>
        try {
          raw = JSON.parse(event.data) as Record<string, unknown>
        } catch {
          return
        }
        mergeExternalEvent(extId, raw)
      }
      externalStreamRef.current = source
    })()
    return () => {
      cancelled = true
      closeExternalStream()
      clearExternalWatch()
    }
  }, [activeExternalSession?.id])

  // 外部会话绑定项目时同步项目文件列表（供产出文件、项目文件面板与附件上传使用）。
  useEffect(() => {
    if (!activeExternalSession?.project_id) return
    const target = projects.find((item) => item.id === activeExternalSession.project_id)
    if (target) void refreshFiles(target.id)
  }, [activeExternalSession?.id, boundExternalProject?.id])

  // 渠道显示名（会话来源标签用）；会话列表统一由项目会话接口提供。
  useEffect(() => {
    void api.channels()
      .then((result) => {
        setChannelLabels(Object.fromEntries(
          result.channels.map((item) => [item.name, item.display_name]),
        ))
      })
      .catch(() => undefined)
  }, [])

  // 页面切走后回来：恢复仍在后台处理的任务现场。
  useEffect(() => {
    if (activeExternalRef.current) return
    if (!activeChat || !projectId || activeChat.projectId !== projectId) return
    // 本页 sendDirect 已持有该会话的 SSE 流时不再重复恢复（用 ref 而非异步 state，
    // 避免 StrictMode 二次执行/状态尚未刷新时误判或漏接）。
    if (directSendingRef.current.has(activeChat.sessionId)) return
    let cancelled = false
    let timeout = 0
    let finishing = false
    const finish = async (timedOut = false) => {
      if (finishing || cancelled) return
      finishing = true
      window.clearTimeout(timeout)
      localStorage.removeItem('cq:active-chat')
      stopProcessWatch()
      stopFileWatch()
      await loadMessages(activeChat.sessionId, false)
      await refreshFiles(projectId)
      await loadOpenChanges(projectId)
      markSessionRunning(activeChat.sessionId, false)
      if (!cancelled) {
        setActiveChat(null)
        markSending(undefined, false)
        if (timedOut) message.warning('该轮次超过 15 分钟未收到结束信号，已停止等待；请刷新消息确认结果')
      }
    }
    setSessionId(activeChat.sessionId)
    sessionIdRef.current = activeChat.sessionId
    runningStartedAtRef.current[activeChat.sessionId] = activeChat.startedAt
    markSending(activeChat.sessionId, true)
    markSessionRunning(activeChat.sessionId, true)
    resetProcessTracking()
    fileEventCursorRef.current = ''
    startFileWatch(projectId)
    void (async () => {
      await loadMessages(activeChat.sessionId, false)
      if (cancelled) return
      // 先加载历史再启动执行链路轮询，避免历史 applyMessages 重置把已拉到的链路清空。
      startProcessWatch(activeChat.sessionId, activeChat.startedAt, () => void finish())
      void resumeSavedCoreRun(activeChat.sessionId, true, activeChat.startedAt)
    })()
    timeout = window.setTimeout(() => void finish(true), 15 * 60 * 1000)
    return () => {
      cancelled = true
      window.clearTimeout(timeout)
      stopProcessWatch()
      stopFileWatch()
    }
  }, [activeChat, projectId])

  useEffect(() => {
    const box = boxRef.current
    if (box) box.scrollTop = box.scrollHeight
  }, [messages, pendingInterrupt])

  useEffect(() => {
    if (!sending) {
      setElapsed(0)
      return
    }
    const startedAt = Date.now()
    const timer = window.setInterval(() => {
      setElapsed(Math.floor((Date.now() - startedAt) / 1000))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [sending])

  useEffect(() => {
    void (async () => {
      try {
        const result = await api.modelProviders()
        const items = result.items.filter((item) => item.enabled)
        setProviders(items)
        const active = items.find((item) => item.is_default) || items[0]
        if (active) {
          const current = active.default_model || active.models[0] || ''
          setModelValue(`${active.id}::${current}`)
        }
      } catch {
        // 模型列表不可用不阻塞对话
      }
    })()
  }, [model?.provider, model?.model])

  function applyMessages(items: SessionMessage[], events: AuditEvent[] = []) {
    const restored: UiMessage[] = restoreMessageProcesses(items, events).map((item, index) => ({
      id: item.id || `history-${index}-${newId()}`,
      role: item.role === 'assistant' ? 'assistant' : item.role === 'user' ? 'user' : 'system',
      content: item.content,
      process: item.process,
      sections: item.sections,
      meta: item.meta,
      createdAt: item.created_at,
    }))
    messagesRef.current = restored
    setMessages(restored)
    resetProcessTracking()
    setPendingInterrupt(null)
    setEditingMessageId(null)
    setEditingContent('')
  }

  async function loadExternalMessages(extId: string) {
    try {
      const [result, events] = await Promise.all([
        api.sessionMessages(extId),
        loadSessionEvents(extId).catch(() => [] as AuditEvent[]),
      ])
      if (sessionIdRef.current !== extId) return
      applyMessages(result.items, events)
    } catch (error) {
      message.error((error as Error).message || '消息加载失败')
    } finally {
      if (sessionIdRef.current === extId) setLoading(false)
    }
  }

  async function loadSessionEvents(id: string): Promise<AuditEvent[]> {
    const first = await api.auditEvents({
      session_id: id, event_types: HISTORY_EVENT_TYPES, order: 'asc', limit: 500,
    })
    if (first.total <= first.items.length) return first.items
    const offsets = Array.from(
      { length: Math.ceil(first.total / 500) - 1 },
      (_, index) => (index + 1) * 500,
    )
    const rest = await Promise.all(offsets.map((offset) =>
      api.auditEvents({
        session_id: id, event_types: HISTORY_EVENT_TYPES, order: 'asc', limit: 500, offset,
      }),
    ))
    return [first, ...rest].flatMap((page) => page.items)
  }

  async function loadProject(id: string) {
    if (activeExternalRef.current) return
    setLoading(true)
    try {
      // 已有上次会话标记时，消息请求与会话/文件并行，少一轮等待
      const marker = readActiveChat()
      const remembered = marker && marker.projectId === id ? marker.sessionId : undefined
      const lastView = readLastView()
      const lastViewed = lastView && lastView.projectId === id ? lastView.sessionId : undefined
      const linked = deepLinkRef.current.projectId === id ? deepLinkRef.current.sessionId : undefined
      const [sessionResult, fileResult, preloaded, teamResult, infoResult, changesResult] = await Promise.all([
        api.projectSessions(id),
        api.projectFiles(id),
        remembered
          ? api.sessionMessages(remembered).catch(() => null)
          : Promise.resolve(null),
        api.projectTeam(id).catch(() => ({ items: [] as { employee_id: string }[] })),
        api.projectInfo(id).catch(() => null),
        api.projectChanges(id, { open: 'true', limit: 50 })
          .catch(() => ({ items: [] as ProjectChangeSet[] })),
      ])
      const projectArchivedNow = infoResult?.project.status !== 'active'
      if (infoResult) {
        setProjects((prev) => prev.map((item) => item.id === id
          ? { ...infoResult.project, role: infoResult.role }
          : item))
      }
      setSessionsByProject((prev) => ({ ...prev, [id]: sessionResult.items }))
      setFiles(fileResult.items)
      setOpenChanges(sortChangeSets(changesResult.items || []))
      setPresetIds(teamResult.items.map((item) => item.employee_id))
      // 点击项目名回到工作区时优先选苍擎创建的会话，避免又被渠道会话吸走。
      const preferWeb = preferWebSessionRef.current
      preferWebSessionRef.current = false
      const pickItems = preferWeb
        ? sessionResult.items.filter((item) => !isChannelSession(item))
        : sessionResult.items
      const exists = (sid?: string) =>
        Boolean(sid && pickItems.some((item) => item.session_id === sid))
      const linkedValid = Boolean(linked && exists(linked))
      const restored = !linked && Boolean(remembered && exists(remembered))
      // 跨项目点会话时 sessionIdRef 已先于本次加载更新；属于本项目就保留，不被默认会话覆盖
      const current = !linked && !restored && exists(sessionIdRef.current)
        ? sessionIdRef.current
        : undefined
      const revived = !linked && !restored && !current && exists(lastViewed) ? lastViewed : undefined
      const preferred = linkedValid ? linked : restored ? remembered : current || revived
      const next = preferred || pickItems[0]?.session_id
      if (linked) {
        if (!linkedValid) message.warning('链接中的会话不存在或无权访问，已打开项目默认会话')
        deepLinkRef.current = {}
      }
      if (next) {
        const nextSession = sessionResult.items.find((item) => item.session_id === next)
        if (nextSession && isChannelSession(nextSession)) {
          // 渠道来源会话与工作区会话同权：统一从项目会话列表恢复，
          // 内部仍走渠道会话 SSE 以接收外部渠道的实时消息。
          openExternalSession(channelItemFromSession(nextSession))
          return
        }
        setSessionId(next)
        sessionIdRef.current = next
        // 页面刷新/重进时若该会话有运行中回合标记，恢复流程统一交给 activeChat effect，
        // 避免重复加载消息把执行链路状态清空。
        const markerNow = readActiveChat()
        if (markerNow && markerNow.sessionId === next) {
          return
        }
        if (preloaded && restored && next === remembered) {
          const events = await loadSessionEvents(next).catch(() => [])
          applyMessages(preloaded.items, events)
          if (!projectArchivedNow) void loadMessages(next, !projectArchivedNow)
        } else {
          await loadMessages(next, !projectArchivedNow)
        }
      } else {
        setSessionId(undefined)
        setMessages([])
        setTeamResult(null)
        setAutoTeam(false)
        watchRunRef.current = ''
      }
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setLoading(false)
    }
  }

  async function refreshProjectMeta(id: string) {
    const [sessionResult, fileResult] = await Promise.all([
      api.projectSessions(id),
      api.projectFiles(id),
      loadOpenChanges(id),
    ])
    setSessionsByProject((prev) => ({ ...prev, [id]: sessionResult.items }))
    setFiles(fileResult.items)
    setFilesUpdatedAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
  }

  function sortChangeSets(items: ProjectChangeSet[]): ProjectChangeSet[] {
    return [...items].sort((a, b) => (
      String(b.created_at || '').localeCompare(String(a.created_at || ''))
      || String(b.id || '').localeCompare(String(a.id || ''))
    ))
  }

  async function loadOpenChanges(id: string) {
    try {
      const result = await api.projectChanges(id, { open: 'true', limit: 50 })
      const items = sortChangeSets(result.items || [])
      setOpenChanges(items)
      setChangeSetDetails((prev) => {
        const ids = new Set(items.map((item) => item.id))
        const next: Record<string, ProjectChangeSet> = {}
        for (const [key, value] of Object.entries(prev)) {
          if (ids.has(key)) next[key] = value
        }
        return next
      })
    } catch {
      // 待审查列表失败不阻断文件面板其它操作
    }
  }

  function changeLabel(changeType: string): string {
    if (changeType === 'added') return '新增'
    if (changeType === 'modified') return '修改'
    if (changeType === 'deleted') return '删除'
    if (changeType === 'renamed') return '重命名'
    if (changeType === 'restored') return '恢复'
    if (changeType === 'created') return '创建'
    return changeType
  }

  function changeStatusLabel(status: string): string {
    if (status === 'pending') return '待审查'
    if (status === 'accepted') return '已接受'
    if (status === 'rejected') return '已拒绝'
    if (status === 'conflict') return '冲突'
    if (status === 'superseded') return '已取代'
    return status
  }

  function originLabel(originType?: string): string {
    if (originType === 'web_session') return '会话'
    if (originType === 'channel_session') return '渠道会话'
    if (originType === 'schedule') return '定时任务'
    if (originType === 'team_run' || originType === 'team_task') return '团队任务'
    if (originType === 'subagent') return '委派子任务'
    if (originType === 'workflow') return '工作流'
    if (originType === 'api') return '接口'
    return '未知来源'
  }

  function changeStatsText(cs: ProjectChangeSet): string {
    const s = cs.stats || { added: 0, modified: 0, deleted: 0, renamed: 0 }
    const parts: string[] = []
    if (s.added) parts.push(`+${s.added} 新增`)
    if (s.modified) parts.push(`~${s.modified} 修改`)
    if (s.deleted) parts.push(`-${s.deleted} 删除`)
    if (s.renamed) parts.push(`→${s.renamed} 重命名`)
    return parts.join(' · ') || '无文件变更'
  }

  async function openReview(changeSetId: string, preferFileId?: string) {
    if (!projectId) return
    try {
      const detail = await api.projectChangeDetail(projectId, changeSetId)
      setReviewChange(detail)
      const preferred = preferFileId
        ? (detail.items || []).find((item) => item.file_id === preferFileId)
        : undefined
      const first = preferred
        || (detail.items || []).find((item) => item.status === 'pending')
        || (detail.items || [])[0]
      if (first) {
        setReviewFileId(first.file_id)
        await loadDiff(detail.id, first.file_id)
      } else {
        setReviewFileId('')
        setReviewDiff(null)
      }
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function loadDiff(changeSetId: string, fileId: string) {
    if (!projectId || !fileId) return
    try {
      const diff = await api.projectChangeDiff(projectId, changeSetId, fileId)
      setReviewDiff(diff)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function runHunkDecision(
    action: 'keep' | 'reject',
    target: { hunk_ids?: string[]; line_ids?: string[]; structured_ids?: string[] },
  ) {
    if (!projectId || !reviewChange || !reviewFileId || reviewBusy) return
    const item = (reviewChange.items || []).find((i) => i.file_id === reviewFileId)
    if (!item || item.status !== 'pending') return
    setReviewBusy(true)
    try {
      if (action === 'keep') {
        const result = await api.acceptProjectChangeHunks(projectId, reviewChange.id, {
          file_id: reviewFileId,
          hunk_ids: target.hunk_ids,
          line_ids: target.line_ids,
          structured_ids: target.structured_ids,
          expected_base_sha: item.base_sha || undefined,
          comment: '',
        })
        message.success(
          result.remaining_hunks
            ? '已保留所选改动，剩余内容继续待审查'
            : '已保留所选改动',
        )
      } else {
        const result = await api.rejectProjectChangeHunks(projectId, reviewChange.id, {
          file_id: reviewFileId,
          hunk_ids: target.hunk_ids,
          line_ids: target.line_ids,
          structured_ids: target.structured_ids,
          expected_base_sha: item.base_sha || undefined,
          comment: '',
        })
        message.success(result.rejected_all ? '已拒绝该文件变更' : '已拒绝所选改动')
      }
      await Promise.all([refreshFiles(projectId), loadOpenChanges(projectId), loadRevisions(true)])
      if (reviewChange.id) {
        await openReview(reviewChange.id, reviewFileId)
      }
    } catch (error) {
      message.error(`${action === 'keep' ? '保留' : '拒绝'}失败：${(error as Error).message}`)
      try {
        await openReview(reviewChange.id, reviewFileId)
      } catch {
        // 保持当前视图
      }
    } finally {
      setReviewBusy(false)
    }
  }

  async function loadHistoryChanges() {
    if (!projectId) return
    setHistoryTab('files')
    setHistoryView({ type: 'list' })
    setHistoryOpen(true)
    setFileHistoryExpanded({})
    await loadFileHistory(1, fileHistoryQuery)
  }

  function revisionSourceLabel(source: string): string {
    const map: Record<string, string> = {
      project_init: '项目创建', baseline: '基线', change_accept: '接受变更',
      upload: '上传', delete: '删除', file_rollback: '文件回滚', project_restore: '项目恢复',
    }
    return map[source] || source
  }

  async function loadFileHistory(page = 1, queryValue?: string) {
    if (!projectId || fileHistoryLoading) return
    const search = queryValue !== undefined ? queryValue : fileHistoryQuery
    setFileHistoryLoading(true)
    try {
      const result = await api.projectFileHistory(projectId, {
        page, page_size: FILE_HISTORY_PAGE_SIZE, query: search.trim() || undefined,
      })
      setFileHistoryItems(result.items || [])
      setFileHistoryTotal(result.total || 0)
      setFileHistoryPage(result.page || page)
      setFileHistoryQuery(search)
      setFileHistoryExpanded({})
      setFileHistoryVersions({})
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setFileHistoryLoading(false)
    }
  }

  async function toggleFileHistoryExpand(fileId: string, expanded: boolean) {
    setFileHistoryExpanded((prev) => ({ ...prev, [fileId]: expanded }))
    if (!expanded || fileHistoryVersions[fileId] || !projectId) return
    try {
      const result = await api.projectFileVersions(projectId, {
        file_id: fileId, include_deleted: 1, include_legacy: 0,
      })
      setFileHistoryVersions((prev) => ({ ...prev, [fileId]: result.items || [] }))
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function renderVersionPanel() {
    return (
      <div className="cq-version-panel">
        <div className="cq-version-section">
          <div className="cq-version-section-head">
            <strong>文件版本时间线</strong>
            {(() => {
              const allTags = Array.from(new Set(versions.flatMap((v) => v.tags || [])))
              if (allTags.length === 0) return null
              return (
                <Select
                  size="small"
                  allowClear
                  placeholder="按标签筛选版本"
                  value={tagFilter || undefined}
                  onChange={(value) => setTagFilter(value || '')}
                  style={{ minWidth: 160 }}
                  options={allTags.map((tag) => ({ value: tag, label: tag }))}
                />
              )
            })()}
          </div>
          <div className="cq-version-list">
            {versions
              .filter((version) => !tagFilter || (version.tags || []).includes(tagFilter))
              .map((version) => (
              <div className="cq-version-row" key={version.id}>
                <div>
                  <strong>
                    {version.revision_no ? `V${version.revision_no} · ` : ''}
                    {changeLabel(version.change_type || '')} · {version.created_at ? new Date(version.created_at).toLocaleString() : version.id.slice(0, 8)}
                    {version.deleted ? '（已删除）' : ''}
                  </strong>
                  <span>
                    {changeLabel(version.change_type || 'legacy')}
                    {version.previous_path ? `：${version.previous_path} → ${version.path}` : ` · ${version.path}`}
                    {' · '}{fileSize(version.size)} · {version.sha256.slice(0, 8)}
                    {version.source ? ` · 来源 ${version.source}` : ''}
                    {version.summary ? ` · ${version.summary}` : ''}
                  </span>
                  <div className="cq-version-tags">
                    {(version.tags || []).map((tag) => (
                      <Tag
                        key={`${version.id}-${tag}`}
                        closable={!projectReadOnly && !tagBusy}
                        onClose={(event) => {
                          event.preventDefault()
                          void removeVersionTag(version.id, tag)
                        }}
                      >
                        {tag}
                      </Tag>
                    ))}
                    {!projectReadOnly && (
                      tagEditVersion === version.id ? (
                        <Space size={4}>
                          <Input
                            size="small"
                            value={newTagName}
                            maxLength={64}
                            placeholder="标签名"
                            onChange={(event) => setNewTagName(event.target.value)}
                            onPressEnter={() => void addVersionTag(version.id)}
                            style={{ width: 130 }}
                          />
                          <Button size="small" type="primary" loading={tagBusy} onClick={() => void addVersionTag(version.id)}>
                            保存
                          </Button>
                          <Button size="small" onClick={() => { setTagEditVersion(''); setNewTagName('') }}>
                            取消
                          </Button>
                        </Space>
                      ) : (
                        <Button
                          size="small"
                          type="dashed"
                          onClick={() => { setTagEditVersion(version.id); setNewTagName('') }}
                        >
                          添加标签
                        </Button>
                      )
                    )}
                  </div>
                </div>
                <Space size={6}>
                  {previewKind(version.path) !== 'none' && (
                    <Button
                      size="small"
                      icon={<EyeOutlined />}
                      onClick={() => {
                        if (version.cleaned) {
                          handleCleanedVersion(version)
                          return
                        }
                        setVersionPreview({
                          versionId: version.id,
                          path: version.path,
                          revisionNo: version.revision_no,
                        })
                      }}
                    >
                      预览
                    </Button>
                  )}
                  {project && (
                    <Button
                      size="small"
                      href={api.projectFileVersionUrl(project.id, version.id)}
                      icon={<DownloadOutlined />}
                      onClick={(event) => {
                        if (version.cleaned) {
                          event.preventDefault()
                          handleCleanedVersion(version)
                        }
                      }}
                    >
                      下载
                    </Button>
                  )}
                  {project && !projectReadOnly && versionFileMeta?.file_id && (
                    <Button
                      size="small"
                      disabled={version.is_current}
                      onClick={() => {
                        if (version.cleaned) {
                          handleCleanedVersion(version)
                          return
                        }
                        void startRollback(version)
                      }}
                    >
                      恢复到此版本
                    </Button>
                  )}
                  {project && !projectReadOnly && versions[0]?.id !== version.id && (
                    <Button
                      size="small"
                      danger
                      loading={versionDeleteBusy}
                      onClick={() => deleteVersion(version)}
                    >
                      删除
                    </Button>
                  )}
                </Space>
              </div>
            ))}
            {versions.length === 0 && (
              <div className="cq-version-empty">还没有版本记录。</div>
            )}
          </div>
          {versions.length >= 2 && (
            <div className="cq-version-compare">
              <strong>版本间对比</strong>
              <Space wrap size={6} align="center">
                <Select
                  size="small"
                  placeholder="基准版本（旧）"
                  value={compareFrom || undefined}
                  onChange={(value) => { setCompareFrom(value || ''); setVersionDiff(null) }}
                  style={{ minWidth: 210 }}
                  options={versions.map((v) => ({ value: v.id, label: versionLabel(v) }))}
                />
                <span>→</span>
                <Select
                  size="small"
                  placeholder="对比版本（新）"
                  value={compareTo || undefined}
                  onChange={(value) => { setCompareTo(value || ''); setVersionDiff(null) }}
                  style={{ minWidth: 210 }}
                  options={versions.map((v) => ({ value: v.id, label: versionLabel(v) }))}
                />
                <Button
                  size="small"
                  type="primary"
                  loading={compareBusy}
                  disabled={!compareFrom || !compareTo || compareFrom === compareTo}
                  onClick={() => void runVersionCompare()}
                >
                  对比所选版本
                </Button>
              </Space>
              {versionDiff && (
                <div className="cq-version-diff">
                  <div className="cq-version-diff-head">
                    <span>
                      V{versionDiff.from_version?.revision_no ?? '-'} → V{versionDiff.to_version?.revision_no ?? '-'}
                    </span>
                    <span>
                      {versionDiff.binary && !(versionDiff.structured && !versionDiff.structured.fallback)
                        ? '二进制文件'
                        : `+${versionDiff.added_lines || 0} / -${versionDiff.deleted_lines || 0}`}
                    </span>
                  </div>
                  <DiffView diff={versionDiff} />
                </div>
              )}
            </div>
          )}
          {legacyVersions.length > 0 && (
            <div className="cq-version-legacy">
              <strong>历史遗留快照（未关联文件身份）</strong>
              {legacyVersions.map((version) => (
                <div className="cq-version-row" key={`legacy-${version.id}`}>
                  <div>
                    <strong>{version.created_at ? new Date(version.created_at).toLocaleString() : version.id.slice(0, 8)}</strong>
                    <span>{version.path} · {fileSize(version.size)} · {version.sha256.slice(0, 8)}</span>
                  </div>
                  <Space size={6}>
                    {previewKind(version.path) !== 'none' && (
                      <Button
                        size="small"
                        icon={<EyeOutlined />}
                        onClick={() => {
                          if (version.cleaned) {
                            handleCleanedVersion(version)
                            return
                          }
                          setVersionPreview({
                            versionId: version.id,
                            path: version.path,
                          })
                        }}
                      >
                        预览
                      </Button>
                    )}
                    {project && (
                      <Button
                        size="small"
                        href={api.projectFileVersionUrl(project.id, version.id)}
                        icon={<DownloadOutlined />}
                        onClick={(event) => {
                          if (version.cleaned) {
                            event.preventDefault()
                            handleCleanedVersion(version)
                          }
                        }}
                      >
                        下载
                      </Button>
                    )}
                    {project && !projectReadOnly && legacyVersions[0]?.id !== version.id && (
                      <Button
                        size="small"
                        danger
                        loading={versionDeleteBusy}
                        onClick={() => deleteVersion(version)}
                      >
                        删除
                      </Button>
                    )}
                  </Space>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    )
  }

  function renderFileHistoryVersions(row: ProjectFileHistoryItem) {
    const versions = fileHistoryVersions[row.file_id]
    if (!versions) {
      return (
        <div className="cq-history-versions">
          <span className="cq-review-meta">正在加载版本明细…</span>
        </div>
      )
    }
    if (versions.length === 0) {
      return (
        <div className="cq-history-versions">
          <span className="cq-review-meta">没有版本记录</span>
        </div>
      )
    }
    return (
      <div className="cq-history-versions">
        {versions.map((version) => (
          <div className="cq-history-version-row" key={version.id}>
            <span className="cq-history-version-rev">
              {version.revision_no ? `V${version.revision_no}` : '—'}
            </span>
            <Tag>{changeLabel(version.change_type || 'legacy')}</Tag>
            <span className="cq-history-version-path">
              {version.previous_path ? `${version.previous_path} → ${version.path}` : version.path}
            </span>
            <span className="cq-history-version-meta">
              {version.source ? `${version.source} · ` : ''}
              {version.created_at ? new Date(version.created_at).toLocaleString() : ''}
              {version.summary ? ` · ${version.summary}` : ''}
            </span>
            <span className="cq-history-version-ops">
              {(version.tags || []).map((tag) => <Tag key={tag}>{tag}</Tag>)}
              {previewKind(version.path) !== 'none' && (
                <Button
                  size="small"
                  type="link"
                  onClick={() => {
                    if (version.cleaned) {
                      handleCleanedVersion(version)
                      return
                    }
                    setVersionPreview({
                      versionId: version.id,
                      path: version.path,
                      revisionNo: version.revision_no,
                    })
                  }}
                >
                  预览
                </Button>
              )}
              {project && (
                <Button
                  size="small"
                  type="link"
                  href={api.projectFileVersionUrl(project.id, version.id)}
                  onClick={(event) => {
                    if (version.cleaned) {
                      event.preventDefault()
                      handleCleanedVersion(version)
                    }
                  }}
                >
                  下载
                </Button>
              )}
              {project && !projectReadOnly && version.id !== row.latest_version_id && (
                <Button
                  size="small"
                  type="link"
                  danger
                  loading={versionDeleteBusy}
                  onClick={() => deleteVersion(version)}
                >
                  删除
                </Button>
              )}
            </span>
          </div>
        ))}
      </div>
    )
  }

  function renderFileHistoryTable() {
    const columns: ColumnsType<ProjectFileHistoryItem> = [
      {
        title: '文件',
        dataIndex: 'path',
        key: 'path',
        ellipsis: true,
        render: (_value: string, row: ProjectFileHistoryItem) => (
          <div className="cq-history-file-cell">
            <strong>{row.path}</strong>
            <span>
              {row.deleted ? '已删除' : `当前 V${row.revision_no ?? '-'}`}
              {row.tags && row.tags.length > 0 ? ` · 标签 ${row.tags.join(' / ')}` : ''}
            </span>
          </div>
        ),
      },
      {
        title: '版本数',
        dataIndex: 'version_count',
        key: 'version_count',
        width: 80,
        align: 'center',
      },
      {
        title: '最近变更',
        key: 'latest_change',
        width: 160,
        render: (_value: unknown, row: ProjectFileHistoryItem) => (
          <span>
            {changeLabel(row.latest_change_type || '')}
            {row.latest_summary ? ` · ${row.latest_summary}` : ''}
          </span>
        ),
      },
      {
        title: '最近更新',
        dataIndex: 'latest_at',
        key: 'latest_at',
        width: 165,
        render: (value: string) => (value ? new Date(value).toLocaleString() : '—'),
      },
      {
        title: '操作',
        key: 'actions',
        width: 100,
        render: (_value: unknown, row: ProjectFileHistoryItem) => (
          <Button
            size="small"
            onClick={(event) => {
              event.stopPropagation()
              setHistoryView({ type: 'file', fileId: row.file_id, path: row.path })
              void loadVersionsFor(row.path, undefined, row.file_id)
            }}
          >
            查看版本
          </Button>
        ),
      },
    ]
    return (
      <Table<ProjectFileHistoryItem>
        className="cq-history-file-table"
        size="small"
        bordered
        rowKey="file_id"
        loading={fileHistoryLoading}
        columns={columns}
        dataSource={fileHistoryItems}
        locale={{ emptyText: '还没有文件历史记录' }}
        pagination={{
          current: fileHistoryPage,
          pageSize: FILE_HISTORY_PAGE_SIZE,
          total: fileHistoryTotal,
          showSizeChanger: false,
          showTotal: (total) => `共 ${total} 个文件`,
          onChange: (page) => void loadFileHistory(page, fileHistoryQuery),
        }}
        expandable={{
          expandedRowKeys: Object.keys(fileHistoryExpanded)
            .filter((key) => fileHistoryExpanded[key]),
          onExpand: (expanded, row) => void toggleFileHistoryExpand(row.file_id, expanded),
          expandedRowRender: (row) => renderFileHistoryVersions(row),
        }}
        scroll={{ x: 640 }}
      />
    )
  }

  async function loadHistoryTimeline(reset = true) {
    if (!projectId || historyTimelineLoading) return
    setHistoryTimelineLoading(true)
    try {
      const result = await api.projectTimeline(projectId, {
        limit: 30,
        cursor: reset ? undefined : (historyTimelineCursor || undefined),
      })
      setHistoryTimeline((prev) => (reset ? result.items : [...prev, ...result.items]))
      setHistoryTimelineCursor(result.next_cursor || null)
      setHistoryTimelineHasMore(Boolean(result.has_more))
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setHistoryTimelineLoading(false)
    }
  }

  function versionLabel(version: ProjectFileVersion): string {
    return `V${version.revision_no ?? '-'} · ${changeLabel(version.change_type || 'legacy')}${version.deleted ? '（已删除）' : ''} · ${version.created_at ? new Date(version.created_at).toLocaleString() : version.id.slice(0, 8)}`
  }

  async function runVersionCompare() {
    if (!projectId || !versionFileMeta?.file_id || !compareFrom || !compareTo || compareBusy) return
    if (compareFrom === compareTo) {
      message.info('请选择两个不同的版本')
      return
    }
    setCompareBusy(true)
    try {
      const diff = await api.projectFileVersionsDiff(
        projectId, versionFileMeta.file_id, compareFrom, compareTo,
      )
      setVersionDiff(diff)
    } catch (error) {
      const detail = (error as Error).message
      if (detail.includes('已被清理')) {
        const bad = versions.find((v) => v.id === compareFrom || v.id === compareTo)
        if (bad) {
          handleCleanedVersion(bad)
          return
        }
      }
      message.error(detail)
    } finally {
      setCompareBusy(false)
    }
  }

  async function addVersionTag(versionId: string) {
    if (!projectId || tagBusy) return
    const tagName = newTagName.trim()
    if (!tagName) {
      message.info('请输入标签名')
      return
    }
    setTagBusy(true)
    try {
      await api.addProjectVersionTag(projectId, versionId, tagName)
      message.success('已添加版本标签')
      setTagEditVersion('')
      setNewTagName('')
      if (versionFile) await loadVersionsFor(versionFile, versionFileMeta)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTagBusy(false)
    }
  }

  async function removeVersionTag(versionId: string, tagName: string) {
    if (!projectId || tagBusy) return
    setTagBusy(true)
    try {
      await api.removeProjectVersionTag(projectId, versionId, tagName)
      message.success('已删除版本标签')
      if (versionFile) await loadVersionsFor(versionFile, versionFileMeta)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTagBusy(false)
    }
  }

  function removeVersionFromLocalLists(versionId: string) {
    setVersions((prev) => prev.filter((v) => v.id !== versionId && v.version_id !== versionId))
    setFileHistoryVersions((prev) => {
      const next: Record<string, ProjectFileVersion[]> = {}
      for (const [key, list] of Object.entries(prev)) {
        next[key] = list.filter((v) => v.id !== versionId && v.version_id !== versionId)
      }
      return next
    })
    setRevisionItems((prev) => {
      const next: Record<string, ProjectRevisionItem[]> = {}
      for (const [key, list] of Object.entries(prev)) {
        next[key] = list.filter((item) => item.version_id !== versionId)
      }
      return next
    })
    if (compareFrom === versionId) setCompareFrom('')
    if (compareTo === versionId) setCompareTo('')
    if (
      versionDiff
      && (
        versionDiff.from_version?.version_id === versionId
        || versionDiff.to_version?.version_id === versionId
      )
    ) {
      setVersionDiff(null)
    }
    if (versionPreview?.versionId === versionId) setVersionPreview(null)
  }

  function handleCleanedVersionById(
    versionId: string, path: string, revisionNo?: number | null,
  ) {
    modal.warning({
      title: '版本文件已被清理',
      content: `${path.split('/').pop() || path}${revisionNo ? ` · V${revisionNo}` : ''} 已超过 15 天保留期，版本文件已被清理。`,
    })
    removeVersionFromLocalLists(versionId)
    if (projectId && !projectReadOnly) {
      void api.deleteProjectFileVersion(projectId, versionId).catch(() => {})
    }
  }

  function handleCleanedVersion(version: ProjectFileVersion) {
    handleCleanedVersionById(version.id, version.path, version.revision_no ?? null)
  }

  function handleCleanedRevisionItem(revisionId: string, item: ProjectRevisionItem) {
    modal.warning({
      title: '版本文件已被清理',
      content: `${item.path} · V${item.file_revision_no} 已超过 15 天保留期，版本文件已被清理。`,
    })
    setRevisionItems((prev) => ({
      ...prev,
      [revisionId]: (prev[revisionId] || []).filter(
        (row) => row.path !== item.path || row.version_id !== item.version_id,
      ),
    }))
    if (item.version_id) {
      removeVersionFromLocalLists(item.version_id)
      if (projectId && !projectReadOnly) {
        void api.deleteProjectFileVersion(projectId, item.version_id).catch(() => {})
      }
    }
  }

  function deleteVersion(version: ProjectFileVersion) {
    if (!projectId || versionDeleteBusy) return
    modal.confirm({
      title: '删除版本',
      content: `确定删除 ${versionLabel(version)} 吗？删除后无法恢复（最新一版始终保留，不可删除）。`,
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setVersionDeleteBusy(true)
        try {
          await api.deleteProjectFileVersion(projectId, version.id)
          message.success('版本已删除')
          removeVersionFromLocalLists(version.id)
          if (version.file_id) {
            setFileHistoryItems((prev) => prev.map((item) => (
              item.file_id === version.file_id
                ? { ...item, version_count: Math.max(0, (item.version_count || 1) - 1) }
                : item
            )))
          }
          if (versionFile) await loadVersionsFor(versionFile, versionFileMeta)
        } catch (error) {
          const detail = (error as Error).message
          if (detail.includes('已被清理') || detail.includes('版本不存在')) {
            // 用户主动删除时直接移除本地展示，不弹“版本已被清理”提示
            removeVersionFromLocalLists(version.id)
            if (versionFile) await loadVersionsFor(versionFile, versionFileMeta)
            return
          }
          message.error(detail)
        } finally {
          setVersionDeleteBusy(false)
        }
      },
    })
  }

  async function loadTimeline(reset = true) {
    if (!projectId) return
    try {
      const result = await api.projectTimeline(projectId, {
        limit: 20,
        cursor: reset ? undefined : (timelineCursor || undefined),
      })
      setTimeline((prev) => (reset ? result.items : [...prev, ...result.items]))
      setTimelineCursor(result.next_cursor || null)
      setTimelineHasMore(Boolean(result.has_more))
    } catch {
      // 时间线读取失败不影响版本弹窗
    }
  }

  function toggleFileFolder(path: string) {
    setFileExpanded((prev) => ({ ...prev, [path]: !prev[path] }))
  }

  function renderFileNodes(parent: FsNode, depth: number): ReactNode {
    const searching = Boolean(fileQuery.trim())
    let nodes = parent.children
    const pageKey = parent.path || '__root__'
    let hiddenCount = 0
    if (nodes.length > FILE_TREE_PAGE_SIZE && !fileShowAll[pageKey]) {
      hiddenCount = nodes.length - FILE_TREE_PAGE_SIZE
      nodes = nodes.slice(0, FILE_TREE_PAGE_SIZE)
    }
    return (
      <>
        {nodes.map((node) => {
          const pendingList = fileByPath.get(node.path)?.pending_changes || []
          const pendingConflict = pendingList.some((p) => p.status === 'conflict')
          const expanded = node.isDir && (searching || Boolean(fileExpanded[node.path]))
          const menuItems = node.isDir
            ? [
                {
                  key: 'toggle',
                  label: expanded ? '折叠文件夹' : '展开文件夹',
                  icon: expanded ? <CaretDownOutlined /> : <CaretRightOutlined />,
                },
                { key: 'copy', label: '复制路径', icon: <CopyOutlined /> },
              ]
            : [
                { key: 'versions', label: '版本与变更', icon: <HistoryOutlined /> },
                { key: 'copy', label: '复制路径', icon: <CopyOutlined /> },
                {
                  key: 'delete', label: '删除', icon: <DeleteOutlined />, danger: true,
                  disabled: projectReadOnly,
                },
              ]
          const handleMenuClick: MenuProps['onClick'] = ({ key, domEvent }) => {
            domEvent.stopPropagation()
            if (key === 'toggle') toggleFileFolder(node.path)
            if (key === 'preview' && project) {
              const target = fileByPath.get(node.path) || files.find((entry) => entry.path === node.path)
              if (target) setPreviewFile(target)
            }
            if (key === 'download' && project) {
              window.open(api.projectFileUrl(project.id, node.path), '_blank')
            }
            if (key === 'versions' && project) void openVersions(node.path)
            if (key === 'copy') void navigator.clipboard?.writeText(node.path)
            if (key === 'delete') void removeFile(node.path)
          }
          const menuProps = { items: menuItems, onClick: handleMenuClick }
          return (
            <Fragment key={node.path}>
              <Dropdown trigger={['contextMenu']} menu={menuProps}>
                <div
                  className={`cq-file-node${node.isDir ? ' is-dir' : ''}${pendingList.length ? ' pending' : ''}`}
                  style={{ paddingLeft: `calc(10px + var(--cq-file-indent, 18px) * ${depth})` }}
                  title={
                    node.isDir
                      ? '单击展开或折叠文件夹'
                      : previewKind(node.path) === 'none'
                        ? '双击下载文件'
                        : '双击预览文件'
                  }
                  onClick={() => {
                    if (node.isDir) toggleFileFolder(node.path)
                  }}
                  onDoubleClick={() => {
                    if (node.isDir) return
                    if (!project) return
                    const target = fileByPath.get(node.path) || files.find((entry) => entry.path === node.path)
                    if (target && previewKind(node.path) !== 'none') setPreviewFile(target)
                    else window.open(api.projectFileUrl(project.id, node.path), '_blank')
                  }}
                >
                  {node.isDir ? (
                    expanded
                      ? <CaretDownOutlined className="cq-file-enter" />
                      : <CaretRightOutlined className="cq-file-enter" />
                  ) : (
                    <span className="cq-file-enter" />
                  )}
                  {node.isDir ? (
                    <FolderOutlined className="cq-file-icon folder" />
                  ) : (
                    <FileOutlined className="cq-file-icon" />
                  )}
                  <span className="cq-file-name">{node.name}</span>
                  {node.isDir && node.name === '交付' && (
                    <span className="cq-file-delivery">智能体输出</span>
                  )}
                  {node.isDir && <span className="cq-file-count">{countTreeFiles(node)}</span>}
                  {pendingList.length > 0 && (
                    <Tag color={pendingConflict ? 'red' : 'gold'}>
                      {pendingConflict ? '冲突' : '待审查'}
                    </Tag>
                  )}
                  {!node.isDir && <span className="cq-file-size">{fileSize(node.size || 0)}</span>}
                  <span className="cq-file-actions">
                    {!node.isDir && (
                      <>
                        <Button
                          size="small"
                          type="text"
                          disabled={previewKind(node.path) === 'none'}
                          onClick={(event) => {
                            event.stopPropagation()
                            const target = fileByPath.get(node.path)
                            if (target) setPreviewFile(target)
                          }}
                          onDoubleClick={(event) => event.stopPropagation()}
                        >
                          预览
                        </Button>
                        <Button
                          size="small"
                          type="text"
                          onClick={(event) => {
                            event.stopPropagation()
                            if (project) window.open(api.projectFileUrl(project.id, node.path), '_blank')
                          }}
                          onDoubleClick={(event) => event.stopPropagation()}
                        >
                          下载
                        </Button>
                      </>
                    )}
                    <Dropdown trigger={['click']} menu={menuProps}>
                      <Button
                        size="small"
                        type="text"
                        className="cq-file-ops"
                        icon={<MoreOutlined />}
                        onClick={(event) => event.stopPropagation()}
                        onDoubleClick={(event) => event.stopPropagation()}
                      >
                        更多
                      </Button>
                    </Dropdown>
                  </span>
                </div>
              </Dropdown>
              {node.isDir && expanded && (
                <div className="cq-file-children">
                  {node.children.length > 0 ? renderFileNodes(node, depth + 1) : (
                    <div
                      className="cq-file-folder-empty"
                      style={{ paddingLeft: `calc(10px + var(--cq-file-indent, 18px) * ${depth + 1})` }}
                    >
                      空文件夹
                    </div>
                  )}
                </div>
              )}
            </Fragment>
          )
        })}
        {hiddenCount > 0 && (
          <div
            className="cq-file-more"
            style={{ paddingLeft: `calc(10px + var(--cq-file-indent, 18px) * ${depth})` }}
          >
            <Button
              size="small"
              type="link"
              onClick={() => setFileShowAll((prev) => ({ ...prev, [pageKey]: true }))}
            >
              显示全部（还有 {hiddenCount} 项）
            </Button>
          </div>
        )}
      </>
    )
  }

  function reviewActionLabel(action: string): string {
    if (action === 'accept') return '接受'
    if (action === 'accept_hunks') return '接受行块'
    if (action === 'reject') return '拒绝'
    if (action === 'hold') return '暂缓'
    if (action === 'supersede') return '放弃'
    if (action === 'restore') return '恢复'
    if (action === 'mark_conflict') return '标记冲突'
    return action
  }

  function timelineEventLabel(event: ProjectTimelineEvent): string {
    if (event.kind === 'review') return `审查 · ${reviewActionLabel(event.action)}`
    if (event.kind === 'revision') {
      const map: Record<string, string> = {
        project_init: '项目创建', baseline: '基线', change_accept: '接受变更',
        upload: '上传', delete: '删除', file_rollback: '文件回退', project_restore: '项目恢复',
      }
      return `修订 #${event.seq ?? '-'} · ${map[event.action] || event.action}`
    }
    if (event.kind === 'version') {
      const map: Record<string, string> = {
        created: '创建', modified: '修改', renamed: '重命名', deleted: '删除',
        restored: '恢复', legacy: '基线',
      }
      return `版本 V${event.revision_no ?? '-'} · ${map[event.action] || event.action}`
    }
    if (event.kind === 'apply') {
      const map: Record<string, string> = {
        committed: '已提交', aborted: '已回滚', recovered: '已恢复', manual_required: '需人工处理',
      }
      const status = event.recovery_state === 'manual_required'
        ? 'manual_required' : event.apply_status
      return `应用记录 · ${map[status || ''] || status || event.action}`
    }
    return event.action
  }

  async function runChangeAction(
    changeSetId: string, action: 'accept' | 'reject' | 'hold' | 'supersede',
    fileIds?: string[],
  ) {
    if (!projectId || reviewBusy) return
    setReviewBusy(true)
    try {
      const body = { file_ids: fileIds, comment: '' }
      if (action === 'accept') await api.acceptProjectChange(projectId, changeSetId, body)
      else if (action === 'reject') await api.rejectProjectChange(projectId, changeSetId, body)
      else if (action === 'hold') await api.holdProjectChange(projectId, changeSetId, { comment: '' })
      else await api.supersedeProjectChange(projectId, changeSetId, body)
      message.success(
        action === 'accept' ? '已应用所选文件变更'
          : action === 'reject' ? '已拒绝所选变更'
            : action === 'hold' ? '已暂缓'
              : '已放弃提案',
      )
      await Promise.all([
        refreshFiles(projectId),
        loadOpenChanges(projectId),
      ])
      if (reviewChange && reviewChange.id === changeSetId) {
        if (action === 'supersede') {
          setReviewChange(null)
          setReviewDiff(null)
        } else {
          await openReview(changeSetId)
        }
      }
    } catch (error) {
      const text = (error as Error).message || ''
      message.error(action === 'accept' ? `未应用任何文件：${text}` : text)
    } finally {
      setReviewBusy(false)
    }
  }

  async function loadRevisions(reset = true) {
    if (!projectId) return
    try {
      const result = await api.projectRevisions(projectId, {
        limit: 20,
        cursor: reset ? undefined : (revisionsCursor || undefined),
      })
      setRevisions((prev) => (reset ? result.items : [...prev, ...result.items]))
      setRevisionsCursor(result.next_cursor || null)
    } catch {
      // 修订列表为空不影响版本弹窗
    }
  }

  async function toggleRevisionItems(revisionId: string) {
    if (!projectId) return
    if (revisionItems[revisionId]) {
      const next = { ...revisionItems }
      delete next[revisionId]
      setRevisionItems(next)
      return
    }
    try {
      const result = await api.projectRevisionItems(projectId, revisionId, { limit: 100 })
      setRevisionItems((prev) => ({ ...prev, [revisionId]: result.items }))
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function openRestorePreview(revision: ProjectRevision) {
    if (!projectId) return
    try {
      const preview = await api.projectRestorePreview(projectId, revision.id)
      setRestoreTarget({ revision, preview })
      setRestoreDetail(null)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function loadRestoreDetail(action: string, cursor?: string) {
    if (!projectId || !restoreTarget) return
    try {
      const result = await api.projectRestorePreviewItems(projectId, restoreTarget.revision.id, {
        action, limit: 20, cursor,
      })
      setRestoreDetail((prev) => ({
        action,
        items: prev && prev.action === action && cursor ? [...prev.items, ...result.items] : result.items,
        cursor: result.next_cursor || null,
        hasMore: Boolean(result.has_more),
      }))
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function confirmRestoreRevision(allowPartial = false) {
    if (!projectId || !restoreTarget || restoreBusy) return
    setRestoreBusy(true)
    try {
      const result = await api.restoreProjectRevision(projectId, restoreTarget.revision.id, {
        confirm: true,
        expected_project_revision_seq: restoreTarget.preview.expected_project_revision_seq,
        comment: allowPartial ? '部分恢复（跳过不可用版本文件）' : '',
        allow_partial: allowPartial,
      })
      if (result.noop) {
        message.info(result.detail || `当前内容已与修订 #${restoreTarget.revision.seq} 一致，无需恢复`)
      } else if (result.partial) {
        const skipped = result.skipped || []
        message.warning(
          `已部分恢复修订 #${restoreTarget.revision.seq}：跳过 ${skipped.length} 个不可用版本的文件，均保持当前内容`,
        )
      } else {
        message.success(`已恢复到修订 #${restoreTarget.revision.seq}`)
      }
      setRestoreTarget(null)
      await Promise.all([refreshFiles(projectId), loadOpenChanges(projectId), loadRevisions(true)])
    } catch (error) {
      const text = (error as Error).message || ''
      message.error(
        text.includes('重新预览')
          ? `${text}，请重新打开恢复预览`
          : text.includes('无法恢复') || text.includes('版本已')
            ? text
            : `已回滚，未产生新修订：${text}`,
      )
      try {
        const preview = await api.projectRestorePreview(projectId, restoreTarget.revision.id)
        setRestoreTarget({ revision: restoreTarget.revision, preview })
      } catch {
        // 保持原预览
      }
    } finally {
      setRestoreBusy(false)
    }
  }

  async function startRollback(version: ProjectFileVersion) {
    if (!projectId || !versionFileMeta?.file_id || !versionFileMeta) return
    try {
      const preview = await api.projectFileRollbackPreview(
        projectId, versionFileMeta.file_id, version.id,
      )
      modal.confirm({
        title: `恢复 ${preview.current.path || version.path} 到第 ${preview.target.revision_no} 版`,
        content: (
          <div className="cq-rollback-confirm">
            <p>{preview.summary}</p>
            <p>
              当前版本：V{preview.current.revision_no ?? '-'} ·
              目标版本：V{preview.target.revision_no ?? '-'}（{preview.target.sha256.slice(0, 8)}）
            </p>
            <p>{preview.is_deleted ? '文件当前已删除，将恢复该文件并延续版本链。' : '将覆盖当前内容并生成新的文件版本。'}</p>
          </div>
        ),
        okText: '确认恢复',
        cancelText: '取消',
        onOk: async () => {
          try {
            await api.rollbackProjectFile(projectId, {
              file_id: versionFileMeta.file_id!,
              version_id: version.id,
              confirm: true,
              expected_revision_no: preview.expected_revision_no,
            })
            message.success('已恢复到所选版本')
            await refreshFiles(projectId)
            await loadVersionsFor(versionFileMeta.path, versionFileMeta)
          } catch (error) {
            message.error(`已回滚，未产生新版本：${(error as Error).message}`)
          }
        },
      })
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  /** 只刷文件面板；in-flight 去重，避免 1s 轮询叠加请求。 */
  async function refreshFiles(id: string) {
    fileProjectRef.current = id
    if (fileRefreshingRef.current) {
      fileRefreshQueuedRef.current = true
      return
    }
    fileRefreshingRef.current = true
    try {
      const result = await api.projectFiles(id)
      setFiles((prev) => {
        // 路径+大小+修改时间都没变时保留原引用，避免文件树无谓重渲染
        const signature = (list: ProjectFile[]) =>
          list.map((f) => `${f.path}:${f.size}:${f.sha256 || ''}`).join('|')
        return signature(prev) === signature(result.items) ? prev : result.items
      })
      setFilesUpdatedAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
    } catch {
      // 文件刷新失败不打断对话，下个 tick 重试
    } finally {
      fileRefreshingRef.current = false
      if (fileRefreshQueuedRef.current) {
        fileRefreshQueuedRef.current = false
        const queuedProject = fileProjectRef.current || id
        window.setTimeout(() => void refreshFiles(queuedProject), 150)
      }
    }
  }

  function stopFileWatch() {
    if (fileTimerRef.current !== null) {
      window.clearInterval(fileTimerRef.current)
      fileTimerRef.current = null
    }
  }

  /** 回合运行期间兜底轮询文件（3s），保证子智能体写入也能及时出现。 */
  function startFileWatch(id: string) {
    stopFileWatch()
    fileTimerRef.current = window.setInterval(() => void refreshFiles(id), 3000)
  }

  // 卸载/切项目时清理所有定时器（docs/42 §4.7 R3）
  useEffect(() => () => {
    if (processTimerRef.current !== null) window.clearInterval(processTimerRef.current)
    if (fileTimerRef.current !== null) window.clearInterval(fileTimerRef.current)
    if (childSessionTimerRef.current !== null) window.clearInterval(childSessionTimerRef.current)
  }, [])

  function resumeSavedCoreRun(
    id: string,
    allowResume = true,
    startedAt?: string,
    force = false,
  ): Promise<void> | undefined {
    if (!allowResume) return undefined
    if (!force && coreRecoveryRef.current.has(id)) return coreRecoveryRef.current.get(id)
    if (!force && directSendingRef.current.has(id)) return undefined
    const recovery = (async () => {
    const turnMessageIds = new Map<number, string>()
    const turnTexts = new Map<number, { text: string; ts: string }>()
    const persistedTurns = new Set<number>()
    for (const existing of messagesRef.current) {
      if (existing.role !== 'assistant' || existing.streamingTurn) continue
      const metaTurn = Number(existing.meta?.turn)
      if (existing.meta?.intermediate && Number.isFinite(metaTurn) && metaTurn > 0) {
        // 刷新恢复：历史中已落库的中间输出段无需再用 SSE 回放重建，避免重复气泡。
        persistedTurns.add(metaTurn)
        turnMessageIds.set(metaTurn, existing.id)
      }
    }
    const marker = readActiveChat()
    const keepRecovery = Boolean(marker && marker.sessionId === id)
    let terminal = false
    const owner = newId()
    streamOwnerRef.current[id] = owner
    const ownsRecovery = () => streamOwnerRef.current[id] === owner
    markSending(sessionIdRef.current || id, true)
    markSessionRunning(id, true)
    if (processTimerRef.current === null) {
      startProcessWatch(
        id, startedAt || marker?.startedAt || new Date().toISOString(),
      )
    }
    const onDelta = (delta: string, turn: number) => {
      if (sessionIdRef.current !== id || !ownsRecovery()) return
      const turnKey = turn || 1
      if (persistedTurns.has(turnKey)) return
      const prevText = turnTexts.get(turnKey)
      if (prevText) prevText.text += delta
      else turnTexts.set(turnKey, { text: delta, ts: new Date().toISOString() })
      setMessages((prev) => {
        const next = [...prev]
        let messageId = turnMessageIds.get(turnKey)
        const index = messageId ? next.findIndex((item) => item.id === messageId) : -1
        if (index < 0) {
          messageId = newId()
          turnMessageIds.set(turnKey, messageId)
          next.push({
            id: messageId, role: 'assistant', content: delta,
            streamingTurn: turnKey, startedAt: new Date().toISOString(), local: true,
          })
          return next
        }
        next[index] = { ...next[index], content: next[index].content + delta }
        return next
      })
    }
    try {
      const result = await api.resumeCoreRun(id, onDelta, applyLiveToolEvent)
      if (!result) {
        // 无可接续的挂起运行：保留运行态由执行链路轮询收尾，避免刷新后链路消失。
        if (!keepRecovery && ownsRecovery() && sessionIdRef.current === id) {
          markSending(undefined, false)
          markSessionRunning(id, false)
        }
        return
      }
      terminal = true
      if (sessionIdRef.current !== id) return
      if (result.status === 'interrupted') {
        setPendingInterrupt(result.interrupts?.[0] ?? {})
        const events = processEventsRef.current
        setMessages((prev) => {
          let attached = false
          let converted = false
          const next = prev.map((item) => {
            if (item.role !== 'assistant' || !item.streamingTurn) return item
            converted = true
            const useEvents = !attached && events.length > 0
            if (useEvents) attached = true
            return {
              ...item,
              streamingTurn: undefined,
              ...(useEvents ? { process: events } : {}),
            }
          })
          if (!converted) {
            next.push({
              id: newId(), role: 'assistant', content: '已恢复运行，等待人工确认。', result,
              ...(events.length ? { process: events } : {}),
            })
          }
          return next
        })
        return
      }
      if (result.cancelled || result.meta?.cancelled) {
        const events = processEventsRef.current
        setMessages((prev) => {
          const next = prev.map((item) => {
            if (item.role !== 'assistant' || !item.streamingTurn) return item
            return {
              ...item,
              streamingTurn: undefined,
              ...(events.length ? { process: events } : {}),
            }
          })
          next.push({
            id: newId(), role: 'notice', content: '该轮 Core 运行已停止（已完成步骤保留）',
          })
          return next
        })
        return
      }
      await loadMessages(id, false)
      if (result.meta?.core_artifacts?.length) {
        setMessages((prev) => {
          const next = [...prev]
          for (let index = next.length - 1; index >= 0; index -= 1) {
            if (next[index].role === 'assistant') {
              next[index] = { ...next[index], result }
              break
            }
          }
          return next
        })
      }
    } catch (error) {
      if (sessionIdRef.current === id) {
        message.warning(`未恢复进行中的 Core 运行：${(error as Error).message}`)
      }
      if (!keepRecovery && ownsRecovery()) {
        if (sendingSessionIdRef.current === id) markSending(undefined, false)
        markSessionRunning(id, false)
      }
    } finally {
      if (terminal && ownsRecovery()) {
        if (sessionIdRef.current === id) {
          stopProcessWatch()
          stopFileWatch()
          setLiveRoundFinished(true)
        }
        if (sendingSessionIdRef.current === id) markSending(undefined, false)
        markSessionRunning(id, false)
        const currentMarker = readActiveChat()
        if (currentMarker?.sessionId === id) {
          localStorage.removeItem('cq:active-chat')
          setActiveChat(null)
        }
        const refreshPid = marker?.projectId || projectId
        if (refreshPid) void refreshProjectMeta(refreshPid)
      }
    }
    })()
    coreRecoveryRef.current.set(id, recovery)
    void recovery.finally(() => {
      if (coreRecoveryRef.current.get(id) === recovery) coreRecoveryRef.current.delete(id)
    })
    return recovery
  }

  async function loadMessages(id: string, allowResume = true) {
    try {
      const [result, events] = await Promise.all([
        api.sessionMessages(id),
        loadSessionEvents(id).catch(() => [] as AuditEvent[]),
      ])
      if (sessionIdRef.current === id) applyMessages(result.items, events)
    } catch (error) {
      message.error((error as Error).message)
    }
    void syncSessionTeam(id)
    if (sessionIdRef.current === id) void resumeSavedCoreRun(id, allowResume)
  }

  // 会话切换/刷新后恢复团队任务：运行中重新挂 SSE 并显示内联状态条；
  // 已完成状态由后端回写的 assistant 消息展示，不需要重复插入。
  async function syncSessionTeam(id: string) {
    if (activeExternalRef.current || !projectId) return
    try {
      const result = await api.teamRuns(projectId, id)
      setTeamHistory(result.items)
      const latest = result.items[0]
      if (!latest) {
        setTeamResult(null)
        return
      }
      // 终态任务也展示过程面板，方便重新打开会话时回看每个子任务的结果。
      if (latest.status !== 'running' && latest.status !== 'waiting_confirmation') {
        setTeamResult(latest)
        setAutoTeam(false)
        return
      }
      setTeamResult(latest)
      setAutoTeam(true)
      if (latest.status === 'running' && watchRunRef.current !== latest.id) {
        watchRunRef.current = latest.id
        setTeamLoading(true)
        void (async () => {
          const current = await streamTeamRun(latest)
          watchRunRef.current = ''
          setTeamLoading(false)
          if (sessionIdRef.current === id) await loadMessages(id)
          setTeamResult(current)
          if (current.status === 'completed') {
            message.success('团队任务已完成')
          } else if (current.status === 'waiting_confirmation') {
            message.warning('团队任务等待人工确认')
          } else {
            message.warning(`团队任务状态：${current.status}`)
          }
        })()
      }
    } catch {
      // 团队任务查询失败不影响对话
    }
  }

  async function refreshProjects(includeArchived = showArchived) {
    const result = await api.projects(includeArchived)
    setProjects(result.items)
  }

  async function refreshExternalSessions(silent = true) {
    try {
      const result = await api.mySessions({ limit: externalLimitRef.current })
      setExternalSessions(result.items)
      setExternalTotal(result.total)
      setActiveExternalSession((prev) => {
        if (!prev) return null
        const next = result.items.find((item) => item.id === prev.id) || prev
        activeExternalRef.current = next
        return next
      })
    } catch (error) {
      if (!silent) message.error((error as Error).message || '外部会话加载失败')
    }
  }

  async function loadMoreExternalSessions() {
    const current = externalLimitRef.current
    const next = current + EXTERNAL_PAGE_SIZE
    setExternalLoading(true)
    try {
      const result = await api.mySessions({ limit: next })
      externalLimitRef.current = next
      setExternalSessions(result.items)
      setExternalTotal(result.total)
    } catch (error) {
      message.error((error as Error).message || '外部会话加载失败')
    } finally {
      setExternalLoading(false)
    }
  }

  function openExternalSession(item: ChannelSessionItem) {
    markExternalSessionRead(item.id, item.updated_at || new Date().toISOString())
    activeExternalRef.current = item
    setActiveExternalSession(item)
    const boundProjectId = item.project_id || ''
    setProjectId((prev) => (prev === (boundProjectId || undefined) ? prev : (boundProjectId || undefined)))
  }

  async function createProject(values: { name: string; description?: string; employee_id?: string; specialist_ids?: string[] }) {
    try {
      const result = await api.createProject({
        name: values.name.trim(),
        description: values.description?.trim() || '',
        employee_id: values.employee_id?.trim() || '',
      })
      if (values.specialist_ids?.length) {
        await api.setProjectTeam(result.project.id, values.specialist_ids)
      }
      setProjectOpen(false)
      form.resetFields()
      await refreshProjects()
      leaveExternalSession()
      setProjectId(result.project.id)
      setExpanded((prev) => ({ ...prev, [result.project.id]: true }))
      message.success('项目已创建，服务器工作区已准备好')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function newSession(targetId = projectId) {
    if (!targetId) return
    try {
      const result = await api.createProjectSession(targetId)
      setSessionsByProject((prev) => ({
        ...prev,
        [targetId]: [
          {
            session_id: result.session.session_id,
            employee_id: project?.employee_id || '',
            title: result.session.title,
          },
          ...(prev[targetId] || []),
        ],
      }))
      leaveExternalSession()
      setProjectId(targetId)
      setSessionId(result.session.session_id)
      sessionIdRef.current = result.session.session_id
      setMessages([])
      setPendingInterrupt(null)
      setTeamResult(null)
      setAutoTeam(false)
      watchRunRef.current = ''
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function selectSession(id: string) {
    leaveExternalSession()
    const marker = readActiveChat()
    const runningHere = runningSessionIds.has(id)
      || sendingSessionIdRef.current === id
      || (marker?.sessionId === id)
    sessionIdRef.current = id
    setSessionId(id)
    if (!runningHere) {
      await loadMessages(id)
      return
    }
    // 切回仍在执行的会话：恢复运行态、执行链路轮询与流式接续。
    const startedAt = runningStartedAtRef.current[id]
      || (marker?.sessionId === id ? marker.startedAt : new Date().toISOString())
    markSending(id, true)
    markSessionRunning(id, true)
    await loadMessages(id, false)
    if (sessionIdRef.current !== id) return
    resetProcessTracking()
    fileEventCursorRef.current = ''
    startProcessWatch(id, startedAt, () => {
      void (async () => {
        if (sessionIdRef.current === id) {
          await loadMessages(id, false)
          stopProcessWatch()
          stopFileWatch()
          markSending(undefined, false)
          setLiveRoundFinished(true)
        }
        markSessionRunning(id, false)
        const currentMarker = readActiveChat()
        if (currentMarker?.sessionId === id) {
          localStorage.removeItem('cq:active-chat')
          setActiveChat(null)
        }
      })()
    })
    void resumeSavedCoreRun(id, true, startedAt, true)
  }

  const messageActionsDisabled = sending || externalRunning || messageActionBusy
    || chatReadOnly || Boolean(pendingInterrupt) || teamLoading
    || teamResult?.status === 'running' || teamResult?.status === 'waiting_confirmation'

  /** 会话内可回退的消息序列（与 session_message 落库顺序一致）。 */
  function persistedMessages(list: UiMessage[] = messages) {
    return list.filter((item) => item.role === 'user' || item.role === 'assistant')
  }

  async function rewindSessionTo(keepCount: number) {
    if (!sessionId || !sessionIdRef.current) return
    const id = sessionIdRef.current
    await api.rewindSession(id, keepCount)
    await loadMessages(id, false)
    setEditingMessageId(null)
    setEditingContent('')
  }

  function startEditMessage(item: UiMessage) {
    if (messageActionsDisabled) return
    setEditingMessageId(item.id)
    setEditingContent(item.content)
  }

  async function submitEditMessage(item: UiMessage) {
    const text = editingContent.trim()
    if (!text) {
      message.warning('消息内容不能为空')
      return
    }
    if (messageActionsDisabled) return
    const persisted = persistedMessages()
    const anchor = persisted.findIndex((entry) => entry.id === item.id)
    if (anchor < 0) return
    setMessageActionBusy(true)
    try {
      await rewindSessionTo(anchor)
      await sendDirect(text, item.attachments || [], true, true)
    } catch (error) {
      message.error((error as Error).message || '编辑发送失败')
    } finally {
      setMessageActionBusy(false)
    }
  }

  function rollbackUserMessage(item: UiMessage) {
    if (messageActionsDisabled) return
    const persisted = persistedMessages()
    const anchor = persisted.findIndex((entry) => entry.id === item.id)
    if (anchor < 0) return
    Modal.confirm({
      title: '回退到此处',
      content: '将删除这条消息及其之后的全部对话，并把原内容放回输入框（不上传附件）；此操作不可恢复。',
      okText: '回退',
      cancelText: '取消',
      onOk: async () => {
        setMessageActionBusy(true)
        try {
          await rewindSessionTo(anchor)
          setInput(item.content)
          message.success('已回退，可将修改后的内容重新发送')
        } catch (error) {
          message.error((error as Error).message || '回退失败')
        } finally {
          setMessageActionBusy(false)
        }
      },
    })
  }

  function regenerateAssistant(item: UiMessage) {
    if (messageActionsDisabled) return
    const persisted = persistedMessages()
    const anchor = persisted.findIndex((entry) => entry.id === item.id)
    if (anchor < 0) return
    let userIndex = -1
    for (let index = anchor - 1; index >= 0; index -= 1) {
      if (persisted[index].role === 'user') {
        userIndex = index
        break
      }
    }
    if (userIndex < 0) {
      message.warning('找不到对应的用户消息，无法重新输出')
      return
    }
    const userMessage = persisted[userIndex]
    const text = userMessage.content.trim()
    if (!text) {
      message.warning('原始用户消息为空，无法重新输出')
      return
    }
    const run = async () => {
      setMessageActionBusy(true)
      try {
        await rewindSessionTo(userIndex)
        await sendDirect(text, userMessage.attachments || [], true, true)
      } catch (error) {
        message.error((error as Error).message || '重新输出失败')
      } finally {
        setMessageActionBusy(false)
      }
    }
    const hasLater = persisted.slice(anchor + 1).length > 0
    if (!hasLater) {
      void run()
      return
    }
    Modal.confirm({
      title: '重新输出',
      content: '将删除这条回复及其后的全部对话，并重新执行对应的用户消息；此操作不可恢复。',
      okText: '重新输出',
      cancelText: '取消',
      onOk: run,
    })
  }

  function branchChat(anchor?: UiMessage) {
    if (!sessionId || !projectId || sending) return
    const sourceId = sessionId
    const targetProject = projectId
    // 分支下标按已持久化的 user/assistant 消息计数，和 session_message 顺序一致。
    const persisted = messages.filter((item) => item.role === 'user' || item.role === 'assistant')
    const anchorPos = anchor ? persisted.findIndex((item) => item.id === anchor.id) : -1
    const upToIndex = anchorPos >= 0 ? anchorPos : persisted.length - 1
    Modal.confirm({
      title: '创建对话分支',
      content: anchor
        ? '以这条回复为分支点，保留此前的对话上下文，新建一个分支会话；原会话保持不变。'
        : '将保留当前对话的上下文，新建一个分支会话；原会话保持不变。',
      okText: '创建分支',
      cancelText: '取消',
      onOk: async () => {
        try {
          const result = await api.branchSession(sourceId, upToIndex >= 0 ? upToIndex : undefined)
          await refreshProjectMeta(targetProject)
          leaveExternalSession()
          setSessionId(result.session.session_id)
          setPendingInterrupt(null)
          setInput('')
          setQueue(result.session.session_id, [])
          await loadMessages(result.session.session_id)
          message.success(
            result.context_cloned ? '分支已创建，已保留对话上下文' : '分支已创建（当前会话尚无模型上下文）',
          )
        } catch (error) {
          message.error((error as Error).message)
        }
      },
    })
  }

  /** 树右键：通用重命名弹窗（项目/会话共用）。 */
  function promptTreeRename(title: string, current: string, onSave: (value: string) => Promise<void>) {
    let value = current
    Modal.confirm({
      title,
      content: (
        <Input
          autoFocus
          defaultValue={current}
          maxLength={60}
          onChange={(event) => {
            value = event.target.value
          }}
        />
      ),
      okText: '保存',
      cancelText: '取消',
      onOk: async () => {
        const next = value.trim()
        if (!next) {
          message.warning('名称不能为空')
          throw new Error('empty name')
        }
        await onSave(next)
      },
    })
  }

  async function toggleProjectPin(target: ProjectInfo) {
    try {
      await api.updateProject(target.id, { pinned: !target.pinned_at })
      await refreshProjects()
      message.success(target.pinned_at ? '已取消置顶' : '项目已置顶')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function renameProject(target: ProjectInfo) {
    promptTreeRename('重命名项目', target.name, async (name) => {
      await api.updateProject(target.id, { name })
      await refreshProjects()
      message.success('项目已重命名')
    })
  }

  async function toggleSessionPin(target: ProjectSession, targetProjectId: string) {
    try {
      await api.updateSession(target.session_id, { pinned: !target.pinned_at })
      await refreshProjectMeta(targetProjectId)
      message.success(target.pinned_at ? '已取消置顶' : '会话已置顶')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function renameSession(target: ProjectSession, targetProjectId: string) {
    promptTreeRename('重命名会话', target.title || '新会话', async (title) => {
      await api.updateSession(target.session_id, { title })
      await refreshProjectMeta(targetProjectId)
      message.success('会话已重命名')
    })
  }

  function branchSessionFromTree(target: ProjectSession, targetProjectId: string) {
    Modal.confirm({
      title: '分叉会话',
      content: '将保留该会话的完整对话上下文，新建一个分支会话；原会话保持不变。',
      okText: '创建分支',
      cancelText: '取消',
      onOk: async () => {
        try {
          const result = await api.branchSession(target.session_id)
          await refreshProjectMeta(targetProjectId)
          leaveExternalSession()
          setProjectId(targetProjectId)
          setSessionId(result.session.session_id)
          setPendingInterrupt(null)
          setInput('')
          setQueue(result.session.session_id, [])
          await loadMessages(result.session.session_id)
          message.success(
            result.context_cloned ? '分支已创建，已保留对话上下文' : '分支已创建（该会话尚无模型上下文）',
          )
        } catch (error) {
          message.error((error as Error).message)
        }
      },
    })
  }

  function deleteSessionFromTree(target: ProjectSession, targetProjectId: string) {
    Modal.confirm({
      title: '删除会话？',
      content: '该会话及其消息会被删除，不可恢复；分支会话不受影响。',
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteSession(target.session_id)
          await refreshProjectMeta(targetProjectId)
          if (target.session_id === sessionId) {
            setSessionId(undefined)
            setMessages([])
            setPendingInterrupt(null)
            setTeamResult(null)
          }
          message.success('会话已删除')
        } catch (error) {
          message.error((error as Error).message)
        }
      },
    })
  }

  /** 消息携带的文件：可预览则打开弹层，否则直接下载（docs/41）。 */
  function openMessageFile(path: string) {
    if (!chatProject) return
    if (previewKind(path) !== 'none') {
      const file = files.find((item) => item.path === path)
      setPreviewFile(file || { path, size: 0, sha256: '', content_type: '' })
      return
    }
    const link = document.createElement('a')
    link.href = api.projectFileUrl(chatProject.id, path)
    link.rel = 'noopener'
    document.body.appendChild(link)
    link.click()
    link.remove()
  }

  async function ensureSession(): Promise<string> {
    if (sessionId) return sessionId
    if (!projectId) throw new Error('请先选择项目')
    const result = await api.createProjectSession(projectId)
    setSessionId(result.session.session_id)
    sessionIdRef.current = result.session.session_id
    setSessionsByProject((prev) => ({
      ...prev,
      [projectId]: [
        {
          session_id: result.session.session_id,
          employee_id: project?.employee_id || '',
          title: result.session.title,
        },
        ...(prev[projectId] || []),
      ],
    }))
    return result.session.session_id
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

  /** Run SSE 实时工具事件：开始即插入进行中步骤，结束更新耗时/结果。 */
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

  /**
   * 一轮任务按模型轮次拆分为多段过程：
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
    if ((sending || externalRunning) && !liveRoundFinished && item.streamingTurn) {
      const isLatestLive = item.id === liveStreaming?.id
      const turn = item.streamingTurn
      const turnEvents = liveTurnSegments.get(turn) || []
      const turnTools = liveTools.filter((tool) =>
        tool.turn != null ? tool.turn === turn : isLatestLive,
      )
      const turnStartedMs = item.startedAt ? Date.parse(item.startedAt) : NaN
      const turnElapsed = Number.isFinite(turnStartedMs)
        ? Math.max(0, Math.floor((Date.now() - turnStartedMs) / 1000))
        : (isLatestLive && sending ? elapsed : undefined)
      return (
        <ProcessBlock
          events={turnEvents}
          liveTools={turnTools}
          running={isLatestLive}
          answering={liveTextStarted}
          elapsed={isLatestLive ? turnElapsed : undefined}
          activeTool={isLatestLive ? activeToolLabel : undefined}
          onOpenSession={(id, title) => void openDelegationSession(id, title)}
        />
      )
    }
    return null
  }

  /** 过程事件合并 + 工具事件驱动刷新：写文件/办公写入后约 400ms 合并一次。 */
  function handleProcessEvents(page: AuditEvent[], projectId?: string) {
    const fresh = page.filter(
      (event) => PROCESS_EVENT_TYPES.has(event.event_type) && !processSeenRef.current.has(event.event_id),
    )
    if (fresh.length) {
      for (const event of fresh) processSeenRef.current.add(event.event_id)
      const merged = [...rawProcessEventsRef.current, ...fresh]
        .sort((a, b) => a.ts.localeCompare(b.ts))
      rawProcessEventsRef.current = merged
      const display = withLocalConfirms(merged)
      processEventsRef.current = display
      setProcessEvents(display)
    }
    const targetProject = projectId || project?.id
    if (!targetProject) return
    let latestTs = fileEventCursorRef.current
    let shouldRefresh = false
    for (const event of page) {
      if (event.ts > latestTs) latestTs = event.ts
      if (event.ts <= fileEventCursorRef.current || event.event_type !== 'tool_call') continue
      const tool = String(event.payload?.tool || '')
      if (tool === 'project.write_file' || tool.startsWith('office.')) {
        shouldRefresh = true
      }
    }
    fileEventCursorRef.current = latestTs
    if (shouldRefresh) {
      window.setTimeout(() => void refreshFiles(targetProject), 400)
    }
  }

  function stopProcessWatch() {
    if (processTimerRef.current !== null) {
      window.clearInterval(processTimerRef.current)
      processTimerRef.current = null
    }
  }

  function startProcessWatch(sessionId: string, startedAt?: string, onFinished?: () => void) {
    stopProcessWatch()
    const started = startedAt || new Date().toISOString()
    let finished = false
    let messageOutOnlyTicks = 0
    const tick = async () => {
      if (finished) return
      try {
        const items = await fetchProcessDelta(sessionId, started)
        handleProcessEvents(items)
        // 后台恢复的页面没有 chat Promise：靠 message_out 自行收尾，避免永久转圈。
        if (onFinished) {
          const msgPage = await api.sessionMessages(sessionId).catch(() => null)
          const msgItems = msgPage?.items || []
          const messageOutSeen = items.some(
            (event) => event.event_type === 'message_out' && event.ts >= started,
          )
          const assistantSeen = msgItems.some(
            (item) => item.role === 'assistant' && Boolean(item.created_at) && item.created_at! >= started,
          )
          if (messageOutSeen && !assistantSeen) {
            // 终态消息落库与 message_out 之间有极小窗口；先等少量轮询周期，
            // 避免刷新恢复时先收尾、之后 assistant 才落库导致“只看到用户输入”。
            messageOutOnlyTicks += 1
            if (messageOutOnlyTicks < 5) return
          }
          if (isRoundFinished(items, msgItems, started)) {
            finished = true
            stopProcessWatch()
            onFinished()
          }
        }
      } catch {
        // 过程日志失败不影响对话
      }
    }
    void tick()
    processTimerRef.current = window.setInterval(() => void tick(), 1000)
  }

  async function sendDirect(
    textArg?: string,
    pathsArg?: string[],
    force = false,
    appendUser = true,
    mentionEmployeeId?: string,
    mentions?: string[],
  ) {
    const text = (textArg ?? input).trim()
    if (!text || (sendingRef.current && sendingSessionIdRef.current === sessionIdRef.current && !force)) return
    const targetProject = chatProject
    const external = isExternalChat
    if (!targetProject && !external) {
      message.warning('请先新建或选择一个项目')
      return
    }
    const runEmployeeId = mentionEmployeeId
      || (external ? activeExternalSession?.employee_id : targetProject?.employee_id)
      || DEFAULT_EMPLOYEE_ID
    markSending(sessionIdRef.current, true)
    setInput('')
    const attachmentPaths = pathsArg ?? attachments.map((item) => item.path)
    if (appendUser) {
      const localUserId = newId()
      if (external) externalPendingUserRef.current = { id: localUserId, content: text }
      setMessages((prev) => [
        ...prev,
        { id: localUserId, role: 'user', content: text, attachments: attachmentPaths, local: true },
      ])
    }
    setAttachments([])
    let activeSession = sessionId
    let roundInterrupted = false
    let ownsStream: () => boolean = () => false
    const startedAt = new Date().toISOString()
    try {
      activeSession = await ensureSession()
      markSending(activeSession, true)
      markSessionRunning(activeSession, true)
      runningStartedAtRef.current[activeSession] = startedAt
      directSendingRef.current.add(activeSession)
      const owner = newId()
      streamOwnerRef.current[activeSession] = owner
      ownsStream = () => streamOwnerRef.current[activeSession || ''] === owner
      const marker: ActiveChat = {
        projectId: targetProject?.id || '', sessionId: activeSession, startedAt,
      }
      if (targetProject && !external) {
        localStorage.setItem('cq:active-chat', JSON.stringify(marker))
        setActiveChat(marker)
      }
      clearExternalWatch()
      resetProcessTracking()
      fileEventCursorRef.current = ''
      startProcessWatch(activeSession, startedAt)
      if (targetProject) startFileWatch(targetProject.id)
      const payloadText = attachmentPaths.length
        ? `${text}\n\n[已上传附件]\n${attachmentPaths.map((path) => `- ${path}`).join('\n')}`
        : text
      const turnMessageIds = new Map<number, string>()
      const turnTexts = new Map<number, { text: string; ts: string }>()
      let lastStreamingId: string | undefined
      const result = await api.chat({
        employee_id: runEmployeeId,
        chat_id: activeSession,
        user_id: 'console-user',
        text: payloadText,
        session_id: activeSession,
        ...(external ? { project_id: targetProject?.id || '' } : {}),
        mentions,
        attachments: attachmentPaths.length ? attachmentPaths : undefined,
        reasoning_effort: reasoningEffort === 'off' ? undefined : reasoningEffort,
        onDelta: (delta, turn) => {
          if (sessionIdRef.current !== activeSession || !ownsStream()) return
          const turnKey = turn || 1
          const prevText = turnTexts.get(turnKey)
          if (prevText) prevText.text += delta
          else turnTexts.set(turnKey, { text: delta, ts: new Date().toISOString() })
          setMessages((prev) => {
            const next = [...prev]
            let messageId = turnMessageIds.get(turnKey)
            let index = messageId ? next.findIndex((item) => item.id === messageId) : -1
            if (index < 0) {
              messageId = newId()
              turnMessageIds.set(turnKey, messageId)
              lastStreamingId = messageId
              if (external) externalPendingAssistantRef.current = { id: messageId }
              next.push({
                id: messageId, role: 'assistant', content: delta,
                streamingTurn: turnKey, startedAt: new Date().toISOString(), local: true,
              })
              return next
            }
            next[index] = { ...next[index], content: next[index].content + delta }
            return next
          })
        },
        onToolEvent: applyLiveToolEvent,
      })
      const stillViewingRound = sessionIdRef.current === activeSession && ownsStream()
      let ingestedItems = (
        (result.meta?.knowledge_ingested as Array<Record<string, any>> | undefined)
        || ((result as unknown as { knowledge_ingested?: Array<Record<string, any>> }).knowledge_ingested)
        || []
      ).filter((item) => item?.ok)
      let failedItems: Array<{ path: string; error?: string }> = []
      if (!ingestedItems.length && attachmentPaths.length && targetProject) {
        // Core 路径不在事件里携带入库结果：按工作区文件状态反查本轮附件的入库结果。
        try {
          const listed = await api.projectFiles(targetProject.id)
          const pathSet = new Set(attachmentPaths)
          const related = (listed.items || []).filter(
            (item) => pathSet.has(item.path) && item.ingest_status,
          )
          ingestedItems = related
            .filter((item) => item.ingest_status === 'ready')
            .map((item) => ({
              ok: true,
              path: item.path,
              chunks: item.chunk_count || 0,
              truncated: Boolean(item.truncated),
            }))
          failedItems = related
            .filter((item) => item.ingest_status === 'failed')
            .map((item) => ({ path: item.path, error: item.ingest_error }))
        } catch {
          // 入库状态查询失败不影响主流程
        }
      }
      if (ingestedItems.length) {
        const summary = ingestedItems
          .map((item) => `${item.path}（${item.chunks} 段${item.truncated ? '，内容超上限仅索引部分' : ''}）`)
          .join('、')
        message.info(`已切片存入知识库：${summary}，后续将按片段检索引用`)
      }
      if (failedItems.length) {
        const summary = failedItems
          .map((item) => `${item.path}${item.error ? `（${item.error}）` : ''}`)
          .join('、')
        message.warning(`附件自动入库失败，本轮按原文件读取：${summary}`)
      }
      if (result.cancelled || result.meta?.cancelled) {
        // docs/38 阶段 C：停止当前回合（已完成步骤保留），不生成空助手回复。
        if (external) {
          externalPendingUserRef.current = null
          externalPendingAssistantRef.current = null
        }
        if (!stillViewingRound) return
        setMessages((prev) => {
          const streamingIds = new Set(turnMessageIds.values())
          const next = prev.filter((item) => !streamingIds.has(item.id))
          next.push({
            id: newId(), role: 'notice', content: '已停止本轮处理（已完成步骤保留）',
          })
          return next
        })
        markSending(undefined, false)
        setLiveRoundFinished(true)
        setActiveChat(null)
        localStorage.removeItem('cq:active-chat')
        stopProcessWatch()
        setSessionId(activeSession)
        return
      }
      if (!stillViewingRound) {
        if (targetProject) await refreshProjectMeta(targetProject.id)
        return
      }
      let finalProcess: AuditEvent[] = []
      try {
        const fetched = await fetchProcessEventsSince(activeSession, startedAt)
        const built = buildRoundProcess(
          withLocalConfirms(fetched), turnMessageIds, lastStreamingId,
        )
        finalProcess = built.finalEvents
        if (sessionIdRef.current !== activeSession) return
        processEventsRef.current = finalProcess
        setProcessEvents(finalProcess)
      } catch {
        // 过程日志失败不影响最终回复
      }
      if (sessionIdRef.current !== activeSession) return
      roundInterrupted = result.status === 'interrupted'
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
      )
      setMessages((prev) => {
        // 最终输出完成：中间段落收进一级链路（二级分段），只保留最终回答气泡。
        const next = prev.filter((item) => !intermediateIds.has(item.id))
        const finalContent = result.final_text || (
          roundInterrupted ? '已暂停，等待人工确认。' : '（员工本轮未返回文本）'
        )
        const streamingIndex = finalAssistantId
          ? next.findIndex((item) => item.id === finalAssistantId)
          : -1
        if (streamingIndex >= 0) {
          next[streamingIndex] = {
            ...next[streamingIndex], content: finalContent, result,
            process: finalProcess, streamingTurn: undefined,
            ...(roundSections ? { sections: roundSections } : { sections: undefined }),
          }
          return next
        }
        next.push({
          id: finalAssistantId, role: 'assistant', content: finalContent, result,
          process: finalProcess, local: true,
          ...(roundSections ? { sections: roundSections } : {}),
        })
        return next
      })
      // 过程链路已挂到最终消息上，底部运行中块立即退场，避免收尾阶段重复闪现。
      setLiveRoundFinished(true)
      if (external) {
        externalPendingAssistantRef.current = roundInterrupted
          ? null
          : { id: finalAssistantId }
      }
      setPendingInterrupt(roundInterrupted ? result.interrupts?.[0] ?? {} : null)
      // 只刷新会话列表和文件，避免重新拉消息把本轮 process 详情覆盖掉
      if (targetProject) {
        await refreshProjectMeta(targetProject.id)
        // 委派的子会话可能在主请求返回后仍在写文件，延迟补刷两次
        window.setTimeout(() => void refreshFiles(targetProject.id), 3000)
        window.setTimeout(() => void refreshFiles(targetProject.id), 8000)
      }
      setSessionId(activeSession)
    } catch (error) {
      const detail = (error as Error).message
      if (external) {
        externalPendingUserRef.current = null
        externalPendingAssistantRef.current = null
      }
      if (sessionIdRef.current === activeSession && ownsStream()) {
        message.error(detail)
        setLiveRoundFinished(true)
        setMessages((prev) => [
          ...prev,
          { id: newId(), role: 'system', content: `发送失败：${detail}` },
        ])
      }
    } finally {
      if (activeSession) directSendingRef.current.delete(activeSession)
      const ownsEnd = activeSession ? ownsStream() : false
      if (ownsEnd) {
        if (sendingSessionIdRef.current === activeSession) markSending(undefined, false)
        if (sessionIdRef.current === activeSession) {
          stopProcessWatch()
          stopFileWatch()
          if (!external) {
            localStorage.removeItem('cq:active-chat')
            setActiveChat(null)
          }
        }
        markSessionRunning(activeSession, false)
      }
      if (targetProject) void refreshFiles(targetProject.id)
      // docs/38 阶段 A：回合结束后自动补发该会话的待发送队列。
      // 用户切走了会话、出现待确认中断、团队任务运行中 → 暂停自动补发。
      const queue = activeSession ? queueRef.current[activeSession] || [] : []
      if (
        activeSession &&
        ownsEnd &&
        queue.length > 0 &&
        sessionIdRef.current === activeSession &&
        !roundInterrupted &&
        !teamLoading
      ) {
        const [next, ...rest] = queue
        setQueue(activeSession, rest)
        void sendDirect(next, [], true, true)
      }
    }
  }

  // docs/38 阶段 B：Ctrl+Enter 插队——消息在下一个模型步边界注入，
  // 不打断正在执行的工具（Cursor/Claude 同款语义）。
  async function steerNow() {
    const text = input.trim()
    if (!text) return
    const steerSessionId = sendingSessionIdRef.current
    if (!steerSessionId) {
      void send()
      return
    }
    setInput('')
    setMessages((prev) => [
      ...prev,
      { id: newId(), role: 'user', content: text, delivery: 'steered' },
    ])
    try {
      const r = await api.steer({ session_id: steerSessionId, text, user_id: 'console-user' })
      if (r.status === 'idle') {
        // 回合刚好结束：转普通发送（消息已上屏，不重复追加）
        await sendDirect(text, [], true, false)
      }
      // queued：当前回合的最终回复会吸收这条消息，无需再处理
    } catch (error) {
      message.error((error as Error).message)
      // steer 失败回退待发送队列，消息不丢
      enqueuePending(steerSessionId, text)
    }
  }

  // docs/38 阶段 C：停止当前回合；队列保留，停止后自动继续补发。
  async function stopRound() {
    const stopSessionId = sendingSessionIdRef.current || sessionId
    if (!stopSessionId) return
    try {
      const r = await api.stop(stopSessionId)
      if (!r.cancelled) message.info(r.detail)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  // 团队任务流式跟踪：只更新内联状态条，不再自动弹出模态框。
  function streamTeamRun(initial: TeamRun): Promise<TeamRun> {
    return new Promise((resolve) => {
      const source = new EventSource(api.teamStreamUrl(initial.project_id, initial.id))
      let latest = initial
      let settled = false
      const finish = () => {
        if (settled) return
        settled = true
        source.close()
        window.clearInterval(pollTimer)
        resolve(latest)
      }
      const TERMINAL = new Set(['completed', 'partial', 'failed', 'cancelled', 'waiting_confirmation'])
      source.onmessage = (event) => {
        try {
          latest = JSON.parse(event.data) as TeamRun
          setTeamResult(latest)
          if (TERMINAL.has(latest.status)) finish()
        } catch {
          // 忽略非 JSON 心跳
        }
      }
      // SSE 经网关代理时可能丢失 done 事件；每 3 秒主动轮询一次状态作为兜底，
      // 确保终态一定能被捕获并结束等待。
      const pollTimer = window.setInterval(async () => {
        if (settled) return
        try {
          const data = await api.getTeamRun(initial.project_id, initial.id)
          latest = data.run
          setTeamResult(data.run)
          if (TERMINAL.has(data.run.status)) finish()
        } catch {
          // 轮询失败时保持现有状态，等待下一次
        }
      }, 3000)
      source.addEventListener('done', finish)
      source.onerror = () => {
        if (!settled) void api.getTeamRun(initial.project_id, initial.id).then((data) => {
          latest = data.run
          setTeamResult(data.run)
          if (TERMINAL.has(data.run.status)) finish()
        }).catch(() => {})
      }
      window.setTimeout(finish, 10 * 60 * 1000)
    })
  }

  async function startAutoTeam(text: string, employeeIds: string[], appendUser = true) {
    if (!chatProject || employeeIds.length < 2) return
    let activeSession: string
    try {
      activeSession = await ensureSession()
    } catch (error) {
      message.error((error as Error).message)
      return
    }
    setTeamLoading(true)
    setAutoTeam(true)
    setTeamResult(null)
    if (appendUser) {
      setMessages((prev) => [...prev, { id: newId(), role: 'user', content: text }])
    }
    try {
      const created = await api.startTeamRun(chatProject.id, {
        text,
        specialist_ids: employeeIds,
        budget_tokens: 100000,
        max_parallel: Math.min(2, employeeIds.length),
        session_id: activeSession,
      })
      setTeamResult(created.run)
      setTeamHistory((prev) => [created.run, ...prev].slice(0, 8))
      markSending(undefined, false)
      const current = await streamTeamRun(created.run)
      // 结果由后端回写为会话消息；重新拉取，保证刷新/切会话后也能看到。
      if (sessionIdRef.current === activeSession) {
        await loadMessages(activeSession)
      }
      await refreshProjectMeta(chatProject.id)
      setTeamResult(current)
      if (current.status === 'completed') {
        message.success('团队任务已完成')
      } else if (current.status === 'waiting_confirmation') {
        message.warning('团队任务等待人工确认')
      } else {
        message.warning(`团队任务状态：${current.status}`)
      }
    } catch (error) {
      message.error((error as Error).message)
      markSending(undefined, false)
    } finally {
      setTeamLoading(false)
    }
  }

  function detectMentionAt(el: HTMLTextAreaElement) {
    const caret = el.selectionStart ?? 0
    const before = el.value.slice(0, caret)
    const at = before.lastIndexOf('@')
    if (at < 0) return null
    const query = before.slice(at + 1)
    if (/\s/.test(query)) return null
    return { at, query }
  }

  function syncMention(el: HTMLTextAreaElement) {
    const hit = detectMentionAt(el)
    if (!hit) {
      setMentionOpen(false)
      return
    }
    setMentionAt(hit.at)
    setMentionQuery(hit.query)
    setMentionIndex(0)
    setMentionOpen(true)
  }

  function openMentionPicker() {
    if (chatReadOnly) return
    const el = textareaRef.current
    const start = el?.selectionStart ?? input.length
    const end = el?.selectionEnd ?? start
    setInput(`${input.slice(0, start)}@${input.slice(end)}`)
    setMentionAt(start)
    setMentionQuery('')
    setMentionIndex(0)
    setMentionOpen(true)
    requestAnimationFrame(() => {
      if (!el) return
      el.focus()
      const caret = start + 1
      el.setSelectionRange(caret, caret)
    })
  }

  function chooseMention(employee: Employee) {
    const el = textareaRef.current
    const caret = el?.selectionStart ?? input.length
    const start = mentionAt >= 0 ? Math.min(mentionAt, caret) : caret
    const end = Math.max(caret, start + 1)
    setInput(`${input.slice(0, start)}@${employee.name} ${input.slice(end)}`)
    setMentionOpen(false)
    setMentionQuery('')
    setMentionAt(-1)
    requestAnimationFrame(() => {
      if (!el) return
      el.focus()
      const caretAfter = start + employee.name.length + 2
      el.setSelectionRange(caretAfter, caretAfter)
    })
  }

  async function send() {
    const text = input.trim()
    if (!text || (!project && !isExternalChat) || sendLockRef.current) return
    const attachmentPaths = attachments.map((item) => item.path)
    // docs/38 阶段 A：运行中 Enter 入待发送队列，回合结束自动补发
    if (sending) {
      if (sessionId) enqueuePending(sessionId, text)
      setInput('')
      setAttachments([])
      return
    }
    sendLockRef.current = true
    setInput('')
    setAttachments([])
    markSending(sessionIdRef.current, true)
    // 先把用户消息上屏：路由/建会话都不再让欢迎页空等
    const localUserId = newId()
    if (isExternalChat) externalPendingUserRef.current = { id: localUserId, content: text }
    setMessages((prev) => [
      ...prev,
      { id: localUserId, role: 'user', content: text, attachments: attachmentPaths, local: true },
    ])
    setMentionOpen(false)
    const typedMentions = activeEmployees
      .filter((emp) => text.includes(`@${emp.name}`) || text.includes(`@${emp.employee_id}`))
      .map((emp) => emp.employee_id)
    const mentions = Array.from(new Set(typedMentions))
    try {
      // 单个 @ 只影响本轮：直接把这一轮交给被 @ 的员工，不改变会话绑定。
      if (mentions.length === 1) {
        markSending(undefined, false)
        await sendDirect(text, attachmentPaths, true, false, mentions[0], mentions)
        return
      }
      if (teamEnabled && mentions.length > 1 && chatProject) {
        // 多个 @ 仍走团队协作路由。
        try {
          const route = await api.routeTask(chatProject.id, { text, mentions, team_enabled: true })
          if (route.mode === 'team' && route.specialists.length === 2) {
            await startAutoTeam(text, route.specialists.map((item) => item.employee_id), false)
            return
          }
          if (route.mode === 'ask' && route.suggested.length >= 1) {
            const existing = route.specialists.slice(0, 1)
            const suggested = route.suggested.slice(0, 2 - existing.length)
            const ids = [...existing, ...suggested].map((item) => item.employee_id)
            if (ids.length === 2) {
              markSending(undefined, false)
              const names = [...existing, ...suggested].map((item) => item.name).join('、')
              Modal.confirm({
                title: '建议补入专业智能体',
                content: `${route.reason}：${names}。是否拉入并组成团队？`,
                okText: '拉入并组队',
                cancelText: '不拉入，主员工直接做',
                onOk: async () => {
                  await startAutoTeam(text, ids, false)
                },
                onCancel: async () => {
                  await sendDirect(text, attachmentPaths, true, false, undefined, mentions)
                },
              })
              return
            }
          }
        } catch {
          // 路由失败不阻断普通对话，回退主员工。
        }
      }
      markSending(undefined, false)
      await sendDirect(text, attachmentPaths, true, false, undefined, mentions)
    } finally {
      sendLockRef.current = false
    }
  }

  async function savePresetTeam() {
    if (!project) return
    setPresetLoading(true)
    try {
      await api.setProjectTeam(project.id, presetIds, presetCaps)
      setPresetOpen(false)
      message.success('预置团队已保存')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setPresetLoading(false)
    }
  }

  async function openPresetTeam() {
    if (!project) return
    try {
      const result = await api.projectTeam(project.id)
      setPresetIds(result.items.map((item) => item.employee_id))
      const caps: Record<string, string> = {}
      result.items.forEach((item) => { caps[item.employee_id] = item.capability || '' })
      setPresetCaps(caps)
      setPresetOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function resume(answer: string) {
    if (!sessionId || sending) return
    const activeSession = sessionIdRef.current || sessionId
    markSessionRunning(activeSession, true)
    const resumeStartedAt = new Date().toISOString()
    runningStartedAtRef.current[activeSession] = resumeStartedAt
    const owner = newId()
    streamOwnerRef.current[activeSession] = owner
    const ownsResume = () => streamOwnerRef.current[activeSession] === owner
    const question = pendingInterrupt ? interruptText(pendingInterrupt) : ''
    const confirmEvent = humanConfirmEvent(answer, question)
    // 点击确认后立即收起确认卡，把确认动作折叠进执行链路。
    setPendingInterrupt(null)
    markSending(sessionIdRef.current, true)
    const startedAt = resumeStartedAt
    clearExternalWatch()
    resetProcessTracking()
    confirmEventsRef.current = [confirmEvent]
    processEventsRef.current = [confirmEvent]
    setProcessEvents([confirmEvent])
    startProcessWatch(activeSession, startedAt)
    const turnMessageIds = new Map<number, string>()
    const turnTexts = new Map<number, { text: string; ts: string }>()
    let lastStreamingId: string | undefined
    try {
      const result = await api.resume(activeSession, answer, (delta, turn) => {
        if (sessionIdRef.current !== activeSession || !ownsResume()) return
        const turnKey = turn || 1
        const prevText = turnTexts.get(turnKey)
        if (prevText) prevText.text += delta
        else turnTexts.set(turnKey, { text: delta, ts: new Date().toISOString() })
        setMessages((prev) => {
          const next = [...prev]
          let messageId = turnMessageIds.get(turnKey)
          let index = messageId ? next.findIndex((item) => item.id === messageId) : -1
          if (index < 0) {
            messageId = newId()
            turnMessageIds.set(turnKey, messageId)
            lastStreamingId = messageId
            if (isExternalChat) externalPendingAssistantRef.current = { id: messageId }
            next.push({
              id: messageId, role: 'assistant', content: delta,
              streamingTurn: turnKey, startedAt: new Date().toISOString(), local: true,
            })
            return next
          }
          next[index] = { ...next[index], content: next[index].content + delta }
          return next
        })
      }, applyLiveToolEvent)
      let finalProcess: AuditEvent[] = []
      try {
        const fetched = await fetchProcessEventsSince(activeSession, startedAt)
        const built = buildRoundProcess(
          withLocalConfirms(fetched), turnMessageIds, lastStreamingId,
        )
        finalProcess = built.finalEvents
        if (sessionIdRef.current !== activeSession) return
        processEventsRef.current = finalProcess
        setProcessEvents(finalProcess)
      } catch {
        // 过程日志失败不影响恢复结果
      }
      if (sessionIdRef.current !== activeSession) return
      const stillInterrupted = result.status === 'interrupted'
      const finalContent = answer === '取消'
        ? '已取消本次操作。'
        : (result.final_text || (
          stillInterrupted ? '已继续执行，等待下一步确认。' : '（员工本轮未返回文本）'
        ))
      const finalAssistantId = lastStreamingId || newId()
      const newSegments = [...turnMessageIds.entries()]
        .filter(([, id]) => id !== finalAssistantId)
        .sort((a, b) => a[0] - b[0])
        .map(([turn, id]) => ({ turn, text: turnTexts.get(turn)?.text || '' }))
        .filter((segment) => segment.text.trim())
      const newSections = buildRoundSections(finalProcess, newSegments) || []
      const intermediateIds = new Set(
        [...turnMessageIds.entries()]
          .filter(([, id]) => id !== finalAssistantId)
          .map(([, id]) => id),
      )
      setMessages((prev) => {
        const next = [...prev]
        let priorEvents: AuditEvent[] = []
        let priorSections: ProcessSection[] = []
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
        const sections = mergeSections(priorSections, newSections)
        const combinedEvents = dedupeEvents([...priorEvents, ...finalProcess])
        const cleaned = next.filter((item) => !intermediateIds.has(item.id))
        const streamingIndex = finalAssistantId
          ? cleaned.findIndex((item) => item.id === finalAssistantId)
          : -1
        if (streamingIndex >= 0) {
          cleaned[streamingIndex] = {
            ...cleaned[streamingIndex], content: finalContent, result,
            process: combinedEvents, streamingTurn: undefined,
            ...(sections.length ? { sections } : { sections: undefined }),
          }
          return cleaned
        }
        cleaned.push({
          id: finalAssistantId, role: 'assistant', content: finalContent,
          result, process: combinedEvents, local: true,
          ...(sections.length ? { sections } : {}),
        })
        return cleaned
      })
      setLiveRoundFinished(true)
      if (isExternalChat) {
        externalPendingAssistantRef.current = stillInterrupted ? null : { id: finalAssistantId }
      }
      setPendingInterrupt(stillInterrupted ? result.interrupts?.[0] ?? {} : null)
    } catch (error) {
      setLiveRoundFinished(true)
      if (isExternalChat) externalPendingAssistantRef.current = null
      message.error((error as Error).message)
      setMessages((prev) => [
        ...prev,
        { id: newId(), role: 'system', content: `确认失败：${(error as Error).message}` },
      ])
    } finally {
      if (ownsResume()) {
        if (sendingSessionIdRef.current === activeSession) markSending(undefined, false)
        stopProcessWatch()
        markSessionRunning(activeSession, false)
      }
    }
  }

  async function uploadOne(file: File, path: string) {
    if (!projectId) return
    try {
      await api.uploadProjectFile(projectId, file, path)
    } catch (error) {
      message.error(`${path}：${(error as Error).message}`)
    }
  }

  async function uploadFiles(fileList: File[]) {
    if (!projectId || fileList.length === 0) return
    setUploading(true)
    let done = 0
    try {
      for (const file of fileList) {
        const relative = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name
        await uploadOne(file, relative)
        done += 1
      }
      message.success(`已上传 ${done} 个文件到项目工作区`)
      const result = await api.projectFiles(projectId)
      setFiles(result.items)
      await refreshProjects()
    } finally {
      setUploading(false)
    }
  }

  async function removeFile(path: string) {
    if (!projectId) return
    try {
      const meta = files.find((item) => item.path === path)
      const result = await api.deleteProjectFile(
        projectId, meta?.file_id ? { file_id: meta.file_id, path } : { path },
      )
      setFiles((prev) => prev.filter((item) => item.path !== path))
      setAttachments((prev) => prev.filter((item) => item.path !== path))
      await loadOpenChanges(projectId)
      const conflicts = (result as any)?.conflicts_marked
      if (conflicts?.length) {
        message.info('相关待审查变更已标记为冲突')
      }
      await refreshProjects()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function loadVersionsFor(path: string, meta?: ProjectFile | null, fileIdOverride?: string) {
    if (!projectId) return
    try {
      const fileMeta = meta || files.find((item) => item.path === path) || null
      const fileId = fileMeta?.file_id || fileIdOverride
      const target = fileId
        ? { file_id: fileId, include_deleted: 1, include_legacy: 1 }
        : { path, include_deleted: 1, include_legacy: 1 }
      const result = await api.projectFileVersions(projectId, target)
      setVersions(result.items || [])
      setLegacyVersions(result.legacy_items || [])
      setVersionFile(path)
      setVersionFileMeta(fileMeta || (fileIdOverride ? {
        path, file_id: fileIdOverride, size: 0, sha256: '', content_type: '',
      } : null))
      setRevisionItems({})
      setCompareFrom('')
      setCompareTo('')
      setVersionDiff(null)
      setTagFilter('')
      setTagEditVersion('')
      setNewTagName('')
      setTimeline([])
      setTimelineCursor(null)
      setTimelineHasMore(false)
      await Promise.all([loadRevisions(true), loadTimeline(true)])
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function openVersions(path: string, fileId?: string) {
    if (!projectId) return
    await loadVersionsFor(path, undefined, fileId)
    setVersionsOpen(true)
  }

  async function attachFiles(fileList: File[]) {
    const targetProjectId = chatProject?.id
    if (!targetProjectId || fileList.length === 0) {
      if (isExternalChat && !targetProjectId) {
        message.info('当前外部会话未绑定项目，暂不能上传到工作区')
      }
      return
    }
    setUploading(true)
    try {
      const added: ProjectFile[] = []
      for (const file of fileList) {
        const relative = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name
        const result = await api.uploadProjectFile(targetProjectId, file, relative)
        added.push({
          path: result.file.path,
          size: result.file.size,
          sha256: result.file.sha256,
          content_type: result.file.content_type,
        })
        if (result.auto_kb) {
          message.info(
            `「${result.file.path}」超过 ${result.kb_threshold_mb ?? 1}MB，发送时将自动切片存入知识库`,
          )
        }
      }
      setAttachments((prev) => [...prev, ...added])
      setFiles((prev) => [...prev, ...added])
      await refreshProjects()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setUploading(false)
    }
  }

  async function changeModel(value: string) {
    const [providerId, modelName] = value.split('::')
    const provider = providers.find((item) => item.id === providerId)
    if (!provider || !modelName) return
    setModelSaving(true)
    try {
      await api.setDefaultModel(providerId, modelName)
      setModelValue(value)
      message.success(`已切换到 ${modelName}`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setModelSaving(false)
    }
  }

  async function openProjectSettings(targetId = project?.id) {
    const target = projects.find((item) => item.id === targetId)
    if (!target) return
    setProjectId(target.id)
    setSettingsProjectId(target.id)
    settingsForm.setFieldsValue({ name: target.name, description: target.description })
    try {
      const [result, directory] = await Promise.all([
        api.projectMembers(target.id), api.authUsers(),
      ])
      setMembers(result.items)
      setDirectoryUsers(directory.items.filter((user) => user.status === 'active'))
      setSettingsOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function saveProjectSettings(values: { name: string; description?: string }) {
    if (!settingsProjectId) return
    try {
      await api.updateProject(settingsProjectId, {
        name: values.name,
        description: values.description || '',
      })
      setSettingsOpen(false)
      await refreshProjects()
      message.success('项目已更新')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function archiveProject(targetId = project?.id) {
    if (!targetId) return
    Modal.confirm({
      title: '归档项目？',
      content: '归档后项目仍保留，但不再出现在活跃项目里。',
      okText: '归档',
      cancelText: '取消',
      onOk: async () => {
        await api.updateProject(targetId, { status: 'archived' })
        setShowArchived(true)
        await refreshProjects(true)
        setProjectId(targetId)
        message.success('项目已归档，历史记录可查看，恢复后可继续执行')
      },
    })
  }

  function deleteProject(targetId = project?.id) {
    if (!targetId) return
    Modal.confirm({
      title: '删除项目？',
      content: '项目、会话和服务器工作区文件都会被删除，不可恢复。',
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        await api.deleteProject(targetId)
        await refreshProjects()
        setProjectId(undefined)
        setSettingsOpen(false)
        message.success('项目已删除')
      },
    })
  }

  async function restoreProject(targetId = project?.id) {
    if (!targetId) return
    try {
      await api.updateProject(targetId, { status: 'active' })
      await refreshProjects(true)
      setShowArchived(true)
      setSettingsOpen(false)
      message.success('项目已恢复；如需定时执行，请重新启用调度任务')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function addMember() {
    if (!settingsProjectId || !memberName.trim()) return
    try {
      await api.addProjectMember(settingsProjectId, { user_id: memberName.trim(), role: memberRole })
      const result = await api.projectMembers(settingsProjectId)
      setMembers(result.items)
      setMemberName('')
      message.success('成员已添加')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function changeMemberRole(userId: string, role: 'member' | 'viewer') {
    if (!settingsProjectId) return
    try {
      const result = await api.updateProjectMember(settingsProjectId, userId, role)
      setMembers((prev) => prev.map((item) => item.user_id === userId ? result.member : item))
      message.success('成员角色已更新，权限立即生效')
    } catch (error) {
      message.error((error as Error).message)
      const refreshed = await api.projectMembers(settingsProjectId)
      setMembers(refreshed.items)
    }
  }

  function transferProject(userId: string) {
    if (!settingsProjectId) return
    modal.confirm({
      title: `将项目转让给 ${userId}？`,
      content: '转让后你将成为普通成员，对方成为负责人并获得项目管理权限。此操作会写入管理审计。',
      okText: '确认转让',
      cancelText: '取消',
      onOk: async () => {
        try {
          const result = await api.transferProject(settingsProjectId, userId)
          setProjects((prev) => prev.map((item) => item.id === settingsProjectId
            ? { ...result.project, role: result.role as ProjectInfo['role'] }
            : item))
          const members = await api.projectMembers(settingsProjectId)
          setMembers(members.items)
          message.success('项目负责人已转让')
          if (result.role !== 'owner') setSettingsOpen(false)
        } catch (error) {
          message.error((error as Error).message)
        }
      },
    })
  }

  async function removeMember(userId: string) {
    if (!settingsProjectId) return
    try {
      await api.removeProjectMember(settingsProjectId, userId)
      setMembers((prev) => prev.filter((item) => item.user_id !== userId))
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function runTeam() {
    if (!project || !teamText.trim()) return
    if (teamSpecIds.length < 2) {
      message.warning('请选择至少两名 specialist')
      return
    }
    setTeamLoading(true)
    let activeSession = sessionId
    try {
      activeSession = await ensureSession()
      const result = await api.teamRun(project.id, {
        text: teamText.trim(),
        specialist_ids: teamSpecIds,
        budget_tokens: 100000,
        max_parallel: 2,
        session_id: activeSession,
      })
      setTeamResult(result.run)
      setTeamHistory((prev) => [result.run, ...prev].slice(0, 8))
      // 创建成功后立即让出确认/取消按钮；SSE 和轮询继续在后台更新任务卡。
      setTeamOpen(false)
      setTeamLoading(false)
      const current = await streamTeamRun(result.run)
      setTeamResult(current)
      if (sessionIdRef.current === activeSession) await loadMessages(activeSession)
      if (current.status === 'completed') {
        message.success('团队任务已完成')
      } else if (current.status === 'partial') {
        message.warning('团队任务部分完成，请查看失败子任务')
      } else if (current.status === 'failed') {
        message.error('团队任务失败，请查看子任务与处理记录')
      } else if (current.status === 'waiting_confirmation') {
        message.warning('团队任务等待人工确认')
      }
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTeamLoading(false)
    }
  }

  async function stopTeam() {
    if (!project || !teamResult) return
    try {
      const result = await api.cancelTeamRun(project.id, teamResult.id)
      setTeamResult(result.run)
      if (result.run.session_id) await loadMessages(result.run.session_id)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function retryTeam() {
    if (!project || !teamResult || projectReadOnly) return
    const previous = teamResult
    const activeSession = previous.session_id || sessionId
    setTeamLoading(true)
    try {
      const result = await api.retryTeamRun(project.id, previous.id)
      setTeamResult(result.run)
      setTeamHistory((items) => [result.run, ...items].slice(0, 8))
      setTeamOpen(false)
      if (result.run.session_id) await loadMessages(result.run.session_id)
      const current = await streamTeamRun(result.run)
      setTeamResult(current)
      if (activeSession && sessionIdRef.current === activeSession) {
        await loadMessages(activeSession)
      }
      if (current.status === 'completed') {
        message.success('团队任务已重试完成')
      } else if (current.status === 'partial') {
        message.warning('重试后仍有部分子任务失败，请查看失败原因')
      } else if (current.status === 'failed') {
        message.error('团队任务重试失败，请查看子任务与处理记录')
      } else if (current.status === 'cancelled') {
        message.info('团队任务已取消')
      } else if (current.status === 'waiting_confirmation') {
        message.warning('重试任务等待人工确认')
      }
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTeamLoading(false)
    }
  }

  async function confirmTeamTask(taskId: string) {
    if (!project || !teamResult) return
    setTeamLoading(true)
    try {
      const result = await api.confirmTeamTask(project.id, teamResult.id, taskId)
      setTeamResult(result.run)
      if (result.run.session_id) await loadMessages(result.run.session_id)
      message.success('已确认并继续')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTeamLoading(false)
    }
  }

  // docs/40 P2：查看某个任务（含动态子任务）的独立会话。
  async function openTaskSession(task: TeamTask) {
    if (!task.session_id) return
    stopChildSessionWatch()
    setDelegationSession(null)
    setTaskSessionTask(task)
    setTaskSessionOpen(true)
    setTaskSessionMessages([])
    setTaskSessionEvents([])
    try {
      const [result, events] = await Promise.all([
        api.sessionMessages(task.session_id),
        loadSessionEvents(task.session_id).catch(() => [] as AuditEvent[]),
      ])
      setTaskSessionMessages(result.items)
      setTaskSessionEvents(events)
    } catch (error) {
      message.error((error as Error).message)
    }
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
      setTaskSessionMessages(result.items)
      setTaskSessionEvents(events.filter((event) => PROCESS_EVENT_TYPES.has(event.event_type)))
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
    setTaskSessionMessages([])
    setTaskSessionEvents([])
    setTaskSessionTask(null)
    setTaskSessionOpen(true)
    const events = await loadChildSession(sessionId)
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

  async function openProfile() {
    setProfileOpen(true)
    if (!usage) {
      try {
        setUsage(await api.usageSummary())
      } catch (error) {
        message.error((error as Error).message)
      }
    }
  }

  const skuLabel = license
    ? ({ agent: '数字员工版', matrix: '矩阵协同版', platform: '企业数字员工平台' } as Record<string, string>)[license.sku] || license.sku
    : '未加载'

  function openTeamPanel() {
    setTeamOpen(true)
    setAutoTeam(
      Boolean(
        teamResult &&
        (teamResult.status === 'running' || teamResult.status === 'waiting_confirmation'),
      ),
    )
    setTeamSpecIds(
      activeEmployees
        .filter((item) => item.employee_id !== chatEmployee?.employee_id)
        .slice(0, 2)
        .map((item) => item.employee_id),
    )
    if (chatProject) {
      // 默认选中最近一次团队任务，避免打开面板一片空白。
      void api.teamRuns(chatProject.id)
        .then((result) => {
          setTeamHistory(result.items)
          setTeamResult((prev) => {
            if (prev && result.items.some((item) => item.id === prev.id)) return prev
            return result.items[0] ?? null
          })
        })
        .catch(() => setTeamHistory([]))
    }
  }

  function startNewChat() {
    if (!projectId) {
      setProjectOpen(true)
      return
    }
    // 树收起时也把当前项目展开，确保能看到新建的会话
    setExpanded((prev) => ({ ...prev, [projectId]: true }))
    void newSession(projectId)
  }

  // 团队协作过程：在会话区消息下方直接展开，不再用弹窗查看详情。
  function renderTeamProcess() {
    if (!teamResult) return null
    const run = teamResult
    const statusLabel: Record<string, string> = {
      running: '执行中',
      completed: '已完成',
      partial: '部分完成',
      failed: '失败',
      cancelled: '已取消',
      waiting_confirmation: '待人工确认',
    }
    const statusColor: Record<string, string> = {
      running: 'blue',
      completed: 'green',
      partial: 'orange',
      failed: 'red',
      cancelled: 'default',
      waiting_confirmation: 'orange',
    }
    const taskLabel: Record<string, string> = {
      pending: '等待中',
      running: '执行中',
      completed: '已完成',
      failed: '失败',
      waiting_confirmation: '待人工确认',
      cancelled: '已取消',
    }
    const taskColor: Record<string, string> = {
      pending: 'default',
      running: 'blue',
      completed: 'green',
      failed: 'red',
      waiting_confirmation: 'orange',
      cancelled: 'default',
    }
    const total = run.tasks.length
    const done = run.tasks.filter((t) => ['completed', 'failed', 'cancelled'].includes(t.status)).length
    const percent = total ? Math.round((100 * done) / total) : 0
    return (
      <div className="cq-msg assistant cq-team-process-wrap">
        <div className={`cq-team-process ${teamProcessOpen ? 'is-open' : ''}`}>
          <div className="cq-team-process-head" onClick={() => setTeamProcessOpen((v) => !v)}>
            <span className="cq-team-process-caret">
              {teamProcessOpen ? <CaretUpOutlined /> : <CaretRightOutlined />}
            </span>
            <TeamOutlined />
            <strong>团队协作过程</strong>
            <Tag color={statusColor[run.status] || 'default'}>{statusLabel[run.status] || run.status}</Tag>
            <span className="cq-team-process-meta">
              {done}/{total} 子任务 · 交接 {run.handoffs?.length || 0} · {run.used_tokens || 0}/{run.budget_tokens || 100000} tokens
            </span>
            {run.status === 'running' && <Spin size="small" />}
          </div>
          {teamProcessOpen && (
            <div className="cq-team-process-body">
              <Progress
                size="small"
                status={run.status === 'failed' ? 'exception' : run.status === 'completed' ? 'success' : 'active'}
                percent={percent}
              />
              {run.tasks.map((task) => {
                const emp = employees.find((e) => e.employee_id === task.employee_id)
                return (
                  <div className="cq-team-task" key={task.id} style={{ marginLeft: (task.depth || 0) * 18 }}>
                    <div className="cq-team-task-head">
                      <strong>{task.title}</strong>
                      {task.created_by === 'agent' && <Tag color="purple">子任务</Tag>}
                      <Tag color={taskColor[task.status] || 'default'}>
                        {taskLabel[task.status] || task.status}
                      </Tag>
                      <span className="cq-team-task-emp">
                        {emp?.name || task.employee_id} · {task.role || ''}
                      </span>
                      {task.session_id && (
                        <Button size="small" type="link" onClick={() => void openTaskSession(task)}>
                          会话
                        </Button>
                      )}
                      {task.status === 'waiting_confirmation' && !projectReadOnly && (
                        <Button
                          size="small"
                          type="primary"
                          loading={teamLoading}
                          onClick={() => void confirmTeamTask(task.id)}
                        >
                          确认并恢复
                        </Button>
                      )}
                    </div>
                    {(task.result || task.status === 'running') && (
                      <div className="cq-team-task-result">
                        {task.status === 'running' && <Spin size="small" tip="执行中…" />}
                        {task.result && (
                          <div className="cq-markdown">
                            <Markdown components={{ pre: CodeBlock }}>
                              {task.result}
                            </Markdown>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
              {!projectViewer && ['running', 'waiting_confirmation'].includes(run.status) && (
                <div className="cq-team-process-actions">
                  <Button danger loading={teamLoading} onClick={() => void stopTeam()}>取消任务</Button>
                </div>
              )}
              {!projectReadOnly && ['partial', 'failed', 'cancelled'].includes(run.status) && (
                <div className="cq-team-process-actions">
                  <Button loading={teamLoading} onClick={() => void retryTeam()}>重试整个任务</Button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    )
  }

  /** 输入框上方的项目级文件变更提示（Trae 风格）：收起仅提示，展开看完整文件列表。 */
  function renderChangeDock() {
    const targetProject = chatProject
    if (!targetProject || openChanges.length === 0) return null
    if ((sending || externalRunning) && !liveRoundFinished) return null
    const totals = openChanges.reduce(
      (acc, cs) => {
        const stat = cs.stats || { added: 0, modified: 0, deleted: 0, renamed: 0 }
        acc.added += stat.added || 0
        acc.modified += stat.modified || 0
        acc.deleted += stat.deleted || 0
        acc.renamed += stat.renamed || 0
        return acc
      },
      { added: 0, modified: 0, deleted: 0, renamed: 0 },
    )
    const summaryParts: string[] = []
    if (totals.added) summaryParts.push(`+${totals.added} 新增`)
    if (totals.modified) summaryParts.push(`~${totals.modified} 修改`)
    if (totals.deleted) summaryParts.push(`-${totals.deleted} 删除`)
    if (totals.renamed) summaryParts.push(`→${totals.renamed} 重命名`)
    const totalFiles = totals.added + totals.modified + totals.deleted + totals.renamed
    const summaryText = summaryParts.join(' · ') || '文件变更'
    return (
      <div className={`cq-change-dock-wrap${changeDockOpen ? ' is-open' : ''}`}>
        <div className="cq-change-dock">
          <button
            type="button"
            className="cq-change-dock-head"
            aria-expanded={changeDockOpen}
            onClick={() => setChangeDockOpen((value) => !value)}
          >
            <span className="cq-change-dock-icon"><DiffOutlined /></span>
            <span className="cq-change-dock-head-main">
              <strong>
                {changeDockOpen ? '文件变更' : '任务已完成，文件需要审查'}
              </strong>
              <span className="cq-change-dock-sub">
                {changeDockOpen
                  ? `${totalFiles} 个文件待审查 · ${summaryText}`
                  : summaryText}
              </span>
            </span>
            <Tag color={openChanges.some((cs) => cs.status === 'pending') ? 'gold' : 'blue'}>
              {openChanges.some((cs) => cs.status === 'pending') ? '待审查' : '处理中'}
            </Tag>
            <span className="cq-change-dock-chevron">
              {changeDockOpen ? <CaretUpOutlined /> : <CaretDownOutlined />}
            </span>
          </button>
          {changeDockOpen && (
            <div className="cq-change-dock-body">
              {openChanges.map((cs) => {
                const detail = changeSetDetails[cs.id]
                const items = (detail?.items || cs.items || []).filter(
                  (item) => item.status === 'pending' || item.status === 'conflict',
                )
                return (
                  <div className="cq-change-dock-group" key={cs.id}>
                    <div className="cq-change-dock-group-head">
                      <div className="cq-change-dock-group-main">
                        <strong>{cs.title || '文件变更提案'}</strong>
                        <span>
                          {originLabel(cs.origin_type)} · {changeStatsText(cs)}
                          {cs.summary && cs.summary !== changeStatsText(cs) ? ` · ${cs.summary}` : ''}
                        </span>
                      </div>
                      <Space size={6} className="cq-change-dock-actions">
                        <Button
                          size="small"
                          onClick={() => { setWorkspaceOpen(true); void openReview(cs.id) }}
                        >
                          查看变更
                        </Button>
                        <Button
                          size="small" type="primary" disabled={projectReadOnly || reviewBusy}
                          onClick={() => void runChangeAction(cs.id, 'accept')}
                        >
                          接受
                        </Button>
                        <Button
                          size="small" danger disabled={projectReadOnly || reviewBusy}
                          onClick={() => void runChangeAction(cs.id, 'reject')}
                        >
                          拒绝
                        </Button>
                      </Space>
                    </div>
                    <div className="cq-change-dock-files">
                      {items.length === 0 ? (
                        <div className="cq-change-dock-empty">正在加载文件列表…</div>
                      ) : items.map((item) => (
                        <button
                          type="button"
                          className="cq-change-dock-file"
                          key={item.id || item.file_id}
                          title="点击进入文件变更详情"
                          onClick={() => {
                            setWorkspaceOpen(true)
                            setChangeDockOpen(false)
                            void openReview(cs.id, item.file_id)
                          }}
                        >
                          <span className="cq-change-dock-file-path">
                            {item.new_path || item.old_path || item.file_id}
                          </span>
                          <Tag>{changeLabel(item.change_type)}</Tag>
                          <Tag color={
                            item.status === 'conflict' ? 'red'
                              : item.status === 'pending' ? 'gold'
                                : item.status === 'accepted' ? 'green' : 'default'
                          }>
                            {changeStatusLabel(item.status)}
                          </Tag>
                        </button>
                      ))}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>
    )
  }

  function renderComposer(hero: boolean) {
    const teamTotal = teamResult?.tasks.length || 0
    const teamDone = teamResult
      ? teamResult.tasks.filter((task) => ['completed', 'failed', 'cancelled'].includes(task.status)).length
      : 0
    const teamPercent = teamTotal ? Math.round((100 * teamDone) / teamTotal) : 0
    const teamVisible = Boolean(
      autoTeam &&
      teamResult &&
      (teamResult.status === 'running' || teamResult.status === 'waiting_confirmation'),
    )
    return (
      <div
        className={`cq-composer-wrap ${dragging ? 'is-dragging' : ''}`}
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={(event) => {
          if (event.currentTarget === event.target) setDragging(false)
        }}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          void attachFiles(Array.from(event.dataTransfer.files))
        }}
      >
        {dragging && (
          <div className="cq-drop-mask">
            <PaperClipOutlined />
            <strong>{chatProject ? '松开即可添加到项目' : '松开上传附件'}</strong>
            <span>
              {chatProject
                ? '文件会保存到当前项目工作区'
                : '当前外部会话未绑定项目，暂不能上传到工作区'}
            </span>
          </div>
        )}
        <div className="cq-composer">
          {autoTeam && (teamVisible || (teamLoading && !teamResult)) && (
            <div className={`cq-team-inline ${teamResult?.status === 'waiting_confirmation' ? 'is-waiting' : ''}`}>
              {teamResult?.status === 'waiting_confirmation' ? (
                <ExclamationCircleOutlined className="cq-team-inline-icon" />
              ) : (
                <Spin size="small" />
              )}
              <strong>团队任务</strong>
              <span className="cq-team-inline-state">
                {!teamResult
                  ? '正在规划…'
                  : teamResult.status === 'waiting_confirmation'
                    ? '待人工确认'
                    : `执行中 ${teamDone}/${teamTotal}`}
              </span>
              {teamResult && (
                <span className="cq-team-inline-bar">
                  <i style={{ width: `${teamPercent}%` }} />
                </span>
              )}
              {teamResult && (
                <button className="cq-team-inline-action" onClick={() => setTeamProcessOpen(true)}>
                  查看
                </button>
              )}
              {teamResult?.status === 'running' && (
                <button className="cq-team-inline-action danger" onClick={() => void stopTeam()}>
                  取消
                </button>
              )}
            </div>
          )}
          {pendingQueue.length > 0 && (
            <div className="cq-pending-queue">
              <div className="cq-pending-title">待发送 · 回合结束后按顺序自动发出</div>
              {pendingQueue.map((text, index) => (
                <div className="cq-pending-item" key={`${index}-${text.slice(0, 12)}`}>
                  <span className="cq-pending-text">{text}</span>
                  {index > 0 && (
                    <button
                      title="插队到最前"
                      onClick={() => {
                        if (!sessionId) return
                        const items = [...pendingQueue]
                        const [picked] = items.splice(index, 1)
                        setQueue(sessionId, [picked, ...items])
                      }}
                    >
                      <CaretUpOutlined />
                    </button>
                  )}
                  <button
                    title="删除"
                    onClick={() => {
                      if (!sessionId) return
                      setQueue(sessionId, pendingQueue.filter((_, i) => i !== index))
                    }}
                  >
                    <CloseOutlined />
                  </button>
                </div>
              ))}
            </div>
          )}
          {attachments.length > 0 && (
            <div className="cq-attachment-chips">
              {attachments.map((item) => (
                <span key={item.path}>
                  <PaperClipOutlined /> {item.path.split('/').pop()}
                  <button
                    onClick={() => setAttachments((prev) => prev.filter((file) => file.path !== item.path))}
                  >
                    <CloseOutlined />
                  </button>
                </span>
              ))}
            </div>
          )}
          {mentionOpen && (
            <div className="cq-mention-pop" role="listbox">
              {mentionCandidates.length === 0 ? (
                <div className="cq-mention-empty">没有匹配的智能体</div>
              ) : mentionCandidates.map((item, index) => (
                <button
                  key={item.employee_id}
                  type="button"
                  role="option"
                  aria-selected={index === mentionIndex}
                  className={`cq-mention-item${index === mentionIndex ? ' is-active' : ''}`}
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseEnter={() => setMentionIndex(index)}
                  onClick={() => chooseMention(item)}
                >
                  <span className="cq-mention-name">{item.name}</span>
                  <span className="cq-mention-id">{item.employee_id}</span>
                </button>
              ))}
            </div>
          )}
          <Input.TextArea
            ref={(node) => {
              textareaRef.current = node?.resizableTextArea?.textArea ?? null
            }}
            value={input}
            onChange={(event) => {
              setInput(event.target.value)
              syncMention(event.target)
            }}
            disabled={chatReadOnly}
            placeholder={
              chatReadOnly
                ? '当前为只读成员，可查看对话与文件，不能发送消息'
                : sending
                  ? '正在处理：Enter 排队等待，Ctrl+Enter 插队注入'
                  : '输入任务，@ 指定员工，或直接拖入文件'
            }
            autoSize={{ minRows: 1, maxRows: 7 }}
            bordered={false}
            onClick={(event) => syncMention(event.currentTarget)}
            onSelect={(event) => syncMention(event.currentTarget)}
            onKeyDown={(event) => {
              if ((event.nativeEvent as KeyboardEvent).isComposing) return
              if (mentionOpen) {
                if (event.key === 'ArrowDown') {
                  event.preventDefault()
                  if (mentionCandidates.length > 0) {
                    setMentionIndex((prev) => (prev + 1) % mentionCandidates.length)
                  }
                  return
                }
                if (event.key === 'ArrowUp') {
                  event.preventDefault()
                  if (mentionCandidates.length > 0) {
                    setMentionIndex((prev) => (prev - 1 + mentionCandidates.length) % mentionCandidates.length)
                  }
                  return
                }
                if ((event.key === 'Enter' || event.key === 'Tab') && mentionCandidates.length > 0) {
                  event.preventDefault()
                  chooseMention(mentionCandidates[Math.min(mentionIndex, mentionCandidates.length - 1)])
                  return
                }
                if (event.key === 'Escape') {
                  event.preventDefault()
                  setMentionOpen(false)
                  return
                }
              }
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault()
                if (event.ctrlKey || event.metaKey) void steerNow()
                else void send()
              }
            }}
            onPaste={(event) => {
              const files = Array.from(event.clipboardData?.files || [])
              const imageFiles = files.length
                ? files
                : Array.from(event.clipboardData?.items || [])
                  .filter((item) => item.kind === 'file')
                  .map((item) => item.getAsFile())
                  .filter((file): file is File => Boolean(file))
              if (imageFiles.length) {
                event.preventDefault()
                void attachFiles(imageFiles)
              }
            }}
          />
          <div className="cq-composer-toolbar">
            <Upload
              multiple
              disabled={chatReadOnly || !chatProject}
              showUploadList={false}
              beforeUpload={(file) => {
                void attachFiles([file as File])
                return false
              }}
            >
              <button
                className="cq-composer-icon"
                title={chatProject ? '上传附件' : '绑定项目后可在工作区上传附件'}
                disabled={chatReadOnly || !chatProject}
              >
                <PaperClipOutlined />
              </button>
            </Upload>
            <Popover
              trigger="click"
              placement="topLeft"
              content={(
                <div className={`cq-mode-pop ${theme === 'dark' ? 'cq-pop-dark' : 'cq-pop-light'}`}>
                  当前会话沿用项目工作区权限：读取、写入文件与调用工具时<b>直接执行</b>，敏感操作仍受后端策略拦截。
                </div>
              )}
            >
              <button className="cq-mode-chip">
                <ThunderboltOutlined className="cq-mode-bolt" />
                <span>完全访问</span>
                <DownOutlined />
              </button>
            </Popover>
            <button
              className="cq-composer-icon"
              title={chatProject ? '项目文件' : '当前外部会话未绑定项目'}
              disabled={!chatProject}
              onClick={() => chatProject && setWorkspaceOpen(true)}
            >
              <FolderOpenOutlined />
            </button>
            <button className="cq-composer-text" disabled={chatReadOnly} onClick={openMentionPicker}>@</button>
            <div className="cq-composer-spacer" />
            <Popover
              trigger="click"
              placement="topRight"
              open={modelPanelOpen}
              onOpenChange={setModelPanelOpen}
              content={(
                <div className={`cq-model-panel ${theme === 'dark' ? 'cq-pop-dark' : 'cq-pop-light'}`}>
                  <div className="cq-model-row">
                    <span>模型</span>
                    <Select
                      size="small"
                      value={modelValue || undefined}
                      placeholder={model?.model || '当前模型'}
                      options={modelOptions}
                      loading={modelSaving}
                      disabled={!me?.user?.can_manage || modelOptions.length === 0}
                      onChange={(value) => void changeModel(value)}
                      popupMatchSelectWidth={false}
                    />
                  </div>
                  <div className="cq-model-row">
                    <span>推理等级</span>
                    <Select
                      size="small"
                      value={reasoningEffort}
                      style={{ minWidth: 96 }}
                      onChange={(value) => {
                        setReasoningEffort(value)
                        localStorage.setItem('cq:reasoning', value)
                      }}
                      options={REASONING_OPTIONS}
                    />
                  </div>
                  <div className="cq-model-row">
                    <span>启用智能体团队协作</span>
                    <Switch
                      size="small"
                      checked={teamEnabled}
                      disabled={chatReadOnly || !chatProject}
                      onChange={setTeamEnabled}
                    />
                  </div>
                </div>
              )}
            >
              <button className="cq-model-trigger">
                <span>{model?.model || '默认模型'}</span>
                <span className="cq-model-trigger-effort">{REASONING_LABELS[reasoningEffort] || reasoningEffort}</span>
                <DownOutlined />
              </button>
            </Popover>
            <button
              className="cq-send-btn"
              disabled={chatReadOnly || (sending ? !sessionId : !input.trim())}
              onClick={() => (sending ? void stopRound() : void send())}
              title={chatReadOnly ? '只读成员不能发送消息' : sending ? '停止当前回合' : '发送'}
            >
              {sending ? <StopOutlined /> : <ArrowUpOutlined />}
            </button>
          </div>
        </div>
        {hero && chatProject && (
          <button className="cq-hero-workspace" onClick={() => setWorkspaceOpen(true)}>
            <FolderOutlined />
            <span>{chatProject.name || '工作区'}</span>
            <DownOutlined />
          </button>
        )}
      </div>
    )
  }

  const isEmpty = !loading && messages.length === 0 && !pendingInterrupt

  return (
    <div
      className={`cq-project-chat ${theme === 'light' ? 'cq-theme-light' : 'cq-theme-dark'}`}
      style={{ '--cq-reader-size': `${readerSize}px`, '--cq-reader-leading': String(readerLeading) } as CSSProperties}
    >
      <aside className={`cq-project-side${sideCollapsed ? ' collapsed' : ''}`}>
        {sideCollapsed ? (
          <div className="cq-side-rail">
            <button
              className="cq-rail-btn"
              onClick={() => toggleSide(false)}
              title="展开侧栏"
            >
              <MenuUnfoldOutlined />
            </button>
            <div className="cq-brand-mark">苍</div>
            <div className="cq-rail-gap" />
            <button className="cq-rail-btn" onClick={startNewChat} title="新建对话">
              <PlusOutlined />
            </button>
            <button className="cq-rail-btn" onClick={() => setProjectOpen(true)} title="新建项目">
              <FolderOutlined />
            </button>
            <div className="cq-rail-spacer" />
            <button className="cq-rail-btn" onClick={onEnterAdmin} title="应用">
              <AppstoreOutlined />
            </button>
            <button className="cq-rail-btn" onClick={openTeamPanel} title="任务">
              <CheckSquareOutlined />
            </button>
            <button className="cq-rail-btn" onClick={onOpenSchedules} title="定时任务">
              <ClockCircleOutlined />
            </button>
            <button className="cq-rail-btn" onClick={() => setMyBotsOpen(true)} title="我的机器人">
              <RobotOutlined />
            </button>
            <button className="cq-rail-btn" onClick={() => void openProfile()} title="设置">
              <SettingOutlined />
            </button>
            <button
              className="cq-rail-btn"
              onClick={onToggleTheme}
              title={theme === 'light' ? '切换深色模式' : '切换浅色模式'}
            >
              {theme === 'light' ? <MoonOutlined /> : <SunOutlined />}
            </button>
          </div>
        ) : (
          <>
        <div className="cq-product-brand">
          <span className="cq-brand-mark">苍</span>
          <span className="cq-brand-text">
            <strong>苍擎 AI</strong>
            <small>数字员工</small>
          </span>
          <button
            className="cq-side-fold"
            onClick={() => toggleSide(true)}
            title="收起侧栏"
          >
            <MenuFoldOutlined />
          </button>
        </div>

        <button className="cq-side-item" onClick={startNewChat}>
          <PlusOutlined />
          <span>新建对话</span>
        </button>
        <button className="cq-side-item" onClick={() => setProjectOpen(true)}>
          <FolderOutlined />
          <span>新建项目</span>
        </button>
        <button
          className={`cq-side-item ${sideSearchOpen ? 'is-open' : ''}`}
          onClick={() => setSideSearchOpen((value) => !value)}
        >
          <SearchOutlined />
          <span>搜索</span>
        </button>
        {sideSearchOpen && (
          <div className="cq-side-search">
            <input
              autoFocus
              value={sideSearch}
              onChange={(event) => setSideSearch(event.target.value)}
              placeholder="搜索会话"
            />
          </div>
        )}

        <div className="cq-side-label cq-side-projects-label">
          <span>项目与会话</span>
          <Button
            type="link"
            size="small"
            onClick={() => {
              const next = !showArchived
              setShowArchived(next)
              void refreshProjects(next).catch((error) => message.error((error as Error).message))
            }}
          >
            {showArchived ? '隐藏归档' : '已归档'}
          </Button>
        </div>
        <div className={`cq-tree${projects.length === 0 ? ' is-empty' : ''}`}>
          {projects.map((item) => {
            const isOpen = Boolean(expanded[item.id])
            const isActive = item.id === projectId
            const keyword = sideSearch.trim().toLowerCase()
            const projectChildSessions = (sessionsByProject[item.id] || []).filter((session) => {
              if (!keyword) return true
              const source = isChannelSession(session) ? platformLabel(session.channel) : ''
              return [session.title || '新会话', session.chat_id || '', source]
                .some((text) => String(text).toLowerCase().includes(keyword))
            })
            const mergedChildren = projectChildSessions
            if (keyword && mergedChildren.length === 0 && !item.name.toLowerCase().includes(keyword)) {
              return null
            }
            return (
              <div key={item.id} className="cq-tree-node">
                <Dropdown
                  trigger={['contextMenu']}
                  disabled={item.role ? item.role !== 'owner' : (!me?.user?.can_manage && item.owner_id !== me?.user?.username)}
                  menu={{
                    items: [
                      {
                        key: 'pin',
                        label: item.pinned_at ? '取消置顶项目' : '置顶项目',
                        icon: <PushpinOutlined />,
                      },
                      { key: 'edit', label: '编辑项目', icon: <EditOutlined /> },
                      { key: 'rename', label: '重命名', icon: <FormOutlined /> },
                      { type: 'divider' as const },
                      { key: 'delete', label: '删除项目', icon: <DeleteOutlined />, danger: true },
                    ],
                    onClick: ({ key, domEvent }) => {
                      domEvent.stopPropagation()
                      if (key === 'pin') void toggleProjectPin(item)
                      if (key === 'edit') void openProjectSettings(item.id)
                      if (key === 'rename') renameProject(item)
                      if (key === 'delete') deleteProject(item.id)
                    },
                  }}
                >
                <div
                  className={`cq-tree-project ${isActive ? 'active' : ''}`}
                  onClick={() => {
                    if (activeExternalSession) {
                      activateProject(item.id)
                    } else if (item.id === projectId) {
                      // 已选中项目：再次点击在展开/收起之间切换
                      setExpanded((prev) => ({ ...prev, [item.id]: !isOpen }))
                    } else {
                      setProjectId(item.id)
                      setExpanded((prev) => ({ ...prev, [item.id]: true }))
                    }
                  }}
                >
                  <span
                    className="cq-tree-chevron"
                    title={isOpen ? '收起会话列表' : '展开会话列表'}
                    onClick={(event) => {
                      event.stopPropagation()
                      setExpanded((prev) => ({ ...prev, [item.id]: !isOpen }))
                    }}
                  >
                    {isOpen ? <DownOutlined /> : <CaretRightOutlined />}
                  </span>
                  <span className="cq-tree-label">{item.name}</span>
                  {item.status === 'archived' && <Tag className="cq-tree-archived">归档</Tag>}
                  <span className="cq-tree-count">{item.session_count || 0}</span>
                  {(item.role === 'owner' || (!item.role && (me?.user?.can_manage || item.owner_id === me?.user?.username))) && (
                    <Dropdown
                      trigger={['click']}
                      menu={{
                        items: [
                          { key: 'settings', label: '项目设置', icon: <EditOutlined /> },
                          { key: 'archive', label: '归档项目' },
                          { key: 'delete', label: '删除项目', danger: true },
                        ],
                        onClick: ({ key, domEvent }) => {
                          domEvent.stopPropagation()
                          activateProject(item.id)
                          if (key === 'settings') void openProjectSettings(item.id)
                          if (key === 'archive') archiveProject(item.id)
                          if (key === 'delete') deleteProject(item.id)
                        },
                      }}
                    >
                      <button
                        className="cq-tree-more"
                        onClick={(event) => event.stopPropagation()}
                        title="项目操作"
                      >
                        <MoreOutlined />
                      </button>
                    </Dropdown>
                  )}
                  {isActive && !projectReadOnly && (
                    <button
                      className="cq-tree-add"
                      title="新建会话"
                      onClick={(event) => {
                        event.stopPropagation()
                        void newSession()
                      }}
                    >
                      <PlusOutlined />
                    </button>
                  )}
                </div>
                </Dropdown>
                {isOpen && (
                  <div className="cq-tree-children">
                    {mergedChildren.map((session) => {
                      const isChannel = isChannelSession(session)
                      const channelItem = isChannel ? channelItemFromSession(session) : null
                      const unread = channelItem ? isExternalUnread(channelItem) : false
                      const isSelected = activeExternalSession
                        ? activeExternalSession.id === session.session_id
                        : session.session_id === sessionId
                      return (
                      <Dropdown
                        key={session.session_id}
                        trigger={['contextMenu']}
                        menu={{
                          items: [
                            {
                              key: 'pin',
                              label: session.pinned_at ? '取消置顶会话' : '置顶会话',
                              icon: <PushpinOutlined />,
                              disabled: projectReadOnly,
                            },
                            { key: 'rename', label: '重命名', icon: <FormOutlined />, disabled: projectReadOnly },
                            { key: 'branch', label: '分叉会话', icon: <BranchesOutlined />, disabled: projectReadOnly },
                            { type: 'divider' as const },
                            { key: 'delete', label: '删除会话', icon: <DeleteOutlined />, danger: true, disabled: projectReadOnly },
                          ],
                          onClick: ({ key, domEvent }) => {
                            domEvent.stopPropagation()
                            if (key === 'pin') void toggleSessionPin(session, item.id)
                            if (key === 'rename') renameSession(session, item.id)
                            if (key === 'branch') branchSessionFromTree(session, item.id)
                            if (key === 'delete') deleteSessionFromTree(session, item.id)
                          },
                        }}
                      >
                      <button
                        className={`cq-tree-session${isChannel ? ' cq-tree-ext-session' : ''}${isSelected ? ' active' : ''}`}
                        title={isChannel
                          ? externalSessionTitle(channelItem!, platformLabel(session.channel))
                          : (session.title || '新会话')}
                        onClick={() => {
                          setExpanded((prev) => ({ ...prev, [item.id]: true }))
                          if (isChannel && channelItem) {
                            openExternalSession(channelItem)
                          } else {
                            setProjectId(item.id)
                            void selectSession(session.session_id)
                          }
                        }}
                      >
                        {isChannel ? <RobotOutlined /> : <MessageOutlined />}
                        <span>{session.title || '新会话'}</span>
                        {isChannel && (
                          <span className="cq-tree-ext-tag">{platformLabel(session.channel)}</span>
                        )}
                        {isChannel && session.chat_type === 'group' && (
                          <span className="cq-tree-ext-tag">群聊</span>
                        )}
                        {unread && !isSelected && <i className="cq-tree-unread-dot" title="有新消息" />}
                        {(runningSessionIds.has(session.session_id) || (sending && session.session_id === sessionId)) && (
                          <span className="cq-dot-spin" title="执行中" />
                        )}
                      </button>
                      </Dropdown>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>

        {booting && projects.length === 0 && (
          <div className="cq-tree-booting">
            <Spin size="small" />
            <span>正在载入…</span>
          </div>
        )}

        {!booting && projects.length === 0 && (
          <div className="cq-tree-empty">
            <strong>暂无会话</strong>
            <span>创建项目后，历史对话会显示在这里</span>
          </div>
        )}

        <div className="cq-side-footer">
          <button className="cq-side-item" onClick={onEnterAdmin}>
            <AppstoreOutlined />
            <span>应用</span>
          </button>
          <button className="cq-side-item" onClick={openTeamPanel}>
            <CheckSquareOutlined />
            <span>任务</span>
          </button>
          <button className="cq-side-item" onClick={onOpenSchedules}>
            <ClockCircleOutlined />
            <span>定时任务</span>
          </button>
          <button className="cq-side-item" onClick={() => setMyBotsOpen(true)}>
            <RobotOutlined />
            <span>我的机器人</span>
          </button>
          <button className="cq-side-item" onClick={() => void openProfile()}>
            <SettingOutlined />
            <span>设置</span>
          </button>
          <div className="cq-side-footline">
            <button
              className="cq-icon-btn"
              onClick={onToggleTheme}
              title={theme === 'light' ? '切换深色模式' : '切换浅色模式'}
            >
              {theme === 'light' ? <MoonOutlined /> : <SunOutlined />}
            </button>
            <span>
              {me?.user?.display_name || me?.user?.username || '未登录'} ·{' '}
              {me?.user?.role === 'admin'
                ? '管理员'
                : (me?.user?.roles?.[0]?.name || (me?.user?.can_manage ? '管理员' : '成员'))}
            </span>
          </div>
        </div>
          </>
        )}
      </aside>

      <main className="cq-project-main">
        {activeExternalSession || project ? (
          <>
            <div className="cq-chat-header">
              {activeExternalSession ? (
                <div className="cq-header-left">
                  <span className="cq-header-title">
                    {externalSessionTitle(activeExternalSession, externalPlatformLabel)}
                  </span>
                  <span className="cq-ext-header-tag">{externalPlatformLabel}</span>
                  {activeExternalSession.account_label && (
                    <span className="cq-ext-header-tag">{activeExternalSession.account_label}</span>
                  )}
                  <span className="cq-ext-header-tag">
                    {activeExternalSession.chat_type === 'group' ? '群聊' : '单聊'}
                  </span>
                  {activeExternalSession.account_mode === 'app' && (
                    <span className="cq-ext-header-tag">企业应用</span>
                  )}
                  {chatEmployee && (
                    <span className="cq-header-employee">
                      {chatEmployee.display_name || chatEmployee.name}
                    </span>
                  )}
                  {chatProject && (
                    <span className="cq-header-employee" title={`绑定项目：${chatProject.name}`}>
                      项目 · {chatProject.name}
                    </span>
                  )}
                </div>
              ) : (
                <div className="cq-header-left">
                  <span className="cq-header-title">{project!.name}</span>
                  {employee && <span className="cq-header-employee">{employee.display_name}</span>}
                </div>
              )}
              <div className="cq-header-actions">
                {chatProject && (
                  <>
                    <button className="cq-header-btn" onClick={openTeamPanel}>
                      <TeamOutlined /> 团队任务
                    </button>
                    <button
                      className="cq-header-btn"
                      onClick={() => {
                        setWorkspaceOpen(true)
                        if (chatProject) {
                          void refreshFiles(chatProject.id)
                          void loadOpenChanges(chatProject.id)
                        }
                      }}
                    >
                      <FolderOpenOutlined /> 项目文件{files.length ? ` · ${files.length}` : ''}
                      {openChanges.length ? ` · 待审查 ${openChanges.length}` : ''}
                    </button>
                    <button
                      className="cq-header-btn"
                      title={filesUpdatedAt ? `最后刷新 ${filesUpdatedAt}` : '刷新文件列表'}
                      onClick={() => chatProject && void refreshFiles(chatProject.id)}
                    >
                      <ReloadOutlined /> 刷新文件
                    </button>
                  </>
                )}
                {activeExternalSession && (
                  <button
                    className="cq-header-btn"
                    disabled={loading || sending}
                    onClick={() => {
                      setLoading(true)
                      void loadExternalMessages(activeExternalSession.id)
                    }}
                  >
                    <ReloadOutlined /> 刷新
                  </button>
                )}
                <button
                  className="cq-header-btn"
                  disabled={!sessionId}
                  onClick={() => onViewAudit(sessionId)}
                >
                  <AuditOutlined /> 处理记录
                </button>
                {activeExternalSession && chatProject && (
                  <button
                    className="cq-header-btn"
                    onClick={() => activateProject(chatProject.id)}
                  >
                    <FolderOpenOutlined /> 打开项目
                  </button>
                )}
              </div>
            </div>

            {loading ? (
              <div className="cq-thread-scroll">
                <div className="cq-thread">
                  <div className="cq-thread-loading">
                    <Spin size="small" />
                    <span>正在载入会话…</span>
                  </div>
                  <div className="cq-skeleton" />
                  <div className="cq-skeleton cq-skeleton-short" />
                  <div className="cq-skeleton" />
                </div>
              </div>
            ) : isEmpty ? (
              <div className="cq-hero">
                <WelcomeMark />
                <div className="cq-hero-stack">
                  {renderChangeDock()}
                  {renderComposer(true)}
                </div>
              </div>
            ) : (
              <>
                <div className="cq-thread-scroll" ref={boxRef}>
                  <div className="cq-thread">
              {messages.map((item, index) => (
                <div key={item.id} className={`cq-msg ${item.role}`}>
                  {item.role === 'user' ? (
                    <>
                      {item.meta?.entry === 'channel' && (() => {
                        const sender = String(
                          item.meta?.sender_name || item.meta?.sender_id || '',
                        ).trim()
                        const isGroup = item.meta?.chat_type === 'group'
                          || activeExternalSession?.chat_type === 'group'
                        const label = isGroup && sender ? `${sender} · 用户` : '用户'
                        return <div className="cq-ext-message-meta">{label}</div>
                      })()}
                      {item.content && editingMessageId === item.id ? (
                        <div className="cq-edit-box">
                          <Input.TextArea
                            value={editingContent}
                            autoSize={{ minRows: 2, maxRows: 10 }}
                            onChange={(event) => setEditingContent(event.target.value)}
                            onPressEnter={(event) => {
                              if (!event.shiftKey) {
                                event.preventDefault()
                                void submitEditMessage(item)
                              }
                            }}
                            disabled={messageActionBusy}
                          />
                          <div className="cq-edit-actions">
                            <Button
                              type="primary"
                              size="small"
                              loading={messageActionBusy}
                              disabled={messageActionBusy || !editingContent.trim()}
                              onClick={() => void submitEditMessage(item)}
                            >保存并发送</Button>
                            <Button
                              size="small"
                              disabled={messageActionBusy}
                              onClick={() => { setEditingMessageId(null); setEditingContent('') }}
                            >取消</Button>
                          </div>
                        </div>
                      ) : (
                        item.content && <div className="cq-user-bubble">{item.content}</div>
                      )}
                      <div className="cq-msg-actions">
                        <CopyAction text={item.content} />
                        {editingMessageId !== item.id && (
                          <>
                            <Button
                              type="text"
                              size="small"
                              className="cq-copy-action"
                              icon={<EditOutlined />}
                              disabled={messageActionsDisabled}
                              onClick={() => startEditMessage(item)}
                            >编辑</Button>
                            <Button
                              type="text"
                              size="small"
                              className="cq-copy-action"
                              icon={<HistoryOutlined />}
                              disabled={messageActionsDisabled}
                              onClick={() => rollbackUserMessage(item)}
                            >回退</Button>
                          </>
                        )}
                      </div>
                      {item.delivery === 'steered' && (
                        <div className="cq-delivery-chip">已送达，等待模型处理</div>
                      )}
                      {item.attachments && item.attachments.length > 0 && (
                        <div className="cq-message-files">
                          {item.attachments.map((path) => (
                            <button
                              key={path}
                              type="button"
                              className="cq-message-file"
                              title={`${path}（点击${previewKind(path) === 'none' ? '下载' : '预览'}）`}
                              onClick={() => openMessageFile(path)}
                            >
                              <PaperClipOutlined /> {path.split('/').pop()}
                            </button>
                          ))}
                        </div>
                      )}
                      {Array.isArray(item.meta?.attachments) && item.meta!.attachments!.length > 0 && (
                        <div className="cq-ext-attachments">
                          {item.meta!.attachments!.map((file, index) => (
                            <div
                              className="cq-ext-attachment"
                              key={`${file.name}-${index}`}
                            >
                              <FileOutlined />
                              <span className="cq-ext-attachment-name">{file.name}</span>
                              <span className="cq-ext-attachment-meta">
                                {[
                                  file.mime_type,
                                  file.size ? fileSize(Number(file.size)) : '',
                                ].filter(Boolean).join(' · ')}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </>
                  ) : item.role === 'system' ? (
                    <div className="cq-error-card">
                      <WarningOutlined />
                      <span>{item.content}</span>
                    </div>
                  ) : item.role === 'notice' ? (
                    <div className="cq-notice-card">{item.content}</div>
                  ) : item.meta?.kind === 'confirmation_request' ? (() => {
                    const confirmation = (
                      item.meta?.confirmation && typeof item.meta.confirmation === 'object'
                    ) ? item.meta.confirmation as { heading?: string; lines?: string[] } : undefined
                    const heading = String(confirmation?.heading || '').trim()
                    const lines = Array.isArray(confirmation?.lines)
                      ? confirmation!.lines!.map((line) => String(line)).filter(Boolean)
                      : []
                    const pending = !messages.slice(index + 1).some(
                      (next) => next.role === 'user' || next.role === 'assistant',
                    )
                    return (
                      <div className="cq-confirm-card cq-confirm-message">
                        <div className="cq-confirm-head">
                          <ExclamationCircleOutlined /> 员工请求人工确认
                        </div>
                        {heading ? (
                          <p className="cq-confirm-summary">{heading}</p>
                        ) : (
                          <p>{item.content}</p>
                        )}
                        {lines.length > 0 && (
                          <ul className="cq-confirm-details">
                            {lines.map((line, lineIndex) => (
                              <li key={`${line}-${lineIndex}`}>{line}</li>
                            ))}
                          </ul>
                        )}
                        {pending ? (
                          <div className="cq-confirm-actions">
                            <Button
                              type="primary"
                              size="small"
                              loading={sending}
                              disabled={sending}
                              onClick={() => void sendDirect('确认', [], true, true)}
                            >
                              确认并继续
                            </Button>
                            <Button
                              size="small"
                              loading={sending}
                              disabled={sending}
                              onClick={() => void sendDirect('取消', [], true, true)}
                            >
                              取消
                            </Button>
                          </div>
                        ) : (
                          <div className="cq-confirm-resolved">已处理</div>
                        )}
                      </div>
                    )
                  })() : (
                    <>
                      {item.result?.employee_id && (
                        <div className="cq-msg-agent">
                          {employees.find((emp) => emp.employee_id === item.result?.employee_id)?.name ||
                            item.result.employee_id}
                        </div>
                      )}
                      <div className="cq-assistant-body">
                        {!item.streamingTurn && !item.meta?.intermediate && renderMessageProcess(item)}
                        <div className="cq-markdown">
                          <Markdown components={{ pre: CodeBlock }}>
                            {item.content}
                          </Markdown>
                        </div>
                        {chatProject && producedFiles(
                          item.content, files, item.result?.meta?.core_artifacts,
                        ).length > 0 && (
                          <div className="cq-produced-files">
                            <div className="cq-produced-title">产出文件</div>
                            {producedFiles(
                              item.content, files, item.result?.meta?.core_artifacts,
                            ).map((file) => {
                              const previewable = previewKind(file.path) !== 'none'
                              return (
                                <div className="cq-produced-row" key={file.path}>
                                  <button
                                    type="button"
                                    className="cq-produced-name"
                                    title={`${file.path}（点击${previewable ? '预览' : '下载'}）`}
                                    onClick={() => openMessageFile(file.path)}
                                  >
                                    <FileOutlined /> {file.path.split('/').pop()}
                                  </button>
                                  <span>{fileSize(file.size)}</span>
                                  {previewable && (
                                    <Button
                                      size="small"
                                      type="link"
                                      onClick={() => setPreviewFile(file)}
                                    >
                                      预览
                                    </Button>
                                  )}
                                  <Button
                                    size="small"
                                    type="link"
                                    href={api.projectFileUrl(chatProject.id, file.path)}
                                  >
                                    下载
                                  </Button>
                                </div>
                              )
                            })}
                          </div>
                        )}
                        {item.result?.status === 'interrupted' && (
                          <div className="cq-msg-status">待确认</div>
                        )}
                        {Boolean(item.streamingTurn || item.meta?.intermediate) && renderMessageProcess(item)}
                        {!item.streamingTurn && !item.meta?.intermediate && (
                          <div className="cq-msg-actions">
                            <CopyAction text={item.content} />
                            <Button
                              type="text"
                              size="small"
                              className="cq-copy-action"
                              icon={<ReloadOutlined />}
                              disabled={messageActionsDisabled || item.result?.status === 'interrupted'}
                              onClick={() => regenerateAssistant(item)}
                            >重新输出</Button>
                            {chatProject && (
                              <Button
                                type="text"
                                size="small"
                                className="cq-copy-action"
                                icon={<BranchesOutlined />}
                                disabled={projectReadOnly || sending || item.result?.status === 'interrupted'}
                                onClick={() => branchChat(item)}
                              >
                                从此处创建分支
                              </Button>
                            )}
                          </div>
                        )}
                      </div>
                    </>
                  )}
                </div>
              ))}
              {(sending || externalRunning) && !teamOpen && !liveStreaming && !liveRoundFinished && (
                <div className="cq-msg assistant">
                  <ProcessBlock
                    events={processEvents}
                    liveTools={liveTools}
                    running
                    elapsed={sending ? elapsed : undefined}
                    activeTool={activeToolLabel}
                    onOpenSession={(id, title) => void openDelegationSession(id, title)}
                  />
                </div>
              )}
              {pendingInterrupt && (
                <div className="cq-confirm-card">
                  <div className="cq-confirm-head">
                    <ExclamationCircleOutlined /> 员工请求人工确认
                  </div>
                  <p>{interruptText(pendingInterrupt)}</p>
                  <div className="cq-confirm-actions">
                    <Button type="primary" size="small" loading={sending} onClick={() => void resume('确认')}>
                      确认并继续
                    </Button>
                    <Button size="small" loading={sending} onClick={() => void resume('取消')}>
                      取消
                    </Button>
                  </div>
                </div>
              )}
              {renderTeamProcess()}
                  </div>
                </div>
                <div className="cq-composer-dock">
                  {renderChangeDock()}
                  {renderComposer(false)}
                </div>
              </>
            )}
          </>
        ) : booting ? (
          <div className="cq-hero">
            <WelcomeMark />
            <div className="cq-hero-stack cq-hero-stack-center">
              <div className="cq-boot-hint">
                <Spin size="small" />
                <span>正在载入项目…</span>
              </div>
            </div>
          </div>
        ) : (
          <div className="cq-hero">
            <WelcomeMark />
            <div className="cq-hero-stack cq-hero-stack-center">
              <div className="cq-hero-empty">
                <h2>从一个项目开始</h2>
                <p>把员工、文件和会话放在一起。项目会自动获得一个服务器工作区。</p>
                <button className="cq-primary-btn" onClick={() => setProjectOpen(true)}>
                  <PlusOutlined /> 新建项目
                </button>
              </div>
            </div>
          </div>
        )}
      </main>

      <MyBotsModal open={myBotsOpen} onClose={() => setMyBotsOpen(false)} />

      <Modal
        title="新建项目"
        open={projectOpen}
        onCancel={() => setProjectOpen(false)}
        onOk={() => form.submit()}
        okText="创建项目"
        cancelText="取消"
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(values) => void createProject(values)}>
          <Form.Item name="name" label="项目名称" rules={[{ required: true, message: '请输入项目名称' }]}>
            <Input placeholder="如：XX 客户合同审查" />
          </Form.Item>
          <Form.Item
            name="employee_id"
            label="默认智能体（可选）"
          >
            <Select
              allowClear
              placeholder="不选则由内置通用助手兜底（需先在员工管理导入内置演示包）"
              options={activeEmployees.map((item) => ({
                value: item.employee_id,
                label: item.display_name,
              }))}
            />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.employee_id !== next.employee_id}>
            {({ getFieldValue }) => (
              <Form.Item name="specialist_ids" label="预置团队（可选，最多 2 人）">
                <Select
                  mode="multiple"
                  maxCount={2}
                  placeholder="选择常驻 specialist，之后团队任务优先使用"
                  options={activeEmployees
                    .filter(
                      (item) =>
                        item.employee_id !== (getFieldValue('employee_id') || DEFAULT_EMPLOYEE_ID),
                    )
                    .map((item) => ({ value: item.employee_id, label: item.display_name }))}
                />
              </Form.Item>
            )}
          </Form.Item>
          <Form.Item name="description" label="项目说明">
            <Input.TextArea rows={3} placeholder="可空" />
          </Form.Item>
          <Alert
            type="info"
            showIcon
            message="项目会自动创建服务器工作区目录"
            description="之后可以在项目文件里上传本地目录；也可以把整个工作区下载回本地。"
          />
        </Form>
      </Modal>

      <Modal
        title={`版本与变更 · ${versionFile.split('/').pop() || ''}`}
        open={versionsOpen}
        onCancel={() => setVersionsOpen(false)}
        footer={null}
        width={720}
        destroyOnHidden
      >
                {renderVersionPanel()}
      </Modal>

      <VersionPreviewModal
        projectId={project?.id || projectId || ''}
        target={versionPreview}
        onClose={() => setVersionPreview(null)}
        onCleaned={(target) => handleCleanedVersionById(target.versionId, target.path, target.revisionNo)}
      />

      <Modal
        title={restoreTarget ? `恢复预览 · 修订 #${restoreTarget.revision.seq}` : '恢复预览'}
        open={Boolean(restoreTarget)}
        onCancel={() => setRestoreTarget(null)}
        width={680}
        footer={restoreTarget ? (() => {
          const blocked = restoreTarget.preview.blocked || []
          const hasChanges = restoreTarget.preview.counts.add > 0
            || restoreTarget.preview.counts.overwrite > 0
            || restoreTarget.preview.counts.delete > 0
          const usable = restoreTarget.preview.usable_files
            ?? (restoreTarget.preview.counts.add + restoreTarget.preview.counts.overwrite
              + restoreTarget.preview.counts.unchanged)
          return (
            <Space>
              <Button onClick={() => setRestoreTarget(null)}>取消</Button>
              {blocked.length > 0 ? (
                <Button
                  type="primary"
                  loading={restoreBusy}
                  disabled={projectReadOnly || usable === 0 || !hasChanges}
                  onClick={() => void confirmRestoreRevision(true)}
                >
                  部分恢复（跳过 {blocked.length} 个不可用版本文件）
                </Button>
              ) : (
                <Button
                  type="primary"
                  loading={restoreBusy}
                  disabled={projectReadOnly || !hasChanges}
                  onClick={() => void confirmRestoreRevision(false)}
                >
                  确认恢复到修订 #{restoreTarget.revision.seq}
                </Button>
              )}
            </Space>
          )
        })() : null}
        destroyOnHidden
      >
        {restoreTarget && (
          <div className="cq-restore-preview">
            <Alert
              type="warning"
              showIcon
              message="恢复将按该修订清单对齐当前项目文件，并生成一条新的项目修订；历史修订不会被修改。"
              description={`当前修订 #${restoreTarget.preview.current_project_revision_seq ?? '-'} → 目标修订 #${restoreTarget.revision.seq}`}
            />
            <div className="cq-restore-counts">
              <Tag>将新增 {restoreTarget.preview.counts.add}</Tag>
              <Tag>将覆盖 {restoreTarget.preview.counts.overwrite}</Tag>
              <Tag>将删除 {restoreTarget.preview.counts.delete}</Tag>
              <Tag>未变化 {restoreTarget.preview.counts.unchanged}</Tag>
            </div>
            {(restoreTarget.preview.blocked || []).length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`有 ${(restoreTarget.preview.blocked || []).length} 个文件版本已不可用，可执行“部分恢复”`}
                description={
                  <div>
                    <div>以下文件将被跳过并保持当前内容（若当前已删除则保持缺失）：</div>
                    {(restoreTarget.preview.blocked || []).map((item) => (
                      <div key={`${item.path}-${item.file_revision_no}`}>
                        {item.path} · V{item.file_revision_no} · {item.message}
                      </div>
                    ))}
                  </div>
                }
              />
            )}
            {restoreTarget.preview.counts.add === 0
              && restoreTarget.preview.counts.overwrite === 0
              && restoreTarget.preview.counts.delete === 0 && (
              <Alert
                type="info"
                showIcon
                message={(restoreTarget.preview.blocked || []).length > 0
                  ? '可用文件已与当前一致，无需恢复；不可用版本文件将被跳过'
                  : '当前项目内容已与目标修订一致，无需恢复'}
              />
            )}
            {(['add', 'overwrite', 'delete'] as const).map((action) => (
              <div className="cq-restore-action" key={action}>
                <Space>
                  <Button size="small" onClick={() => void loadRestoreDetail(action)}>
                    {action === 'add' ? '查看将新增' : action === 'overwrite' ? '查看将覆盖' : '查看将删除'}
                  </Button>
                  <span>{(restoreTarget.preview.samples[action] || []).slice(0, 3).map((s) => s.path).join('、')}</span>
                </Space>
                {restoreDetail?.action === action && (
                  <div className="cq-revision-items">
                    {restoreDetail.items.map((item) => (
                      <span key={`${action}-${item.path}`}>{item.path} · {item.action || action}</span>
                    ))}
                    {restoreDetail.hasMore && (
                      <Button size="small" onClick={() => void loadRestoreDetail(action, restoreDetail.cursor || undefined)}>
                        加载更多
                      </Button>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Modal>

      <Modal
        title="发起团队任务"
        open={teamOpen}
        onCancel={() => setTeamOpen(false)}
        width={620}
        footer={
          <Space>
            <Button onClick={() => setTeamOpen(false)}>关闭</Button>
            <Button type="primary" loading={teamLoading} disabled={projectReadOnly} onClick={() => void runTeam()}>
              拆解并执行
            </Button>
          </Space>
        }
        destroyOnHidden
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          {teamHistory.length > 0 && (
            <div className="cq-team-history">
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>最近团队任务（点击复用需求）</Typography.Text>
              <Space wrap size={6}>
                {teamHistory.slice(0, 8).map((run) => (
                  <Button key={run.id} size="small" onClick={() => setTeamText(run.user_text)}>
                    {run.user_text.slice(0, 18)}
                  </Button>
                ))}
                <Button size="small" onClick={() => void openPresetTeam()}>预置团队</Button>
              </Space>
            </div>
          )}
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            supervisor：{employee?.display_name || project?.employee_id}；2–6 名 specialist 按依赖并行执行，过程会直接显示在会话下方。
          </Typography.Text>
          <Select
            mode="multiple"
            style={{ width: '100%' }}
            placeholder="选择 2–6 名 specialist"
            value={teamSpecIds}
            disabled={projectReadOnly}
            onChange={(values) => setTeamSpecIds(values.slice(0, 6))}
            options={activeEmployees
              .filter((item) => item.employee_id !== project?.employee_id)
              .map((item) => ({ value: item.employee_id, label: item.display_name }))}
          />
          <Input.TextArea
            rows={3}
            value={teamText}
            onChange={(event) => setTeamText(event.target.value)}
            placeholder="描述一个需要团队协作的复杂任务"
            disabled={projectReadOnly}
          />
          {activeEmployees.length < 3 && (
            <Alert
              type="warning"
              showIcon
              message="至少需要 3 名已上岗员工"
              description="1 名 supervisor + 2 名 specialist；当前员工不足，请先在后台导入更多数字员工。"
            />
          )}
        </Space>
      </Modal>

      <Drawer
        title={delegationSession?.title || `任务会话 · ${taskSessionTask?.title || ''}`}
        open={taskSessionOpen}
        onClose={() => {
          stopChildSessionWatch()
          setTaskSessionOpen(false)
          setDelegationSession(null)
        }}
        width={620}
      >
        {taskSessionEvents.length > 0 && (
          <ProcessBlock events={taskSessionEvents} />
        )}
        {taskSessionMessages.length === 0 && (
          <div className="cq-version-empty">该任务还没有落库消息，或会话尚未开始。</div>
        )}
        {taskSessionMessages.map((item, index) => (
          <div className="cq-team-task" key={`${item.created_at || ''}-${index}`}>
            <strong>{item.role === 'user' ? '用户' : item.role === 'assistant' ? '员工' : item.role}</strong>
            <p style={{ whiteSpace: 'pre-wrap' }}>{item.content}</p>
          </div>
        ))}
      </Drawer>

      <Modal
        title="项目设置"
        open={settingsOpen}
        onCancel={() => setSettingsOpen(false)}
        onOk={() => settingsForm.submit()}
        okText="保存"
        okButtonProps={{ disabled: projectViewer }}
        cancelText="取消"
        destroyOnHidden
        width={520}
      >
        <Form form={settingsForm} layout="vertical" onFinish={(values) => void saveProjectSettings(values)}>
          <Form.Item name="name" label="项目名称" rules={[{ required: true, message: '请输入项目名称' }]}>
            <Input disabled={projectViewer} />
          </Form.Item>
          <Form.Item name="description" label="项目说明">
            <Input.TextArea rows={2} disabled={projectViewer} />
          </Form.Item>
        </Form>

        <div className="cq-settings-section">
          <div className="cq-settings-title"><TeamOutlined /> 项目成员</div>
          {members.map((member) => (
            <div className="cq-member-row" key={member.user_id}>
              <span>{member.user_id}</span>
              {member.role === 'owner' || !projectOwner ? (
                <span className="cq-member-role">
                  {({ owner: '负责人', member: '成员', viewer: '只读' } as Record<string, string>)[member.role] || member.role}
                </span>
              ) : (
                <Select
                  size="small"
                  value={member.role === 'viewer' ? 'viewer' : 'member'}
                  style={{ width: 104 }}
                  onChange={(role: 'member' | 'viewer') => void changeMemberRole(member.user_id, role)}
                  options={[
                    { value: 'member', label: '成员（可编辑）' },
                    { value: 'viewer', label: '只读' },
                  ]}
                />
              )}
              {member.role !== 'owner' && projectOwner && (
                <Space size={0}>
                  <Button type="link" size="small" onClick={() => transferProject(member.user_id)}>
                    转让
                  </Button>
                  <Button type="link" size="small" danger onClick={() => void removeMember(member.user_id)}>
                    移除
                  </Button>
                </Space>
              )}
            </div>
          ))}
          {projectOwner && (
            <Space.Compact style={{ width: '100%', marginTop: 8 }}>
              <AutoComplete
                value={memberName}
                placeholder="选择或输入用户 ID"
                onChange={setMemberName}
                filterOption={(input, option) =>
                  String(option?.value ?? '').toLowerCase().includes(input.toLowerCase())
                }
                options={directoryUsers.map((user) => ({
                  value: user.username,
                  label: `${user.username}${user.source === 'environment' ? '（环境账号）' : ''}`,
                }))}
                style={{ minWidth: 180 }}
              />
              <Select
                value={memberRole}
                onChange={setMemberRole}
                style={{ width: 110 }}
                options={[
                  { value: 'member', label: '成员' },
                  { value: 'viewer', label: '只读' },
                ]}
              />
              <Button onClick={() => void addMember()}>添加</Button>
            </Space.Compact>
          )}
        </div>

        <div className="cq-settings-actions">
          {!projectViewer && (
            <>
              {projects.find((item) => item.id === settingsProjectId)?.status === 'archived' ? (
                <Button type="primary" onClick={() => void restoreProject(settingsProjectId)}>恢复项目</Button>
              ) : (
                <Button onClick={() => archiveProject(settingsProjectId)}>归档项目</Button>
              )}
              <Button danger onClick={() => deleteProject(settingsProjectId)}>删除项目</Button>
            </>
          )}
        </div>
      </Modal>

      <Drawer
        title={`项目文件 · ${project?.name || ''}${openChanges.length ? ` · 待审查 ${openChanges.length}` : ''}`}
        open={workspaceOpen}
        onClose={() => {
          setWorkspaceOpen(false)
          setReviewChange(null)
          setReviewDiff(null)
        }}
        extra={(
          <Button
            size="small"
            icon={<HistoryOutlined />}
            loading={fileHistoryLoading}
            onClick={() => void loadHistoryChanges()}
          >
            历史记录
          </Button>
        )}
        width={reviewChange ? 'min(960px, 92vw)' : 560}
      >
        {reviewChange ? (
          <div className="cq-review-view">
            <div className="cq-review-head">
              <div className="cq-review-head-main">
                <Space wrap size={6}>
                  <Tag>{originLabel(reviewChange.origin_type)}</Tag>
                  <strong>{reviewChange.title || '文件变更提案'}</strong>
                  <Tag color={reviewChange.open ? 'gold' : 'default'}>
                    {changeStatusLabel(reviewChange.status)}
                  </Tag>
                </Space>
                <div className="cq-review-meta">
                  {reviewChange.summary || changeStatsText(reviewChange)} · {reviewChange.employee_id || ''}
                  {' · '}{reviewChange.created_at ? new Date(reviewChange.created_at).toLocaleString() : ''}
                </div>
              </div>
              <Space size={6} className="cq-review-head-actions">
                <Button size="small" onClick={() => { setReviewChange(null); setReviewDiff(null) }}>
                  返回文件
                </Button>
                <Button
                  size="small" type="primary" disabled={projectReadOnly || reviewBusy || !reviewChange.open}
                  onClick={() => void runChangeAction(reviewChange.id, 'accept')}
                >
                  全部接受
                </Button>
                <Button
                  size="small" danger disabled={projectReadOnly || reviewBusy || !reviewChange.open}
                  onClick={() => void runChangeAction(reviewChange.id, 'reject')}
                >
                  全部拒绝
                </Button>
              </Space>
            </div>
            <div className="cq-review-body">
              <div className="cq-review-files">
                {(reviewChange.items || []).map((item) => (
                  <button
                    key={item.id}
                    className={`cq-review-file${reviewFileId === item.file_id ? ' active' : ''}`}
                    onClick={() => {
                      setReviewFileId(item.file_id)
                      void loadDiff(reviewChange.id, item.file_id)
                    }}
                  >
                    <div>
                      <strong>{item.new_path || item.old_path || item.file_id.slice(0, 8)}</strong>
                      <span>
                        {changeLabel(item.change_type)}
                        {item.old_path && item.new_path && item.old_path !== item.new_path
                          ? `：${item.old_path} → ${item.new_path}` : ''}
                      </span>
                      {item.conflict_reason && (
                        <small className="cq-review-conflict">{item.conflict_reason}</small>
                      )}
                    </div>
                    <Tag color={
                      item.status === 'conflict' ? 'red'
                        : item.status === 'pending' ? 'gold'
                          : item.status === 'accepted' ? 'green' : 'default'
                    }>
                      {changeStatusLabel(item.status)}
                    </Tag>
                  </button>
                ))}
                {(reviewChange.items || []).length === 0 && (
                  <div className="cq-version-empty">该提案没有文件变更项。</div>
                )}
              </div>
              <div className="cq-review-diff">
                <div className="cq-review-diff-head">
                  <strong>
                    {reviewDiff?.new_path || reviewDiff?.old_path || '选择左侧文件查看变更'}
                  </strong>
                  {reviewDiff && (
                    <span>
                      {reviewDiff.binary && !(reviewDiff.structured && !reviewDiff.structured.fallback)
                        ? '二进制文件'
                        : `+${reviewDiff.added_lines || 0} / -${reviewDiff.deleted_lines || 0}`}
                    </span>
                  )}
                </div>
                {(() => {
                  const selectedItem = (reviewChange.items || []).find((item) => item.file_id === reviewFileId)
                  const pendingItem = Boolean(
                    selectedItem
                    && selectedItem.status === 'pending'
                    && ['modified', 'added'].includes(selectedItem.change_type)
                    && reviewDiff,
                  )
                  const structuredDocx = Boolean(
                    reviewDiff?.structured
                    && !reviewDiff.structured.fallback
                    && reviewDiff.structured.format === 'docx',
                  )
                  const canDecideText = Boolean(
                    pendingItem
                    && reviewDiff
                    && !reviewDiff.binary
                    && !(reviewDiff.structured && !reviewDiff.structured.fallback)
                    && (reviewDiff.hunks || []).length > 0,
                  )
                  const canDecideDocx = Boolean(
                    pendingItem && structuredDocx && (reviewDiff?.structured?.changes || []).length > 0,
                  )
                  const hint = canDecideText
                    ? '鼠标移到变更块或 +/- 行上可直接点击「保留」或「拒绝」'
                    : canDecideDocx
                      ? '可对每个 Word 段落/表格变更块点击「保留此块」或「拒绝此块」，也可整文件接受/拒绝'
                      : reviewDiff?.structured && !reviewDiff.structured.fallback
                        ? '该格式暂仅支持整文件接受或拒绝'
                        : ''
                  return (
                    <>
                      <div className="cq-diff-toolbar">
                        <span className="cq-review-meta">{hint || ' '}</span>
                      </div>
                      <DiffView
                        diff={reviewDiff}
                        actions={canDecideText || canDecideDocx ? {
                          disabled: projectReadOnly || reviewBusy,
                          ...(canDecideText ? {
                            onHunkAction: (hunkId: string, action: 'keep' | 'reject') =>
                              void runHunkDecision(action, { hunk_ids: [hunkId] }),
                            onLineAction: (lineId: string, action: 'keep' | 'reject') =>
                              void runHunkDecision(action, { line_ids: [lineId] }),
                          } : {}),
                          ...(canDecideDocx ? {
                            onStructuredAction: (changeId: string, action: 'keep' | 'reject') =>
                              void runHunkDecision(action, { structured_ids: [changeId] }),
                          } : {}),
                        } : undefined}
                      />
                    </>
                  )
                })()}
                {(() => {
                  const selected = (reviewChange.items || []).find((item) => item.file_id === reviewFileId)
                  if (!selected) return null
                  return (
                    <div className="cq-review-file-actions">
                      {selected.conflict_reason && (
                        <span className="cq-review-conflict">冲突原因：{selected.conflict_reason}</span>
                      )}
                      <Space>
                        <Button
                          size="small" type="primary"
                          disabled={
                            projectReadOnly || reviewBusy || selected.status !== 'pending'
                          }
                          onClick={() => void runChangeAction(reviewChange.id, 'accept', [selected.file_id])}
                        >
                          接受该文件
                        </Button>
                        <Button
                          size="small" danger
                          disabled={
                            projectReadOnly || reviewBusy
                            || !['pending', 'conflict'].includes(selected.status)
                          }
                          onClick={() => void runChangeAction(reviewChange.id, 'reject', [selected.file_id])}
                        >
                          拒绝该文件
                        </Button>
                        {selected.status === 'conflict' && (
                          <span className="cq-review-meta">冲突项不可直接接受，可先拒绝后重新生成修改</span>
                        )}
                      </Space>
                    </div>
                  )
                })()}
              </div>
            </div>
          </div>
        ) : (
          <>
            {openChanges.length > 0 && (
              <>
                <div className="cq-review-list-head">
                  <strong>待审查变更</strong>
                  <span>共 {openChanges.length} 条 · 最新在前</span>
                </div>
                <div className="cq-review-bars">
                  {openChanges.map((cs) => (
                    <div className="cq-review-bar" key={cs.id}>
                      <div className="cq-review-bar-main">
                        <strong>
                          待审查 {cs.file_count ?? 0} 个文件 · {changeStatsText(cs)}
                        </strong>
                        <span>
                          {originLabel(cs.origin_type)} · {cs.summary || cs.title || '文件变更'}
                          {cs.created_at ? ` · ${new Date(cs.created_at).toLocaleString()}` : ''}
                        </span>
                      </div>
                      <Space size={6} className="cq-review-bar-actions">
                        <Button size="small" onClick={() => void openReview(cs.id)}>查看变更</Button>
                        <Button
                          size="small" type="primary" disabled={projectReadOnly}
                          onClick={() => void runChangeAction(cs.id, 'accept')}
                        >全部接受</Button>
                        <Button
                          size="small" danger disabled={projectReadOnly}
                          onClick={() => void runChangeAction(cs.id, 'reject')}
                        >全部拒绝</Button>
                      </Space>
                    </div>
                  ))}
                </div>
              </>
            )}
            <Space style={{ marginBottom: 16 }} wrap>
              <Upload
                directory
                multiple
                disabled={projectReadOnly}
                showUploadList={false}
                beforeUpload={(file) => {
                  void uploadFiles([file as File])
                  return false
                }}
              >
                <Button icon={<UploadOutlined />} loading={uploading} disabled={projectReadOnly}>
                  上传文件夹
                </Button>
              </Upload>
              <Upload
                multiple
                disabled={projectReadOnly}
                showUploadList={false}
                beforeUpload={(file) => {
                  void uploadFiles([file as File])
                  return false
                }}
              >
                <Button icon={<UploadOutlined />} loading={uploading} disabled={projectReadOnly}>
                  上传文件
                </Button>
              </Upload>
              {project && (
                <Button
                  href={api.projectDownloadUrl(project.id)}
                  icon={<FolderOpenOutlined />}
                  disabled={files.length === 0}
                >
                  下载全部
                </Button>
              )}
            </Space>
            <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
              单击文件夹展开/折叠，双击 md/pdf/txt/图片等可读文件在线预览；文件右侧直接提供「预览」「下载」，点击「更多」可查看版本与变更、复制路径或删除。交付文件夹默认展开，文件较多时可搜索或点击「显示全部」。上传文件夹会保留相对路径，下载得到 zip。
            </Typography.Paragraph>
            <div className="cq-file-toolbar">
              <Input
                size="small"
                allowClear
                prefix={<SearchOutlined />}
                placeholder="搜索文件或路径"
                value={fileQuery}
                onChange={(event) => {
                  setFileQuery(event.target.value)
                  setFileShowAll({})
                }}
              />
              <Space size={6} className="cq-file-toolbar-actions">
                <Button
                  size="small"
                  onClick={() => setFileExpanded(Object.fromEntries(
                    collectDirPaths(fileRoot).map((path) => [path, true]),
                  ))}
                >
                  全部展开
                </Button>
                <Button size="small" onClick={() => setFileExpanded({})}>
                  全部折叠
                </Button>
              </Space>
            </div>
            <div className="cq-file-summary">
              <span>
                {fileQuery.trim()
                  ? `匹配 ${countTreeFiles(displayFileRoot)} 个文件`
                  : `共 ${files.length} 个文件`}
              </span>
              {files.length > 0 && <span>交付文件夹已默认展开</span>}
            </div>
            <div className="cq-file-tree">
              {displayFileRoot.children.length > 0 ? renderFileNodes(displayFileRoot, 0) : (
                <div className="cq-file-empty">
                  <FolderOpenOutlined />
                  <span>{fileQuery.trim() ? '没有匹配的文件' : '项目还没有文件'}</span>
                  <small>{fileQuery.trim() ? '换个关键词试试' : '上传文件夹或文件后会显示在这里'}</small>
                </div>
              )}
            </div>
          </>
        )}
      </Drawer>

      <Modal
        title={historyView.type === 'file' ? `历史记录 · ${historyView.path}` : '历史记录'}
        open={historyOpen}
        onCancel={() => setHistoryOpen(false)}
        footer={null}
        width={960}
        destroyOnHidden
        styles={{ body: { maxHeight: '78vh', overflowY: 'auto' } }}
      >
        <div className="cq-history-modal">
          {historyView.type === 'file' ? (
            <>
              <div className="cq-history-detail-head">
                <Button
                  size="small"
                  onClick={() => {
                    setHistoryView({ type: 'list' })
                    void loadFileHistory(fileHistoryPage, fileHistoryQuery)
                  }}
                >
                  ← 返回文件列表
                </Button>
                <span className="cq-review-meta">{historyView.path}</span>
              </div>
              {renderVersionPanel()}
            </>
          ) : (
            <>
              <div className="cq-history-modal-head">
                <Space size={6} wrap>
                  <Button
                    size="small"
                    type={historyTab === 'files' ? 'primary' : 'default'}
                    onClick={() => {
                      setHistoryTab('files')
                      if (fileHistoryItems.length === 0) void loadFileHistory(1, fileHistoryQuery)
                    }}
                  >
                    按文件
                  </Button>
                  <Button
                    size="small"
                    type={historyTab === 'revisions' ? 'primary' : 'default'}
                    onClick={() => {
                      setHistoryTab('revisions')
                      void loadRevisions(true)
                    }}
                  >
                    项目修订
                  </Button>
                  <Button
                    size="small"
                    type={historyTab === 'timeline' ? 'primary' : 'default'}
                    onClick={() => {
                      setHistoryTab('timeline')
                      void loadTimeline(true)
                    }}
                  >
                    项目操作
                  </Button>
                </Space>
                <Space size={6} wrap className="cq-history-modal-tools">
                  {historyTab === 'files' ? (
                    <>
                      <Input.Search
                        size="small"
                        allowClear
                        placeholder="搜索文件或路径"
                        value={fileHistoryQuery}
                        onChange={(event) => setFileHistoryQuery(event.target.value)}
                        onSearch={(value) => void loadFileHistory(1, value)}
                        style={{ width: 200 }}
                      />
                      <Button
                        size="small"
                        loading={fileHistoryLoading}
                        onClick={() => void loadFileHistory(1, fileHistoryQuery)}
                      >
                        刷新
                      </Button>
                    </>
                  ) : (
                    <Button
                      size="small"
                      onClick={() => (historyTab === 'revisions'
                        ? void loadRevisions(true)
                        : void loadTimeline(true))}
                    >
                      刷新
                    </Button>
                  )}
                </Space>
              </div>
              {historyTab === 'files' && renderFileHistoryTable()}
              {historyTab === 'revisions' && (
                <div className="cq-history-modal-list">
                  {revisions.map((revision) => (
                    <div className="cq-history-modal-row" key={revision.id}>
                      <div className="cq-history-modal-main">
                        <div className="cq-history-modal-title">
                          <Tag>修订 #{revision.seq}</Tag>
                          <strong>{revisionSourceLabel(revision.source)}</strong>
                          <span className="cq-review-meta">{revision.file_count} 个文件</span>
                        </div>
                        <span className="cq-review-meta">
                          {revision.summary || '无摘要'}
                          {revision.created_at ? ` · ${new Date(revision.created_at).toLocaleString()}` : ''}
                          {revision.actor ? ` · ${revision.actor}` : ''}
                        </span>
                        {revisionItems[revision.id] && (
                          <div className="cq-revision-items">
                            {revisionItems[revision.id].map((item) => (
                              <div className="cq-revision-item-row" key={`${revision.id}-${item.path}`}>
                                <span>
                                  {item.path} · V{item.file_revision_no} · {fileSize(item.size)}
                                </span>
                                {item.version_id && previewKind(item.path) !== 'none' && (
                                  <Button
                                    size="small"
                                    type="link"
                                    onClick={() => {
                                      if (item.cleaned) {
                                        handleCleanedRevisionItem(revision.id, item)
                                        return
                                      }
                                      setVersionPreview({
                                        versionId: item.version_id!,
                                        path: item.path,
                                        revisionNo: item.file_revision_no,
                                      })
                                    }}
                                  >
                                    预览
                                  </Button>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                      <Space size={6} wrap className="cq-history-modal-actions">
                        <Button size="small" onClick={() => void toggleRevisionItems(revision.id)}>
                          {revisionItems[revision.id] ? '收起清单' : '查看清单'}
                        </Button>
                        {project && !projectReadOnly && (
                          <Button size="small" onClick={() => void openRestorePreview(revision)}>
                            恢复到此修订
                          </Button>
                        )}
                      </Space>
                    </div>
                  ))}
                  {revisions.length === 0 && (
                    <div className="cq-version-empty">还没有项目修订记录。</div>
                  )}
                  {revisionsCursor && (
                    <div className="cq-history-more">
                      <Button size="small" onClick={() => void loadRevisions(false)}>加载更多修订</Button>
                    </div>
                  )}
                </div>
              )}
              {historyTab === 'timeline' && (
                <div className="cq-history-modal-list">
                  {timeline.map((event) => (
                    <div className="cq-history-modal-row" key={`${event.kind}-${event.id}`}>
                      <div className="cq-history-modal-main">
                        <div className="cq-history-modal-title">
                          <Tag>
                            {event.kind === 'review' ? '审查'
                              : event.kind === 'revision' ? '修订'
                                : event.kind === 'version' ? '版本'
                                  : event.kind === 'apply' ? '应用' : event.kind}
                          </Tag>
                          <strong>{timelineEventLabel(event)}</strong>
                        </div>
                        <span className="cq-review-meta">
                          {event.path ? `${event.path} · ` : ''}
                          {event.summary || '—'}
                          {event.reason_code ? ` · 原因 ${event.reason_code}` : ''}
                        </span>
                      </div>
                      <div className="cq-history-modal-meta">
                        <span className="cq-review-meta">
                          {event.kind === 'review'
                            ? (event.actor_type === 'system' ? '系统' : (event.actor || '—'))
                            : (event.actor || '—')}
                        </span>
                        <span className="cq-review-meta">
                          {event.created_at ? new Date(event.created_at).toLocaleString() : ''}
                        </span>
                      </div>
                    </div>
                  ))}
                  {timeline.length === 0 && (
                    <div className="cq-version-empty">还没有操作记录。</div>
                  )}
                  {timelineHasMore && (
                    <div className="cq-history-more">
                      <Button size="small" onClick={() => void loadTimeline(false)}>加载更多记录</Button>
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </Modal>

      <Modal
        title="我的"
        open={profileOpen}
        onCancel={() => setProfileOpen(false)}
        footer={null}
        width={420}
        destroyOnHidden
      >
        <div className="cq-profile">
          <div className="cq-profile-head">
            <span className="cq-profile-avatar">{(me?.user?.display_name || me?.user?.username)?.slice(0, 1).toUpperCase() || 'U'}</span>
            <div>
              <strong>{me?.user?.display_name || me?.user?.username || '未登录'}</strong>
              <span>
                {me?.user?.role === 'admin'
                  ? '管理员'
                  : (me?.user?.roles?.[0]?.name || (me?.user?.can_manage ? '管理员' : '成员'))}
                {me?.user?.department_name ? ` · ${me.user.department_name}` : ''} · {skuLabel}
              </span>
            </div>
          </div>

          <div className="cq-profile-grid">
            <div>
              <strong>{usage?.counts.projects ?? projects.length}</strong>
              <span>项目</span>
            </div>
            <div>
              <strong>{usage?.counts.sessions ?? 0}</strong>
              <span>会话</span>
            </div>
            <div>
              <strong>{usage?.token_usage.model_calls ?? 0}</strong>
              <span>模型调用</span>
            </div>
          </div>

          <div className="cq-profile-section">
            <div className="cq-profile-row">
              <span>Token 用量</span>
              <strong>{(usage?.token_usage.total_tokens ?? 0).toLocaleString()}</strong>
            </div>
            <div className="cq-profile-row">
              <span>输入 / 输出</span>
              <span>
                {(usage?.token_usage.prompt_tokens ?? 0).toLocaleString()} /{' '}
                {(usage?.token_usage.completion_tokens ?? 0).toLocaleString()}
              </span>
            </div>
            <div className="cq-profile-row">
              <span>员工位</span>
              <span>{license ? `${license.employee_count}/${license.max_employees}` : '—'}</span>
            </div>
            <div className="cq-profile-row">
              <span>授权</span>
              <span>{license?.expired ? '已到期' : '有效'}</span>
            </div>
          </div>

          <div className="cq-profile-section">
            <div className="cq-reader-title">阅读设置</div>
            <div className="cq-reader-row">
              <span>正文字号</span>
              <Slider
                min={13}
                max={19}
                step={1}
                value={readerSize}
                style={{ width: 140 }}
                onChange={(value) => {
                  setReaderSize(value)
                  localStorage.setItem('cq:reader-size', String(value))
                }}
              />
              <span className="cq-reader-val">{readerSize}px</span>
            </div>
            <div className="cq-reader-row">
              <span>输出行距</span>
              <Slider
                min={1.4}
                max={2.2}
                step={0.05}
                value={readerLeading}
                style={{ width: 140 }}
                onChange={(value) => {
                  setReaderLeading(value)
                  localStorage.setItem('cq:reader-leading', String(value))
                }}
              />
              <span className="cq-reader-val">{readerLeading.toFixed(2)}</span>
            </div>
          </div>

          <div className="cq-profile-actions">
            {me?.user?.can_manage && (
              <Button type="primary" block onClick={() => { setProfileOpen(false); onEnterAdmin() }}>
                进入后台
              </Button>
            )}
            {me?.authenticated && (
              <Button block icon={<DesktopOutlined />} onClick={() => { setProfileOpen(false); onOpenSessions() }}>
                登录设备
              </Button>
            )}
            <Button block icon={<LogoutOutlined />} onClick={onLogout}>
              退出登录
            </Button>
          </div>
        </div>
      </Modal>

      <Modal
        title="项目预置团队"
        open={presetOpen}
        onCancel={() => setPresetOpen(false)}
        okText="保存"
        confirmLoading={presetLoading}
        onOk={() => void savePresetTeam()}
        destroyOnHidden
      >
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          预置团队作为主智能体可调用的专员；主智能体在普通对话中按需派生，不再自动组队。最多两名 specialist。
        </Typography.Paragraph>
        <Select
          mode="multiple"
          maxCount={2}
          style={{ width: '100%' }}
          value={presetIds}
          onChange={(ids) => {
            setPresetIds(ids)
            // 清理已移除成员的 capability
            setPresetCaps((prev) => {
              const next: Record<string, string> = {}
              ids.forEach((id) => { next[id] = prev[id] || '' })
              return next
            })
          }}
          options={activeEmployees
            .filter((emp) => emp.employee_id !== project?.employee_id)
            .map((emp) => ({ value: emp.employee_id, label: emp.name }))}
        />
        {presetIds.map((id) => {
          const emp = activeEmployees.find((e) => e.employee_id === id)
          const inherited = emp?.capability?.trim() || '未填写员工能力描述（将使用技能摘要）'
          return (
            <div key={id} style={{ marginTop: 12 }}>
              <div style={{ fontSize: 12, color: '#888', marginBottom: 4 }}>
                {emp?.name || id} 的项目覆盖描述（可选；留空继承员工能力卡）
              </div>
              <Input.TextArea
                rows={2}
                placeholder={`继承员工能力卡：${inherited}`}
                value={presetCaps[id] || ''}
                onChange={(e) => setPresetCaps((prev) => ({ ...prev, [id]: e.target.value }))}
              />
            </div>
          )
        })}
      </Modal>

      {project && (
        <FilePreviewModal
          projectId={project.id}
          file={previewFile}
          onClose={() => setPreviewFile(null)}
        />
      )}
    </div>
  )
}
