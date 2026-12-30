import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Modal,
  Progress,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
} from 'antd'
import {
  DeleteOutlined,
  EyeOutlined,
  PlusOutlined,
  ReloadOutlined,
  SettingOutlined,
} from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type AgentBinding,
  type AssetCallLog,
  type AssetCallQuality,
  type AssetEvalConfig,
  type AssetExportPreview,
  type AssetExportResult,
  type AssetPreviewBlock,
  type AssetQualityGroup,
  type AssetQualityTrendPoint,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import { formatDateTime } from '../../utils/format'

const ASSET_KINDS = [
  'document', 'standard', 'image', 'question', 'exam_paper', 'knowledge_point', 'graph',
]

const BLOCK_TYPES = [
  { value: 'heading', label: '标题' },
  { value: 'paragraph', label: '段落' },
  { value: 'image', label: '图片' },
  { value: 'question', label: '试题' },
  { value: 'exam_paper', label: '试卷' },
  { value: 'standard', label: '标准知识' },
  { value: 'knowledge_point', label: '知识点/图谱实体' },
  { value: 'document_excerpt', label: '教材摘录' },
]

type BlockDraft = {
  key: number
  type: string
  text?: string
  level?: number
  image_id?: string
  caption?: string
  width_inches?: number
  question_id?: string
  paper_id?: string
  standard_id?: string
  entity_id?: string
  query?: string
  document_id?: string
  top_k?: number
  include_answer?: boolean
  include_analysis?: boolean
  include_images?: boolean
}

