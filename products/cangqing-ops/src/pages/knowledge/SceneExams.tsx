import { useCallback, useEffect, useMemo, useRef, useState, type Key, type ReactNode } from 'react'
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
  Table,
  Tabs,
  Tag,
  Tree,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SettingOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { ApiError, errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type ExamConfig,
  type ExamEnumOption,
  type ExamFacetNode,
  type ExamFacets,
  type KnowledgeExamPaper,
  type KnowledgeExamPaperDetail,
  type KnowledgeExamQuestion,
  type KnowledgeExamQuestionDetail,
  type KnowledgeImageAsset,
  type KnowledgeBase,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

const EXAM_STATUS_LABEL: Record<string, string> = {
  draft: '草稿', pending_review: '待审核', ready: '可用', published: '已发布', archived: '已归档',
}
const REVIEW_STATUS_LABEL: Record<string, string> = {
  none: '未审核', pending: '待审核', approved: '已通过', rejected: '已驳回',
}
const PAPER_SOURCE_LABEL: Record<string, string> = {
  manual: '人工创建', upload: '原始文件上传', import: '结构化导入',
}
const QUESTION_SOURCE_LABEL: Record<string, string> = {
  manual: '人工录入', import: '结构化导入',
}
const IMAGE_TYPE_LABEL: Record<string, string> = {
  unclassified: '未分类', textbook_figure: '教材插图', chart: '图表', formula: '公式图',
  object_photo: '实物图', diagram: '示意图', exam_figure: '题图', other: '其他',
}

type TreeNode = { title: ReactNode; key: string; children?: TreeNode[] }

function statusTag(status: string) {
  const color = status === 'published' ? 'green' : status === 'ready' ? 'cyan'
    : status === 'pending_review' ? 'orange' : status === 'archived' ? 'default' : 'blue'
  return <Tag color={color}>{EXAM_STATUS_LABEL[status] ?? status}</Tag>
}

function reviewTag(status: string) {
  const color = status === 'approved' ? 'green' : status === 'rejected' ? 'red'
    : status === 'pending' ? 'orange' : 'default'
  return <Tag color={color}>{REVIEW_STATUS_LABEL[status] ?? status}</Tag>
}

function enumLabel(options: ExamEnumOption[] | undefined, value: string): string {
  if (!value) return '未设置'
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

function examErrorText(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const raw = err.raw as
      | { error?: { details?: { errors?: Array<{ index: number; field?: string; message: string }> } } }
      | undefined
    const errors = raw?.error?.details?.errors
    if (Array.isArray(errors) && errors.length > 0) {
      const lines = errors.slice(0, 5).map((item) => {
        const field = item.field ? `(${item.field})` : ''
        return `第${Number(item.index || 0) + 1}题${field}：${item.message}`
      })
      return `${err.message}：${lines.join('；')}`
    }
  }
  return errorMessage(err, fallback)
}

function buildTreeNodes(nodes: ExamFacetNode[], parentPath: string[] = [], depth = 0): TreeNode[] {
  return (nodes || []).map((node) => {
    const value = String(node.value ?? '')
    const pathValues = [...parentPath, value]
    const key = JSON.stringify({ d: depth, p: pathValues })
    return {
      key,
      title: (
        <span>
          {node.name}
          <span className="cq-ops-muted" style={{ marginLeft: 6 }}>({node.count})</span>
        </span>
      ),
      children: node.children?.length
        ? buildTreeNodes(node.children, pathValues, depth + 1)
        : undefined,
    }
  })
}

function pageOffset(page: number, pageSize: number): number {
  return Math.max(0, (page - 1) * pageSize)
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
                style={{ marginBottom: 0, width: 190 }}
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

function OptionListEditor({ name }: { name: string }) {
  return (
    <Form.List name={name}>
      {(fields, { add, remove }) => (
        <div className="cq-ops-stack-tight">
          {fields.map((field, index) => (
            <div className="cq-ops-exam-enum-row" key={field.key}>
              <Form.Item name={[field.name, 'key']} style={{ marginBottom: 0, width: 96 }}>
                <Input placeholder={String.fromCharCode(65 + index)} />
              </Form.Item>
              <Form.Item name={[field.name, 'text']} style={{ marginBottom: 0, flex: 1 }}>
                <Input.TextArea autoSize placeholder="选项文本" />
              </Form.Item>
              <Button danger onClick={() => remove(field.name)}>删除</Button>
            </div>
          ))}
          <Button
            icon={<PlusOutlined />}
            onClick={() => add({ key: String.fromCharCode(65 + fields.length), text: '' })}
          >
            添加选项
          </Button>
        </div>
      )}
    </Form.List>
  )
}

function PaperActionButtons({
  paper, canManage, onAction,
}: {
  paper: KnowledgeExamPaperDetail
  canManage: boolean
  onAction: (paperId: string, action: string, okText: string, reason: string) => Promise<void>
}) {
  const buttons: ReactNode[] = []
  const add = (action: string, text: string, danger = false) => {
    buttons.push(
      <SensitiveAction
        key={action}
        buttonText={text}
        title={`${text}「${paper.title}」`}
        description="操作将写入审核留痕与操作审计；发布/归档需要再验证当前密码。"
        danger={danger}
        disabled={!canManage}
        onConfirm={(reason) => onAction(paper.id, action, text, reason)}
      />,
    )
  }
  if (paper.status === 'draft') add('submit_review', '提交审核')
  if (paper.status === 'pending_review') {
    add('approve', '审核通过')
    add('reject', '驳回', true)
  }
  if (paper.status === 'ready' && paper.review_status === 'approved') add('publish', '发布')
  if (paper.status !== 'archived') add('archive', '归档', true)
  if (!buttons.length) return <span className="cq-ops-muted">当前状态无可用流转操作</span>
  return <Space wrap>{buttons}</Space>
}

function QuestionActionButtons({
  question, canManage, onAction,
}: {
  question: KnowledgeExamQuestionDetail
  canManage: boolean
  onAction: (questionId: string, action: string, okText: string, reason: string) => Promise<void>
}) {
  const buttons: ReactNode[] = []
  const add = (action: string, text: string, danger = false) => {
    buttons.push(
      <SensitiveAction
        key={action}
        buttonText={text}
        title={`${text}「第${question.question_no}题」`}
        description="操作将写入审核留痕与操作审计；发布/归档需要再验证当前密码。"
        danger={danger}
        disabled={!canManage}
        onConfirm={(reason) => onAction(question.id, action, text, reason)}
      />,
    )
  }
  if (question.status === 'draft') add('submit_review', '提交审核')
  if (question.status === 'pending_review') {
    add('approve', '审核通过')
    add('reject', '驳回', true)
  }
  if (question.status === 'ready' && question.review_status === 'approved') add('publish', '发布')
  if (question.status !== 'archived') add('archive', '归档', true)
  if (!buttons.length) return <span className="cq-ops-muted">当前状态无可用流转操作</span>
  return <Space wrap>{buttons}</Space>
}

export default function SceneExams({
  sceneId, bases = [], baseId,
}: { sceneId: string; bases?: KnowledgeBase[]; baseId?: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')
  const [selectedBaseId, setSelectedBaseId] = useState<string | null>(baseId ?? null)
  const activeBaseId = baseId || (selectedBaseId === '__all__' ? '' : selectedBaseId || bases[0]?.id || '')
  const activeBase = bases.find((base) => base.id === activeBaseId)
  const canManageBase = canManage && Boolean(activeBaseId) && activeBase?.status === 'active'
  const metaRequestId = useRef(0)
  const paperListRequestId = useRef(0)
  const questionListRequestId = useRef(0)
  const paperDetailRequestId = useRef(0)
  const questionDetailRequestId = useRef(0)

  const [config, setConfig] = useState<ExamConfig | null>(null)
  const [facets, setFacets] = useState<ExamFacets | null>(null)
  const [images, setImages] = useState<KnowledgeImageAsset[]>([])
  const [paperOptions, setPaperOptions] = useState<KnowledgeExamPaper[]>([])
  const [activeTab, setActiveTab] = useState<'papers' | 'questions'>('papers')
  const [treeKey, setTreeKey] = useState<string>('')

  // ------------------------------------------------------------ 试卷列表
  const [paperFilters, setPaperFilters] = useState({
    q: '', year: '', region: '', exam_type: '', subject: '', status: '', review_status: '',
  })
  const [paperQInput, setPaperQInput] = useState('')
  const [paperItems, setPaperItems] = useState<KnowledgeExamPaper[]>([])
  const [paperTotal, setPaperTotal] = useState(0)
  const [paperPage, setPaperPage] = useState(1)
  const [paperLoading, setPaperLoading] = useState(false)
  const paperPageSize = 20

  // ------------------------------------------------------------ 试题列表
  const [questionFilters, setQuestionFilters] = useState({
    q: '', paper_id: '', question_type: '', difficulty: '', status: '', review_status: '',
  })
  const [questionQInput, setQuestionQInput] = useState('')
  const [questionItems, setQuestionItems] = useState<KnowledgeExamQuestion[]>([])
  const [questionTotal, setQuestionTotal] = useState(0)
  const [questionPage, setQuestionPage] = useState(1)
  const [questionLoading, setQuestionLoading] = useState(false)
  const questionPageSize = 20

  // ------------------------------------------------------------ 试卷弹窗/详情
  const [paperModalOpen, setPaperModalOpen] = useState(false)
  const [paperEditing, setPaperEditing] = useState<KnowledgeExamPaper | null>(null)
  const [paperForm] = Form.useForm()
  const [paperSaving, setPaperSaving] = useState(false)
  const [paperDetailOpen, setPaperDetailOpen] = useState(false)
  const [paperDetail, setPaperDetail] = useState<KnowledgeExamPaperDetail | null>(null)
  const [paperDetailLoading, setPaperDetailLoading] = useState(false)
  const [paperUploading, setPaperUploading] = useState(false)

  // ------------------------------------------------------------ 试题弹窗/详情
  const [questionModalOpen, setQuestionModalOpen] = useState(false)
  const [questionEditing, setQuestionEditing] = useState<KnowledgeExamQuestionDetail | null>(null)
  const [questionForm] = Form.useForm()
  const [questionSaving, setQuestionSaving] = useState(false)
  const [questionDetailOpen, setQuestionDetailOpen] = useState(false)
  const [questionDetail, setQuestionDetail] = useState<KnowledgeExamQuestionDetail | null>(null)
  const [questionDetailLoading, setQuestionDetailLoading] = useState(false)

  // ------------------------------------------------------------ 导入/配置
  const [importOpen, setImportOpen] = useState(false)
  const [importForm] = Form.useForm()
  const [importing, setImporting] = useState(false)
  const [configOpen, setConfigOpen] = useState(false)
  const [configForm] = Form.useForm()
  const [configSaving, setConfigSaving] = useState(false)

  const loadMeta = useCallback(async () => {
    const requestId = ++metaRequestId.current
    try {
      const [cfg, facetData, imageData, paperData] = await Promise.all([
        knowledgeApi.getExamConfig(),
        knowledgeApi.getPaperFacets(sceneId, activeBaseId),
        knowledgeApi.listImages(sceneId, { limit: 200, knowledge_base_id: activeBaseId || undefined }),
        knowledgeApi.listPapers(sceneId, { limit: 200, knowledge_base_id: activeBaseId || undefined }),
      ])
      if (requestId !== metaRequestId.current) return
      setConfig(cfg)
      setFacets(facetData)
      setImages(imageData.items ?? [])
      setPaperOptions(paperData.items ?? [])
    } catch (err) {
      if (requestId === metaRequestId.current) message.error(errorMessage(err, '加载试卷库配置与统计失败'))
    }
  }, [sceneId, activeBaseId, message])

  const loadPapers = useCallback(async () => {
    const requestId = ++paperListRequestId.current
    setPaperLoading(true)
    try {
      const data = await knowledgeApi.listPapers(sceneId, {
        q: paperFilters.q || undefined,
        year: paperFilters.year || undefined,
        region: paperFilters.region || undefined,
        exam_type: paperFilters.exam_type || undefined,
        subject: paperFilters.subject || undefined,
        status: paperFilters.status || undefined,
        review_status: paperFilters.review_status || undefined,
        knowledge_base_id: activeBaseId || undefined,
        limit: paperPageSize,
        offset: pageOffset(paperPage, paperPageSize),
      })
      if (requestId !== paperListRequestId.current) return
      setPaperItems(data.items ?? [])
      setPaperTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      if (requestId === paperListRequestId.current) message.error(errorMessage(err, '加载试卷列表失败'))
    } finally {
      if (requestId === paperListRequestId.current) setPaperLoading(false)
    }
  }, [sceneId, activeBaseId, paperFilters, paperPage, message])

  const loadQuestions = useCallback(async () => {
    const requestId = ++questionListRequestId.current
    setQuestionLoading(true)
    try {
      const data = await knowledgeApi.listQuestions(sceneId, {
        q: questionFilters.q || undefined,
        paper_id: questionFilters.paper_id || undefined,
        question_type: questionFilters.question_type || undefined,
        difficulty: questionFilters.difficulty || undefined,
        status: questionFilters.status || undefined,
        review_status: questionFilters.review_status || undefined,
        knowledge_base_id: activeBaseId || undefined,
        limit: questionPageSize,
        offset: pageOffset(questionPage, questionPageSize),
      })
      if (requestId !== questionListRequestId.current) return
      setQuestionItems(data.items ?? [])
      setQuestionTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      if (requestId === questionListRequestId.current) message.error(errorMessage(err, '加载试题列表失败'))
    } finally {
      if (requestId === questionListRequestId.current) setQuestionLoading(false)
    }
  }, [sceneId, activeBaseId, questionFilters, questionPage, message])

  useEffect(() => {
    if (baseId) setSelectedBaseId(baseId)
    else if (selectedBaseId === null && bases.length) setSelectedBaseId(bases[0].id)
    else if (selectedBaseId && selectedBaseId !== '__all__' && !bases.some((base) => base.id === selectedBaseId)) {
      setSelectedBaseId(bases[0]?.id ?? '__all__')
    }
  }, [baseId, bases, selectedBaseId])

  useEffect(() => {
    // 知识库切换时清空上一库的试卷/试题数据，并使在途请求失效。
    metaRequestId.current += 1
    paperListRequestId.current += 1
    questionListRequestId.current += 1
    paperDetailRequestId.current += 1
    questionDetailRequestId.current += 1
    setFacets(null)
    setImages([])
    setPaperOptions([])
    setPaperItems([])
    setPaperTotal(0)
    setPaperLoading(false)
    setQuestionItems([])
    setQuestionTotal(0)
    setQuestionLoading(false)
    setPaperDetail(null)
    setPaperDetailLoading(false)
    setPaperDetailOpen(false)
    setQuestionDetail(null)
    setQuestionDetailOpen(false)
    setQuestionDetailLoading(false)
    setPaperModalOpen(false)
    setPaperEditing(null)
    paperForm.resetFields()
    setQuestionModalOpen(false)
    setQuestionEditing(null)
    questionForm.resetFields()
    setImportOpen(false)
    importForm.resetFields()
    setTreeKey('')
    setPaperPage(1)
    setQuestionPage(1)
  }, [activeBaseId, paperForm, questionForm, importForm])

  useEffect(() => { void loadMeta() }, [loadMeta])
  useEffect(() => { void loadPapers() }, [loadPapers])
  useEffect(() => { void loadQuestions() }, [loadQuestions])

  const treeData = useMemo(() => buildTreeNodes(facets?.hierarchy ?? []), [facets])
  const imageOptions = useMemo(
    () => images.map((item) => ({
      value: item.id,
      label: `${item.title || item.file_name}（${IMAGE_TYPE_LABEL[item.image_type] ?? item.image_type}）`,
    })),
    [images],
  )
  const paperSelectOptions = useMemo(
    () => [
      { value: '__standalone__', label: '独立试题（不归属试卷）' },
      ...paperOptions.map((item) => ({
        value: item.id,
        label: `${item.year || '未填年份'} · ${item.region || '未填地区'} · ${item.title}`,
      })),
    ],
    [paperOptions],
  )
  const paperFormOptions = useMemo(
    () => paperOptions.map((item) => ({
      value: item.id,
      label: `${item.year || '未填年份'} · ${item.title}`,
    })),
    [paperOptions],
  )

  function onSelectTree(keys: Key[]) {
    const key = String(keys[0] ?? '')
    setTreeKey(key)
    if (!key) {
      setPaperFilters((prev) => ({
        ...prev, year: '', region: '', exam_type: '', subject: '',
      }))
      setPaperPage(1)
      return
    }
    try {
      const parsed = JSON.parse(key) as { d: number; p: string[] }
      const values = parsed.p || []
      setPaperFilters((prev) => ({
        ...prev,
        year: values[0] || '',
        region: values[1] || '',
        exam_type: values[2] || '',
        subject: values[3] || '',
      }))
      setPaperPage(1)
      setActiveTab('papers')
    } catch {
      // 忽略非法 key
    }
  }

  function updatePaperFilter(patch: Record<string, string>) {
    setPaperFilters((prev) => ({ ...prev, ...patch }))
    setPaperPage(1)
  }

  function updateQuestionFilter(patch: Record<string, string>) {
    setQuestionFilters((prev) => ({ ...prev, ...patch }))
    setQuestionPage(1)
  }

  // ------------------------------------------------------------ 试卷详情
  const loadPaperDetail = useCallback(async (paperId: string, open = true) => {
    const requestId = ++paperDetailRequestId.current
    if (open) setPaperDetailOpen(true)
    setPaperDetailLoading(true)
    try {
      const listed = paperItems.find((item) => item.id === paperId)
      const knowledgeBaseId = listed?.knowledge_base_id ?? paperDetail?.knowledge_base_id ?? activeBaseId
      const detail = await knowledgeApi.getPaper(sceneId, paperId, knowledgeBaseId)
      if (requestId !== paperDetailRequestId.current) return
      setPaperDetail(detail)
    } catch (err) {
      if (requestId === paperDetailRequestId.current) message.error(errorMessage(err, '加载试卷详情失败'))
    } finally {
      if (requestId === paperDetailRequestId.current) setPaperDetailLoading(false)
    }
  }, [sceneId, activeBaseId, paperItems, paperDetail?.knowledge_base_id, message])

  // ------------------------------------------------------------ 试题详情
  const loadQuestionDetail = useCallback(async (questionId: string, open = true) => {
    const requestId = ++questionDetailRequestId.current
    if (open) setQuestionDetailOpen(true)
    setQuestionDetailLoading(true)
    try {
      const listed = questionItems.find((item) => item.id === questionId)
      const knowledgeBaseId = listed?.knowledge_base_id ?? questionDetail?.knowledge_base_id ?? activeBaseId
      const detail = await knowledgeApi.getQuestion(sceneId, questionId, knowledgeBaseId)
      if (requestId !== questionDetailRequestId.current) return
      setQuestionDetail(detail)
    } catch (err) {
      if (requestId === questionDetailRequestId.current) message.error(errorMessage(err, '加载试题详情失败'))
    } finally {
      if (requestId === questionDetailRequestId.current) setQuestionDetailLoading(false)
    }
  }, [sceneId, activeBaseId, questionItems, questionDetail?.knowledge_base_id, message])

  // ------------------------------------------------------------ 试卷创建/编辑
  function openCreatePaper() {
    if (!activeBaseId) { message.warning('请先选择一个知识库'); return }
    setPaperEditing(null)
    paperForm.resetFields()
    paperForm.setFieldsValue({
      year: new Date().getFullYear(),
      exam_type: config?.exam_types?.[0]?.value,
      subject: config?.subjects?.[0],
      metadata: '{}',
    })
    setPaperModalOpen(true)
  }

  function openEditPaper(target: KnowledgeExamPaper) {
    setPaperEditing(target)
    paperForm.setFieldsValue({
      title: target.title,
      year: target.year || undefined,
      region: target.region,
      exam_type: target.exam_type || undefined,
      subject: target.subject || undefined,
      stage: target.stage,
      grade: target.grade,
      license_type: target.license_type,
      source_note: target.source_note,
      metadata: JSON.stringify(target.metadata ?? {}, null, 2),
    })
    setPaperModalOpen(true)
  }

  async function submitPaper() {
    let values
    try { values = await paperForm.validateFields() } catch { return }
    let metadata: Record<string, unknown>
    try {
      metadata = parseJsonObject(values.metadata || '', 'metadata')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'metadata 格式错误')
      return
    }
    const payload = {
      title: values.title,
      year: values.year === undefined || values.year === null ? 0 : Number(values.year),
      region: values.region || '',
      exam_type: values.exam_type || '',
      subject: values.subject || '',
      stage: values.stage || '',
      grade: values.grade || '',
      license_type: values.license_type || '',
      source_note: values.source_note || '',
      metadata,
      knowledge_base_id: activeBaseId,
    }
    setPaperSaving(true)
    try {
      if (paperEditing) {
        const updated = await knowledgeApi.updatePaper(sceneId, paperEditing.id, payload, activeBaseId)
        message.success('试卷草稿已更新')
        if (paperDetailOpen && paperDetail?.id === paperEditing.id) setPaperDetail(updated)
      } else {
        await knowledgeApi.createPaper(sceneId, payload)
        message.success('试卷已创建（草稿）')
      }
      setPaperModalOpen(false)
      await Promise.all([loadPapers(), loadMeta()])
    } catch (err) {
      message.error(errorMessage(err, paperEditing ? '更新试卷失败' : '创建试卷失败'))
    } finally {
      setPaperSaving(false)
    }
  }

  async function handlePaperFileUpload(paperId: string, file: File) {
    setPaperUploading(true)
    try {
      const updated = await knowledgeApi.uploadPaperFile(sceneId, paperId, file, activeBaseId)
      message.success('试卷原始文件已上传（KnowledgeStorage）并记录来源')
      if (paperDetailOpen && paperDetail?.id === paperId) setPaperDetail(updated)
      await Promise.all([loadPapers(), loadMeta()])
    } catch (err) {
      message.error(errorMessage(err, '上传试卷原始文件失败'))
    } finally {
      setPaperUploading(false)
    }
    return false
  }

  async function runPaperAction(paperId: string, action: string, okText: string, reason: string) {
    try {
      await knowledgeApi.paperAction(sceneId, paperId, { action }, reason || okText, activeBaseId)
      message.success(okText)
      await Promise.all([loadPapers(), loadMeta()])
      if (paperDetailOpen && paperDetail?.id === paperId) await loadPaperDetail(paperId, false)
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  // ------------------------------------------------------------ 试题创建/编辑
  function openCreateQuestion(prefillPaperId?: string) {
    if (!activeBaseId) { message.warning('请先选择一个知识库'); return }
    setQuestionEditing(null)
    questionForm.resetFields()
    questionForm.setFieldsValue({
      paper_id: prefillPaperId || undefined,
      question_no: '',
      question_type: config?.question_types?.[0]?.value,
      stem: '',
      options: [],
      answer: '',
      analysis: '',
      difficulty: undefined,
      score: 0,
      knowledge_point_ids: '',
      image_ids: [],
      source_page: 0,
      source_page_end: 0,
      source_bbox: '',
      source_text: '',
      source_version_id: '',
      license_type: '',
      source_note: '',
    })
    setQuestionModalOpen(true)
  }

  async function openEditQuestion(target: KnowledgeExamQuestion) {
    try {
      const detail = await knowledgeApi.getQuestion(sceneId, target.id, target.knowledge_base_id ?? activeBaseId)
      setQuestionEditing(detail)
      questionForm.setFieldsValue({
        paper_id: detail.paper_id || undefined,
        question_no: detail.question_no,
        question_type: detail.question_type,
        stem: detail.stem,
        options: detail.options || [],
        answer: detail.answer,
        analysis: detail.analysis,
        difficulty: detail.difficulty || undefined,
        score: detail.score,
        knowledge_point_ids: (detail.knowledge_point_ids || []).join('，'),
        image_ids: (detail.images || []).map((item) => item.image_id),
        source_page: detail.source_page || 0,
        source_page_end: detail.source_page_end || 0,
        source_bbox: Object.keys(detail.source_bbox || {}).length
          ? JSON.stringify(detail.source_bbox, null, 2) : '',
        source_text: detail.source_text,
        source_version_id: detail.source_version_id,
        license_type: detail.license_type,
        source_note: detail.source_note,
      })
      setQuestionModalOpen(true)
    } catch (err) {
      message.error(errorMessage(err, '加载试题详情失败'))
    }
  }

  async function submitQuestion() {
    let values
    try { values = await questionForm.validateFields() } catch { return }
    let bbox: Record<string, unknown>
    try {
      bbox = parseJsonObject(values.source_bbox || '', 'source_bbox')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'source_bbox 格式错误')
      return
    }
    const options = (values.options || [])
      .map((item: { key?: string; text?: string }) => ({
        key: String(item?.key || '').trim(),
        text: String(item?.text || '').trim(),
      }))
      .filter((item: { key: string; text: string }) => item.key || item.text)
    const kpText = String(values.knowledge_point_ids || '')
    const kpIds = kpText.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
    const payload = {
      paper_id: values.paper_id || '',
      knowledge_base_id: activeBaseId,
      question_no: values.question_no,
      question_type: values.question_type,
      stem: values.stem,
      options,
      answer: values.answer || '',
      analysis: values.analysis || '',
      difficulty: values.difficulty || '',
      knowledge_point_ids: kpIds,
      image_ids: values.image_ids || [],
      score: values.score === undefined || values.score === null ? 0 : Number(values.score),
      source_page: values.source_page === undefined || values.source_page === null ? 0 : Number(values.source_page),
      source_page_end: values.source_page_end === undefined || values.source_page_end === null
        ? 0 : Number(values.source_page_end),
      source_bbox: bbox,
      source_text: values.source_text || '',
      source_version_id: values.source_version_id || '',
      license_type: values.license_type || '',
      source_note: values.source_note || '',
    }
    setQuestionSaving(true)
    try {
      let saved: KnowledgeExamQuestionDetail
      if (questionEditing) {
        saved = await knowledgeApi.updateQuestion(sceneId, questionEditing.id, payload, activeBaseId)
        message.success('试题草稿已更新')
      } else {
        saved = await knowledgeApi.createQuestion(sceneId, payload)
        message.success('试题已创建（草稿）')
      }
      setQuestionModalOpen(false)
      await Promise.all([loadQuestions(), loadMeta()])
      if (paperDetailOpen && paperDetail && saved.paper_id === paperDetail.id) {
        await loadPaperDetail(paperDetail.id, false)
      }
      if (questionDetailOpen && questionDetail?.id === saved.id) {
        setQuestionDetail(saved)
      }
    } catch (err) {
      message.error(errorMessage(err, questionEditing ? '更新试题失败' : '创建试题失败'))
    } finally {
      setQuestionSaving(false)
    }
  }

  async function runQuestionAction(
    questionId: string, action: string, okText: string, reason: string,
  ) {
    try {
      const updated = await knowledgeApi.questionAction(
        sceneId, questionId, { action }, reason || okText, activeBaseId,
      )
      message.success(okText)
      await Promise.all([loadQuestions(), loadMeta()])
      if (questionDetailOpen && questionDetail?.id === questionId) setQuestionDetail(updated)
      if (paperDetailOpen && paperDetail && updated.paper_id === paperDetail.id) {
        await loadPaperDetail(paperDetail.id, false)
      }
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  // ------------------------------------------------------------ 导入
  function openImport(paperId?: string) {
    if (!activeBaseId) { message.warning('请先选择一个知识库'); return }
    importForm.resetFields()
    importForm.setFieldsValue({
      paper_id: paperId || undefined,
      mode: 'skip_existing',
      json: '',
      reason: '',
    })
    setImportOpen(true)
  }

  async function submitImport() {
    let values
    try { values = await importForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写导入操作原因')
      return
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(values.json)
    } catch {
      message.warning('JSON 格式不合法，请检查后重试')
      return
    }
    let payload: Record<string, unknown>
    if (Array.isArray(parsed)) {
      payload = { questions: parsed, mode: values.mode || 'skip_existing' }
    } else if (parsed && typeof parsed === 'object') {
      const record = { ...(parsed as Record<string, unknown>) }
      payload = {
        ...record,
        mode: values.mode || record.mode || 'skip_existing',
      }
    } else {
      message.warning('JSON 必须为试题数组或包含 questions 的对象')
      return
    }
    payload.knowledge_base_id = activeBaseId
    if (values.paper_id) payload.paper_id = values.paper_id
    if (!Array.isArray(payload.questions) || payload.questions.length === 0) {
      message.warning('导入数据需包含非空 questions 数组')
      return
    }
    setImporting(true)
    try {
      const result = await knowledgeApi.importQuestions(sceneId, payload, reason)
      message.success(
        `导入完成：新建 ${result.created} 题，更新 ${result.updated} 题，跳过 ${result.skipped} 题`,
      )
      setImportOpen(false)
      await Promise.all([loadQuestions(), loadPapers(), loadMeta()])
      if (paperDetailOpen && paperDetail && result.paper_id === paperDetail.id) {
        await loadPaperDetail(paperDetail.id, false)
      }
    } catch (err) {
      message.error(examErrorText(err, '导入结构化试题失败'))
    } finally {
      setImporting(false)
    }
  }

  // ------------------------------------------------------------ 配置
  function openConfig() {
    if (!config) return
    configForm.resetFields()
    configForm.setFieldsValue({
      question_types: config.question_types,
      difficulties: config.difficulties,
      exam_types: config.exam_types,
      subjects: config.subjects,
      max_questions: config.import.max_questions,
      max_file_size_mb: config.import.max_file_size_mb,
      allowed_extensions: config.import.allowed_extensions.join(', '),
      auto_extract_enabled: config.import.auto_extract_enabled,
      auto_extract_note: config.import.auto_extract_note,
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
    const extensions = String(values.allowed_extensions || '')
      .split(/[,，\s]+/)
      .map((item) => item.trim())
      .filter(Boolean)
    setConfigSaving(true)
    try {
      const updated = await knowledgeApi.putExamConfig({
        question_types: values.question_types || [],
        difficulties: values.difficulties || [],
        exam_types: values.exam_types || [],
        subjects: values.subjects || [],
        import: {
          max_questions: Number(values.max_questions),
          max_file_size_mb: Number(values.max_file_size_mb),
          allowed_extensions: extensions,
          auto_extract_enabled: Boolean(values.auto_extract_enabled),
          auto_extract_note: values.auto_extract_note || '',
        },
      }, reason)
      setConfig(updated)
      setConfigOpen(false)
      message.success('试卷库配置已保存')
      await loadMeta()
    } catch (err) {
      message.error(errorMessage(err, '保存试卷库配置失败'))
    } finally {
      setConfigSaving(false)
    }
  }

  // ------------------------------------------------------------ 表格列
  const paperColumns: ColumnsType<KnowledgeExamPaper> = [
    {
      title: '试卷',
      key: 'title',
      render: (_v, row) => (
        <div className="cq-ops-stack-tight">
          <span>{row.title}</span>
          <span className="cq-ops-muted">
            {row.year || '未填年份'} · {row.region || '未填地区'} · {enumLabel(config?.exam_types, row.exam_type)}
          </span>
        </div>
      ),
    },
    {
      title: '学科',
      dataIndex: 'subject',
      width: 100,
      render: (value: string, row) => (
        <div className="cq-ops-stack-tight">
          <span>{value || '未填写'}</span>
          <span className="cq-ops-muted">{[row.stage, row.grade].filter(Boolean).join(' / ') || '—'}</span>
        </div>
      ),
    },
    {
      title: '试题数',
      dataIndex: 'question_count',
      width: 84,
      render: (value?: number) => Number(value || 0),
    },
    {
      title: '原文件',
      key: 'source',
      width: 150,
      render: (_v, row) => (row.has_source_file
        ? <span className="cq-ops-muted">{row.source_file_name}</span>
        : <span className="cq-ops-muted">未上传</span>),
    },
    {
      title: '状态',
      key: 'status',
      width: 150,
      render: (_v, row) => (
        <Space size={4} wrap>
          {statusTag(row.status)}
          {reviewTag(row.review_status)}
        </Space>
      ),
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
          <Button size="small" onClick={() => void loadPaperDetail(row.id)}>详情</Button>
          {canManageBase && row.status === 'draft' && (
            <Button size="small" icon={<EditOutlined />} onClick={() => openEditPaper(row)}>
              编辑
            </Button>
          )}
        </Space>
      ),
    },
  ]

  const questionColumns: ColumnsType<KnowledgeExamQuestion> = [
    {
      title: '题号',
      dataIndex: 'question_no',
      width: 76,
    },
    {
      title: '题型',
      dataIndex: 'question_type',
      width: 110,
      render: (value: string) => <Tag>{enumLabel(config?.question_types, value)}</Tag>,
    },
    {
      title: '题干',
      key: 'stem',
      render: (_v, row) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-exam-stem">{row.stem.length > 120 ? `${row.stem.slice(0, 120)}…` : row.stem}</span>
          <span className="cq-ops-muted">
            {row.paper_title || '独立试题'} · {enumLabel(config?.difficulties, row.difficulty)} · {row.score} 分
          </span>
        </div>
      ),
    },
    {
      title: '答案/解析',
      key: 'answer',
      width: 130,
      render: (_v, row) => (
        <Space size={4} wrap>
          <Tag color={row.has_answer ? 'green' : 'default'}>{row.has_answer ? '有答案' : '无答案'}</Tag>
          <Tag color={row.has_analysis ? 'green' : 'default'}>{row.has_analysis ? '有解析' : '无解析'}</Tag>
        </Space>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 150,
      render: (_v, row) => (
        <Space size={4} wrap>
          {statusTag(row.status)}
          {reviewTag(row.review_status)}
        </Space>
      ),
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
          <Button size="small" onClick={() => void loadQuestionDetail(row.id)}>详情</Button>
          {canManageBase && row.status === 'draft' && (
            <Button size="small" icon={<EditOutlined />} onClick={() => void openEditQuestion(row)}>
              编辑
            </Button>
          )}
        </Space>
      ),
    },
  ]

  const configSummary = [
    { label: '试卷总数', value: facets?.totals.papers ?? 0 },
    { label: '已发布试卷', value: facets?.totals.published_papers ?? 0 },
    { label: '试题总数', value: facets?.totals.questions ?? 0 },
    { label: '独立试题', value: facets?.totals.standalone_questions ?? 0 },
    { label: '缺答案试题', value: facets?.totals.questions_missing_answer ?? 0 },
    { label: '缺解析试题', value: facets?.totals.questions_missing_analysis ?? 0 },
  ]

  const paperFilterOptions = (options: ExamEnumOption[] | undefined) => (
    (options || []).map((item) => ({ value: item.value, label: item.label }))
  )
  const subjectOptions = (config?.subjects || []).map((item) => ({ value: item, label: item }))

  return (
    <div className="cq-ops-stack">
      {!baseId && (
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
              onChange={(value) => setSelectedBaseId(value)}
            />
            {!activeBaseId && <Tag color="warning">只读</Tag>}
          </Space>
        </Card>
      )}
      {!activeBaseId && (
        <Alert
          type="info"
          showIcon
          message="当前为跨知识库总览，仅支持查看"
          description="选择一个具体知识库后，才能创建、编辑、导入、上传、审核和发布试卷与试题。"
        />
      )}
      {activeBaseId && activeBase?.status !== 'active' && (
        <Alert type="warning" showIcon message="当前知识库已停用，试卷与试题仅支持查看" />
      )}
      <div className="cq-ops-stat-grid cq-ops-kpi-grid">
        {configSummary.map((item) => (
          <Card key={item.label}>
            <Statistic title={item.label} value={item.value} />
          </Card>
        ))}
      </div>

      <div className="cq-ops-asset-layout">
        <Card
          title="试卷目录"
          size="small"
          extra={canManage ? <Button size="small" icon={<SettingOutlined />} onClick={openConfig}>考试配置</Button> : null}
        >
          <div className="cq-ops-stack-tight">
            <Button
              size="small"
              type={treeKey ? 'default' : 'primary'}
              onClick={() => { setTreeKey(''); onSelectTree([]) }}
            >
              全部试卷
            </Button>
            {treeData.length > 0 ? (
              <Tree
                treeData={treeData}
                selectedKeys={treeKey ? [treeKey] : []}
                defaultExpandAll
                onSelect={onSelectTree}
              />
            ) : (
              <span className="cq-ops-muted">暂无试卷目录数据（创建试卷后按年份→地区→考试类型→学科自动归类）</span>
            )}
            <div className="cq-ops-muted">
              组织维度：年份 → 地区 → 考试类型 → 学科
            </div>
          </div>
        </Card>

        <Tabs
          activeKey={activeTab}
          onChange={(key) => setActiveTab(key as 'papers' | 'questions')}
          items={[
            {
              key: 'papers',
              label: '试卷库',
              children: (
                <div className="cq-ops-stack">
                  <div className="cq-ops-filter-bar">
                    <div className="cq-ops-filter-item">
                      <span>关键词</span>
                      <Input.Search
                        allowClear
                        value={paperQInput}
                        placeholder="标题 / 地区 / 来源说明"
                        onChange={(event) => setPaperQInput(event.target.value)}
                        onSearch={(value) => updatePaperFilter({ q: value.trim() })}
                        style={{ width: 220 }}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>状态</span>
                      <Select
                        allowClear
                        value={paperFilters.status || undefined}
                        style={{ width: 130 }}
                        options={Object.entries(EXAM_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                        onChange={(value) => updatePaperFilter({ status: value || '' })}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>审核状态</span>
                      <Select
                        allowClear
                        value={paperFilters.review_status || undefined}
                        style={{ width: 130 }}
                        options={Object.entries(REVIEW_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                        onChange={(value) => updatePaperFilter({ review_status: value || '' })}
                      />
                    </div>
                    <Space>
                      <Button icon={<ReloadOutlined />} onClick={() => void Promise.all([loadPapers(), loadMeta()])}>
                        刷新
                      </Button>
                      {canManageBase && (
                        <Button type="primary" icon={<PlusOutlined />} onClick={openCreatePaper}>
                          新建试卷
                        </Button>
                      )}
                    </Space>
                  </div>
                  {paperFilters.year || paperFilters.region || paperFilters.exam_type || paperFilters.subject ? (
                    <Space wrap>
                      <span className="cq-ops-muted">当前目录筛选：</span>
                      {paperFilters.year && <Tag closable onClose={() => updatePaperFilter({ year: '' })}>年份：{paperFilters.year === '0' ? '未填写' : paperFilters.year}</Tag>}
                      {paperFilters.region && <Tag closable onClose={() => updatePaperFilter({ region: '' })}>地区：{paperFilters.region || '未填写'}</Tag>}
                      {paperFilters.exam_type && <Tag closable onClose={() => updatePaperFilter({ exam_type: '' })}>考试类型：{enumLabel(config?.exam_types, paperFilters.exam_type)}</Tag>}
                      {paperFilters.subject && <Tag closable onClose={() => updatePaperFilter({ subject: '' })}>学科：{paperFilters.subject}</Tag>}
                    </Space>
                  ) : null}
                  <Table<KnowledgeExamPaper>
                    rowKey="id"
                    loading={paperLoading}
                    columns={paperColumns}
                    dataSource={paperItems}
                    locale={{ emptyText: <EmptyState description="暂无试卷，点击「新建试卷」创建草稿或通过结构化 JSON 导入试题" /> }}
                    pagination={{
                      current: paperPage,
                      pageSize: paperPageSize,
                      total: paperTotal,
                      showSizeChanger: false,
                      onChange: (page) => setPaperPage(page),
                    }}
                  />
                </div>
              ),
            },
            {
              key: 'questions',
              label: '试题库',
              children: (
                <div className="cq-ops-stack">
                  <div className="cq-ops-filter-bar">
                    <div className="cq-ops-filter-item">
                      <span>关键词</span>
                      <Input.Search
                        allowClear
                        value={questionQInput}
                        placeholder="题号 / 题干 / 答案 / 解析 / 原文"
                        onChange={(event) => setQuestionQInput(event.target.value)}
                        onSearch={(value) => updateQuestionFilter({ q: value.trim() })}
                        style={{ width: 200 }}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>所属试卷</span>
                      <Select
                        allowClear
                        showSearch
                        optionFilterProp="label"
                        value={questionFilters.paper_id || undefined}
                        style={{ width: 200 }}
                        options={paperSelectOptions}
                        onChange={(value) => updateQuestionFilter({ paper_id: value || '' })}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>题型</span>
                      <Select
                        allowClear
                        value={questionFilters.question_type || undefined}
                        style={{ width: 130 }}
                        options={paperFilterOptions(config?.question_types)}
                        onChange={(value) => updateQuestionFilter({ question_type: value || '' })}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>难度</span>
                      <Select
                        allowClear
                        value={questionFilters.difficulty || undefined}
                        style={{ width: 110 }}
                        options={paperFilterOptions(config?.difficulties)}
                        onChange={(value) => updateQuestionFilter({ difficulty: value || '' })}
                      />
                    </div>
                    <div className="cq-ops-filter-item">
                      <span>状态</span>
                      <Select
                        allowClear
                        value={questionFilters.status || undefined}
                        style={{ width: 120 }}
                        options={Object.entries(EXAM_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                        onChange={(value) => updateQuestionFilter({ status: value || '' })}
                      />
                    </div>
                    <Space>
                      <Button icon={<ReloadOutlined />} onClick={() => void Promise.all([loadQuestions(), loadMeta()])}>
                        刷新
                      </Button>
                      {canManageBase && (
                        <>
                          <Button icon={<UploadOutlined />} onClick={() => openImport()}>
                            批量导入
                          </Button>
                          <Button type="primary" icon={<PlusOutlined />} onClick={() => openCreateQuestion()}>
                            新建试题
                          </Button>
                        </>
                      )}
                    </Space>
                  </div>
                  <Table<KnowledgeExamQuestion>
                    rowKey="id"
                    loading={questionLoading}
                    columns={questionColumns}
                    dataSource={questionItems}
                    locale={{ emptyText: <EmptyState description="暂无试题，可新建试题或通过结构化 JSON 批量导入" /> }}
                    pagination={{
                      current: questionPage,
                      pageSize: questionPageSize,
                      total: questionTotal,
                      showSizeChanger: false,
                      onChange: (page) => setQuestionPage(page),
                    }}
                  />
                </div>
              ),
            },
          ]}
        />
      </div>

      {/* ------------------------------------------------------ 新建/编辑试卷 */}
      <Modal
        open={paperModalOpen}
        title={paperEditing ? '编辑试卷草稿' : '新建试卷'}
        width={680}
        confirmLoading={paperSaving}
        okText={paperEditing ? '保存' : '创建'}
        onCancel={() => setPaperModalOpen(false)}
        onOk={() => void submitPaper()}
      >
        <Form
          form={paperForm}
          layout="vertical"
          className="cq-ops-exam-form-grid"
        >
          <Form.Item
            name="title"
            label="试卷标题"
            rules={[{ required: true, message: '请输入试卷标题' }]}
            style={{ gridColumn: '1 / -1' }}
          >
            <Input maxLength={300} placeholder="如：2025 年八年级物理期末考试" />
          </Form.Item>
          <Form.Item name="year" label="年份">
            <InputNumber min={1900} max={2100} style={{ width: '100%' }} placeholder="如 2025" />
          </Form.Item>
          <Form.Item name="region" label="地区">
            <Input maxLength={100} placeholder="如：安徽 / 北京" />
          </Form.Item>
          <Form.Item name="exam_type" label="考试类型">
            <Select allowClear options={paperFilterOptions(config?.exam_types)} placeholder="选择考试类型" />
          </Form.Item>
          <Form.Item name="subject" label="学科">
            <Select allowClear options={subjectOptions} placeholder="选择学科" />
          </Form.Item>
          <Form.Item name="stage" label="学段">
            <Input maxLength={100} placeholder="如：初中 / 高中" />
          </Form.Item>
          <Form.Item name="grade" label="年级">
            <Input maxLength={100} placeholder="如：初中二年级" />
          </Form.Item>
          <Form.Item name="license_type" label="版权/授权类型">
            <Input maxLength={100} placeholder="如：内部教研 / 已授权" />
          </Form.Item>
          <Form.Item name="source_note" label="来源说明">
            <Input maxLength={500} placeholder="来源说明（用于来源追溯与版权展示）" />
          </Form.Item>
          <Form.Item name="metadata" label="扩展元数据（JSON 对象）" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={3} placeholder='{"full_score": 100}' />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 试卷详情 */}
      <Drawer
        open={paperDetailOpen}
        title={paperDetail ? `试卷详情 · ${paperDetail.title}` : '试卷详情'}
        width={920}
        onClose={() => setPaperDetailOpen(false)}
        loading={paperDetailLoading}
      >
        {paperDetail ? (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              bordered
              size="small"
              items={[
                { key: 'status', label: '状态', children: statusTag(paperDetail.status) },
                { key: 'review', label: '审核状态', children: reviewTag(paperDetail.review_status) },
                { key: 'year', label: '年份', children: paperDetail.year || '未填写' },
                { key: 'region', label: '地区', children: paperDetail.region || '未填写' },
                { key: 'exam_type', label: '考试类型', children: enumLabel(config?.exam_types, paperDetail.exam_type) },
                { key: 'subject', label: '学科', children: paperDetail.subject || '未填写' },
                { key: 'stage', label: '学段/年级', children: [paperDetail.stage, paperDetail.grade].filter(Boolean).join(' / ') || '未填写' },
                { key: 'source_type', label: '来源类型', children: PAPER_SOURCE_LABEL[paperDetail.source_type] ?? paperDetail.source_type },
                { key: 'license', label: '版权/授权', children: paperDetail.license_type || '未填写' },
                { key: 'asset', label: '统一资产 ID', children: <span className="cq-ops-code">{paperDetail.asset_id}</span> },
                { key: 'note', label: '来源说明', children: paperDetail.source_note || '—', span: 2 },
                { key: 'metadata', label: '扩展元数据', children: <pre className="cq-ops-code">{JSON.stringify(paperDetail.metadata || {}, null, 2)}</pre>, span: 2 },
              ]}
            />

            <Card size="small" title="原始试卷文件（KnowledgeStorage）">
              <div className="cq-ops-stack-tight">
                {paperDetail.has_source_file ? (
                  <Descriptions
                    column={2}
                    size="small"
                    items={[
                      { key: 'file', label: '文件名', children: paperDetail.source_file_name },
                      { key: 'size', label: '大小', children: `${paperDetail.source_file_size} B` },
                      { key: 'sha', label: 'SHA-256', children: <span className="cq-ops-code">{paperDetail.source_sha256}</span> },
                      { key: 'version', label: '来源版本', children: paperDetail.source_version_id || '—' },
                      { key: 'link', label: '文件访问', children: (
                        <a href={knowledgeApi.paperFileUrl(sceneId, paperDetail.id, paperDetail.knowledge_base_id ?? activeBaseId)} target="_blank" rel="noreferrer">
                          查看/下载原始文件
                        </a>
                      ), span: 2 },
                    ]}
                  />
                ) : (
                  <span className="cq-ops-muted">尚未上传原始试卷文件（数据库仅保存来源引用，不保存文件二进制）</span>
                )}
                {canManageBase && paperDetail.status === 'draft' && (
                  <Upload
                    accept={config?.import.allowed_extensions?.join(',')}
                    showUploadList={false}
                    beforeUpload={(file) => {
                      if (paperUploading) return false
                      void handlePaperFileUpload(paperDetail.id, file as unknown as File)
                      return false
                    }}
                  >
                    <Button icon={<UploadOutlined />} loading={paperUploading}>
                      {paperDetail.has_source_file ? '替换原始文件' : '上传原始文件'}
                    </Button>
                  </Upload>
                )}
              </div>
            </Card>

            <Card size="small" title="自动抽题能力">
              <Alert
                type="info"
                showIcon
                title="需人工录入 / 暂未开通"
                description={paperDetail.auto_extract.note || '复杂试卷 OCR/版面自动抽题能力暂未开通，请使用结构化 JSON 导入或人工录入试题。'}
              />
              <Space style={{ marginTop: 10 }}>
                <Button disabled>自动抽题（暂未开通）</Button>
                {canManageBase && (
                  <>
                    <Button icon={<UploadOutlined />} onClick={() => openImport(paperDetail.id)}>
                      导入结构化试题
                    </Button>
                    <Button icon={<PlusOutlined />} onClick={() => openCreateQuestion(paperDetail.id)}>
                      新建试题
                    </Button>
                  </>
                )}
              </Space>
            </Card>

            <Card size="small" title="试卷操作">
              <PaperActionButtons paper={paperDetail} canManage={canManageBase} onAction={runPaperAction} />
            </Card>

            <Card size="small" title={`试卷试题（${paperDetail.question_count}）`}>
              <Table<KnowledgeExamQuestion>
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={paperDetail.questions || []}
                locale={{ emptyText: <EmptyState description="该试卷暂无试题，可导入结构化 JSON 或人工新建" /> }}
                columns={[
                  { title: '题号', dataIndex: 'question_no', width: 70 },
                  {
                    title: '题型',
                    dataIndex: 'question_type',
                    width: 105,
                    render: (value: string) => <Tag>{enumLabel(config?.question_types, value)}</Tag>,
                  },
                  {
                    title: '题干',
                    key: 'stem',
                    render: (_v, row) => (
                      <span className="cq-ops-exam-stem">
                        {row.stem.length > 80 ? `${row.stem.slice(0, 80)}…` : row.stem}
                      </span>
                    ),
                  },
                  {
                    title: '答案/解析',
                    key: 'answer',
                    width: 130,
                    render: (_v, row) => (
                      <Space size={4} wrap>
                        <Tag color={row.has_answer ? 'green' : 'default'}>{row.has_answer ? '有答案' : '无答案'}</Tag>
                        <Tag color={row.has_analysis ? 'green' : 'default'}>{row.has_analysis ? '有解析' : '无解析'}</Tag>
                      </Space>
                    ),
                  },
                  {
                    title: '难度/分值',
                    key: 'diff',
                    width: 110,
                    render: (_v, row) => `${enumLabel(config?.difficulties, row.difficulty)} / ${row.score}分`,
                  },
                  {
                    title: '状态',
                    key: 'status',
                    width: 120,
                    render: (_v, row) => (
                      <Space size={4} wrap>{statusTag(row.status)}{reviewTag(row.review_status)}</Space>
                    ),
                  },
                  {
                    title: '操作',
                    key: 'actions',
                    width: 80,
                    render: (_v, row) => (
                      <Button size="small" onClick={() => void loadQuestionDetail(row.id)}>查看</Button>
                    ),
                  },
                ]}
              />
            </Card>

            <Card size="small" title="来源追溯">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={paperDetail.sources || []}
                locale={{ emptyText: <EmptyState description="暂无来源记录" /> }}
                columns={[
                  { title: '来源类型', dataIndex: 'source_type', width: 110, render: (value: string) => PAPER_SOURCE_LABEL[value] ?? value },
                  { title: '来源对象', key: 'ref', width: 180, render: (_v, row: { source_ref_type: string; source_ref_id: string }) => `${row.source_ref_type}${row.source_ref_id ? ` · ${row.source_ref_id}` : ''}` },
                  { title: '定位', dataIndex: 'locator', render: (value: string) => value || '—' },
                  { title: '版本', dataIndex: 'source_version_id', width: 150, render: (value: string) => value || '—' },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (value: string) => formatDateTime(value) },
                ]}
              />
            </Card>

            <Card size="small" title="审核记录">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={paperDetail.reviews || []}
                locale={{ emptyText: <EmptyState description="暂无审核记录" /> }}
                columns={[
                  { title: '动作', dataIndex: 'action', width: 120 },
                  { title: '状态', dataIndex: 'status', width: 110 },
                  { title: '审核人', dataIndex: 'reviewer', width: 150 },
                  { title: '原因', dataIndex: 'reason' },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (value: string) => formatDateTime(value) },
                ]}
              />
            </Card>
          </div>
        ) : (
          <EmptyState description="请选择试卷查看详情" />
        )}
      </Drawer>

      {/* ------------------------------------------------------ 新建/编辑试题 */}
      <Modal
        open={questionModalOpen}
        title={questionEditing ? `编辑试题草稿 · 第${questionEditing.question_no}题` : '新建试题'}
        width={860}
        confirmLoading={questionSaving}
        okText={questionEditing ? '保存' : '创建'}
        onCancel={() => setQuestionModalOpen(false)}
        onOk={() => void submitQuestion()}
      >
        <Form form={questionForm} layout="vertical" className="cq-ops-exam-form-grid">
          <Form.Item name="paper_id" label="所属试卷">
            <Select allowClear showSearch optionFilterProp="label" options={paperFormOptions} placeholder="留空表示独立试题" />
          </Form.Item>
          <Form.Item
            name="question_no"
            label="题号"
            rules={[{ required: true, message: '请输入题号' }]}
          >
            <Input maxLength={64} placeholder="如：1 / 17" />
          </Form.Item>
          <Form.Item
            name="question_type"
            label="题型"
            rules={[{ required: true, message: '请选择题型' }]}
          >
            <Select options={paperFilterOptions(config?.question_types)} placeholder="选择题型" />
          </Form.Item>
          <Form.Item name="difficulty" label="难度">
            <Select allowClear options={paperFilterOptions(config?.difficulties)} placeholder="可选" />
          </Form.Item>
          <Form.Item name="score" label="分值">
            <InputNumber min={0} max={1000} step={0.5} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item
            name="stem"
            label="题干"
            rules={[{ required: true, message: '请输入题干' }]}
            style={{ gridColumn: '1 / -1' }}
          >
            <Input.TextArea rows={3} placeholder="题干内容（支持换行）" />
          </Form.Item>
          <div style={{ gridColumn: '1 / -1' }}>
            <div className="cq-ops-field-label">选项（选择题/多选题等按需填写）</div>
            <OptionListEditor name="options" />
          </div>
          <Form.Item name="answer" label="答案（无答案请留空，不伪造）">
            <Input.TextArea rows={2} placeholder="标准答案；未录入时保持为空" />
          </Form.Item>
          <Form.Item name="analysis" label="解析（无解析请留空，不伪造）">
            <Input.TextArea rows={2} placeholder="题目解析；未录入时保持为空" />
          </Form.Item>
          <Form.Item name="knowledge_point_ids" label="知识点 ID（逗号分隔）" style={{ gridColumn: '1 / -1' }}>
            <Input placeholder="知识点资产 ID，多个用逗号分隔；不存在的 ID 仅保存不建关系" />
          </Form.Item>
          <Form.Item name="image_ids" label="配图（引用图片素材资产，不复制文件）" style={{ gridColumn: '1 / -1' }}>
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              options={imageOptions}
              placeholder="从当前场景图片素材中选择配图"
            />
          </Form.Item>
          <Form.Item name="source_page" label="来源页码">
            <InputNumber min={0} style={{ width: '100%' }} placeholder="起始页" />
          </Form.Item>
          <Form.Item name="source_page_end" label="来源结束页码">
            <InputNumber min={0} style={{ width: '100%' }} placeholder="结束页（可选）" />
          </Form.Item>
          <Form.Item name="source_version_id" label="来源版本">
            <Input maxLength={128} placeholder="如：paper-v1 / 文件 sha 前缀" />
          </Form.Item>
          <Form.Item name="license_type" label="版权/授权类型">
            <Input maxLength={100} placeholder="如：内部教研" />
          </Form.Item>
          <Form.Item name="source_bbox" label="来源 bbox（JSON 对象）" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={2} placeholder='{"x": 10, "y": 20, "w": 100, "h": 30}' />
          </Form.Item>
          <Form.Item name="source_text" label="来源原文" style={{ gridColumn: '1 / -1' }}>
            <Input.TextArea rows={2} placeholder="试卷中的原文摘录，用于来源追溯" />
          </Form.Item>
          <Form.Item name="source_note" label="来源说明" style={{ gridColumn: '1 / -1' }}>
            <Input maxLength={500} placeholder="可选" />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 试题详情 */}
      <Drawer
        open={questionDetailOpen}
        title={questionDetail ? `试题详情 · 第${questionDetail.question_no}题` : '试题详情'}
        width={820}
        onClose={() => setQuestionDetailOpen(false)}
        loading={questionDetailLoading}
      >
        {questionDetail ? (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              bordered
              size="small"
              items={[
                { key: 'status', label: '状态', children: statusTag(questionDetail.status) },
                { key: 'review', label: '审核状态', children: reviewTag(questionDetail.review_status) },
                { key: 'type', label: '题型', children: enumLabel(config?.question_types, questionDetail.question_type) },
                { key: 'difficulty', label: '难度', children: enumLabel(config?.difficulties, questionDetail.difficulty) },
                { key: 'score', label: '分值', children: `${questionDetail.score} 分` },
                { key: 'paper', label: '所属试卷', children: questionDetail.paper ? questionDetail.paper.title : '独立试题' },
                { key: 'source_paper', label: '来源试卷', children: questionDetail.source_paper_id || '—' },
                { key: 'source_version', label: '来源版本', children: questionDetail.source_version_id || '—' },
                { key: 'source_page', label: '来源页码', children: questionDetail.source_page ? (questionDetail.source_page_end && questionDetail.source_page_end !== questionDetail.source_page ? `${questionDetail.source_page}-${questionDetail.source_page_end}` : String(questionDetail.source_page)) : '—' },
                { key: 'license', label: '版权/授权', children: questionDetail.license_type || '未填写' },
                { key: 'bbox', label: '来源 bbox', children: Object.keys(questionDetail.source_bbox || {}).length ? <pre className="cq-ops-code">{JSON.stringify(questionDetail.source_bbox, null, 2)}</pre> : '—', span: 2 },
              ]}
            />

            <Card size="small" title="题干与选项">
              <div className="cq-ops-exam-stem">{questionDetail.stem}</div>
              {questionDetail.options && questionDetail.options.length > 0 ? (
                <div className="cq-ops-stack-tight" style={{ marginTop: 10 }}>
                  {questionDetail.options.map((option) => (
                    <div key={option.key} className="cq-ops-exam-stem">
                      <span className="cq-ops-code">{option.key}</span>. {option.text}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="cq-ops-muted" style={{ marginTop: 8 }}>无选项</div>
              )}
            </Card>

            <Card size="small" title="答案与解析">
              <div className="cq-ops-stack-tight">
                <div>
                  <span className="cq-ops-field-label">答案</span>
                  {questionDetail.has_answer ? (
                    <div className="cq-ops-exam-stem">{questionDetail.answer}</div>
                  ) : (
                    <Alert type="warning" showIcon title="暂无答案（未录入，系统不自动生成或伪造答案）" />
                  )}
                </div>
                <div>
                  <span className="cq-ops-field-label">解析</span>
                  {questionDetail.has_analysis ? (
                    <div className="cq-ops-exam-stem">{questionDetail.analysis}</div>
                  ) : (
                    <Alert type="warning" showIcon title="暂无解析（未录入，系统不自动生成或伪造解析）" />
                  )}
                </div>
              </div>
            </Card>

            <Card size="small" title="知识点">
              {questionDetail.knowledge_points && questionDetail.knowledge_points.length > 0 ? (
                <Space wrap>
                  {questionDetail.knowledge_points.map((item) => (
                    <Tag key={item.id} color={item.exists ? 'blue' : 'default'}>
                      {item.exists ? (item.title || item.id) : `${item.id}（未建知识点资产）`}
                    </Tag>
                  ))}
                </Space>
              ) : (
                <span className="cq-ops-muted">未关联知识点</span>
              )}
            </Card>

            <Card size="small" title="配图（引用图片素材资产）">
              {questionDetail.images && questionDetail.images.length > 0 ? (
                <div className="cq-ops-exam-image-grid">
                  {questionDetail.images.map((item) => (
                    <div className="cq-ops-exam-image-card" key={item.image_id}>
                      <img
                        src={item.content_url || knowledgeApi.imageContentUrl(sceneId, item.image_id)}
                        alt={item.title || item.file_name}
                        loading="lazy"
                      />
                      <span className="cq-ops-muted">{item.title || item.file_name}</span>
                      <span className="cq-ops-muted">{IMAGE_TYPE_LABEL[item.image_type] ?? item.image_type} · {item.width}×{item.height}</span>
                    </div>
                  ))}
                </div>
              ) : (
                <span className="cq-ops-muted">未引用配图</span>
              )}
            </Card>

            <Card size="small" title="来源原文">
              {questionDetail.source_text ? (
                <div className="cq-ops-exam-stem">{questionDetail.source_text}</div>
              ) : (
                <span className="cq-ops-muted">未录入来源原文</span>
              )}
              {questionDetail.source_note && (
                <div className="cq-ops-muted" style={{ marginTop: 6 }}>来源说明：{questionDetail.source_note}</div>
              )}
            </Card>

            <Card size="small" title="试题操作">
              <Space wrap style={{ marginBottom: 8 }}>
                {canManageBase && questionDetail.status === 'draft' && (
                  <Button icon={<EditOutlined />} onClick={() => void openEditQuestion(questionDetail)}>
                    编辑草稿
                  </Button>
                )}
              </Space>
              <QuestionActionButtons
                question={questionDetail}
                canManage={canManageBase}
                onAction={runQuestionAction}
              />
            </Card>

            <Card size="small" title="来源追溯">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={questionDetail.sources || []}
                locale={{ emptyText: <EmptyState description="暂无来源记录" /> }}
                columns={[
                  { title: '来源类型', dataIndex: 'source_type', width: 100, render: (value: string) => QUESTION_SOURCE_LABEL[value] ?? value },
                  { title: '来源对象', key: 'ref', render: (_v, row: { source_ref_type: string; source_ref_id: string; source_version_id: string }) => [row.source_ref_type, row.source_ref_id, row.source_version_id].filter(Boolean).join(' · ') || '—' },
                  { title: '定位', dataIndex: 'locator', width: 90 },
                  { title: '页码', dataIndex: 'page_start', width: 70 },
                  { title: '抽取器', dataIndex: 'extractor', width: 140 },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (value: string) => formatDateTime(value) },
                ]}
              />
            </Card>

            <Card size="small" title="审核记录">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={questionDetail.reviews || []}
                locale={{ emptyText: <EmptyState description="暂无审核记录" /> }}
                columns={[
                  { title: '动作', dataIndex: 'action', width: 120 },
                  { title: '状态', dataIndex: 'status', width: 110 },
                  { title: '审核人', dataIndex: 'reviewer', width: 150 },
                  { title: '原因', dataIndex: 'reason' },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (value: string) => formatDateTime(value) },
                ]}
              />
            </Card>
          </div>
        ) : (
          <EmptyState description="请选择试题查看详情" />
        )}
      </Drawer>

      {/* ------------------------------------------------------ 结构化 JSON 导入 */}
      <Modal
        open={importOpen}
        title="结构化试题批量导入"
        width={720}
        confirmLoading={importing}
        okText="开始导入"
        onCancel={() => setImportOpen(false)}
        onOk={() => void submitImport()}
      >
        <Form form={importForm} layout="vertical">
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 14 }}
            title="导入格式说明"
            description="支持 JSON 数组或包含 questions 数组的对象；每个试题需包含 question_no、question_type、stem，可选 options、answer、analysis、difficulty、score、knowledge_point_ids、image_ids、source_page、source_bbox、source_text。校验失败整批不写入；同试卷按 question_no 幂等（skip_existing 跳过 / upsert 更新草稿）。"
          />
          <Form.Item name="paper_id" label="目标试卷">
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              options={paperFormOptions}
              placeholder="留空表示导入为独立试题"
            />
          </Form.Item>
          <Form.Item name="mode" label="重复处理方式">
            <Select
              options={[
                { value: 'skip_existing', label: '跳过已存在试题（skip_existing）' },
                { value: 'upsert', label: '更新已存在草稿试题（upsert）' },
              ]}
            />
          </Form.Item>
          <Form.Item
            name="json"
            label="结构化 JSON"
            rules={[{ required: true, message: '请粘贴结构化 JSON' }]}
          >
            <Input.TextArea
              rows={10}
              placeholder={'[{"question_no":"1","question_type":"single_choice","stem":"题干","options":[{"key":"A","text":"选项"}],"answer":"","analysis":"","difficulty":"easy","score":3}]'}
            />
          </Form.Item>
          <Form.Item
            name="reason"
            label="操作原因"
            rules={[{ required: true, message: '请填写导入原因' }]}
          >
            <Input maxLength={500} placeholder="导入原因（写入审计与 X-Ops-Reason）" />
          </Form.Item>
        </Form>
      </Modal>

      {/* ------------------------------------------------------ 试卷库配置 */}
      <Modal
        open={configOpen}
        title="试卷库配置（题型 / 难度 / 学科 / 考试类型 / 导入参数）"
        width={760}
        confirmLoading={configSaving}
        okText="保存配置"
        onCancel={() => setConfigOpen(false)}
        onOk={() => void submitConfig()}
      >
        <Form form={configForm} layout="vertical">
          <div className="cq-ops-stack">
            <div>
              <div className="cq-ops-field-label">题型枚举（value 用于存储，label 用于展示）</div>
              <EnumListEditor name="question_types" />
            </div>
            <div>
              <div className="cq-ops-field-label">难度枚举</div>
              <EnumListEditor name="difficulties" />
            </div>
            <div>
              <div className="cq-ops-field-label">考试类型枚举</div>
              <EnumListEditor name="exam_types" />
            </div>
            <Form.Item name="subjects" label="学科列表（支持输入后回车添加）">
              <Select mode="tags" tokenSeparators={[',', '，']} placeholder="输入学科名称后回车" />
            </Form.Item>
            <div className="cq-ops-exam-form-grid">
              <Form.Item name="max_questions" label="单次导入最大试题数" rules={[{ required: true, message: '必填' }]}>
                <InputNumber min={1} max={5000} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="max_file_size_mb" label="原始试卷文件大小上限（MB）" rules={[{ required: true, message: '必填' }]}>
                <InputNumber min={1} max={200} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item name="allowed_extensions" label="允许的原始文件扩展名（逗号分隔）" style={{ gridColumn: '1 / -1' }}>
                <Input placeholder=".pdf, .docx, .doc, .txt, .md" />
              </Form.Item>
              <Form.Item name="auto_extract_enabled" label="自动抽题开关（能力暂未集成，开启也不会伪造抽取结果）">
                <Select
                  options={[
                    { value: false, label: '关闭' },
                    { value: true, label: '开启（仍会提示暂未开通）' },
                  ]}
                  style={{ width: '100%' }}
                />
              </Form.Item>
              <Form.Item name="auto_extract_note" label="自动抽题不可用提示文案" style={{ gridColumn: '1 / -1' }}>
                <Input.TextArea rows={2} maxLength={500} />
              </Form.Item>
            </div>
            <Form.Item
              name="reason"
              label="变更原因"
              rules={[{ required: true, message: '请填写配置变更原因' }]}
            >
              <Input maxLength={500} placeholder="配置变更原因（写入审计与 X-Ops-Reason）" />
            </Form.Item>
          </div>
        </Form>
      </Modal>
    </div>
  )
}
