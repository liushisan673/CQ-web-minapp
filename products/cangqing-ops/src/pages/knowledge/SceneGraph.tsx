import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  ApartmentOutlined,
  EditOutlined,
  FileTextOutlined,
  PlusOutlined,
  ReloadOutlined,
  SettingOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type GraphConfig,
  type GraphEntity,
  type GraphEntityDetail,
  type GraphEntitySummary,
  type GraphEnumOption,
  type GraphEvidence,
  type GraphExtractJob,
  type GraphNeighborhood,
  type GraphRelation,
  type GraphRelationDetail,
  type GraphReview,
  type KnowledgeBase,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

const ENTITY_STATUS_LABEL: Record<string, string> = {
  draft: '草稿', pending_review: '待审核', ready: '可用', published: '已发布',
  archived: '已归档', merged: '已合并',
}
const RELATION_STATUS_LABEL: Record<string, string> = {
  draft: '草稿', pending_review: '待审核', ready: '可用', published: '已发布', archived: '已归档',
}
const REVIEW_STATUS_LABEL: Record<string, string> = {
  none: '未审核', pending: '待审核', approved: '已通过', rejected: '已驳回',
}
const SOURCE_KIND_LABEL: Record<string, string> = {
  manual: '人工', ai_extracted: 'Agent 抽取', import: '导入',
}
const JOB_STATUS_LABEL: Record<string, string> = {
  pending: '待执行/重试中', running: '执行中', succeeded: '已完成',
  failed: '失败', dead_letter: '死信',
}

type GraphView = { nodes: GraphEntitySummary[]; edges: GraphRelation[] }

function statusTag(status: string) {
  const color = status === 'published' ? 'green' : status === 'ready' ? 'cyan'
    : status === 'pending_review' ? 'orange' : status === 'merged' ? 'purple'
      : status === 'archived' ? 'default' : 'blue'
  return <Tag color={color}>{ENTITY_STATUS_LABEL[status] ?? RELATION_STATUS_LABEL[status] ?? status}</Tag>
}

function reviewTag(status: string) {
  const color = status === 'approved' ? 'green' : status === 'rejected' ? 'red'
    : status === 'pending' ? 'orange' : 'default'
  return <Tag color={color}>{REVIEW_STATUS_LABEL[status] ?? status}</Tag>
}

function enumLabel(options: GraphEnumOption[] | undefined, value: string): string {
  if (!value) return '—'
  const found = (options || []).find((item) => item.value === value)
  return found ? found.label : value
}

function parseJsonObject(text: string, label: string): Record<string, unknown> {
  const raw = String(text || '').trim()
  if (!raw) return {}
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    throw new Error(`${label} 不是合法 JSON`)
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`${label} 必须为 JSON 对象`)
  }
  return parsed as Record<string, unknown>
}

function splitList(text: string): string[] {
  return String(text || '')
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function EnumListEditor({ name }: { name: string }) {
  return (
    <Form.List name={name}>
      {(fields, { add, remove }) => (
        <div className="cq-ops-stack-tight">
          {fields.map((field) => (
            <div className="cq-ops-exam-enum-row" key={field.key}>
              <Form.Item
                name={[field.name, 'value']}
                rules={[{ required: true, message: 'value 必填' }]}
                style={{ marginBottom: 0, width: 200 }}
              >
                <Input placeholder="value（小写标识）" />
              </Form.Item>
              <Form.Item
                name={[field.name, 'label']}
                rules={[{ required: true, message: 'label 必填' }]}
                style={{ marginBottom: 0, flex: 1 }}
              >
                <Input placeholder="中文名称" />
              </Form.Item>
              <Button danger onClick={() => remove(field.name)}>删除</Button>
            </div>
          ))}
          <Button icon={<PlusOutlined />} onClick={() => add({ value: '', label: '' })}>
            添加一项
          </Button>
        </div>
      )}
    </Form.List>
  )
}

function computeNodePositions(nodes: GraphEntitySummary[], edges: GraphRelation[]) {
  const width = 560
  const height = 380
  const cx = width / 2
  const cy = height / 2
  const positions = new Map<string, { x: number; y: number }>()
  if (nodes.length === 1) {
    positions.set(nodes[0].id, { x: cx, y: cy })
    return positions
  }
  const nodeIds = new Set(nodes.map((node) => node.id))
  const links = edges.filter((edge) => nodeIds.has(edge.source_entity_id) && nodeIds.has(edge.target_entity_id))
  const state = nodes.map((node, index) => {
    const angle = (2 * Math.PI * index) / Math.max(nodes.length, 2) - Math.PI / 2
    return {
      id: node.id,
      x: cx + 125 * Math.cos(angle),
      y: cy + 105 * Math.sin(angle),
      vx: 0,
      vy: 0,
    }
  })
  const indexById = new Map<string, number>(state.map((item, index) => [item.id, index] as const))
  const area = width * height
  const repulsion = Math.sqrt(area / Math.max(state.length, 1)) * 1.35
  const idealLength = Math.max(54, Math.min(112, 520 / Math.sqrt(Math.max(state.length, 1))))
  // Deterministic Fruchterman-Reingold style layout: connected entities attract,
  // unrelated entities repel, and the viewport boundary keeps the graph readable.
  for (let iteration = 0; iteration < 90; iteration += 1) {
    const temperature = 12 * (1 - iteration / 90) + 0.35
    const forces = state.map(() => ({ x: 0, y: 0 }))
    for (let i = 0; i < state.length; i += 1) {
      for (let j = i + 1; j < state.length; j += 1) {
        const dx = state[i].x - state[j].x
        const dy = state[i].y - state[j].y
        const distance = Math.max(1, Math.hypot(dx, dy))
        const force = (repulsion * repulsion) / distance
        const fx = (dx / distance) * force
        const fy = (dy / distance) * force
        forces[i].x += fx
        forces[i].y += fy
        forces[j].x -= fx
        forces[j].y -= fy
      }
    }
    for (const edge of links) {
      const sourceIndex = indexById.get(edge.source_entity_id)
      const targetIndex = indexById.get(edge.target_entity_id)
      if (sourceIndex === undefined || targetIndex === undefined) continue
      const source = state[sourceIndex]
      const target = state[targetIndex]
      const dx = target.x - source.x
      const dy = target.y - source.y
      const distance = Math.max(1, Math.hypot(dx, dy))
      const force = (distance * distance) / idealLength
      const fx = (dx / distance) * force
      const fy = (dy / distance) * force
      forces[sourceIndex].x += fx
      forces[sourceIndex].y += fy
      forces[targetIndex].x -= fx
      forces[targetIndex].y -= fy
    }
    state.forEach((item, index) => {
      const dx = cx - item.x
      const dy = cy - item.y
      forces[index].x += dx * 0.018
      forces[index].y += dy * 0.018
      const magnitude = Math.max(1, Math.hypot(forces[index].x, forces[index].y))
      item.x += (forces[index].x / magnitude) * Math.min(magnitude, temperature)
      item.y += (forces[index].y / magnitude) * Math.min(magnitude, temperature)
      item.x = Math.max(34, Math.min(width - 34, item.x))
      item.y = Math.max(34, Math.min(height - 34, item.y))
    })
  }
  state.forEach((item) => positions.set(item.id, { x: item.x, y: item.y }))
  return positions
}

function GraphCanvas({
  view, selectedId, onSelect,
}: {
  view: GraphView
  selectedId: string
  onSelect: (entityId: string) => void
}) {
  const [zoom, setZoom] = useState(1)
  const positions = useMemo(() => computeNodePositions(view.nodes, view.edges), [view.nodes, view.edges])
  if (!view.nodes.length) {
    return <EmptyState description="暂无可展示的关系网络。可先搜索实体，或从实体列表选择一个节点展开关联知识。" />
  }
  const edges = view.edges.filter(
    (edge) => positions.has(edge.source_entity_id) && positions.has(edge.target_entity_id),
  )
  const width = 560 / zoom
  const height = 380 / zoom
  const palette = ['#2563eb', '#0891b2', '#7c3aed', '#059669', '#d97706', '#db2777']
  const typeColor = (type: string) => {
    let hash = 0
    for (let i = 0; i < type.length; i += 1) hash = (hash * 31 + type.charCodeAt(i)) >>> 0
    return palette[hash % palette.length]
  }
  return (
    <div className="cq-ops-graph-visual">
      <div className="cq-ops-graph-toolbar">
        <span className="cq-ops-form-hint">
          当前子图 {view.nodes.length} 个实体 · {edges.length} 条关系
        </span>
        <Space size={4}>
          <Button size="small" onClick={() => setZoom((value) => Math.max(0.55, Number((value - 0.15).toFixed(2))))}>−</Button>
          <Tag>{Math.round(zoom * 100)}%</Tag>
          <Button size="small" onClick={() => setZoom((value) => Math.min(2.2, Number((value + 0.15).toFixed(2))))}>+</Button>
          <Button size="small" onClick={() => setZoom(1)}>重置视图</Button>
        </Space>
      </div>
      <svg
        className="cq-ops-graph-canvas"
        viewBox={`${(560 - width) / 2} ${(380 - height) / 2} ${width} ${height}`}
        role="img"
        aria-label="知识实体与关系网络"
        style={{ width: '100%', height: 460, display: 'block', background: 'var(--cq-color-bg-container, #fff)', borderRadius: 12 }}
      >
        <defs>
          <marker id="cq-graph-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
            <path d="M0,0 L8,4 L0,8 z" fill="#94a3b8" />
          </marker>
        </defs>
        {edges.map((edge) => {
          const source = positions.get(edge.source_entity_id)
          const target = positions.get(edge.target_entity_id)
          if (!source || !target) return null
          const midX = (source.x + target.x) / 2
          const midY = (source.y + target.y) / 2
          return (
            <g key={edge.id} className="cq-ops-graph-edge-group">
              <line
                className="cq-ops-graph-edge"
                x1={source.x}
                y1={source.y}
                x2={target.x}
                y2={target.y}
                markerEnd="url(#cq-graph-arrow)"
              />
              <text x={midX} y={midY - 5} textAnchor="middle" className="cq-ops-graph-edge-label">
                {edge.relation_type.length > 10 ? `${edge.relation_type.slice(0, 10)}…` : edge.relation_type}
              </text>
            </g>
          )
        })}
        {view.nodes.map((node) => {
          const pos = positions.get(node.id)
          if (!pos) return null
          const color = typeColor(node.entity_type || 'concept')
          const isSelected = selectedId === node.id
          return (
            <g
              key={node.id}
              className={`cq-ops-graph-node-group ${isSelected ? 'is-selected' : ''}`}
              transform={`translate(${pos.x}, ${pos.y})`}
              onClick={() => onSelect(node.id)}
              role="button"
              tabIndex={0}
              aria-label={`${node.name}，${node.entity_type}，${node.status}`}
              onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault()
                  onSelect(node.id)
                }
              }}
              style={{ cursor: 'pointer' }}
            >
              <title>{`${node.name} · ${node.entity_type} · ${node.status}`}</title>
              <circle
                r={isSelected ? 22 : 18}
                fill={color}
                fillOpacity={node.status === 'published' ? 0.96 : 0.68}
                stroke={isSelected ? '#0f172a' : '#ffffff'}
                strokeWidth={isSelected ? 3 : 2}
              />
              <text y={34} textAnchor="middle" className="cq-ops-graph-node-label">
                {node.name.length > 9 ? `${node.name.slice(0, 9)}…` : node.name}
              </text>
            </g>
          )
        })}
      </svg>
      <div className="cq-ops-graph-legend">
        <span><i className="cq-ops-graph-legend-dot is-published" /> 已发布节点</span>
        <span><i className="cq-ops-graph-legend-dot is-draft" /> 草稿/待审核节点</span>
        <span><i className="cq-ops-graph-legend-line" /> 有向关系</span>
      </div>
    </div>
  )
}