function str(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function percentLabel(value: number): string {
  return `${Math.round((Number(value) || 0) * 1000) / 10}%`
}

function TrendChart({ points }: { points: AssetQualityTrendPoint[] }) {
  if (!points.length) {
    return <EmptyState description="所选窗口暂无每日趋势数据" />
  }
  const width = 560
  const height = 190
  const padX = 24
  const padY = 20
  const plotHeight = height - padY * 2
  const maxCalls = Math.max(...points.map((item) => item.calls), 1)
  const step = (width - padX * 2) / Math.max(points.length, 1)
  const barWidth = Math.max(6, Math.min(30, step * 0.55))
  return (
    <svg className="cq-ops-trend-svg" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="每日调用趋势">
      <line className="cq-ops-trend-axis" x1={padX} y1={height - padY} x2={width - padX} y2={height - padY} />
      {points.map((point, index) => {
        const x = padX + step * index + (step - barWidth) / 2
        const unit = plotHeight / maxCalls
        const okHeight = point.ok * unit
        const deniedHeight = point.denied * unit
        const errorHeight = point.error * unit
        return (
          <g key={point.date}>
            <rect
              className="cq-ops-trend-bar is-ok"
              x={x}
              y={height - padY - okHeight}
              width={barWidth}
              height={Math.max(okHeight, point.ok ? 1 : 0)}
            >
              <title>{`${point.date} 成功 ${point.ok}`}</title>
            </rect>
            <rect
              className="cq-ops-trend-bar is-denied"
              x={x}
              y={height - padY - okHeight - deniedHeight}
              width={barWidth}
              height={Math.max(deniedHeight, point.denied ? 1 : 0)}
            >
              <title>{`${point.date} 拒绝 ${point.denied}`}</title>
            </rect>
            <rect
              className="cq-ops-trend-bar is-error"
              x={x}
              y={height - padY - okHeight - deniedHeight - errorHeight}
              width={barWidth}
              height={Math.max(errorHeight, point.error ? 1 : 0)}
            >
              <title>{`${point.date} 错误 ${point.error}`}</title>
            </rect>
            <text
              className="cq-ops-trend-label"
              x={x + barWidth / 2}
              y={height - 5}
              textAnchor="middle"
            >
              {point.date.slice(5)}
            </text>
          </g>
        )
      })}
    </svg>
  )
}

function QuestionPreview({
  item, sceneId, showImages = true,
}: {
  item: Record<string, unknown>
  sceneId: string
  showImages?: boolean
}) {
  const options = Array.isArray(item.options) ? item.options : []
  const images = Array.isArray(item.images) ? item.images : []
  const hasAnswer = Boolean(item.has_answer)
  const hasAnalysis = Boolean(item.has_analysis)
  const includeAnswer = item.include_answer !== false
  const includeAnalysis = item.include_analysis !== false
  return (
    <div className="cq-ops-preview-question">
      <div className="cq-ops-preview-question-head">
        <strong>第{str(item.question_no)}题</strong>
        <Tag>{str(item.question_type) || '试题'}</Tag>
        {item.difficulty ? <Tag color="blue">{str(item.difficulty)}</Tag> : null}
        {item.score ? <Tag>分值 {str(item.score)}</Tag> : null}
      </div>
      <p className="cq-ops-preview-stem">{str(item.stem)}</p>
      {options.length > 0 && (
        <div className="cq-ops-preview-options">
          {options.map((option, idx) => {
            if (option && typeof option === 'object') {
              const obj = option as Record<string, unknown>
              return <div key={idx}>{`${str(obj.key)}. ${str(obj.text)}`}</div>
            }
            return <div key={idx}>{String(option)}</div>
          })}
        </div>
      )}
      {includeAnswer && (
        <div className="cq-ops-preview-line">
          <strong>答案：</strong>{hasAnswer ? str(item.answer) : '暂无答案（未录入，不自动生成或伪造）'}
        </div>
      )}
      {includeAnalysis && (
        <div className="cq-ops-preview-line">
          <strong>解析：</strong>{hasAnalysis ? str(item.analysis) : '暂无解析（未录入，不自动生成或伪造）'}
        </div>
      )}
      {showImages && images.length > 0 && (
        <div className="cq-ops-preview-images">
          {images.map((raw, idx) => {
            const img = raw as Record<string, unknown>
            const imageId = str(img.image_id)
            if (!imageId) return null
            if (img.embedded === false) {
              return (
                <Tag key={`${imageId}-${idx}`} color="orange">
                  配图 {imageId} 未嵌入（{str(img.reason) || '未授权/未发布'}）
                </Tag>
              )
            }
            return (
              <figure className="cq-ops-preview-figure" key={`${imageId}-${idx}`}>
                <img
                  className="cq-ops-preview-image"
                  src={knowledgeApi.imageContentUrl(sceneId, imageId)}
                  alt={str(img.title) || imageId}
                  loading="lazy"
                />
                <figcaption>{str(img.caption) || str(img.title) || imageId}</figcaption>
              </figure>
            )
          })}
        </div>
      )}
    </div>
  )
}

function PreviewBlockView({ block, sceneId }: { block: AssetPreviewBlock; sceneId: string }) {
  const type = str(block.type)
  if (type === 'heading') {
    const level = Math.max(1, Math.min(Number(block.level) || 1, 3))
    return <div className={`cq-ops-preview-heading is-level-${level}`}>{str(block.text)}</div>
  }
  if (type === 'paragraph') {
    return <p className="cq-ops-preview-paragraph">{str(block.text)}</p>
  }
  if (type === 'image') {
    const imageId = str(block.image_id)
    return (
      <figure className="cq-ops-preview-figure">
        {imageId && (
          <img
            className="cq-ops-preview-image"
            src={knowledgeApi.imageContentUrl(sceneId, imageId)}
            alt={str(block.caption) || str(block.title) || imageId}
            loading="lazy"
          />
        )}
        <figcaption>
          {str(block.caption) || str(block.title) || imageId}
          {str(block.sha256) ? ` · ${str(block.mime_type)} · ${Number(block.size || 0)} B` : ''}
        </figcaption>
      </figure>
    )
  }
  if (type === 'question') {
    return <QuestionPreview item={block} sceneId={sceneId} />
  }
  if (type === 'exam_paper') {
    const questions = Array.isArray(block.questions)
      ? (block.questions as Array<Record<string, unknown>>) : []
    return (
      <div className="cq-ops-preview-paper">
        <div className="cq-ops-preview-subtitle">{str(block.title)}</div>
        <div className="cq-ops-muted">{str(block.text)}</div>
        <div className="cq-ops-muted">已发布试题 {Number(block.question_count || 0)} 道</div>
        {questions.map((q, idx) => (
          <QuestionPreview key={`${str(q.question_id)}-${idx}`} item={q} sceneId={sceneId} />
        ))}
      </div>
    )
  }
  if (type === 'standard') {
    return (
      <div className="cq-ops-preview-card">
        <div className="cq-ops-preview-subtitle">{str(block.title)}</div>
        {str(block.summary) && <p className="cq-ops-preview-paragraph">{str(block.summary)}</p>}
        <div className="cq-ops-muted">{str(block.meta_text)}</div>
      </div>
    )
  }
  if (type === 'knowledge_point') {
    const properties = (block.properties && typeof block.properties === 'object'
      ? block.properties as Record<string, unknown> : {})
    const relations = Array.isArray(block.relations) ? block.relations.map(String) : []
    return (
      <div className="cq-ops-preview-card">
        <div className="cq-ops-preview-subtitle">{str(block.name)}</div>
        {Object.entries(properties).map(([key, value]) => (
          <div key={key} className="cq-ops-preview-line">{key}：{String(value)}</div>
        ))}
        {relations.map((line, idx) => <div key={idx} className="cq-ops-muted">{line}</div>)}
      </div>
    )
  }
  if (type === 'document_excerpt') {
    return (
      <div className="cq-ops-preview-excerpt">
        {str(block.title) && <div className="cq-ops-preview-subtitle">{str(block.title)}</div>}
        <p className="cq-ops-preview-paragraph">{str(block.text)}</p>
        <div className="cq-ops-muted">{str(block.citation)}</div>
      </div>
    )
  }
  return <pre className="cq-ops-code">{JSON.stringify(block, null, 2)}</pre>
}

export default function SceneAssetQuality({
  sceneId, bindings,
}: {
  sceneId: string
  bindings: AgentBinding[]
}) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')

  const [activeTab, setActiveTab] = useState('quality')
  const [quality, setQuality] = useState<AssetCallQuality | null>(null)
  const [qualityLoading, setQualityLoading] = useState(false)
  const [filters, setFilters] = useState({ days: 0, employee_id: '', kind: '' })
  const [evalConfig, setEvalConfig] = useState<AssetEvalConfig | null>(null)
  const [evalModalOpen, setEvalModalOpen] = useState(false)
  const [evalSaving, setEvalSaving] = useState(false)
  const [evalForm] = Form.useForm()

  const [calls, setCalls] = useState<AssetCallLog[]>([])
  const [callsTotal, setCallsTotal] = useState(0)
  const [callsLoading, setCallsLoading] = useState(false)

  const [previewForm] = Form.useForm()
  const [blocks, setBlocks] = useState<BlockDraft[]>([])
  const [addType, setAddType] = useState('paragraph')
  const nextKeyRef = useRef(1)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [preview, setPreview] = useState<AssetExportPreview | null>(null)
  const [previewPayload, setPreviewPayload] = useState<Record<string, unknown> | null>(null)
  const [exportProjectId, setExportProjectId] = useState('')
  const [exportReason, setExportReason] = useState('')
  const [exporting, setExporting] = useState(false)
  const [exportResult, setExportResult] = useState<AssetExportResult | null>(null)

  const employeeOptions = useMemo(
    () => bindings.map((item) => ({
      value: item.employee_id,
      label: `${item.employee_name || item.employee_id}（${item.employee_id}）`,
    })),
    [bindings],
  )

  const loadQuality = useCallback(async () => {
    setQualityLoading(true)
    try {
      const data = await knowledgeApi.getAssetCallQuality(sceneId, {
        days: filters.days || undefined,
        employee_id: filters.employee_id || undefined,
        kind: filters.kind || undefined,
      })
      setQuality(data)
      setEvalConfig(data.config)
    } catch (err) {
      message.error(errorMessage(err, '加载调用质量评估失败'))
    } finally {
      setQualityLoading(false)
    }
  }, [sceneId, filters, message])

  const loadCalls = useCallback(async () => {
    setCallsLoading(true)
    try {
      const data = await knowledgeApi.listAssetCalls(sceneId, { limit: 20 })
      setCalls(data.items ?? [])
      setCallsTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch {
      // 监控列表加载失败不阻塞质量评估
    } finally {
      setCallsLoading(false)
    }
  }, [sceneId])

  useEffect(() => { void loadQuality() }, [loadQuality])
  useEffect(() => { void loadCalls() }, [loadCalls])
  useEffect(() => {
    void knowledgeApi.getAssetEvalConfig().then(setEvalConfig).catch(() => undefined)
  }, [])

  function openEvalConfig() {
    const cfg = evalConfig || quality?.config
    if (!cfg) return
    evalForm.setFieldsValue({
      window_days: cfg.window_days,
      min_calls_for_eval: cfg.min_calls_for_eval,
      denial_rate_warning: cfg.denial_rate_warning,
      error_rate_warning: cfg.error_rate_warning,
      avg_duration_warning_ms: cfg.avg_duration_warning_ms,
      p95_duration_warning_ms: cfg.p95_duration_warning_ms,
      note: cfg.note,
      reason: '',
    })
    setEvalModalOpen(true)
  }

  async function submitEvalConfig() {
    let values
    try { values = await evalForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写评估配置变更原因')
      return
    }
    setEvalSaving(true)
    try {
      const saved = await knowledgeApi.putAssetEvalConfig({
        window_days: Number(values.window_days),
        min_calls_for_eval: Number(values.min_calls_for_eval),
        denial_rate_warning: Number(values.denial_rate_warning),
        error_rate_warning: Number(values.error_rate_warning),
        avg_duration_warning_ms: Number(values.avg_duration_warning_ms),
        p95_duration_warning_ms: Number(values.p95_duration_warning_ms),
        note: values.note || '',
      }, reason)
      setEvalConfig(saved)
      setEvalModalOpen(false)
      message.success('调用质量评估配置已保存')
      await loadQuality()
    } catch (err) {
      message.error(errorMessage(err, '保存评估配置失败'))
    } finally {
      setEvalSaving(false)
    }
  }

  // ------------------------------------------------------------ 导出预览编排
  function addBlock() {
    const key = nextKeyRef.current
    nextKeyRef.current += 1
    setBlocks((prev) => [...prev, { key, type: addType, text: '', level: 1, include_answer: true,
      include_analysis: true, include_images: true, width_inches: 4.5, top_k: 1 }])
  }

  function updateBlock(key: number, patch: Partial<BlockDraft>) {
    setBlocks((prev) => prev.map((item) => (item.key === key ? { ...item, ...patch } : item)))
  }

  function removeBlock(key: number) {
    setBlocks((prev) => prev.filter((item) => item.key !== key))
  }

  function buildBlocksPayload(): Record<string, unknown>[] | null {
    if (!blocks.length) {
      message.warning('请先添加至少一个内容块')
      return null
    }
    const out: Record<string, unknown>[] = []
    for (const block of blocks) {
      if (block.type === 'heading' || block.type === 'paragraph') {
        if (!String(block.text || '').trim()) {
          message.warning(`请填写「${block.type === 'heading' ? '标题' : '段落'}」文本`)
          return null
        }
        out.push({
          type: block.type,
          text: block.text,
          level: block.type === 'heading' ? Number(block.level || 1) : undefined,
        })
      } else if (block.type === 'image') {
        if (!String(block.image_id || '').trim()) {
          message.warning('请填写图片 ID')
          return null
        }
        out.push({
          type: 'image', image_id: block.image_id,
          caption: block.caption || '', width_inches: Number(block.width_inches || 4.5),
        })
      } else if (block.type === 'question') {
        if (!String(block.question_id || '').trim()) {
          message.warning('请填写试题 ID')
          return null
        }
        out.push({
          type: 'question', question_id: block.question_id,
          include_answer: block.include_answer !== false,
          include_analysis: block.include_analysis !== false,
          include_images: block.include_images !== false,
        })
      } else if (block.type === 'exam_paper') {
        if (!String(block.paper_id || '').trim()) {
          message.warning('请填写试卷 ID')
          return null
        }
        out.push({
          type: 'exam_paper', paper_id: block.paper_id,
          include_answer: block.include_answer !== false,
          include_analysis: block.include_analysis === true,
          include_images: block.include_images !== false,
        })
      } else if (block.type === 'standard') {
        if (!String(block.standard_id || '').trim()) {
          message.warning('请填写标准知识 ID')
          return null
        }
        out.push({ type: 'standard', standard_id: block.standard_id })
      } else if (block.type === 'knowledge_point') {
        if (!String(block.entity_id || '').trim()) {
          message.warning('请填写知识点/图谱实体 ID')
          return null
        }
        out.push({ type: 'knowledge_point', entity_id: block.entity_id })
      } else if (block.type === 'document_excerpt') {
        if (!String(block.query || '').trim()) {
          message.warning('请填写教材摘录检索关键词')
          return null
        }
        out.push({
          type: 'document_excerpt', query: block.query,
          document_id: block.document_id || undefined,
          top_k: Number(block.top_k || 1),
        })
      }
    }
    return out
  }

  async function submitPreview() {
    let values
    try { values = await previewForm.validateFields() } catch { return }
    const blocksPayload = buildBlocksPayload()
    if (!blocksPayload) return
    const payload: Record<string, unknown> = {
      employee_id: values.employee_id,
      title: values.title,
      filename: values.filename || '',
      format: 'docx',
      blocks: blocksPayload,
    }
    setPreviewLoading(true)
    try {
      const result = await knowledgeApi.previewAssetExport(sceneId, payload)
      setPreview(result)
      setPreviewPayload(payload)
      setExportResult(null)
      setPreviewOpen(true)
    } catch (err) {
      message.error(errorMessage(err, '生成导出预览失败'))
    } finally {
      setPreviewLoading(false)
    }
  }

  async function submitDirectExport() {
    if (!previewPayload) return
    const projectId = exportProjectId.trim()
    const reason = exportReason.trim()
    if (!projectId) {
      message.warning('请填写目标项目 ID（导出将生成项目待审查文件变更）')
      return
    }
    if (!reason) {
      message.warning('请填写导出原因（写入操作审计）')
      return
    }
    setExporting(true)
    try {
      const result = await knowledgeApi.exportAssets(sceneId, {
        ...previewPayload, project_id: projectId,
      }, reason)
      setExportResult(result)
      setExportReason('')
      message.success(`已生成待审查文件变更：${result.path}`)
      await Promise.all([loadQuality(), loadCalls()])
    } catch (err) {
      message.error(errorMessage(err, '导出到项目失败'))
    } finally {
      setExporting(false)
    }
  }

  const evaluation = quality?.evaluation
  const evaluationAlert = useMemo(() => {
    if (!quality || !evaluation) {
      return { type: 'info' as const, title: '暂无评估数据', description: '' }
    }
    if (evaluation.status === 'empty') {
      return {
        type: 'info' as const,
        title: '所选窗口暂无调用记录',
        description: evaluation.note,
      }
    }
    if (evaluation.status === 'insufficient_data') {
      return {
        type: 'warning' as const,
        title: '样本不足，暂不输出评估结论',
        description: evaluation.reasons.map((r) => r.message).join('；') || evaluation.note,
      }
    }
    if (evaluation.status === 'healthy') {
      return {
        type: 'success' as const,
        title: '调用质量健康（真实指标均未超过配置阈值）',
        description: evaluation.note,
      }
    }
    return {
      type: 'warning' as const,
      title: '调用质量需关注（存在超过配置阈值的指标）',
      description: evaluation.reasons.map((r) => r.message).join('；'),
    }
  }, [quality, evaluation])

  const totals = quality?.totals

  const groupColumns = (key: 'name' | 'employee_id'): Array<Record<string, unknown>> => [
    {
      title: key === 'name' ? '分组' : 'Agent',
      dataIndex: key,
      render: (value: string) => value || '—',
    },
    { title: '调用', dataIndex: 'calls', width: 70 },
    { title: '成功', dataIndex: 'ok', width: 70 },
    { title: '拒绝', dataIndex: 'denied', width: 70 },
    { title: '错误', dataIndex: 'error', width: 70 },
    { title: '命中', dataIndex: 'hit_count', width: 70 },
    {
      title: '成功率',
      key: 'success',
      width: 150,
      render: (_v: unknown, row: AssetQualityGroup) => (
        <Space size={6}>
          <Progress
            percent={Math.round((row.success_rate || 0) * 100)}
            size="small"
            showInfo={false}
            className="cq-ops-quality-progress"
          />
          <span>{percentLabel(row.success_rate)}</span>
        </Space>
      ),
    },
    {
      title: '平均耗时(ms)',
      dataIndex: 'avg_duration_ms',
      width: 110,
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: 'quality',
            label: '调用质量评估',
            children: (
              <div className="cq-ops-stack">
                <div className="cq-ops-filter-bar">
                  <div className="cq-ops-filter-item">
                    <span>时间窗口</span>
                    <Select
                      value={filters.days}
                      style={{ width: 140 }}
                      options={[
                        { value: 0, label: '默认窗口' },
                        { value: 7, label: '近 7 天' },
                        { value: 14, label: '近 14 天' },
                        { value: 30, label: '近 30 天' },
                        { value: 90, label: '近 90 天' },
                      ]}
                      onChange={(value) => setFilters((prev) => ({ ...prev, days: value }))}
                    />
                  </div>
                  <div className="cq-ops-filter-item">
                    <span>Agent</span>
                    <Select
                      allowClear
                      showSearch
                      optionFilterProp="label"
                      value={filters.employee_id || undefined}
                      style={{ width: 220 }}
                      options={employeeOptions}
                      placeholder="全部 Agent"
                      onChange={(value) => setFilters((prev) => ({ ...prev, employee_id: value || '' }))}
                    />
                  </div>
                  <div className="cq-ops-filter-item">
                    <span>资产类型</span>
                    <Select
                      allowClear
                      value={filters.kind || undefined}
                      style={{ width: 150 }}
                      options={ASSET_KINDS.map((item) => ({ value: item, label: item }))}
                      placeholder="全部类型"
                      onChange={(value) => setFilters((prev) => ({ ...prev, kind: value || '' }))}
                    />
                  </div>
                  <Space wrap>
                    <Button
                      icon={<ReloadOutlined />}
                      loading={qualityLoading}
                      onClick={() => void Promise.all([loadQuality(), loadCalls()])}
                    >
                      刷新
                    </Button>
                    <Button icon={<SettingOutlined />} onClick={openEvalConfig}>评估阈值配置</Button>
                  </Space>
                </div>

                <Alert
                  type={evaluationAlert.type}
                  showIcon
                  title={evaluationAlert.title}
                  description={evaluationAlert.description || undefined}
                />

                <div className="cq-ops-stat-grid cq-ops-kpi-grid">
                  <Card><Statistic title="调用总数" value={totals?.calls ?? 0} loading={qualityLoading} /></Card>
                  <Card><Statistic title="成功率" value={totals ? Math.round(totals.success_rate * 1000) / 10 : 0} suffix="%" loading={qualityLoading} /></Card>
                  <Card><Statistic title="拒绝率" value={totals ? Math.round(totals.denial_rate * 1000) / 10 : 0} suffix="%" loading={qualityLoading} /></Card>
                  <Card><Statistic title="错误率" value={totals ? Math.round(totals.error_rate * 1000) / 10 : 0} suffix="%" loading={qualityLoading} /></Card>
                  <Card><Statistic title="平均耗时" value={totals?.avg_duration_ms ?? 0} suffix="ms" loading={qualityLoading} /></Card>
                  <Card><Statistic title="P95 耗时" value={totals?.p95_duration_ms ?? 0} suffix="ms" loading={qualityLoading} /></Card>
                  <Card><Statistic title="命中总数" value={totals?.hit_count ?? 0} loading={qualityLoading} /></Card>
                  <Card><Statistic title="拒绝次数" value={totals?.denied_count ?? 0} loading={qualityLoading} /></Card>
                </div>

                <div className="cq-ops-quality-grid">
                  <Card size="small" title="每日调用趋势（成功 / 拒绝 / 错误）">
                    <TrendChart points={quality?.trend || []} />
                    <div className="cq-ops-graph-legend">
                      <span><i className="cq-ops-graph-dot is-published" />成功</span>
                      <span><i className="cq-ops-graph-dot is-draft" />拒绝</span>
                      <span><i className="cq-ops-graph-dot is-archived" />错误</span>
                      <span className="cq-ops-muted">
                        窗口 {quality?.window?.days ?? '—'} 天 · {quality?.window?.since ? formatDateTime(quality.window.since) : '—'}
                      </span>
                    </div>
                  </Card>
                  <Card size="small" title="拒绝/错误原因分布">
                    <Table
                      rowKey="error_code"
                      size="small"
                      loading={qualityLoading}
                      pagination={false}
                      dataSource={quality?.denial_reasons || []}
                      locale={{ emptyText: <EmptyState description="所选窗口无拒绝或错误" /> }}
                      columns={[
                        { title: '错误码', dataIndex: 'error_code' },
                        { title: '次数', dataIndex: 'count', width: 80 },
                      ]}
                    />
                  </Card>
                </div>

                <Card size="small" title="按资产类型（kind）">
                  <Table
                    rowKey="name"
                    size="small"
                    loading={qualityLoading}
                    pagination={false}
                    dataSource={quality?.by_kind || []}
                    locale={{ emptyText: <EmptyState description="暂无类型分布数据" /> }}
                    columns={groupColumns('name') as never}
                  />
                </Card>

                <div className="cq-ops-quality-grid">
                  <Card size="small" title="Agent 调用排行">
                    <Table
                      rowKey="employee_id"
                      size="small"
                      loading={qualityLoading}
                      pagination={false}
                      dataSource={quality?.by_employee || []}
                      locale={{ emptyText: <EmptyState description="暂无 Agent 调用数据" /> }}
                      columns={groupColumns('employee_id') as never}
                    />
                  </Card>
                  <Card size="small" title="按工具 / 动作">
                    <Table
                      rowKey="name"
                      size="small"
                      loading={qualityLoading}
                      pagination={false}
                      dataSource={quality?.by_tool || []}
                      locale={{ emptyText: <EmptyState description="暂无工具调用数据" /> }}
                      columns={[
                        { title: '工具/动作', dataIndex: 'name' },
                        { title: '调用', dataIndex: 'calls', width: 70 },
                        { title: '成功', dataIndex: 'ok', width: 70 },
                        { title: '拒绝', dataIndex: 'denied', width: 70 },
                        { title: '平均耗时(ms)', dataIndex: 'avg_duration_ms', width: 110 },
                      ]}
                    />
                  </Card>
                </div>

                <Card
                  size="small"
                  title="最近调用明细"
                  extra={(
                    <Button size="small" icon={<ReloadOutlined />} loading={callsLoading} onClick={() => void loadCalls()}>
                      刷新
                    </Button>
                  )}
                >
                  <Table<AssetCallLog>
                    rowKey="id"
                    size="small"
                    loading={callsLoading}
                    dataSource={calls}
                    pagination={{ pageSize: 10, total: callsTotal, showSizeChanger: false }}
                    locale={{ emptyText: <EmptyState description="暂无调用记录" /> }}
                    columns={[
                      { title: '时间', dataIndex: 'created_at', width: 165, render: (value: string) => formatDateTime(value) },
                      { title: 'Agent', dataIndex: 'employee_id', width: 140 },
                      { title: '工具/动作', key: 'tool', width: 180, render: (_v, row) => `${row.tool || row.action} / ${row.action}` },
                      { title: '类型', dataIndex: 'kind', width: 110 },
                      {
                        title: '状态',
                        key: 'status',
                        width: 140,
                        render: (_v, row) => (
                          <Tag color={row.status === 'ok' ? 'green' : row.status === 'denied' ? 'orange' : 'red'}>
                            {row.status === 'ok' ? '成功' : row.status === 'denied' ? '拒绝' : '错误'}
                            {row.error_code ? ` · ${row.error_code}` : ''}
                          </Tag>
                        ),
                      },
                      { title: '命中/拒绝', key: 'counts', width: 100, render: (_v, row) => `${row.hit_count} / ${row.denied_count}` },
                      { title: '耗时(ms)', dataIndex: 'duration_ms', width: 90 },
                      { title: '查询', dataIndex: 'query', ellipsis: true },
                    ]}
                  />
                </Card>
              </div>
            ),
          },
          {
            key: 'preview',
            label: '导出预览（Word 组合）',
            children: (
              <div className="cq-ops-stack">
                <Alert
                  type="info"
                  showIcon
                  title="导出预览与组合编排"
                  description="按内容块组合教材片段、标准、试题、试卷、知识点与图片，仅允许调用绑定的执行 Agent 已授权且已发布的资产；预览不写入项目文件，图片真实内嵌并校验授权（未发布/未授权自动跳过并告警）；PDF 暂未开通。"
                />
                {!employeeOptions.length && (
                  <Alert
                    type="warning"
                    showIcon
                    title="当前场景暂无 Agent 绑定"
                    description="请先在上方「智能体关联」中绑定 Agent 并配置资产授权，才能预览/导出。"
                  />
                )}
                <Card size="small" title="文档设置">
                  <Form form={previewForm} layout="vertical" className="cq-ops-exam-form-grid">
                    <Form.Item
                      name="employee_id"
                      label="执行 Agent（按其绑定与资产授权校验）"
                      rules={[{ required: true, message: '请选择执行 Agent' }]}
                    >
                      <Select showSearch optionFilterProp="label" options={employeeOptions} placeholder="选择 Agent" />
                    </Form.Item>
                    <Form.Item
                      name="title"
                      label="文档标题"
                      rules={[{ required: true, message: '请输入文档标题' }]}
                    >
                      <Input maxLength={200} placeholder="如：浮力组合讲义" />
                    </Form.Item>
                    <Form.Item name="filename" label="项目内路径（可选，默认 交付/<标题>.docx）" style={{ gridColumn: '1 / -1' }}>
                      <Input maxLength={300} placeholder="交付/浮力组合讲义.docx" />
                    </Form.Item>
                  </Form>
                </Card>

                <Card
                  size="small"
                  title="内容块编排"
                  extra={(
                    <Space>
                      <Select
                        value={addType}
                        style={{ width: 170 }}
                        options={BLOCK_TYPES}
                        onChange={setAddType}
                      />
                      <Button icon={<PlusOutlined />} onClick={addBlock}>添加内容块</Button>
                    </Space>
                  )}
                >
                  {!blocks.length ? (
                    <EmptyState description="暂无内容块，请选择类型后点击「添加内容块」" />
                  ) : (
                    <div className="cq-ops-preview-composer">
                      {blocks.map((block, index) => (
                        <Card
                          key={block.key}
                          size="small"
                          className="cq-ops-preview-composer-item"
                          title={`#${index + 1} ${BLOCK_TYPES.find((t) => t.value === block.type)?.label || block.type}`}
                          extra={<Button danger size="small" icon={<DeleteOutlined />} onClick={() => removeBlock(block.key)}>移除</Button>}
                        >
                          {block.type === 'heading' && (
                            <Space wrap>
                              <Input
                                style={{ width: 360 }}
                                placeholder="标题文本"
                                value={block.text}
                                onChange={(e) => updateBlock(block.key, { text: e.target.value })}
                              />
                              <Select
                                value={Number(block.level || 1)}
                                style={{ width: 110 }}
                                options={[1, 2, 3].map((lvl) => ({ value: lvl, label: `${lvl} 级标题` }))}
                                onChange={(value) => updateBlock(block.key, { level: value })}
                              />
                            </Space>
                          )}
                          {block.type === 'paragraph' && (
                            <Input.TextArea
                              rows={2}
                              placeholder="段落正文"
                              value={block.text}
                              onChange={(e) => updateBlock(block.key, { text: e.target.value })}
                            />
                          )}
                          {block.type === 'image' && (
                            <div className="cq-ops-exam-form-grid">
                              <Input
                                placeholder="图片 ID（已发布且需授权）"
                                value={block.image_id}
                                onChange={(e) => updateBlock(block.key, { image_id: e.target.value })}
                              />
                              <Input
                                placeholder="图注（可选）"
                                value={block.caption}
                                onChange={(e) => updateBlock(block.key, { caption: e.target.value })}
                              />
                              <InputNumber
                                min={1}
                                max={6}
                                step={0.5}
                                style={{ width: '100%' }}
                                value={block.width_inches}
                                addonAfter="英寸宽"
                                onChange={(value) => updateBlock(block.key, { width_inches: Number(value || 4.5) })}
                              />
                            </div>
                          )}
                          {block.type === 'question' && (
                            <Space wrap>
                              <Input
                                style={{ width: 280 }}
                                placeholder="试题 ID（已发布）"
                                value={block.question_id}
                                onChange={(e) => updateBlock(block.key, { question_id: e.target.value })}
                              />
                              <Space size={4}>
                                <span className="cq-ops-muted">答案</span>
                                <Switch
                                  size="small"
                                  checked={block.include_answer !== false}
                                  onChange={(checked) => updateBlock(block.key, { include_answer: checked })}
                                />
                              </Space>
                              <Space size={4}>
                                <span className="cq-ops-muted">解析</span>
                                <Switch
                                  size="small"
                                  checked={block.include_analysis !== false}
                                  onChange={(checked) => updateBlock(block.key, { include_analysis: checked })}
                                />
                              </Space>
                              <Space size={4}>
                                <span className="cq-ops-muted">配图</span>
                                <Switch
                                  size="small"
                                  checked={block.include_images !== false}
                                  onChange={(checked) => updateBlock(block.key, { include_images: checked })}
                                />
                              </Space>
                            </Space>
                          )}
                          {block.type === 'exam_paper' && (
                            <Space wrap>
                              <Input
                                style={{ width: 280 }}
                                placeholder="试卷 ID（已发布）"
                                value={block.paper_id}
                                onChange={(e) => updateBlock(block.key, { paper_id: e.target.value })}
                              />
                              <Space size={4}>
                                <span className="cq-ops-muted">答案</span>
                                <Switch
                                  size="small"
                                  checked={block.include_answer !== false}
                                  onChange={(checked) => updateBlock(block.key, { include_answer: checked })}
                                />
                              </Space>
                              <Space size={4}>
                                <span className="cq-ops-muted">解析</span>
                                <Switch
                                  size="small"
                                  checked={block.include_analysis === true}
                                  onChange={(checked) => updateBlock(block.key, { include_analysis: checked })}
                                />
                              </Space>
                              <Space size={4}>
                                <span className="cq-ops-muted">配图</span>
                                <Switch
                                  size="small"
                                  checked={block.include_images !== false}
                                  onChange={(checked) => updateBlock(block.key, { include_images: checked })}
                                />
                              </Space>
                            </Space>
                          )}
                          {block.type === 'standard' && (
                            <Input
                              placeholder="标准知识 ID（已发布且生效）"
                              value={block.standard_id}
                              onChange={(e) => updateBlock(block.key, { standard_id: e.target.value })}
                            />
                          )}
                          {block.type === 'knowledge_point' && (
                            <Input
                              placeholder="知识点/图谱实体 ID（已发布）"
                              value={block.entity_id}
                              onChange={(e) => updateBlock(block.key, { entity_id: e.target.value })}
                            />
                          )}
                          {block.type === 'document_excerpt' && (
                            <div className="cq-ops-exam-form-grid">
                              <Input
                                placeholder="教材检索关键词"
                                value={block.query}
                                onChange={(e) => updateBlock(block.key, { query: e.target.value })}
                              />
                              <Input
                                placeholder="限定文档 ID（可选）"
                                value={block.document_id}
                                onChange={(e) => updateBlock(block.key, { document_id: e.target.value })}
                              />
                              <InputNumber
                                min={1}
                                max={3}
                                style={{ width: '100%' }}
                                value={block.top_k}
                                addonAfter="条"
                                onChange={(value) => updateBlock(block.key, { top_k: Number(value || 1) })}
                              />
                            </div>
                          )}
                        </Card>
                      ))}
                    </div>
                  )}
                </Card>
                <Space>
                  <Button
                    type="primary"
                    icon={<EyeOutlined />}
                    loading={previewLoading}
                    disabled={!employeeOptions.length}
                    onClick={() => void submitPreview()}
                  >
                    生成 Word 预览
                  </Button>
                </Space>
              </div>
            ),
          },
        ]}
      />

      {/* ------------------------------------------------------ 评估阈值配置 */}
      <Modal
        open={evalModalOpen}
        title="调用质量评估阈值配置"
        width={620}
        confirmLoading={evalSaving}
        okText="保存配置"
        onCancel={() => setEvalModalOpen(false)}
        onOk={() => void submitEvalConfig()}
      >
        <Alert
          className="cq-ops-mb-3"
          type="info"
          showIcon
          title="阈值仅用于基于真实调用日志的评估状态判断；样本不足不输出结论。"
        />
        <Form form={evalForm} layout="vertical">
          <div className="cq-ops-exam-form-grid">
            <Form.Item name="window_days" label="默认时间窗口（天，1-90）" rules={[{ required: true, message: '必填' }]}>
              <InputNumber min={1} max={90} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="min_calls_for_eval" label="最少样本数" rules={[{ required: true, message: '必填' }]}>
              <InputNumber min={1} max={100000} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="denial_rate_warning" label="拒绝率预警阈值（0-1）" rules={[{ required: true, message: '必填' }]}>
              <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="error_rate_warning" label="错误率预警阈值（0-1）" rules={[{ required: true, message: '必填' }]}>
              <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="avg_duration_warning_ms" label="平均耗时预警（ms）" rules={[{ required: true, message: '必填' }]}>
              <InputNumber min={1} max={600000} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="p95_duration_warning_ms" label="P95 耗时预警（ms）" rules={[{ required: true, message: '必填' }]}>
              <InputNumber min={1} max={600000} style={{ width: '100%' }} />
            </Form.Item>
          </div>
          <Form.Item name="note" label="评估说明文案">
            <Input.TextArea rows={2} maxLength={500} />
          </Form.Item>
          <Form.Item
            name="reason"
            label="变更原因"
            rules={[{ required: true, message: '请填写配置变更原因' }]}
          >
            <Input maxLength={500} placeholder="写入操作审计与 X-Ops-Reason" />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 预览结果 */}
      <Modal
        open={previewOpen}
        title={preview ? `导出预览 · ${preview.title}` : '导出预览'}
        width={920}
        footer={null}
        onCancel={() => setPreviewOpen(false)}
      >
        {preview && (
          <div className="cq-ops-stack">
            <Alert
              type="info"
              showIcon
              title={`${preview.title} · ${preview.filename}`}
              description={`约 ${preview.size} 字节 · 内容块 ${preview.blocks_count} · 内嵌图片 ${preview.embedded_images.length} · ${preview.pdf_note}`}
            />
            {preview.warnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                title="部分图片未嵌入（已校验授权与发布状态，不伪造内容）"
                description={preview.warnings.join('；')}
              />
            )}
            {preview.skipped_images.length > 0 && (
              <Space wrap>
                <span className="cq-ops-muted">跳过图片：</span>
                {preview.skipped_images.map((item) => (
                  <Tag key={`${item.image_id}-${item.reason}`} color="orange">
                    {item.image_id}（{item.reason}）
                  </Tag>
                ))}
              </Space>
            )}
            <Card size="small" title="文档内容预览（按实际 Word 生成结果渲染）">
              <div className="cq-ops-preview-doc">
                <div className="cq-ops-preview-doc-title">{preview.title}</div>
                {preview.preview_blocks.map((block, idx) => (
                  <PreviewBlockView key={`${str(block.type)}-${idx}`} block={block} sceneId={sceneId} />
                ))}
              </div>
            </Card>
            <Card size="small" title={`来源清单（${preview.sources.length}）`}>
              <Table
                rowKey={(_, idx) => String(idx)}
                size="small"
                pagination={false}
                dataSource={preview.sources}
                locale={{ emptyText: <EmptyState description="无来源记录" /> }}
                columns={[
                  { title: '资产类型', dataIndex: 'asset_type', width: 130 },
                  { title: '资产 ID', dataIndex: 'asset_id', width: 200, ellipsis: true },
                  { title: '场景', dataIndex: 'scene_id', width: 160, ellipsis: true },
                  {
                    title: '定位/附加',
                    key: 'extra',
                    render: (_v, row) => {
                      const extras = Object.entries(row as Record<string, unknown>).filter(
                        ([key, value]) => !['asset_type', 'asset_id', 'scene_id'].includes(key) && value !== '' && value !== null && value !== undefined,
                      )
                      return extras.map(([key, value]) => `${key}: ${String(value)}`).join(' · ') || '—'
                    },
                  },
                ]}
              />
            </Card>
            <Card size="small" title="导出到项目（可选，生成待审查文件变更）">
              {!canManage && (
                <Alert type="warning" showIcon title="当前账号无 ops.knowledge.manage 权限，不能导出到项目" />
              )}
              <div className="cq-ops-exam-form-grid">
                <Input
                  placeholder="目标项目 ID（必填）"
                  value={exportProjectId}
                  onChange={(event) => setExportProjectId(event.target.value)}
                />
                <Input
                  placeholder="导出原因（必填，写入操作审计）"
                  value={exportReason}
                  onChange={(event) => setExportReason(event.target.value)}
                />
              </div>
              <Space style={{ marginTop: 12 }}>
                <Button
                  type="primary"
                  loading={exporting}
                  disabled={!canManage}
                  onClick={() => void submitDirectExport()}
                >
                  按此内容导出到项目
                </Button>
                <Button onClick={() => setPreviewOpen(false)}>关闭</Button>
              </Space>
              {exportResult && (
                <Alert
                  style={{ marginTop: 12 }}
                  type="success"
                  showIcon
                  title={`已生成待审查变更：${exportResult.path}`}
                  description={`变更集 ${exportResult.change_set_id} · 项目 ${exportResult.project_id} · 内嵌图片 ${exportResult.embedded_images.length} · 大小 ${exportResult.size} 字节（接受后成为正式文件，可版本回退/回收站）`}
                />
              )}
            </Card>
          </div>
        )}
      </Modal>
    </div>
  )
}
