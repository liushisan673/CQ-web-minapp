import { useCallback, useEffect, useMemo, useRef, useState, type Key, type ReactNode } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Drawer,
  Form,
  Input,
  Modal,
  Pagination,
  Segmented,
  Select,
  Space,
  Table,
  Tag,
  Tree,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined, SettingOutlined, SyncOutlined, UploadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type ImageFacets,
  type ImageProcessingConfig,
  type KnowledgeImageAsset,
  type KnowledgeImageDetail,
  type KnowledgeSceneDocumentSummary,
  type KnowledgeBase,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

export const IMAGE_TYPE_LABEL: Record<string, string> = {
  unclassified: '未分类',
  textbook_figure: '教材插图',
  chart: '图表',
  formula: '公式图',
  object_photo: '实物图',
  diagram: '示意图',
  exam_figure: '题图',
  other: '其他',
}

const IMAGE_TYPE_OPTIONS = Object.entries(IMAGE_TYPE_LABEL).map(([value, label]) => ({ value, label }))

const SOURCE_LABEL: Record<string, string> = {
  manual_upload: '人工上传',
  docx_extract: 'DOCX 教材提取',
  pdf_extract: 'PDF 提取',
  extracted: '解析提取',
  ai_generated: 'AI 生成',
  import: '导入',
}

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿', pending_review: '待审核', ready: '可用', published: '已发布', archived: '已归档',
}
const REVIEW_LABEL: Record<string, string> = {
  none: '未审核', pending: '待审核', approved: '已通过', rejected: '已驳回',
}

type TreeDataNode = { title: ReactNode; key: string; children?: TreeDataNode[] }
type FacetNode = { name: string; count: number; children?: FacetNode[] }

function statusTag(status: string) {
  const color = status === 'published' ? 'green' : status === 'ready' ? 'cyan'
    : status === 'pending_review' ? 'orange' : status === 'archived' ? 'default' : 'blue'
  return <Tag color={color}>{STATUS_LABEL[status] ?? status}</Tag>
}

function reviewTag(status: string) {
  const color = status === 'approved' ? 'green' : status === 'rejected' ? 'red'
    : status === 'pending' ? 'orange' : 'default'
  return <Tag color={color}>{REVIEW_LABEL[status] ?? status}</Tag>
}