export default function SceneGraph({
  sceneId, bases = [],
}: { sceneId: string; bases?: KnowledgeBase[] }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')
  const [selectedBaseId, setSelectedBaseId] = useState<string | null>(null)
  const activeBaseId = selectedBaseId === '__all__' ? '' : selectedBaseId || bases[0]?.id || ''
  const activeBase = bases.find((base) => base.id === activeBaseId)
  const canManageBase = canManage && Boolean(activeBaseId) && activeBase?.status === 'active'

  const [config, setConfig] = useState<GraphConfig | null>(null)
  const [counts, setCounts] = useState({
    entities: 0, publishedEntities: 0, relations: 0, publishedRelations: 0,
  })
  const [entityOptions, setEntityOptions] = useState<GraphEntity[]>([])
  const [activeTab, setActiveTab] = useState('entities')

  const [filters, setFilters] = useState({
    q: '', entity_type: '', status: '', source_kind: '', manual_locked: '',
  })
  const [qInput, setQInput] = useState('')
  const [entityItems, setEntityItems] = useState<GraphEntity[]>([])
  const [entityTotal, setEntityTotal] = useState(0)
  const [entityPage, setEntityPage] = useState(1)
  const [entityLoading, setEntityLoading] = useState(false)
  const pageSize = 20

  const [relationFilters, setRelationFilters] = useState({
    relation_type: '', status: '', entity_id: '',
  })
  const [relationItems, setRelationItems] = useState<GraphRelation[]>([])
  const [relationTotal, setRelationTotal] = useState(0)
  const [relationPage, setRelationPage] = useState(1)
  const [relationLoading, setRelationLoading] = useState(false)

  const [extractJobs, setExtractJobs] = useState<GraphExtractJob[]>([])
  const [extractLoading, setExtractLoading] = useState(false)
  const [buildingStructure, setBuildingStructure] = useState(false)

  const [graphView, setGraphView] = useState<GraphView>({ nodes: [], edges: [] })
  const [graphDepth, setGraphDepth] = useState(1)
  const [graphOnlyPublished, setGraphOnlyPublished] = useState(false)
  const [graphLoading, setGraphLoading] = useState(false)
  const graphRequestId = useRef(0)
  const entityDetailRequestId = useRef(0)
  const relationDetailRequestId = useRef(0)
  const entityListRequestId = useRef(0)
  const relationListRequestId = useRef(0)
  const extractListRequestId = useRef(0)
  const [selectedEntityId, setSelectedEntityId] = useState('')

  const [entityModalOpen, setEntityModalOpen] = useState(false)
  const [entityEditing, setEntityEditing] = useState<GraphEntityDetail | null>(null)
  const [entityForm] = Form.useForm()
  const [entitySaving, setEntitySaving] = useState(false)

  const [entityDetailOpen, setEntityDetailOpen] = useState(false)
  const [entityDetail, setEntityDetail] = useState<GraphEntityDetail | null>(null)
  const [entityDetailLoading, setEntityDetailLoading] = useState(false)

  const [relationModalOpen, setRelationModalOpen] = useState(false)
  const [relationEditing, setRelationEditing] = useState<GraphRelationDetail | null>(null)
  const [relationForm] = Form.useForm()
  const [relationSaving, setRelationSaving] = useState(false)

  const [relationDetailOpen, setRelationDetailOpen] = useState(false)
  const [relationDetail, setRelationDetail] = useState<GraphRelationDetail | null>(null)
  const [relationDetailLoading, setRelationDetailLoading] = useState(false)

  const [mergeOpen, setMergeOpen] = useState(false)
  const [mergeForm] = Form.useForm()
  const [merging, setMerging] = useState(false)
  const [splitOpen, setSplitOpen] = useState(false)
  const [splitForm] = Form.useForm()
  const [splitting, setSplitting] = useState(false)

  const [evidenceOpen, setEvidenceOpen] = useState(false)
  const [evidenceForm] = Form.useForm()
  const [evidenceSaving, setEvidenceSaving] = useState(false)

  const [configOpen, setConfigOpen] = useState(false)
  const [configForm] = Form.useForm()
  const [configSaving, setConfigSaving] = useState(false)

  const [extractOpen, setExtractOpen] = useState(false)
  const [extractForm] = Form.useForm()
  const [extracting, setExtracting] = useState(false)

  const loadMeta = useCallback(async () => {
    try {
      const [cfg, allEntities, totalEntities, pubEntities, totalRels, pubRels] = await Promise.all([
        knowledgeApi.getGraphConfig(),
        knowledgeApi.listGraphEntities(sceneId, { limit: 200, knowledge_base_id: activeBaseId || undefined }),
        knowledgeApi.listGraphEntities(sceneId, { limit: 1, knowledge_base_id: activeBaseId || undefined }),
        knowledgeApi.listGraphEntities(sceneId, { status: 'published', limit: 1, knowledge_base_id: activeBaseId || undefined }),
        knowledgeApi.listGraphRelations(sceneId, { limit: 1, knowledge_base_id: activeBaseId || undefined }),
        knowledgeApi.listGraphRelations(sceneId, { status: 'published', limit: 1, knowledge_base_id: activeBaseId || undefined }),
      ])
      setConfig(cfg)
      setEntityOptions(allEntities.items ?? [])
      setCounts({
        entities: totalEntities.page?.total ?? 0,
        publishedEntities: pubEntities.page?.total ?? 0,
        relations: totalRels.page?.total ?? 0,
        publishedRelations: pubRels.page?.total ?? 0,
      })
    } catch (err) {
      message.error(errorMessage(err, '加载知识图谱配置与统计失败'))
    }
  }, [sceneId, activeBaseId, message])

  const loadEntities = useCallback(async () => {
    const requestId = ++entityListRequestId.current
    setEntityLoading(true)
    try {
      const data = await knowledgeApi.listGraphEntities(sceneId, {
        q: filters.q || undefined,
        entity_type: filters.entity_type || undefined,
        status: filters.status || undefined,
        source_kind: filters.source_kind || undefined,
        manual_locked: filters.manual_locked || undefined,
        knowledge_base_id: activeBaseId || undefined,
        limit: pageSize,
        offset: Math.max(0, (entityPage - 1) * pageSize),
      })
      if (requestId !== entityListRequestId.current) return
      setEntityItems(data.items ?? [])
      setEntityTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      if (requestId === entityListRequestId.current) message.error(errorMessage(err, '加载图谱实体失败'))
    } finally {
      if (requestId === entityListRequestId.current) setEntityLoading(false)
    }
  }, [sceneId, activeBaseId, filters, entityPage, message])

  const loadRelations = useCallback(async () => {
    const requestId = ++relationListRequestId.current
    setRelationLoading(true)
    try {
      const data = await knowledgeApi.listGraphRelations(sceneId, {
        relation_type: relationFilters.relation_type || undefined,
        status: relationFilters.status || undefined,
        entity_id: relationFilters.entity_id || undefined,
        knowledge_base_id: activeBaseId || undefined,
        limit: pageSize,
        offset: Math.max(0, (relationPage - 1) * pageSize),
      })
      if (requestId !== relationListRequestId.current) return
      setRelationItems(data.items ?? [])
      setRelationTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      if (requestId === relationListRequestId.current) message.error(errorMessage(err, '加载图谱关系失败'))
    } finally {
      if (requestId === relationListRequestId.current) setRelationLoading(false)
    }
  }, [sceneId, activeBaseId, relationFilters, relationPage, message])

  const loadExtractJobs = useCallback(async () => {
    const requestId = ++extractListRequestId.current
    setExtractLoading(true)
    try {
      const data = await knowledgeApi.listGraphExtracts(sceneId, 20, activeBaseId)
      if (requestId !== extractListRequestId.current) return
      setExtractJobs(data)
    } catch (err) {
      if (requestId === extractListRequestId.current) message.error(errorMessage(err, '加载图谱抽取任务失败'))
    } finally {
      if (requestId === extractListRequestId.current) setExtractLoading(false)
    }
  }, [sceneId, activeBaseId, message])

  useEffect(() => {
    if (selectedBaseId === null && bases.length) setSelectedBaseId(bases[0].id)
    else if (selectedBaseId && selectedBaseId !== '__all__' && !bases.some((base) => base.id === selectedBaseId)) {
      setSelectedBaseId(bases[0]?.id ?? '__all__')
    }
  }, [bases, selectedBaseId])

  useEffect(() => {
    // 切换知识库时清空上一库的图谱与详情，并使旧请求失效。
    graphRequestId.current += 1
    entityDetailRequestId.current += 1
    relationDetailRequestId.current += 1
    entityListRequestId.current += 1
    relationListRequestId.current += 1
    extractListRequestId.current += 1
    setGraphView({ nodes: [], edges: [] })
    setEntityItems([])
    setEntityTotal(0)
    setEntityLoading(false)
    setRelationItems([])
    setRelationTotal(0)
    setRelationLoading(false)
    setExtractLoading(false)
    setEntityOptions([])
    setExtractJobs([])
    setSelectedEntityId('')
    setEntityDetail(null)
    setEntityDetailOpen(false)
    setEntityDetailLoading(false)
    setRelationDetail(null)
    setRelationDetailOpen(false)
    setRelationDetailLoading(false)
    setEntityModalOpen(false)
    setEntityEditing(null)
    entityForm.resetFields()
    setRelationModalOpen(false)
    setRelationEditing(null)
    relationForm.resetFields()
    setMergeOpen(false)
    mergeForm.resetFields()
    setSplitOpen(false)
    splitForm.resetFields()
    setEvidenceOpen(false)
    evidenceForm.resetFields()
    setExtractOpen(false)
    extractForm.resetFields()
    setEntityPage(1)
    setRelationPage(1)
  }, [activeBaseId, entityForm, relationForm, mergeForm, splitForm, evidenceForm, extractForm])

  useEffect(() => { void loadMeta() }, [loadMeta])
  useEffect(() => { void loadEntities() }, [loadEntities])
  useEffect(() => { void loadRelations() }, [loadRelations])
  useEffect(() => { void loadExtractJobs() }, [loadExtractJobs])

  const entitySelectOptions = useMemo(
    () => entityOptions.map((item) => ({
      value: item.id,
      label: `${item.name}（${enumLabel(config?.entity_types, item.entity_type)} · ${ENTITY_STATUS_LABEL[item.status] ?? item.status}）`,
    })),
    [entityOptions, config],
  )

  const loadSubgraphFromQuery = useCallback(async () => {
    const requestId = ++graphRequestId.current
    setGraphLoading(true)
    try {
      const data = await knowledgeApi.queryGraph(sceneId, {
        q: filters.q || undefined,
        entity_type: filters.entity_type || undefined,
        only_published: graphOnlyPublished,
        knowledge_base_id: activeBaseId || undefined,
        limit: 100,
      })
      if (requestId !== graphRequestId.current) return
      setGraphView({ nodes: data.entities as GraphEntitySummary[], edges: data.relations })
    } catch (err) {
      if (requestId === graphRequestId.current) message.error(errorMessage(err, '加载图谱子图失败'))
    } finally {
      if (requestId === graphRequestId.current) setGraphLoading(false)
    }
  }, [sceneId, activeBaseId, filters, graphOnlyPublished, message])

  const loadNeighborhood = useCallback(async (entityId: string) => {
    if (!entityId) return
    const requestId = ++graphRequestId.current
    setGraphLoading(true)
    try {
      const data: GraphNeighborhood = await knowledgeApi.getGraphNeighborhood(sceneId, entityId, {
        depth: graphDepth, only_published: graphOnlyPublished, limit: 200, knowledge_base_id: activeBaseId || undefined,
      })
      if (requestId !== graphRequestId.current) return
      setGraphView({ nodes: data.nodes ?? [], edges: data.edges ?? [] })
    } catch (err) {
      if (requestId === graphRequestId.current) message.error(errorMessage(err, '加载实体邻域失败'))
    } finally {
      if (requestId === graphRequestId.current) setGraphLoading(false)
    }
  }, [sceneId, activeBaseId, graphDepth, graphOnlyPublished, message])

  // 场景筛选、知识库切换或发布状态变化时，图谱画布必须同步刷新，不能残留上一个知识库的节点。
  useEffect(() => { void loadSubgraphFromQuery() }, [loadSubgraphFromQuery])

  const loadEntityDetail = useCallback(async (entityId: string, open = true) => {
    const requestId = ++entityDetailRequestId.current
    if (open) setEntityDetailOpen(true)
    setEntityDetailLoading(true)
    try {
      const listed = entityItems.find((item) => item.id === entityId)
      const knowledgeBaseId = listed?.knowledge_base_id ?? entityDetail?.knowledge_base_id ?? activeBaseId
      const detail = await knowledgeApi.getGraphEntity(sceneId, entityId, knowledgeBaseId)
      if (requestId !== entityDetailRequestId.current) return
      setEntityDetail(detail)
    } catch (err) {
      if (requestId === entityDetailRequestId.current) message.error(errorMessage(err, '加载实体详情失败'))
    } finally {
      if (requestId === entityDetailRequestId.current) setEntityDetailLoading(false)
    }
  }, [sceneId, activeBaseId, entityItems, entityDetail?.knowledge_base_id, message])

  const loadRelationDetail = useCallback(async (relationId: string, open = true) => {
    const requestId = ++relationDetailRequestId.current
    if (open) setRelationDetailOpen(true)
    setRelationDetailLoading(true)
    try {
      const listed = relationItems.find((item) => item.id === relationId)
      const knowledgeBaseId = listed?.knowledge_base_id ?? relationDetail?.knowledge_base_id ?? activeBaseId
      const detail = await knowledgeApi.getGraphRelation(sceneId, relationId, knowledgeBaseId)
      if (requestId !== relationDetailRequestId.current) return
      setRelationDetail(detail)
    } catch (err) {
      if (requestId === relationDetailRequestId.current) message.error(errorMessage(err, '加载关系详情失败'))
    } finally {
      if (requestId === relationDetailRequestId.current) setRelationDetailLoading(false)
    }
  }, [sceneId, activeBaseId, relationItems, relationDetail?.knowledge_base_id, message])

  async function selectEntity(entityId: string, openDetail = false) {
    setSelectedEntityId(entityId)
    await loadNeighborhood(entityId)
    if (openDetail) await loadEntityDetail(entityId)
  }

  function updateFilter(patch: Record<string, string>) {
    setFilters((prev) => ({ ...prev, ...patch }))
    setEntityPage(1)
  }

  function updateRelationFilter(patch: Record<string, string>) {
    setRelationFilters((prev) => ({ ...prev, ...patch }))
    setRelationPage(1)
  }

  // ------------------------------------------------------------ 实体创建/编辑
  function openCreateEntity() {
    setEntityEditing(null)
    entityForm.resetFields()
    entityForm.setFieldsValue({
      name: '',
      entity_type: config?.entity_types?.[0]?.value || 'concept',
      canonical_key: '',
      aliases: '',
      properties: '{}',
      confidence: 1,
      manual_locked: false,
    })
    setEntityModalOpen(true)
  }

  function openEditEntity(target: GraphEntity | GraphEntityDetail) {
    setEntityEditing(target as GraphEntityDetail)
    entityForm.setFieldsValue({
      name: target.name,
      entity_type: target.entity_type,
      canonical_key: target.canonical_key,
      aliases: (target.aliases || []).join('，'),
      properties: JSON.stringify(target.properties ?? {}, null, 2),
      confidence: target.confidence,
      manual_locked: target.manual_locked,
    })
    setEntityModalOpen(true)
  }

  async function submitEntity() {
    let values
    try { values = await entityForm.validateFields() } catch { return }
    let properties: Record<string, unknown>
    try {
      properties = parseJsonObject(values.properties || '', 'properties')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'properties 格式错误')
      return
    }
    const payload = {
      name: values.name,
      entity_type: values.entity_type,
      canonical_key: values.canonical_key || '',
      aliases: splitList(values.aliases || ''),
      properties,
      confidence: values.confidence === undefined || values.confidence === null
        ? 1 : Number(values.confidence),
      manual_locked: Boolean(values.manual_locked),
      knowledge_base_id: activeBaseId,
      reason: entityEditing ? '人工编辑图谱实体' : undefined,
    }
    setEntitySaving(true)
    try {
      let saved: GraphEntityDetail
      if (entityEditing) {
        saved = await knowledgeApi.updateGraphEntity(sceneId, entityEditing.id, payload, activeBaseId)
        message.success('实体已更新（已人工锁定，防止自动抽取覆盖）')
      } else {
        saved = await knowledgeApi.createGraphEntity(sceneId, payload)
        message.success('实体已创建（草稿）')
      }
      setEntityModalOpen(false)
      await Promise.all([loadEntities(), loadMeta()])
      if (entityDetailOpen && entityDetail?.id === saved.id) setEntityDetail(saved)
      if (selectedEntityId === saved.id) await loadNeighborhood(saved.id)
    } catch (err) {
      message.error(errorMessage(err, entityEditing ? '更新实体失败' : '创建实体失败'))
    } finally {
      setEntitySaving(false)
    }
  }

  async function runEntityAction(entityId: string, action: string, okText: string, reason: string) {
    try {
      const updated = await knowledgeApi.graphEntityAction(sceneId, entityId, { action }, reason || okText, activeBaseId)
      message.success(okText)
      await Promise.all([loadEntities(), loadMeta()])
      if (entityDetailOpen && entityDetail?.id === entityId) setEntityDetail(updated)
      if (selectedEntityId === entityId) await loadNeighborhood(entityId)
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  // ------------------------------------------------------------ 关系创建/编辑
  function openCreateRelation(prefill?: { source?: string; target?: string }) {
    setRelationEditing(null)
    relationForm.resetFields()
    relationForm.setFieldsValue({
      source_entity_id: prefill?.source || undefined,
      target_entity_id: prefill?.target || undefined,
      relation_type: config?.relation_types?.[0]?.value,
      confidence: 1,
      properties: '{}',
      quote: '',
      source_asset_id: '',
      source_page: 0,
      locator: '',
    })
    setRelationModalOpen(true)
  }

  function openEditRelation(target: GraphRelation | GraphRelationDetail) {
    setRelationEditing(target as GraphRelationDetail)
    relationForm.setFieldsValue({
      source_entity_id: target.source_entity_id,
      target_entity_id: target.target_entity_id,
      relation_type: target.relation_type,
      confidence: target.confidence,
      properties: JSON.stringify(target.properties ?? {}, null, 2),
      quote: '',
      source_asset_id: '',
      source_page: 0,
      locator: '',
    })
    setRelationModalOpen(true)
  }

  async function submitRelation() {
    let values
    try { values = await relationForm.validateFields() } catch { return }
    let properties: Record<string, unknown>
    try {
      properties = parseJsonObject(values.properties || '', 'properties')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'properties 格式错误')
      return
    }
    const payload: Record<string, unknown> = {
      source_entity_id: values.source_entity_id,
      target_entity_id: values.target_entity_id,
      knowledge_base_id: activeBaseId,
      relation_type: values.relation_type,
      confidence: values.confidence === undefined || values.confidence === null
        ? 1 : Number(values.confidence),
      properties,
      reason: relationEditing ? '人工编辑图谱关系' : undefined,
    }
    if (!relationEditing && String(values.quote || '').trim()) {
      payload.evidence = [{
        quote: values.quote,
        source_asset_id: values.source_asset_id || '',
        source_type: 'manual',
        page_start: values.source_page || 0,
        locator: values.locator || '',
        extractor: 'manual',
      }]
    }
    setRelationSaving(true)
    try {
      let saved: GraphRelationDetail
      if (relationEditing) {
        saved = await knowledgeApi.updateGraphRelation(sceneId, relationEditing.id, payload, activeBaseId)
        message.success('关系已更新（已人工锁定）')
      } else {
        saved = await knowledgeApi.createGraphRelation(sceneId, payload)
        message.success('关系已创建（草稿）')
      }
      setRelationModalOpen(false)
      await Promise.all([loadRelations(), loadMeta()])
      if (relationDetailOpen && relationDetail?.id === saved.id) setRelationDetail(saved)
      if (selectedEntityId) await loadNeighborhood(selectedEntityId)
    } catch (err) {
      message.error(errorMessage(err, relationEditing ? '更新关系失败' : '创建关系失败'))
    } finally {
      setRelationSaving(false)
    }
  }

  async function runRelationAction(relationId: string, action: string, okText: string, reason: string) {
    try {
      const updated = await knowledgeApi.graphRelationAction(sceneId, relationId, { action }, reason || okText, activeBaseId)
      message.success(okText)
      await Promise.all([loadRelations(), loadMeta()])
      if (relationDetailOpen && relationDetail?.id === relationId) setRelationDetail(updated)
      if (selectedEntityId) await loadNeighborhood(selectedEntityId)
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  // ------------------------------------------------------------ 教材结构生成图谱候选
  async function buildStructureCandidates() {
    setBuildingStructure(true)
    try {
      const result = await knowledgeApi.buildGraphStructure(sceneId, { knowledge_base_id: activeBaseId })
      message.success(
        `已从教材目录生成候选：章节 ${result.chapters_created}、知识点 ${result.knowledge_points_created}、关系 ${result.relations_created}（跳过已有实体 ${result.entities_skipped}、关系 ${result.relations_skipped}）；候选为草稿，审核发布后生效`,
      )
      await Promise.all([loadEntities(), loadRelations(), loadMeta()])
      await loadSubgraphFromQuery()
      setActiveTab('entities')
    } catch (err) {
      message.error(errorMessage(err, '从教材目录生成图谱候选失败'))
    } finally {
      setBuildingStructure(false)
    }
  }

  async function publishImportedCandidates(reason: string) {
    try {
      const result = await knowledgeApi.batchGraphAction(sceneId, {
        kind: 'all', action: 'approve_publish', filter: { source_kind: 'import' }, knowledge_base_id: activeBaseId,
      }, reason)
      message.success(
        `批量审核发布完成：成功 ${result.succeeded}，跳过 ${result.skipped}，失败 ${result.failed}`,
      )
      await Promise.all([loadEntities(), loadRelations(), loadMeta()])
      if (selectedEntityId) await loadNeighborhood(selectedEntityId)
      else await loadSubgraphFromQuery()
    } catch (err) {
      message.error(errorMessage(err, '批量发布导入候选失败'))
      throw err
    }
  }

  // ------------------------------------------------------------ 合并/拆分/证据
  function openMerge() {
    if (!entityDetail) return
    mergeForm.resetFields()
    mergeForm.setFieldsValue({
      target_entity_id: entityDetail.id,
      source_entity_ids: [],
      reason: '',
    })
    setMergeOpen(true)
  }

  async function submitMerge() {
    let values
    try { values = await mergeForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写合并原因')
      return
    }
    setMerging(true)
    try {
      const result = await knowledgeApi.mergeGraphEntities(sceneId, {
        target_entity_id: values.target_entity_id,
        source_entity_ids: values.source_entity_ids || [],
        knowledge_base_id: activeBaseId,
      }, reason)
      message.success(
        `合并完成：迁移关系 ${result.merge_summary.relations_moved}，归档重复关系 ${result.merge_summary.relations_archived}，更新试题 ${result.merge_summary.questions_updated}`,
      )
      setMergeOpen(false)
      await Promise.all([loadEntities(), loadRelations(), loadMeta()])
      if (entityDetailOpen) setEntityDetail(result)
      if (selectedEntityId) await loadNeighborhood(selectedEntityId)
    } catch (err) {
      message.error(errorMessage(err, '合并实体失败'))
    } finally {
      setMerging(false)
    }
  }

  function openSplit() {
    if (!entityDetail) return
    splitForm.resetFields()
    splitForm.setFieldsValue({
      name: '',
      entity_type: entityDetail.entity_type,
      aliases: '',
      properties: JSON.stringify(entityDetail.properties ?? {}, null, 2),
      relation_ids: [],
      reason: '',
    })
    setSplitOpen(true)
  }

  async function submitSplit() {
    let values
    try { values = await splitForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写拆分原因')
      return
    }
    if (!entityDetail) return
    let properties: Record<string, unknown>
    try {
      properties = parseJsonObject(values.properties || '', 'properties')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'properties 格式错误')
      return
    }
    setSplitting(true)
    try {
      const result = await knowledgeApi.splitGraphEntity(sceneId, {
        entity_id: entityDetail.id,
        knowledge_base_id: activeBaseId,
        name: values.name,
        entity_type: values.entity_type,
        aliases: splitList(values.aliases || ''),
        properties,
        relation_ids: values.relation_ids || [],
      }, reason)
      message.success(`拆分完成：新建实体「${result.entity.name}」，迁移关系 ${result.migrated_relation_ids.length} 条`)
      setSplitOpen(false)
      await Promise.all([loadEntities(), loadRelations(), loadMeta()])
      setEntityDetail(result.entity)
      await loadNeighborhood(result.entity.id)
      setSelectedEntityId(result.entity.id)
    } catch (err) {
      message.error(errorMessage(err, '拆分实体失败'))
    } finally {
      setSplitting(false)
    }
  }

  function openEvidence(target: { entityId?: string; relationId?: string }) {
    evidenceForm.resetFields()
    evidenceForm.setFieldsValue({
      entity_id: target.entityId || '',
      relation_id: target.relationId || '',
      source_asset_id: '',
      source_type: 'manual',
      source_version_id: '',
      page_start: 0,
      page_end: 0,
      chapter_path: '',
      locator: '',
      bbox: '{}',
      quote: '',
      extractor: 'manual',
      extractor_version: 'v1',
      confidence: 1,
    })
    setEvidenceOpen(true)
  }

  async function submitEvidence() {
    let values
    try { values = await evidenceForm.validateFields() } catch { return }
    let bbox: Record<string, unknown>
    try {
      bbox = parseJsonObject(values.bbox || '', 'bbox')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'bbox 格式错误')
      return
    }
    setEvidenceSaving(true)
    try {
      const payload: Record<string, unknown> = {
        source_asset_id: values.source_asset_id || '',
        source_type: values.source_type || 'manual',
        source_version_id: values.source_version_id || '',
        page_start: values.page_start || 0,
        page_end: values.page_end || 0,
        chapter_path: values.chapter_path || '',
        locator: values.locator || '',
        bbox,
        quote: values.quote || '',
        extractor: values.extractor || 'manual',
        extractor_version: values.extractor_version || 'v1',
        confidence: values.confidence === undefined || values.confidence === null
          ? 1 : Number(values.confidence),
      }
      if (values.entity_id) payload.entity_id = values.entity_id
      if (values.relation_id) payload.relation_id = values.relation_id
      await knowledgeApi.addGraphEvidence(sceneId, payload)
      message.success('来源证据已追加')
      setEvidenceOpen(false)
      if (entityDetailOpen && entityDetail) await loadEntityDetail(entityDetail.id, false)
      if (relationDetailOpen && relationDetail) await loadRelationDetail(relationDetail.id, false)
    } catch (err) {
      message.error(errorMessage(err, '追加来源证据失败'))
    } finally {
      setEvidenceSaving(false)
    }
  }

  // ------------------------------------------------------------ 配置/抽取
  function openConfig() {
    if (!config) return
    configForm.resetFields()
    configForm.setFieldsValue({
      enabled: config.enabled,
      provider: config.provider,
      model: config.model,
      prompt_template: config.prompt_template,
      max_entities: config.max_entities,
      max_relations: config.max_relations,
      min_confidence: config.min_confidence,
      entity_types: config.entity_types,
      relation_types: config.relation_types,
      auto_extract_note: config.auto_extract_note,
      reason: '',
    })
    setConfigOpen(true)
  }

  async function submitConfig() {
    let values
    try { values = await configForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写配置变更原因')
      return
    }
    setConfigSaving(true)
    try {
      const updated = await knowledgeApi.putGraphConfig({
        enabled: Boolean(values.enabled),
        provider: values.provider || '',
        model: values.model || '',
        prompt_template: values.prompt_template || '',
        max_entities: Number(values.max_entities),
        max_relations: Number(values.max_relations),
        min_confidence: Number(values.min_confidence),
        entity_types: values.entity_types || [],
        relation_types: values.relation_types || [],
        auto_extract_note: values.auto_extract_note || '',
      }, reason)
      setConfig(updated)
      setConfigOpen(false)
      message.success('知识图谱抽取配置已保存')
    } catch (err) {
      message.error(errorMessage(err, '保存图谱配置失败'))
    } finally {
      setConfigSaving(false)
    }
  }

  function openExtract() {
    extractForm.resetFields()
    extractForm.setFieldsValue({
      instructions: '',
      source_asset_ids: '',
      idempotency_key: '',
      max_entities: config?.max_entities,
      max_relations: config?.max_relations,
    })
    setExtractOpen(true)
  }

  async function submitExtract() {
    let values
    try { values = await extractForm.validateFields() } catch { return }
    setExtracting(true)
    try {
      const payload: Record<string, unknown> = {
        knowledge_base_id: activeBaseId,
        instructions: values.instructions || '',
        source_asset_ids: splitList(values.source_asset_ids || ''),
      }
      if (String(values.idempotency_key || '').trim()) {
        payload.idempotency_key = String(values.idempotency_key).trim()
      }
      if (values.max_entities) payload.max_entities = Number(values.max_entities)
      if (values.max_relations) payload.max_relations = Number(values.max_relations)
      const result = await knowledgeApi.triggerGraphExtract(sceneId, payload)
      message.success(
        `抽取任务已入队（${result.job_id.slice(0, 10)}…，状态 ${JOB_STATUS_LABEL[result.status] ?? result.status}），完成后刷新查看`,
      )
      setExtractOpen(false)
      await loadExtractJobs()
      setActiveTab('extracts')
    } catch (err) {
      message.error(errorMessage(err, '发起图谱抽取失败'))
    } finally {
      setExtracting(false)
    }
  }

  // ------------------------------------------------------------ 表格列
  const entityColumns: ColumnsType<GraphEntity> = [
    {
      title: '实体',
      key: 'name',
      render: (_v, row) => (
        <div className="cq-ops-stack-tight">
          <span>{row.name}</span>
          <span className="cq-ops-muted">
            {enumLabel(config?.entity_types, row.entity_type)} · {row.canonical_key}
            {row.merged_into ? ' · 已合并' : ''}
          </span>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 160,
      render: (_v, row) => (
        <Space size={4} wrap>
          {statusTag(row.status)}
          {reviewTag(row.review_status)}
        </Space>
      ),
    },
    {
      title: '来源/锁定',
      key: 'source',
      width: 150,
      render: (_v, row) => (
        <Space size={4} wrap>
          <Tag>{SOURCE_KIND_LABEL[row.source_kind] ?? row.source_kind}</Tag>
          {row.manual_locked && <Tag color="gold">人工锁定</Tag>}
        </Space>
      ),
    },
    {
      title: '关系数',
      dataIndex: 'relation_count',
      width: 80,
      render: (value?: number) => Number(value || 0),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 160,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_v, row) => (
        <Space size={4}>
          <Button size="small" onClick={() => void selectEntity(row.id, true)}>详情</Button>
          {canManageBase && !['merged', 'archived'].includes(row.status) && (
            <Button size="small" icon={<EditOutlined />} onClick={() => openEditEntity(row)}>编辑</Button>
          )}
        </Space>
      ),
    },
  ]

  const relationColumns: ColumnsType<GraphRelation> = [
    {
      title: '关系',
      key: 'edge',
      render: (_v, row) => (
        <div className="cq-ops-stack-tight">
          <span>
            {row.source_entity?.name || row.source_entity_id}
            {' → '}
            {row.target_entity?.name || row.target_entity_id}
          </span>
          <span className="cq-ops-muted">
            {enumLabel(config?.relation_types, row.relation_type)} · 置信度 {row.confidence}
          </span>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 160,
      render: (_v, row) => (
        <Space size={4} wrap>
          {statusTag(row.status)}
          {reviewTag(row.review_status)}
        </Space>
      ),
    },
    {
      title: '来源/锁定',
      key: 'source',
      width: 150,
      render: (_v, row) => (
        <Space size={4} wrap>
          <Tag>{SOURCE_KIND_LABEL[row.source_kind] ?? row.source_kind}</Tag>
          {row.manual_locked && <Tag color="gold">人工锁定</Tag>}
        </Space>
      ),
    },
    {
      title: '证据',
      dataIndex: 'evidence_count',
      width: 70,
      render: (value?: number) => Number(value || 0),
    },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_v, row) => (
        <Space size={4}>
          <Button size="small" onClick={() => void loadRelationDetail(row.id)}>详情</Button>
          {canManageBase && row.status !== 'archived' && (
            <Button size="small" icon={<EditOutlined />} onClick={() => openEditRelation(row)}>编辑</Button>
          )}
        </Space>
      ),
    },
  ]

  const extractColumns: ColumnsType<GraphExtractJob> = [
    {
      title: '任务',
      key: 'job',
      render: (_v, row) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{row.job_id}</span>
          <span className="cq-ops-muted">
            {row.payload?.instructions || '（无补充说明）'}
            {row.payload?.source_asset_ids?.length ? ` · 来源资产 ${row.payload.source_asset_ids.length} 个` : ''}
          </span>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_v, row) => <Tag color={row.status === 'succeeded' ? 'green' : row.status === 'dead_letter' ? 'red' : 'orange'}>{JOB_STATUS_LABEL[row.status] ?? row.status}</Tag>,
    },
    {
      title: '尝试次数',
      key: 'attempts',
      width: 100,
      render: (_v, row) => `${row.attempts}/${row.max_attempts}`,
    },
    {
      title: '最近错误',
      dataIndex: 'last_error',
      render: (value: string) => value ? <span className="cq-ops-muted">{value}</span> : '—',
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      width: 160,
      render: (value: string) => formatDateTime(value),
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Card size="small" className="cq-ops-filter-bar">
        <Space wrap>
          <span className="cq-ops-muted">当前知识库</span>
          <Select
            value={selectedBaseId ?? bases[0]?.id ?? '__all__'}
            style={{ minWidth: 240 }}
            options={[
              { value: '__all__', label: '全部知识库（只读总览）' },
              ...bases.map((base) => ({ value: base.id, label: base.status === 'active' ? base.name : `${base.name}（已停用）` })),
            ]}
            onChange={(value) => {
              setSelectedBaseId(value)
              setSelectedEntityId('')
              setEntityDetailOpen(false)
              setRelationDetailOpen(false)
            }}
          />
          {!activeBaseId && <Tag color="warning">只读</Tag>}
        </Space>
      </Card>
      {!activeBaseId && (
        <Alert type="info" showIcon message="当前为跨知识库总览，仅支持查看" description="选择一个具体知识库后，才能新建、编辑、抽取、合并、拆分、审核和发布图谱资产。" />
      )}
      {activeBaseId && activeBase?.status !== 'active' && (
        <Alert type="warning" showIcon message="当前知识库已停用，图谱资产仅支持查看" />
      )}
      <div className="cq-ops-stat-grid cq-ops-kpi-grid">
        <Card><Statistic title="实体总数" value={counts.entities} /></Card>
        <Card><Statistic title="已发布实体" value={counts.publishedEntities} /></Card>
        <Card><Statistic title="关系总数" value={counts.relations} /></Card>
        <Card><Statistic title="已发布关系" value={counts.publishedRelations} /></Card>
      </div>

      <Alert
        type="info"
        showIcon
        title="知识图谱（关系表模型，不引入图数据库）"
        description="实体登记统一资产（知识点实体 asset_type=knowledge_point），人工编辑自动锁定（manual_locked）。无需外部模型即可从已解析教材目录/章节生成图谱草稿候选（章节/知识点层级关系+来源证据，幂等不覆盖人工编辑），再一键批量审核发布；语义/概念抽取仍可由 Agent 抽取适配器或人工补充。"
      />

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span>关键词</span>
          <Input.Search
            allowClear
            value={qInput}
            placeholder="名称 / 归一化键 / 别名 / 属性"
            onChange={(event) => setQInput(event.target.value)}
            onSearch={(value) => updateFilter({ q: value.trim() })}
            style={{ width: 220 }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span>实体类型</span>
          <Select
            allowClear
            value={filters.entity_type || undefined}
            style={{ width: 140 }}
            options={(config?.entity_types || []).map((item) => ({ value: item.value, label: item.label }))}
            onChange={(value) => updateFilter({ entity_type: value || '' })}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span>状态</span>
          <Select
            allowClear
            value={filters.status || undefined}
            style={{ width: 130 }}
            options={Object.entries(ENTITY_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
            onChange={(value) => updateFilter({ status: value || '' })}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span>来源</span>
          <Select
            allowClear
            value={filters.source_kind || undefined}
            style={{ width: 130 }}
            options={Object.entries(SOURCE_KIND_LABEL).map(([value, label]) => ({ value, label }))}
            onChange={(value) => updateFilter({ source_kind: value || '' })}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span>人工锁定</span>
          <Select
            allowClear
            value={filters.manual_locked || undefined}
            style={{ width: 120 }}
            options={[{ value: '1', label: '已锁定' }, { value: '0', label: '未锁定' }]}
            onChange={(value) => updateFilter({ manual_locked: value || '' })}
          />
        </div>
        <Space wrap>
          <Button icon={<ReloadOutlined />} onClick={() => void Promise.all([loadEntities(), loadRelations(), loadMeta(), loadExtractJobs()])}>
            刷新
          </Button>
          {canManageBase && (
            <>
              <Button icon={<PlusOutlined />} onClick={openCreateEntity}>新建实体</Button>
              <Button icon={<PlusOutlined />} onClick={() => openCreateRelation()}>新建关系</Button>
              <Button
                icon={<FileTextOutlined />}
                loading={buildingStructure}
                onClick={() => void buildStructureCandidates()}
              >
                从教材目录生成
              </Button>
              <SensitiveAction
                buttonText="发布全部导入候选"
                title="批量审核并发布导入候选"
                description="将 source_kind=import 的草稿图谱实体/关系依次提交审核→通过→发布，写入审核留痕与操作审计；已发布自动跳过。"
                onConfirm={(reason) => publishImportedCandidates(reason)}
              />
              <Button icon={<ThunderboltOutlined />} onClick={openExtract}>发起抽取</Button>
            </>
          )}
          {canManage && <Button icon={<SettingOutlined />} onClick={openConfig}>图谱配置</Button>}
        </Space>
      </div>

      <div className="cq-ops-asset-layout">
        <Card
          title="关系图可视化"
          size="small"
          extra={(
            <Button size="small" icon={<ApartmentOutlined />} loading={graphLoading} onClick={() => void loadSubgraphFromQuery()}>
              按筛选加载子图
            </Button>
          )}
        >
          <div className="cq-ops-stack-tight">
            <Space wrap>
              <span className="cq-ops-muted">邻域深度</span>
              <Select
                size="small"
                value={graphDepth}
                style={{ width: 76 }}
                options={[{ value: 1, label: '1 层' }, { value: 2, label: '2 层' }, { value: 3, label: '3 层' }]}
                onChange={(value) => {
                  setGraphDepth(value)
                  if (selectedEntityId) void loadNeighborhood(selectedEntityId)
                }}
              />
              <Space size={4}>
                <span className="cq-ops-muted">仅已发布</span>
                <Switch
                  size="small"
                  checked={graphOnlyPublished}
                  onChange={(checked) => {
                    setGraphOnlyPublished(checked)
                    if (selectedEntityId) void loadNeighborhood(selectedEntityId)
                  }}
                />
              </Space>
              {selectedEntityId && (
                <Button
                  size="small"
                  onClick={() => {
                    setSelectedEntityId('')
                    void loadSubgraphFromQuery()
                  }}
                >
                  取消选中
                </Button>
              )}
            </Space>
            <GraphCanvas
              view={graphView}
              selectedId={selectedEntityId}
              onSelect={(entityId) => void selectEntity(entityId, true)}
            />
            <div className="cq-ops-graph-legend">
              <span><i className="cq-ops-graph-dot is-published" />已发布</span>
              <span><i className="cq-ops-graph-dot is-draft" />草稿/待审</span>
              <span><i className="cq-ops-graph-dot is-archived" />归档/合并</span>
              <span className="cq-ops-muted">节点 {graphView.nodes.length} · 关系 {graphView.edges.length}</span>
            </div>
          </div>
        </Card>

        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
            {
              key: 'entities',
              label: `实体（${entityTotal}）`,
              children: (
                <Table<GraphEntity>
                  rowKey="id"
                  loading={entityLoading}
                  columns={entityColumns}
                  dataSource={entityItems}
                  locale={{ emptyText: <EmptyState description="暂无图谱实体，点击「新建实体」或发起 Agent 抽取" /> }}
                  pagination={{
                    current: entityPage,
                    pageSize,
                    total: entityTotal,
                    showSizeChanger: false,
                    onChange: (page) => setEntityPage(page),
                  }}
                />
              ),
            },
            {
              key: 'relations',
              label: `关系（${relationTotal}）`,
              children: (
                <div className="cq-ops-stack">
                  <div className="cq-ops-filter-bar">
                    <div className="cq-ops-filter-item">
                      <span>关系类型</span>
                      <Select
                        allowClear
                        value={relationFilters.relation_type || undefined}
                        style={{ width: 150 }}
                        options={(config?.relation_types || []).map((item) => ({ value: item.value, label: item.label }))}
                        onChange={(value) => updateRelationFilter({ relation_type: value || '' })}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>状态</span>
                      <Select
                        allowClear
                        value={relationFilters.status || undefined}
                        style={{ width: 130 }}
                        options={Object.entries(RELATION_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                        onChange={(value) => updateRelationFilter({ status: value || '' })}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>关联实体</span>
                      <Select
                        allowClear
                        showSearch
                        optionFilterProp="label"
                        value={relationFilters.entity_id || undefined}
                        style={{ width: 220 }}
                        options={entitySelectOptions}
                        onChange={(value) => updateRelationFilter({ entity_id: value || '' })}
                        placeholder="选择实体"
                      />
                    </div>
                  </div>
                  <Table<GraphRelation>
                    rowKey="id"
                    loading={relationLoading}
                    columns={relationColumns}
                    dataSource={relationItems}
                    locale={{ emptyText: <EmptyState description="暂无图谱关系，可新建关系或通过 Agent 抽取生成候选" /> }}
                    pagination={{
                      current: relationPage,
                      pageSize,
                      total: relationTotal,
                      showSizeChanger: false,
                      onChange: (page) => setRelationPage(page),
                    }}
                  />
                </div>
              ),
            },
            {
              key: 'extracts',
              label: `抽取任务（${extractJobs.length}）`,
              children: (
                <div className="cq-ops-stack">
                  <Alert
                    type={config?.enabled ? 'info' : 'warning'}
                    showIcon
                    title={config?.enabled
                      ? `抽取配置：${config.provider || '模型管理默认供应商'} / ${config.model || '默认模型'}`
                      : '图谱抽取未开启'}
                    description={config?.auto_extract_note || '启用后复用模型管理默认模型，抽取结果须提供可回查原文证据并等待人工审核。'}
                  />
                  <Table<GraphExtractJob>
                    rowKey="job_id"
                    loading={extractLoading}
                    columns={extractColumns}
                    dataSource={extractJobs}
                    pagination={false}
                    locale={{ emptyText: <EmptyState description="暂无抽取任务，点击「发起抽取」入队" /> }}
                  />
                </div>
              ),
            },
          ]}
        />
      </div>

      {/* ------------------------------------------------------ 新建/编辑实体 */}
      <Modal
        open={entityModalOpen}
        title={entityEditing ? `编辑实体 · ${entityEditing.name}` : '新建图谱实体'}
        width={620}
        confirmLoading={entitySaving}
        okText={entityEditing ? '保存' : '创建'}
        onCancel={() => setEntityModalOpen(false)}
        onOk={() => void submitEntity()}
      >
        <Form form={entityForm} layout="vertical" className="cq-ops-exam-form-grid">
          <Form.Item
            name="name"
            label="实体名称"
            rules={[{ required: true, message: '请输入实体名称' }]}
            style={{ gridColumn: '1 / -1' }}
          >
            <Input maxLength={200} placeholder="如：浮力 / 受力分析" />
          </Form.Item>
          <Form.Item
            name="entity_type"
            label="实体类型"
            rules={[{ required: true, message: '请选择实体类型' }]}
          >
            <Select options={(config?.entity_types || []).map((item) => ({ value: item.value, label: item.label }))} />
          </Form.Item>
          <Form.Item name="canonical_key" label="归一化键（留空按名称归一化）">
            <Input maxLength={200} placeholder="如：浮力" />
          </Form.Item>
          <Form.Item name="aliases" label="别名（逗号分隔）" style={{ gridColumn: '1 / -1' }}>
            <Input placeholder="如：浮力公式，阿基米德原理" />
          </Form.Item>
          <Form.Item name="confidence" label="置信度（0-1）">
            <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="manual_locked" label="人工锁定（自动抽取不覆盖）" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Form.Item name="properties" label="属性（JSON 对象）" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={4} placeholder='{"subject": "物理"}' />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 实体详情 */}
      <Drawer
        open={entityDetailOpen}
        title={entityDetail ? `实体详情 · ${entityDetail.name}` : '实体详情'}
        width={860}
        onClose={() => setEntityDetailOpen(false)}
        loading={entityDetailLoading}
      >
        {entityDetail ? (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              bordered
              size="small"
              items={[
                { key: 'status', label: '状态', children: statusTag(entityDetail.status) },
                { key: 'review', label: '审核状态', children: reviewTag(entityDetail.review_status) },
                { key: 'type', label: '实体类型', children: enumLabel(config?.entity_types, entityDetail.entity_type) },
                { key: 'key', label: '归一化键', children: entityDetail.canonical_key },
                { key: 'source', label: '来源', children: SOURCE_KIND_LABEL[entityDetail.source_kind] ?? entityDetail.source_kind },
                { key: 'locked', label: '人工锁定', children: entityDetail.manual_locked ? <Tag color="gold">已锁定</Tag> : <Tag>未锁定</Tag> },
                { key: 'confidence', label: '置信度', children: entityDetail.confidence },
                { key: 'version', label: '版本', children: `v${entityDetail.version}` },
                { key: 'asset', label: '统一资产 ID', children: <span className="cq-ops-code">{entityDetail.asset_id}</span> },
                { key: 'merged', label: '合并目标', children: entityDetail.merged_into || '—' },
                {
                  key: 'aliases',
                  label: '别名',
                  span: 2,
                  children: entityDetail.aliases?.length
                    ? <Space wrap>{entityDetail.aliases.map((alias) => <Tag key={alias}>{alias}</Tag>)}</Space>
                    : '—',
                },
                {
                  key: 'properties',
                  label: '属性',
                  span: 2,
                  children: <pre className="cq-ops-code">{JSON.stringify(entityDetail.properties || {}, null, 2)}</pre>,
                },
              ]}
            />
            {entityDetail.merged_from && entityDetail.merged_from.length > 0 && (
              <Card size="small" title="已合并来源实体">
                <Space wrap>
                  {entityDetail.merged_from.map((item) => (
                    <Tag key={item.id} color="purple">{item.name}</Tag>
                  ))}
                </Space>
              </Card>
            )}
            <Card size="small" title="实体操作">
              <Space wrap style={{ marginBottom: 8 }}>
                {canManageBase && !['merged', 'archived'].includes(entityDetail.status) && (
                  <>
                    <Button icon={<EditOutlined />} onClick={() => openEditEntity(entityDetail)}>编辑</Button>
                    <Button onClick={openMerge}>合并其他实体到此</Button>
                    <Button onClick={openSplit}>拆分实体</Button>
                  </>
                )}
                <Button onClick={() => openEvidence({ entityId: entityDetail.id })}>追加来源证据</Button>
                {entityDetail.status !== 'merged' && (
                  <Button onClick={() => openCreateRelation({ source: entityDetail.id })}>新建关系</Button>
                )}
              </Space>
              <EntityActionButtons
                entity={entityDetail}
                canManage={canManageBase}
                onAction={runEntityAction}
              />
            </Card>
            <Card size="small" title={`关联关系（${entityDetail.relations?.length ?? 0}）`}>
              <Table<GraphRelation>
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={entityDetail.relations || []}
                locale={{ emptyText: <EmptyState description="暂无关联关系" /> }}
                columns={[
                  {
                    title: '方向',
                    dataIndex: 'direction',
                    width: 80,
                    render: (value: string) => (value === 'out' ? '出边' : '入边'),
                  },
                  {
                    title: '相关实体',
                    key: 'other',
                    render: (_v, row) => row.other_entity?.name || '—',
                  },
                  {
                    title: '关系类型',
                    dataIndex: 'relation_type',
                    render: (value: string) => enumLabel(config?.relation_types, value),
                  },
                  {
                    title: '状态',
                    key: 'status',
                    width: 150,
                    render: (_v, row) => <Space size={4} wrap>{statusTag(row.status)}{reviewTag(row.review_status)}</Space>,
                  },
                  {
                    title: '操作',
                    key: 'actions',
                    width: 80,
                    render: (_v, row) => (
                      <Button size="small" onClick={() => void loadRelationDetail(row.id)}>查看</Button>
                    ),
                  },
                ]}
              />
            </Card>
            <Card size="small" title={`来源证据（${entityDetail.evidence?.length ?? 0}）`}>
              <EvidenceTable evidence={entityDetail.evidence || []} />
            </Card>
            <Card size="small" title="审核与操作记录">
              <ReviewTable reviews={entityDetail.reviews || []} />
            </Card>
          </div>
        ) : (
          <EmptyState description="请选择实体查看详情" />
        )}
      </Drawer>

      {/* ------------------------------------------------------ 新建/编辑关系 */}
      <Modal
        open={relationModalOpen}
        title={relationEditing ? '编辑图谱关系' : '新建图谱关系'}
        width={660}
        confirmLoading={relationSaving}
        okText={relationEditing ? '保存' : '创建'}
        onCancel={() => setRelationModalOpen(false)}
        onOk={() => void submitRelation()}
      >
        <Form form={relationForm} layout="vertical" className="cq-ops-exam-form-grid">
          <Form.Item
            name="source_entity_id"
            label="起点实体"
            rules={[{ required: true, message: '请选择起点实体' }]}
          >
            <Select showSearch optionFilterProp="label" options={entitySelectOptions} placeholder="选择起点实体" />
          </Form.Item>
          <Form.Item
            name="target_entity_id"
            label="终点实体"
            rules={[{ required: true, message: '请选择终点实体' }]}
          >
            <Select showSearch optionFilterProp="label" options={entitySelectOptions} placeholder="选择终点实体" />
          </Form.Item>
          <Form.Item
            name="relation_type"
            label="关系类型"
            rules={[{ required: true, message: '请选择关系类型' }]}
          >
            <Select options={(config?.relation_types || []).map((item) => ({ value: item.value, label: item.label }))} />
          </Form.Item>
          <Form.Item name="confidence" label="置信度（0-1）">
            <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="properties" label="属性（JSON 对象）" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={3} placeholder='{"weight": 0.8}' />
          </Form.Item>
          {!relationEditing && (
            <>
              <Form.Item name="quote" label="证据原文（可选）" style={{ gridColumn: '1 / -1' }}>
                <Input.TextArea rows={2} placeholder="来源摘录，用于来源证据追溯" />
              </Form.Item>
              <Form.Item name="source_asset_id" label="来源资产 ID（可选）">
                <Input maxLength={128} placeholder="文档/图片/教材等资产 ID" />
              </Form.Item>
              <Form.Item name="source_page" label="来源页码（可选）">
                <InputNumber min={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="locator" label="定位（可选）" style={{ gridColumn: '1 / -1' }}>
                <Input maxLength={500} placeholder="如：p12 / 第一章第二节" />
              </Form.Item>
            </>
          )}
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 关系详情 */}
      <Drawer
        open={relationDetailOpen}
        title={relationDetail ? '关系详情' : '关系详情'}
        width={760}
        onClose={() => setRelationDetailOpen(false)}
        loading={relationDetailLoading}
      >
        {relationDetail ? (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              bordered
              size="small"
              items={[
                {
                  key: 'source',
                  label: '起点实体',
                  children: relationDetail.source_entity?.name || relationDetail.source_entity_id,
                },
                {
                  key: 'target',
                  label: '终点实体',
                  children: relationDetail.target_entity?.name || relationDetail.target_entity_id,
                },
                {
                  key: 'type',
                  label: '关系类型',
                  children: enumLabel(config?.relation_types, relationDetail.relation_type),
                },
                { key: 'confidence', label: '置信度', children: relationDetail.confidence },
                { key: 'status', label: '状态', children: statusTag(relationDetail.status) },
                { key: 'review', label: '审核状态', children: reviewTag(relationDetail.review_status) },
                { key: 'source_kind', label: '来源', children: SOURCE_KIND_LABEL[relationDetail.source_kind] ?? relationDetail.source_kind },
                { key: 'locked', label: '人工锁定', children: relationDetail.manual_locked ? <Tag color="gold">已锁定</Tag> : <Tag>未锁定</Tag> },
                { key: 'version', label: '版本', children: `v${relationDetail.version}` },
                { key: 'id', label: '关系 ID', children: <span className="cq-ops-code">{relationDetail.id}</span> },
                {
                  key: 'properties',
                  label: '属性',
                  span: 2,
                  children: <pre className="cq-ops-code">{JSON.stringify(relationDetail.properties || {}, null, 2)}</pre>,
                },
              ]}
            />
            <Card size="small" title="关系操作">
              <Space wrap style={{ marginBottom: 8 }}>
                {canManageBase && relationDetail.status !== 'archived' && (
                  <Button icon={<EditOutlined />} onClick={() => openEditRelation(relationDetail)}>编辑</Button>
                )}
                <Button onClick={() => openEvidence({ relationId: relationDetail.id })}>追加来源证据</Button>
              </Space>
              <RelationActionButtons
                relation={relationDetail}
                canManage={canManageBase}
                onAction={runRelationAction}
              />
            </Card>
            <Card size="small" title={`来源证据（${relationDetail.evidence?.length ?? 0}）`}>
              <EvidenceTable evidence={relationDetail.evidence || []} />
            </Card>
            <Card size="small" title="审核与操作记录">
              <ReviewTable reviews={relationDetail.reviews || []} />
            </Card>
          </div>
        ) : (
          <EmptyState description="请选择关系查看详情" />
        )}
      </Drawer>

      {/* ------------------------------------------------------ 合并实体 */}
      <Modal
        open={mergeOpen}
        title="合并实体（需二次验证）"
        width={620}
        confirmLoading={merging}
        okText="确认合并"
        onCancel={() => setMergeOpen(false)}
        onOk={() => void submitMerge()}
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          title="合并将被合并实体标记为已合并并归档，关系迁移到目标实体（重复关系归档），试题知识点引用与统一资产关系同步替换。"
        />
        <Form form={mergeForm} layout="vertical">
          <Form.Item
            name="target_entity_id"
            label="目标实体（保留）"
            rules={[{ required: true, message: '请选择目标实体' }]}
          >
            <Select showSearch optionFilterProp="label" options={entitySelectOptions} />
          </Form.Item>
          <Form.Item
            name="source_entity_ids"
            label="被合并实体（可多选）"
            rules={[{ required: true, message: '请选择被合并实体' }]}
          >
            <Select mode="multiple" showSearch optionFilterProp="label" options={entitySelectOptions} placeholder="选择要合并的实体" />
          </Form.Item>
          <Form.Item
            name="reason"
            label="合并原因"
            rules={[{ required: true, message: '请填写合并原因' }]}
          >
            <Input maxLength={500} placeholder="写入审核记录与操作审计" />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 拆分实体 */}
      <Modal
        open={splitOpen}
        title="拆分实体（需二次验证）"
        width={640}
        confirmLoading={splitting}
        okText="确认拆分"
        onCancel={() => setSplitOpen(false)}
        onOk={() => void submitSplit()}
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          title="拆分将新建一个草稿实体并迁移所选关系；源实体保留并标记人工锁定。"
        />
        <Form form={splitForm} layout="vertical" className="cq-ops-exam-form-grid">
          <Form.Item
            name="name"
            label="新实体名称"
            rules={[{ required: true, message: '请输入新实体名称' }]}
            style={{ gridColumn: '1 / -1' }}
          >
            <Input maxLength={200} placeholder="如：受力分析方法" />
          </Form.Item>
          <Form.Item
            name="entity_type"
            label="新实体类型"
            rules={[{ required: true, message: '请选择实体类型' }]}
          >
            <Select options={(config?.entity_types || []).map((item) => ({ value: item.value, label: item.label }))} />
          </Form.Item>
          <Form.Item name="aliases" label="别名（逗号分隔）">
            <Input placeholder="可选" />
          </Form.Item>
          <Form.Item name="relation_ids" label="迁移到新实体的关系" style={{ gridColumn: '1 / -1' }}>
            <Select
              mode="multiple"
              allowClear
              options={(entityDetail?.relations || [])
                .filter((rel) => rel.status !== 'archived')
                .map((rel) => ({
                  value: rel.id,
                  label: `${enumLabel(config?.relation_types, rel.relation_type)}：${rel.direction === 'out' ? '出边' : '入边'} · ${rel.other_entity?.name || ''}`,
                }))}
              placeholder="可选，选择后对应关系改挂到新实体"
            />
          </Form.Item>
          <Form.Item name="properties" label="新实体属性（JSON 对象）" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item
            name="reason"
            label="拆分原因"
            rules={[{ required: true, message: '请填写拆分原因' }]}
            style={{ gridColumn: '1 / -1' }}
          >
            <Input maxLength={500} placeholder="写入审核记录与操作审计" />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 追加证据 */}
      <Modal
        open={evidenceOpen}
        title="追加来源证据（只增不改）"
        width={660}
        confirmLoading={evidenceSaving}
        okText="追加证据"
        onCancel={() => setEvidenceOpen(false)}
        onOk={() => void submitEvidence()}
      >
        <Form form={evidenceForm} layout="vertical" className="cq-ops-exam-form-grid">
          <Form.Item name="entity_id" label="实体 ID" hidden><Input /></Form.Item>
          <Form.Item name="relation_id" label="关系 ID" hidden><Input /></Form.Item>
          <Form.Item name="source_asset_id" label="来源资产 ID">
            <Input maxLength={128} placeholder="文档/图片/教材/试卷等统一资产 ID" />
          </Form.Item>
          <Form.Item name="source_type" label="来源类型">
            <Select
              options={[
                { value: 'manual', label: '人工' },
                { value: 'document', label: '文档' },
                { value: 'image', label: '图片' },
                { value: 'exam_paper', label: '试卷' },
                { value: 'standard', label: '标准' },
                { value: 'ai_extracted', label: 'Agent 抽取' },
              ]}
            />
          </Form.Item>
          <Form.Item name="source_version_id" label="来源版本">
            <Input maxLength={128} placeholder="可选" />
          </Form.Item>
          <Form.Item name="page_start" label="页码">
            <InputNumber min={0} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="chapter_path" label="章节路径">
            <Input maxLength={500} placeholder="如：第一章/第二节" />
          </Form.Item>
          <Form.Item name="locator" label="定位">
            <Input maxLength={500} placeholder="如：p12 / block-3" />
          </Form.Item>
          <Form.Item
            name="quote"
            label="证据原文"
            style={{ gridColumn: '1 / -1' }}
            rules={[{ required: true, message: '请填写证据原文' }]}
          >
            <Input.TextArea rows={3} placeholder="来源原文摘录" />
          </Form.Item>
          <Form.Item name="bbox" label="bbox（JSON 对象）" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={2} placeholder='{"x": 10, "y": 20}' />
          </Form.Item>
          <Form.Item name="extractor" label="抽取器">
            <Input maxLength={100} />
          </Form.Item>
          <Form.Item name="confidence" label="置信度（0-1）">
            <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 图谱配置 */}
      <Modal
        open={configOpen}
        title="知识图谱抽取配置（复用模型管理默认模型）"
        width={760}
        confirmLoading={configSaving}
        okText="保存配置"
        onCancel={() => setConfigOpen(false)}
        onOk={() => void submitConfig()}
      >
        <Form form={configForm} layout="vertical">
          <div className="cq-ops-stack">
            <Form.Item name="enabled" label="启用图谱抽取" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Alert
              type="info"
              showIcon
              title="默认复用模型管理中当前启用的默认模型"
              description="供应商和模型名称留空即可自动跟随默认模型；如填写，则用于校验当前默认模型是否匹配。抽取结果必须带有原文证据，并以草稿进入人工审核。"
            />
            <Form.Item name="provider" label="供应商校验（可选）">
              <Input maxLength={128} placeholder="留空：跟随模型管理默认供应商" />
            </Form.Item>
            <Form.Item name="model" label="模型校验（可选）">
              <Input maxLength={128} placeholder="留空或填写 default：跟随默认模型" />
            </Form.Item>
            <Form.Item name="prompt_template" label="提示词模板（可选）">
              <Input.TextArea rows={3} maxLength={4000} />
            </Form.Item>
            <div className="cq-ops-exam-form-grid">
              <Form.Item name="max_entities" label="单次最大实体数" rules={[{ required: true, message: '必填' }]}>
                <InputNumber min={1} max={500} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="max_relations" label="单次最大关系数" rules={[{ required: true, message: '必填' }]}>
                <InputNumber min={1} max={1000} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="min_confidence" label="最低置信度阈值（0-1）" rules={[{ required: true, message: '必填' }]}>
                <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
              </Form.Item>
            </div>
            <div>
              <div className="cq-ops-field-label">实体类型枚举</div>
              <EnumListEditor name="entity_types" />
            </div>
            <div>
              <div className="cq-ops-field-label">关系类型枚举</div>
              <EnumListEditor name="relation_types" />
            </div>
            <Form.Item name="auto_extract_note" label="自动抽取说明（面向运营）">
              <Input.TextArea rows={2} maxLength={500} />
            </Form.Item>
            <Form.Item
              name="reason"
              label="变更原因"
              rules={[{ required: true, message: '请填写配置变更原因' }]}
            >
              <Input maxLength={500} placeholder="写入操作审计与 X-Ops-Reason" />
            </Form.Item>
          </div>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 发起抽取 */}
      <Modal
        open={extractOpen}
        title="发起 Agent 辅助抽取（复用统一后台任务）"
        width={680}
        confirmLoading={extracting}
        okText="入队抽取任务"
        onCancel={() => setExtractOpen(false)}
        onOk={() => void submitExtract()}
      >
        {config && !config.enabled ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            title="当前未开启图谱抽取"
            description={config.auto_extract_note || '启用后复用模型管理默认模型，抽取结果须提供可回查原文证据并等待人工审核。'}
          />
        ) : (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            title={`当前配置：${config?.provider || '模型管理默认供应商'} / ${config?.model || '默认模型'}`}
            description="抽取结果仅写入草稿候选（source_kind=ai_extracted，未锁定），每条候选必须附可回查原文证据；人工编辑自动锁定后重跑不覆盖。"
          />
        )}
        <Form form={extractForm} layout="vertical">
          <Form.Item name="instructions" label="抽取说明（可选）">
            <Input.TextArea rows={3} placeholder="如：从指定教材章节抽取物理知识点与前置关系" />
          </Form.Item>
          <Form.Item name="source_asset_ids" label="来源资产 ID（逗号分隔，可选）">
            <Input placeholder="文档资产 ID；留空则抽取场景内已完成加工的文档" />
          </Form.Item>
          <Form.Item name="idempotency_key" label="幂等键（可选，重复提交返回同一任务）">
            <Input maxLength={128} />
          </Form.Item>
          <div className="cq-ops-exam-form-grid">
            <Form.Item name="max_entities" label="最大实体数">
              <InputNumber min={1} max={500} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="max_relations" label="最大关系数">
              <InputNumber min={1} max={1000} style={{ width: '100%' }} />
            </Form.Item>
          </div>
        </Form>
      </Modal>
    </div>
  )
}

function EntityActionButtons({
  entity, canManage, onAction,
}: {
  entity: GraphEntityDetail
  canManage: boolean
  onAction: (entityId: string, action: string, okText: string, reason: string) => Promise<void>
}) {
  if (entity.status === 'merged') return <span className="cq-ops-muted">已合并实体无可用流转操作</span>
  const buttons: ReactNode[] = []
  const add = (action: string, text: string, danger = false) => {
    buttons.push(
      <SensitiveAction
        key={action}
        buttonText={text}
        title={`${text}「${entity.name}」`}
        description="操作将写入审核留痕与操作审计；发布/归档需要再验证当前密码。"
        danger={danger}
        disabled={!canManage}
        onConfirm={(reason) => onAction(entity.id, action, text, reason)}
      />,
    )
  }
  if (entity.status === 'draft') add('submit_review', '提交审核')
  if (entity.status === 'pending_review') {
    add('approve', '审核通过')
    add('reject', '驳回', true)
  }
  if (entity.status === 'ready' && entity.review_status === 'approved') add('publish', '发布')
  if (entity.status !== 'archived') add('archive', '归档', true)
  if (!buttons.length) return <span className="cq-ops-muted">当前状态无可用流转操作</span>
  return <Space wrap>{buttons}</Space>
}

function RelationActionButtons({
  relation, canManage, onAction,
}: {
  relation: GraphRelationDetail
  canManage: boolean
  onAction: (relationId: string, action: string, okText: string, reason: string) => Promise<void>
}) {
  const buttons: ReactNode[] = []
  const add = (action: string, text: string, danger = false) => {
    buttons.push(
      <SensitiveAction
        key={action}
        buttonText={text}
        title={`${text}关系`}
        description="操作将写入审核留痕与操作审计；发布/归档需要再验证当前密码。"
        danger={danger}
        disabled={!canManage}
        onConfirm={(reason) => onAction(relation.id, action, text, reason)}
      />,
    )
  }
  if (relation.status === 'draft') add('submit_review', '提交审核')
  if (relation.status === 'pending_review') {
    add('approve', '审核通过')
    add('reject', '驳回', true)
  }
  if (relation.status === 'ready' && relation.review_status === 'approved') add('publish', '发布')
  if (relation.status !== 'archived') add('archive', '归档', true)
  if (!buttons.length) return <span className="cq-ops-muted">当前状态无可用流转操作</span>
  return <Space wrap>{buttons}</Space>
}