function sizeLabel(bytes: number) {
  const value = Number(bytes || 0)
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / 1024 / 1024).toFixed(2)} MB`
}

function facetTreeNodes(nodes: FacetNode[], parentKey = '', depth = 0): TreeDataNode[] {
  return nodes.map((node) => {
    const prefixKey = parentKey ? `${parentKey}|${node.name}` : node.name
    return {
      key: `${depth}|${prefixKey}`,
      title: (
        <span>
          {node.name}
          <span className="cq-ops-muted" style={{ marginLeft: 6 }}>({node.count})</span>
        </span>
      ),
      children: node.children?.length ? facetTreeNodes(node.children, prefixKey, depth + 1) : undefined,
    }
  })
}

export default function SceneImages({
  sceneId, bases = [], baseId,
}: { sceneId: string; bases?: KnowledgeBase[]; baseId?: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')

  const [selectedBaseId, setSelectedBaseId] = useState<string | null>(baseId ?? null)
  const activeBaseId = baseId || (selectedBaseId === '__all__' ? '' : selectedBaseId || bases[0]?.id || '')
  const activeBase = bases.find((base) => base.id === activeBaseId)
  const canManageBase = canManage && Boolean(activeBaseId) && activeBase?.status === 'active'
  const [items, setItems] = useState<KnowledgeImageAsset[]>([])
  const imageLoadRequestId = useRef(0)
  const facetLoadRequestId = useRef(0)
  const detailRequestId = useRef(0)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [facets, setFacets] = useState<ImageFacets | null>(null)
  const [docs, setDocs] = useState<KnowledgeSceneDocumentSummary[]>([])
  const [viewMode, setViewMode] = useState<'wall' | 'list'>('wall')
  const [offset, setOffset] = useState(0)
  const pageSize = 24
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [filters, setFilters] = useState({
    q: '', image_type: '', stage: '', grade: '', subject: '', textbook_version: '',
    source_type: '', status: '', review_status: '', document_id: '',
  })
  const [qInput, setQInput] = useState('')

  const [uploadOpen, setUploadOpen] = useState(false)
  const [uploadForm] = Form.useForm()
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [uploading, setUploading] = useState(false)

  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<KnowledgeImageDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  const [editOpen, setEditOpen] = useState(false)
  const [editForm] = Form.useForm()
  const [savingEdit, setSavingEdit] = useState(false)

  const [configOpen, setConfigOpen] = useState(false)
  const [config, setConfig] = useState<ImageProcessingConfig | null>(null)
  const [configForm] = Form.useForm()
  const [savingConfig, setSavingConfig] = useState(false)

  const [extractOpen, setExtractOpen] = useState(false)
  const [extractForm] = Form.useForm()
  const [extracting, setExtracting] = useState(false)

  const loadImages = useCallback(async () => {
    const requestId = ++imageLoadRequestId.current
    setLoading(true)
    try {
      const params: Record<string, string | number | undefined> = {
        limit: pageSize,
        offset,
        knowledge_base_id: activeBaseId || undefined,
      }
      for (const key of [
        'q', 'image_type', 'stage', 'grade', 'subject', 'textbook_version',
        'source_type', 'status', 'review_status', 'document_id',
      ] as const) {
        const value = filters[key]
        if (value) params[key] = value
      }
      const data = await knowledgeApi.listImages(sceneId, params)
      if (requestId !== imageLoadRequestId.current) return
      setItems(data.items ?? [])
      setTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      if (requestId === imageLoadRequestId.current) message.error(errorMessage(err, '加载图片素材失败'))
    } finally {
      if (requestId === imageLoadRequestId.current) setLoading(false)
    }
  }, [sceneId, filters, offset, activeBaseId, message])

  const loadFacets = useCallback(async () => {
    const requestId = ++facetLoadRequestId.current
    try {
      const [facetData, docData] = await Promise.all([
        knowledgeApi.getImageFacets(sceneId, activeBaseId),
        knowledgeApi.listSceneDocuments(sceneId, {
          limit: 200, knowledge_base_id: activeBaseId || undefined,
        }),
      ])
      if (requestId !== facetLoadRequestId.current) return
      setFacets(facetData)
      setDocs(docData.items ?? [])
    } catch {
      // 参考数据失败不阻塞主列表
    }
  }, [sceneId, activeBaseId])

  useEffect(() => {
    if (baseId) setSelectedBaseId(baseId)
    else if (selectedBaseId === null && bases.length) setSelectedBaseId(bases[0].id)
  }, [baseId, bases, selectedBaseId])
  useEffect(() => {
    // 知识库切换后立即清空旧素材，并让前一个知识库的在途响应失效。
    imageLoadRequestId.current += 1
    facetLoadRequestId.current += 1
    detailRequestId.current += 1
    setItems([])
    setTotal(0)
    setFacets(null)
    setDocs([])
    setSelectedIds([])
    setDetail(null)
    setDetailOpen(false)
  }, [activeBaseId])
  useEffect(() => { void loadImages() }, [loadImages])
  useEffect(() => { void loadFacets() }, [loadFacets])
  useEffect(() => { setOffset(0); setSelectedIds([]) }, [filters])

  const treeData = useMemo(() => facetTreeNodes(facets?.hierarchy ?? []), [facets])

  function onSelectTree(keys: Key[]) {
    const key = String(keys[0] || '')
    if (!key) {
      setFilters((prev) => ({ ...prev, stage: '', grade: '', subject: '', textbook_version: '' }))
      return
    }
    const parts = key.split('|')
    const depth = Number(parts[0] || 0)
    const names = parts.slice(1)
    setFilters((prev) => ({
      ...prev,
      stage: names[0] || '',
      grade: depth >= 1 ? (names[1] || '') : '',
      subject: depth >= 2 ? (names[2] || '') : '',
      textbook_version: depth >= 3 ? (names[3] || '') : '',
    }))
  }

  function toggleSelected(imageId: string, checked: boolean) {
    setSelectedIds((prev) => {
      if (checked) return prev.includes(imageId) ? prev : [...prev, imageId]
      return prev.filter((id) => id !== imageId)
    })
  }

  function togglePageSelection(checked: boolean) {
    if (checked) {
      setSelectedIds((prev) => Array.from(new Set([...prev, ...items.map((item) => item.id)])))
    } else {
      const pageIds = new Set(items.map((item) => item.id))
      setSelectedIds((prev) => prev.filter((id) => !pageIds.has(id)))
    }
  }

  async function loadDetail(imageId: string, open = true) {
    const requestId = ++detailRequestId.current
    if (open) {
      setDetailOpen(true)
    }
    setDetailLoading(true)
    try {
      const listed = items.find((item) => item.id === imageId)
      const data = await knowledgeApi.getImage(sceneId, imageId, listed?.knowledge_base_id ?? activeBaseId)
      if (requestId !== detailRequestId.current) return
      setDetail(data)
    } catch (err) {
      if (requestId === detailRequestId.current) message.error(errorMessage(err, '加载图片详情失败'))
    } finally {
      if (requestId === detailRequestId.current) setDetailLoading(false)
    }
  }

  function openEdit(target: KnowledgeImageDetail | KnowledgeImageAsset) {
    editForm.setFieldsValue({
      title: target.title,
      description: target.description,
      image_type: target.image_type,
      stage: target.stage,
      grade: target.grade,
      subject: target.subject,
      textbook_version: target.textbook_version,
      chapter_path: target.chapter_path,
      knowledge_points: (target.knowledge_points || []).join('，'),
      tags: (target.tags || []).join('，'),
      ocr_text: target.ocr_text,
      license_type: target.license_type,
      source_note: target.source_note,
    })
    setEditOpen(true)
  }

  async function submitEdit() {
    if (!detail) return
    let values
    try { values = await editForm.validateFields() } catch { return }
    setSavingEdit(true)
    try {
      const updated = await knowledgeApi.updateImage(sceneId, detail.id, {
        title: values.title,
        description: values.description || '',
        image_type: values.image_type,
        stage: values.stage || '',
        grade: values.grade || '',
        subject: values.subject || '',
        textbook_version: values.textbook_version || '',
        chapter_path: values.chapter_path || '',
        knowledge_points: values.knowledge_points || '',
        tags: values.tags || '',
        ocr_text: values.ocr_text || '',
        license_type: values.license_type || '',
        source_note: values.source_note || '',
      }, detail.knowledge_base_id ?? activeBaseId)
      setDetail(updated)
      setEditOpen(false)
      message.success('图片元数据已更新')
      await Promise.all([loadImages(), loadFacets()])
    } catch (err) {
      message.error(errorMessage(err, '更新图片元数据失败'))
    } finally {
      setSavingEdit(false)
    }
  }

  async function runSingleAction(target: KnowledgeImageAsset, action: string, okText: string) {
    try {
      await knowledgeApi.imageAction(sceneId, target.id, { action }, `${IMAGE_TYPE_LABEL[target.image_type] ?? '图片'}：${okText}`, target.knowledge_base_id ?? activeBaseId)
      message.success(okText)
      await Promise.all([loadImages(), loadFacets()])
      if (detailOpen && detail?.id === target.id) await loadDetail(target.id, false)
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  async function runBatchAction(action: string, okText: string, reason: string) {
    if (!selectedIds.length) return
    try {
      const result = await knowledgeApi.batchReviewImages(sceneId, {
        image_ids: selectedIds, action, knowledge_base_id: activeBaseId,
      }, reason)
      message.success(`${okText}完成：成功 ${result.succeeded} 张，失败 ${result.failed} 张`)
      setSelectedIds([])
      await Promise.all([loadImages(), loadFacets()])
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  async function submitUpload() {
    let values
    try { values = await uploadForm.validateFields() } catch { return }
    if (!activeBaseId) {
      message.warning('请先选择一个知识库，历史未归属资产仅支持查看')
      return
    }
    if (!uploadFile) {
      message.warning('请选择要上传的图片文件')
      return
    }
    setUploading(true)
    try {
      const result = await knowledgeApi.uploadImage(sceneId, {
        file: uploadFile,
        title: values.title || '',
        description: values.description || '',
        image_type: values.image_type || 'unclassified',
        stage: values.stage || '',
        grade: values.grade || '',
        subject: values.subject || '',
        textbook_version: values.textbook_version || '',
        chapter_path: values.chapter_path || '',
        knowledge_points: values.knowledge_points || '',
        tags: values.tags || '',
        license_type: values.license_type || '',
        source_note: values.source_note || '',
        knowledge_base_id: activeBaseId,
      })
      if (result.deduplicated) {
        message.success('检测到相同图片（sha256 去重），已复用已有图片资产并追加来源记录')
      } else {
        message.success('图片已上传（草稿）')
      }
      setUploadOpen(false)
      setUploadFile(null)
      uploadForm.resetFields()
      await Promise.all([loadImages(), loadFacets()])
    } catch (err) {
      message.error(errorMessage(err, '上传图片失败'))
    } finally {
      setUploading(false)
    }
  }

  async function openConfig() {
    try {
      const cfg = await knowledgeApi.getImageConfig()
      setConfig(cfg)
      configForm.setFieldsValue({
        ocr_enabled: cfg.ocr_enabled,
        description_enabled: cfg.description_enabled,
        classify_enabled: cfg.classify_enabled,
        provider: cfg.provider,
        model: cfg.model,
        reason: '',
      })
      setConfigOpen(true)
    } catch (err) {
      message.error(errorMessage(err, '加载图片处理配置失败'))
    }
  }

  async function submitConfig() {
    let values
    try { values = await configForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写配置变更原因')
      return
    }
    setSavingConfig(true)
    try {
      const updated = await knowledgeApi.putImageConfig({
        ocr_enabled: Boolean(values.ocr_enabled),
        description_enabled: Boolean(values.description_enabled),
        classify_enabled: Boolean(values.classify_enabled),
        provider: values.provider || '',
        model: values.model || '',
      }, reason)
      setConfig(updated)
      setConfigOpen(false)
      message.success('图片处理配置已保存')
    } catch (err) {
      message.error(errorMessage(err, '保存图片处理配置失败'))
    } finally {
      setSavingConfig(false)
    }
  }

  async function submitExtract() {
    let values
    try { values = await extractForm.validateFields() } catch { return }
    setExtracting(true)
    try {
      const result = await knowledgeApi.extractDocumentImages(sceneId, values.document_id)
      message.success(`图片抽取任务已入队（job ${result.job_id.slice(0, 10)}…），完成后刷新查看`)
      setExtractOpen(false)
      extractForm.resetFields()
    } catch (err) {
      message.error(errorMessage(err, '发起图片抽取失败'))
    } finally {
      setExtracting(false)
    }
  }

  async function triggerProcess(target: KnowledgeImageAsset) {
    try {
      await knowledgeApi.processImage(sceneId, target.id, target.knowledge_base_id ?? activeBaseId)
      message.success('图片处理任务已入队（OCR/描述/分类按配置执行），完成后刷新查看')
    } catch (err) {
      message.error(errorMessage(err, '发起图片处理失败'))
    }
  }

  const activeFilters = Object.entries(filters).filter(([, value]) => Boolean(value))
  const docOptions = docs.map((doc) => ({ value: doc.id, label: `${doc.file_name}（${doc.status}）` }))

  const columns: ColumnsType<KnowledgeImageAsset> = [
    {
      title: '预览',
      key: 'preview',
      width: 86,
      render: (_v, r) => (
        <img
          src={r.content_url || knowledgeApi.imageContentUrl(sceneId, r.id, r.knowledge_base_id ?? '')}
          alt={r.title}
          className="cq-ops-image-thumb"
          loading="lazy"
          onClick={() => void loadDetail(r.id)}
        />
      ),
    },
    {
      title: '图片',
      key: 'title',
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <span>{r.title || r.file_name}</span>
          <span className="cq-ops-muted">
            {r.width}×{r.height} · {sizeLabel(r.file_size)}
            {r.caption ? ` · ${r.caption}` : ''}
          </span>
        </div>
      ),
    },
    {
      title: '类型',
      dataIndex: 'image_type',
      width: 110,
      render: (v: string) => <Tag>{IMAGE_TYPE_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '归属',
      key: 'path',
      width: 220,
      render: (_v, r) => {
        const parts = [r.stage, r.grade, r.subject, r.textbook_version].filter(Boolean)
        return parts.length ? <span>{parts.join(' / ')}</span> : <span className="cq-ops-muted">未填写</span>
      },
    },
    {
      title: '来源',
      dataIndex: 'source_type',
      width: 130,
      render: (v: string) => SOURCE_LABEL[v] ?? v,
    },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_v, r) => <Space size={4}>{statusTag(r.status)}{reviewTag(r.review_status)}</Space>,
    },
    { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      render: (_v, r) => <Button size="small" onClick={() => void loadDetail(r.id)}>详情</Button>,
    },
  ]

  const pageAllSelected = items.length > 0 && items.every((item) => selectedIds.includes(item.id))

  return (
    <div className="cq-ops-stack">
      <div className="cq-ops-stat-grid">
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">图片总数</span><strong>{facets?.totals.images ?? 0}</strong></div></Card>
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">已发布</span><strong>{facets?.totals.published ?? 0}</strong></div></Card>
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">教材提取</span><strong>{facets?.totals.extracted ?? 0}</strong></div></Card>
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">占用存储</span><strong>{sizeLabel(facets?.totals.total_size ?? 0)}</strong></div></Card>
      </div>
      <Alert
        type="info"
        showIcon
        title="图片二进制存 KnowledgeStorage（Local/MinIO/OSS），数据库仅存元数据与sha256引用"
        description="相同图片（场景内 sha256）自动去重复用，不同来源/文档/页码追加来源记录；DOCX 教材解析产出的图片由后台任务自动登记为图片资产，保留文档/版本/页码/章节/图注来源。"
      />
      <div className="cq-ops-asset-layout">
        <Card
          title="分类目录（按图片元数据派生）"
          extra={<Button size="small" icon={<ReloadOutlined />} onClick={() => { void loadFacets(); void loadImages() }}>刷新</Button>}
        >
          {treeData.length > 0 ? (
            <Tree
              treeData={treeData}
              defaultExpandAll
              onSelect={onSelectTree}
            />
          ) : (
            <EmptyState title="暂无图片分类" description="上传图片或为图片填写学段/年级/学科/教材版本后，将在此派生目录。" />
          )}
          <div className="cq-ops-stack" style={{ marginTop: 14 }}>
            <Button onClick={() => setFilters((prev) => ({ ...prev, stage: '', grade: '', subject: '', textbook_version: '' }))}>
              清除目录筛选
            </Button>
            <span className="cq-ops-muted">另可按图片类型/来源/状态/关键词检索；目录仅作为图片元数据派生视图，不改变图片归属。</span>
          </div>
        </Card>
        <div className="cq-ops-stack">
          <Card
            title="图片素材"
            extra={
              <Space wrap>
                {!baseId && (
                  <Select
                    size="small"
                    value={selectedBaseId ?? bases[0]?.id}
                    options={[
                      { value: '__all__', label: '全部知识库（历史资产只读）' },
                      ...bases.map((base) => ({ value: base.id, label: base.status === 'active' ? base.name : `${base.name}（已停用）` })),
                    ]}
                    onChange={(value) => setSelectedBaseId(value)}
                    style={{ minWidth: 190 }}
                    placeholder="选择知识库"
                  />
                )}
                <Segmented
                  value={viewMode}
                  options={[{ value: 'wall', label: '图片墙' }, { value: 'list', label: '列表' }]}
                  onChange={(value) => setViewMode(value as 'wall' | 'list')}
                />
                <Button icon={<SettingOutlined />} onClick={() => void openConfig()}>处理配置</Button>
                {canManageBase && (
                  <>
                    <Button icon={<SyncOutlined />} onClick={() => setExtractOpen(true)}>从文档抽取</Button>
                    <Button icon={<PlusOutlined />} type="primary" disabled={!activeBaseId} onClick={() => { uploadForm.resetFields(); uploadForm.setFieldsValue({ image_type: 'unclassified' }); setUploadFile(null); setUploadOpen(true) }}>
                      上传图片
                    </Button>
                  </>
                )}
              </Space>
            }
          >
            <div className="cq-ops-filter-bar" style={{ marginBottom: 14 }}>
              <div className="cq-ops-filter-item">
                <span>关键词</span>
                <Input
                  allowClear
                  placeholder="标题/说明/图注/OCR/标签"
                  value={qInput}
                  onChange={(e) => setQInput(e.target.value)}
                  onPressEnter={() => setFilters((prev) => ({ ...prev, q: qInput.trim() }))}
                  style={{ width: 200 }}
                />
              </div>
              <div className="cq-ops-filter-item">
                <span>类型</span>
                <Select
                  allowClear
                  placeholder="全部类型"
                  value={filters.image_type || undefined}
                  options={IMAGE_TYPE_OPTIONS}
                  onChange={(value) => setFilters((prev) => ({ ...prev, image_type: value || '' }))}
                  style={{ width: 130 }}
                />
              </div>
              <div className="cq-ops-filter-item">
                <span>来源</span>
                <Select
                  allowClear
                  placeholder="全部来源"
                  value={filters.source_type || undefined}
                  options={Object.entries(SOURCE_LABEL).map(([value, label]) => ({ value, label }))}
                  onChange={(value) => setFilters((prev) => ({ ...prev, source_type: value || '' }))}
                  style={{ width: 130 }}
                />
              </div>
              <div className="cq-ops-filter-item">
                <span>状态</span>
                <Select
                  allowClear
                  placeholder="全部状态"
                  value={filters.status || undefined}
                  options={Object.entries(STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                  onChange={(value) => setFilters((prev) => ({ ...prev, status: value || '' }))}
                  style={{ width: 110 }}
                />
              </div>
              <div className="cq-ops-filter-item">
                <span>审核</span>
                <Select
                  allowClear
                  placeholder="全部审核"
                  value={filters.review_status || undefined}
                  options={Object.entries(REVIEW_LABEL).map(([value, label]) => ({ value, label }))}
                  onChange={(value) => setFilters((prev) => ({ ...prev, review_status: value || '' }))}
                  style={{ width: 110 }}
                />
              </div>
              <Button onClick={() => setFilters((prev) => ({ ...prev, q: qInput.trim() }))}>搜索</Button>
              <Button
                onClick={() => {
                  setQInput('')
                  setFilters({
                    q: '', image_type: '', stage: '', grade: '', subject: '', textbook_version: '',
                    source_type: '', status: '', review_status: '', document_id: '',
                  })
                }}
              >
                重置
              </Button>
            </div>
            {!activeBaseId && (
              <Alert
                type="info"
                showIcon
                message="当前为跨知识库总览，仅支持查看"
                description="选择一个具体知识库后，才能上传、编辑、抽取、审核和发布图片素材。"
                style={{ marginBottom: 12 }}
              />
            )}
            {activeBaseId && activeBase?.status !== 'active' && (
              <Alert
                type="warning"
                showIcon
                message="当前知识库已停用，图片素材仅支持查看"
                style={{ marginBottom: 12 }}
              />
            )}
            {activeFilters.length > 0 && (
              <div className="cq-ops-tag-list" style={{ marginBottom: 12 }}>
                {activeFilters.map(([key, value]) => (
                  <Tag key={key} closable onClose={() => setFilters((prev) => ({ ...prev, [key]: '' }))}>
                    {key}: {value}
                  </Tag>
                ))}
              </div>
            )}
            {canManageBase && selectedIds.length > 0 && (
              <div className="cq-ops-filter-bar" style={{ marginBottom: 12 }}>
                <span>已选择 {selectedIds.length} 张</span>
                <Button size="small" onClick={() => setSelectedIds([])}>清空选择</Button>
                <SensitiveAction
                  size="small"
                  buttonText="批量提交审核"
                  title="批量提交图片审核"
                  description="将选中图片提交为待审核状态。"
                  onConfirm={(reason) => runBatchAction('submit_review', '批量提交审核', reason)}
                />
                <SensitiveAction
                  size="small"
                  buttonText="批量审核通过"
                  title="批量审核通过图片"
                  description="仅待审核图片可通过，其他状态会逐条返回失败。"
                  onConfirm={(reason) => runBatchAction('approve', '批量审核通过', reason)}
                />
                <SensitiveAction
                  size="small"
                  danger
                  buttonText="批量驳回"
                  title="批量驳回图片"
                  description="驳回后图片回到草稿状态。"
                  onConfirm={(reason) => runBatchAction('reject', '批量驳回', reason)}
                />
                <SensitiveAction
                  size="small"
                  type="primary"
                  buttonText="批量发布"
                  title="批量发布图片"
                  description="需图片已审核通过；发布后可用于智能体调用（WP17 工具接入）。"
                  onConfirm={(reason) => runBatchAction('publish', '批量发布', reason)}
                />
                <SensitiveAction
                  size="small"
                  danger
                  buttonText="批量归档"
                  title="批量归档图片"
                  description="归档后不再参与智能体检索/调用。"
                  onConfirm={(reason) => runBatchAction('archive', '批量归档', reason)}
                />
              </div>
            )}
            {items.length === 0 && !loading ? (
              <EmptyState
                title="暂无图片素材"
                description={canManageBase ? '可上传图片，或从当前知识库文档中抽取图片素材。' : '当前为跨知识库总览或未选择知识库，仅支持查看图片。'}
              />
            ) : viewMode === 'wall' ? (
              <div className="cq-ops-stack">
                <div className="cq-ops-row">
                  <Checkbox
                    checked={pageAllSelected}
                    onChange={(e) => togglePageSelection(e.target.checked)}
                  >
                    全选本页
                  </Checkbox>
                  <span className="cq-ops-muted">共 {total} 张，当前第 {Math.floor(offset / pageSize) + 1} 页</span>
                </div>
                <div className="cq-ops-image-grid">
                  {items.map((item) => (
                    <div key={item.id} className="cq-ops-image-card">
                      <div className="cq-ops-image-card-cover">
                        {canManageBase && (
                          <Checkbox
                            className="cq-ops-image-card-check"
                            checked={selectedIds.includes(item.id)}
                            onChange={(e) => toggleSelected(item.id, e.target.checked)}
                          />
                        )}
                        <img
                          src={item.content_url || knowledgeApi.imageContentUrl(sceneId, item.id, item.knowledge_base_id ?? '')}
                          alt={item.title}
                          loading="lazy"
                          onClick={() => void loadDetail(item.id)}
                        />
                      </div>
                      <div className="cq-ops-image-card-body">
                        <div className="cq-ops-row" style={{ justifyContent: 'space-between' }}>
                          <strong className="cq-ops-image-card-title">{item.title || item.file_name}</strong>
                          <Tag>{IMAGE_TYPE_LABEL[item.image_type] ?? item.image_type}</Tag>
                        </div>
                        <span className="cq-ops-muted">
                          {item.width}×{item.height} · {sizeLabel(item.file_size)} · {SOURCE_LABEL[item.source_type] ?? item.source_type}
                        </span>
                        <div className="cq-ops-row" style={{ justifyContent: 'space-between' }}>
                          <Space size={4}>{statusTag(item.status)}{reviewTag(item.review_status)}</Space>
                          <Button size="small" onClick={() => void loadDetail(item.id)}>详情</Button>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
                <Pagination
                  current={Math.floor(offset / pageSize) + 1}
                  pageSize={pageSize}
                  total={total}
                  showSizeChanger={false}
                  onChange={(page) => setOffset((page - 1) * pageSize)}
                />
              </div>
            ) : (
              <Table<KnowledgeImageAsset>
                rowKey="id"
                loading={loading}
                dataSource={items}
                columns={columns}
                rowSelection={canManageBase ? {
                  selectedRowKeys: selectedIds,
                  onChange: (keys) => setSelectedIds(keys.map(String)),
                } : undefined}
                pagination={false}
                scroll={{ x: 1100 }}
              />
            )}
            {viewMode === 'list' && (
              <Pagination
                style={{ marginTop: 12, textAlign: 'right' }}
                current={Math.floor(offset / pageSize) + 1}
                pageSize={pageSize}
                total={total}
                showSizeChanger={false}
                onChange={(page) => setOffset((page - 1) * pageSize)}
              />
            )}
          </Card>
        </div>
      </div>

      <Modal
        open={uploadOpen}
        title="上传图片素材"
        width={700}
        onCancel={() => setUploadOpen(false)}
        onOk={() => void submitUpload()}
        confirmLoading={uploading}
        okText="上传"
      >
        <Form form={uploadForm} layout="vertical" initialValues={{ image_type: 'unclassified' }}>
          <Form.Item label="图片文件" required>
            <Upload
              maxCount={1}
              accept=".png,.jpg,.jpeg,.gif,.webp,.bmp,image/*"
              beforeUpload={(file) => { setUploadFile(file); return false }}
              onRemove={() => setUploadFile(null)}
            >
              <Button icon={<UploadOutlined />}>选择图片</Button>
            </Upload>
            <div className="cq-ops-form-hint">支持 png/jpg/jpeg/gif/webp/bmp，默认上限 20MB；相同 sha256 自动去重并追加来源。</div>
          </Form.Item>
          <Form.Item name="title" label="图片标题"><Input maxLength={200} placeholder="留空使用文件名" /></Form.Item>
          <Form.Item name="description" label="描述（供智能体检索/配图参考）"><Input.TextArea rows={2} maxLength={2000} /></Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="image_type" label="图片类型" style={{ width: 180 }}>
              <Select options={IMAGE_TYPE_OPTIONS} />
            </Form.Item>
            <Form.Item name="stage" label="学段" style={{ width: 140 }}><Input placeholder="初中 / 高中" /></Form.Item>
            <Form.Item name="grade" label="年级" style={{ width: 160 }}><Input placeholder="初中二年级" /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="subject" label="学科" style={{ width: 140 }}><Input placeholder="物理" /></Form.Item>
            <Form.Item name="textbook_version" label="教材版本" style={{ width: 240 }}><Input placeholder="人教版八年级物理" /></Form.Item>
          </Space>
          <Form.Item name="chapter_path" label="章节路径"><Input maxLength={500} placeholder="第一章 力学 > 第一节 力的概念" /></Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="knowledge_points" label="知识点（逗号分隔）"><Input style={{ width: 280 }} placeholder="力的合成，受力分析" /></Form.Item>
            <Form.Item name="tags" label="标签（逗号分隔）"><Input style={{ width: 280 }} placeholder="力学，示意图" /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="license_type" label="版权/授权类型"><Input style={{ width: 240 }} placeholder="内部教材 / 已授权 / 自建" /></Form.Item>
            <Form.Item name="source_note" label="来源备注"><Input style={{ width: 300 }} /></Form.Item>
          </Space>
        </Form>
      </Modal>

      <Modal
        open={editOpen}
        title="编辑图片元数据"
        width={700}
        onCancel={() => setEditOpen(false)}
        onOk={() => void submitEdit()}
        confirmLoading={savingEdit}
        okText="保存"
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="title" label="图片标题" rules={[{ required: true, message: '请输入标题' }]}>
            <Input maxLength={200} />
          </Form.Item>
          <Form.Item name="description" label="描述"><Input.TextArea rows={2} maxLength={2000} /></Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="image_type" label="图片类型" style={{ width: 180 }}>
              <Select options={IMAGE_TYPE_OPTIONS} />
            </Form.Item>
            <Form.Item name="stage" label="学段" style={{ width: 140 }}><Input /></Form.Item>
            <Form.Item name="grade" label="年级" style={{ width: 160 }}><Input /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="subject" label="学科" style={{ width: 140 }}><Input /></Form.Item>
            <Form.Item name="textbook_version" label="教材版本" style={{ width: 240 }}><Input /></Form.Item>
          </Space>
          <Form.Item name="chapter_path" label="章节路径"><Input maxLength={500} /></Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="knowledge_points" label="知识点（逗号分隔）"><Input style={{ width: 280 }} /></Form.Item>
            <Form.Item name="tags" label="标签（逗号分隔）"><Input style={{ width: 280 }} /></Form.Item>
          </Space>
          <Form.Item name="ocr_text" label="OCR 文本（可手动修正）"><Input.TextArea rows={3} maxLength={10000} /></Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="license_type" label="版权/授权类型"><Input style={{ width: 240 }} /></Form.Item>
            <Form.Item name="source_note" label="来源备注"><Input style={{ width: 300 }} /></Form.Item>
          </Space>
        </Form>
      </Modal>

      <Modal
        open={configOpen}
        title="图片处理配置（OCR / 描述 / 分类）"
        width={560}
        onCancel={() => setConfigOpen(false)}
        onOk={() => void submitConfig()}
        confirmLoading={savingConfig}
        okText="保存配置"
      >
        <Form form={configForm} layout="vertical">
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 14 }}
            title="未配置/未接入能力不会伪造结果"
            description="DOCX 教材图片在解析阶段已按解析配置决定是否 OCR；本配置控制人工上传/重新处理的 OCR 与外部图片描述/分类开关。外部描述/分类需提供 provider 与 model，当前适配器未接入时会记录 not_configured/not_integrated。"
          />
          <Form.Item name="ocr_enabled" label="启用 OCR 处理（人工上传/重新处理）" valuePropName="checked"><Checkbox /></Form.Item>
          <Form.Item name="description_enabled" label="启用图片语义描述（外部 AI）" valuePropName="checked"><Checkbox /></Form.Item>
          <Form.Item name="classify_enabled" label="启用图片自动分类（外部 AI）" valuePropName="checked"><Checkbox /></Form.Item>
          <Form.Item name="provider" label="外部能力 Provider（可选）"><Input placeholder="未配置则记录 not_configured" /></Form.Item>
          <Form.Item name="model" label="外部能力 Model（可选）"><Input /></Form.Item>
          <Form.Item name="reason" label="变更原因（必填）" rules={[{ required: true, message: '请填写变更原因' }]}>
            <Input maxLength={500} />
          </Form.Item>
          {config?.meta?.updated_at && (
            <div className="cq-ops-muted">
              最近更新：{config.meta.updated_by || '—'} · {formatDateTime(config.meta.updated_at)} {config.meta.updated_reason ? `· ${config.meta.updated_reason}` : ''}
            </div>
          )}
        </Form>
      </Modal>

      <Modal
        open={extractOpen}
        title="从文档抽取图片"
        onCancel={() => setExtractOpen(false)}
        onOk={() => void submitExtract()}
        confirmLoading={extracting}
        okText="发起抽取"
      >
        <Form form={extractForm} layout="vertical">
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            title="抽取任务异步执行"
            description="从文档结构化产物中登记已提取的图片并保留来源；文档入库时会自动入队，此入口用于手动重跑。任务完成后刷新查看。"
          />
          <Form.Item name="document_id" label="选择文档" rules={[{ required: true, message: '请选择文档' }]}>
            <Select showSearch optionFilterProp="label" options={docOptions} placeholder="选择场景内文档" />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        open={detailOpen}
        title={detail ? `图片详情：${detail.title || detail.file_name}` : '图片详情'}
        width={760}
        onClose={() => { setDetailOpen(false); setDetail(null) }}
        loading={detailLoading}
        extra={detail && (
          <Space wrap>
            {canManageBase && (
              <>
                <Button size="small" onClick={() => openEdit(detail)}>编辑元数据</Button>
                <Button size="small" onClick={() => void triggerProcess(detail)}>发起 OCR/描述处理</Button>
                {detail.status === 'draft' && (
                  <SensitiveAction
                    size="small"
                    buttonText="提交审核"
                    title="提交图片审核"
                    description="提交后进入待审核状态，审核通过并发布后才可供智能体使用。"
                    onConfirm={() => runSingleAction(detail, 'submit_review', '已提交审核')}
                  />
                )}
                {detail.status === 'pending_review' && detail.review_status === 'pending' && (
                  <>
                    <SensitiveAction
                      size="small"
                      buttonText="审核通过"
                      title="审核通过图片"
                      description="确认图片内容、来源与版权备注无误。"
                      onConfirm={() => runSingleAction(detail, 'approve', '已审核通过')}
                    />
                    <SensitiveAction
                      size="small"
                      danger
                      buttonText="驳回"
                      title="驳回图片"
                      description="驳回后回到草稿状态。"
                      onConfirm={() => runSingleAction(detail, 'reject', '已驳回')}
                    />
                  </>
                )}
                {detail.status === 'ready' && detail.review_status === 'approved' && (
                  <SensitiveAction
                    size="small"
                    type="primary"
                    buttonText="发布"
                    title="发布图片素材"
                    description="发布后进入可调用图库（WP17 智能体工具按授权/场景/状态检索）。"
                    onConfirm={() => runSingleAction(detail, 'publish', '已发布')}
                  />
                )}
                {detail.status !== 'archived' && (
                  <SensitiveAction
                    size="small"
                    danger
                    buttonText="归档"
                    title="归档图片素材"
                    description="归档后不再参与智能体检索/调用，不可直接恢复发布。"
                    onConfirm={() => runSingleAction(detail, 'archive', '已归档')}
                  />
                )}
              </>
            )}
          </Space>
        )}
      >
        {detail && (
          <div className="cq-ops-stack">
            <div className="cq-ops-image-detail-preview">
              <img
                src={detail.content_url || knowledgeApi.imageContentUrl(sceneId, detail.id, detail.knowledge_base_id ?? '')}
                alt={detail.title}
              />
            </div>
            <Descriptions
              column={2}
              size="small"
              bordered
              items={[
                { key: 'status', label: '状态', children: <Space>{statusTag(detail.status)}{reviewTag(detail.review_status)}</Space> },
                { key: 'type', label: '类型', children: IMAGE_TYPE_LABEL[detail.image_type] ?? detail.image_type },
                { key: 'size', label: '尺寸/大小', children: `${detail.width}×${detail.height} · ${sizeLabel(detail.file_size)}` },
                { key: 'mime', label: 'MIME', children: detail.mime_type },
                { key: 'sha', label: 'SHA-256', span: 2, children: <span className="cq-ops-code">{detail.sha256}</span> },
                { key: 'source', label: '来源方式', children: SOURCE_LABEL[detail.source_type] ?? detail.source_type },
                { key: 'filename', label: '文件名', children: detail.file_name || '—' },
                { key: 'stage', label: '学段/年级', children: `${detail.stage || '—'} / ${detail.grade || '—'}` },
                { key: 'subject', label: '学科/教材', children: `${detail.subject || '—'} / ${detail.textbook_version || '—'}` },
                { key: 'chapter', label: '章节路径', span: 2, children: detail.chapter_path || '—' },
                { key: 'kp', label: '知识点', span: 2, children: detail.knowledge_points.length ? detail.knowledge_points.join('、') : '—' },
                { key: 'tags', label: '标签', span: 2, children: detail.tags.length ? detail.tags.map((t) => <Tag key={t}>{t}</Tag>) : '—' },
                { key: 'desc', label: '描述', span: 2, children: detail.description || '—' },
                { key: 'caption', label: '图注', span: 2, children: detail.caption || '—' },
                { key: 'ocr', label: 'OCR 文本', span: 2, children: detail.ocr_text || '—' },
                { key: 'license', label: '版权/来源备注', span: 2, children: `${detail.license_type || '—'}${detail.source_note ? ` · ${detail.source_note}` : ''}` },
                { key: 'processing', label: '处理状态', span: 2, children: <span className="cq-ops-code">{JSON.stringify((detail.metadata || {}).processing ?? {})}</span> },
              ]}
            />
            <Card size="small" title={`来源追溯（${detail.sources.length}）`}>
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={detail.sources}
                columns={[
                  { title: '来源类型', dataIndex: 'source_type', render: (v: string) => SOURCE_LABEL[v] ?? v },
                  { title: '来源对象', key: 'ref', render: (_v, r) => `${r.source_ref_type || '—'} / ${r.source_ref_id || '—'}` },
                  { title: '页码/章节', key: 'loc', render: (_v, r) => `${r.page_start ? `p${r.page_start}` : '—'}${r.chapter_path ? ` · ${r.chapter_path}` : ''}` },
                  { title: '定位', dataIndex: 'locator' },
                  { title: '抽取器', key: 'ex', render: (_v, r) => `${r.extractor || '—'} ${r.extractor_version || ''}` },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                ]}
              />
            </Card>
            <Card size="small" title={`业务引用与关联（被引用 ${detail.cited_by_count}）`}>
              {detail.relations.length === 0 ? (
                <EmptyState title="暂无业务引用" description="图片可被试题/讲义/标准等通过统一资产关系引用。" />
              ) : (
                <Table
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={detail.relations}
                  columns={[
                    { title: '方向', dataIndex: 'direction', render: (v: string) => (v === 'in' ? '被引用' : '引用') },
                    { title: '关系', dataIndex: 'relation_type' },
                    { title: '关联资产', key: 'asset', render: (_v, r) => r.related_asset ? `${r.related_asset.title}（${r.related_asset.asset_type}）` : '—' },
                    { title: '时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                  ]}
                />
              )}
            </Card>
            <Card size="small" title="审核与操作记录">
              {detail.reviews.length === 0 ? (
                <EmptyState title="暂无审核记录" />
              ) : (
                <Space direction="vertical" style={{ width: '100%' }}>
                  {detail.reviews.map((review) => (
                    <div key={review.id} className="cq-ops-provider-card" style={{ padding: 12 }}>
                      <Space wrap>
                        <Tag>{review.action}</Tag>
                        <Tag>{STATUS_LABEL[review.status] ?? review.status}</Tag>
                        <span>{review.reviewer || '系统'}</span>
                        <span className="cq-ops-muted">{formatDateTime(review.created_at)}</span>
                      </Space>
                      <div className="cq-ops-muted" style={{ marginTop: 6 }}>{review.reason || '未填写原因'}</div>
                    </div>
                  ))}
                </Space>
              )}
            </Card>
          </div>
        )}
      </Drawer>
    </div>
  )
}