function EvidenceTable({ evidence }: { evidence: GraphEvidence[] }) {
  return (
    <Table<GraphEvidence>
      rowKey="id"
      size="small"
      pagination={false}
      dataSource={evidence}
      locale={{ emptyText: <EmptyState description="暂无来源证据" /> }}
      columns={[
        {
          title: '来源资产',
          key: 'source',
          width: 140,
          render: (_v, row) => (
            <div className="cq-ops-stack-tight">
              <span>{SOURCE_KIND_LABEL[row.source_type] ?? row.source_type}</span>
              <span className="cq-ops-muted">{row.source_asset_id || '—'}</span>
            </div>
          ),
        },
        {
          title: '定位',
          key: 'loc',
          width: 150,
          render: (_v, row) => (
            <div className="cq-ops-stack-tight">
              <span>{row.locator || '—'}</span>
              <span className="cq-ops-muted">
                {row.page_start ? `第 ${row.page_start} 页` : '—'}
                {row.chapter_path ? ` · ${row.chapter_path}` : ''}
              </span>
            </div>
          ),
        },
        {
          title: '证据原文',
          dataIndex: 'quote',
          render: (value: string, row) => (
            <div className="cq-ops-stack-tight">
              <span className="cq-ops-exam-stem">{value || '—'}</span>
              <span className="cq-ops-muted">
                抽取器：{row.extractor || '—'}（{row.extractor_version || '—'}）· 置信度 {row.confidence}
              </span>
            </div>
          ),
        },
        {
          title: '时间',
          dataIndex: 'created_at',
          width: 160,
          render: (value: string) => formatDateTime(value),
        },
      ]}
    />
  )
}

function ReviewTable({ reviews }: { reviews: GraphReview[] }) {
  return (
    <Table<GraphReview>
      rowKey="id"
      size="small"
      pagination={false}
      dataSource={reviews}
      locale={{ emptyText: <EmptyState description="暂无审核与操作记录" /> }}
      columns={[
        { title: '动作', dataIndex: 'action', width: 120 },
        { title: '状态', dataIndex: 'status', width: 110 },
        { title: '操作人', dataIndex: 'reviewer', width: 150 },
        { title: '原因', dataIndex: 'reason' },
        { title: '时间', dataIndex: 'created_at', width: 160, render: (value: string) => formatDateTime(value) },
      ]}
    />
  )
}
