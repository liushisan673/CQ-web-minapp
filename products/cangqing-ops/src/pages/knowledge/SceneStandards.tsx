import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Form,
  Input,
  Modal,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type KnowledgeBase,
  type KnowledgeSceneDocumentSummary,
  type KnowledgeStandard,
  type KnowledgeStandardDetail,
  type StandardScope,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'
import { navigate } from '../../router/hash'

export const STANDARD_TYPE_LABEL: Record<string, string> = {
  curriculum_standard: '课程标准',
  question_standard: '出题规范',
  drawing_standard: '画图规范',
  teaching_standard: '教学规范',
  agent_knowledge_pack: '智能体专项知识包',
}

const STANDARD_TYPE_OPTIONS = Object.entries(STANDARD_TYPE_LABEL).map(([value, label]) => ({ value, label }))

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  pending_review: '待审核',
  published: '已发布',
  archived: '已归档',
}

const REVIEW_LABEL: Record<string, string> = {
  none: '未审核',
  pending: '待审核',
  approved: '已通过',
  rejected: '已驳回',
}

const EFFECTIVE_LABEL: Record<string, string> = {
  draft: '草稿',
  pending_review: '待审核',
  archived: '已归档',
  scheduled: '待生效',
  expired: '已过期',
  effective: '生效中',
}

const DOC_STATUS_LABEL: Record<string, string> = {
  uploaded: '待处理', queued: '排队中', processing: '处理中', ready: '可检索',
  failed: '失败', paused: '已暂停', deleted: '已删除',
}

function statusTag(status: string) {
  const color = status === 'published' ? 'green' : status === 'pending_review' ? 'orange'
    : status === 'archived' ? 'default' : 'blue'
  return <Tag color={color}>{STATUS_LABEL[status] ?? status}</Tag>
}

function reviewTag(status: string) {
  const color = status === 'approved' ? 'green' : status === 'rejected' ? 'red'
    : status === 'pending' ? 'orange' : 'default'
  return <Tag color={color}>{REVIEW_LABEL[status] ?? status}</Tag>
}

function effectiveTag(item: KnowledgeStandard) {
  const state = item.effective_status || item.status
  const color = state === 'effective' ? 'green' : state === 'scheduled' ? 'gold'
    : state === 'expired' ? 'red' : state === 'archived' ? 'default' : 'blue'
  return <Tag color={color}>{EFFECTIVE_LABEL[state] ?? state}</Tag>
}

function parseList(text?: string): string[] {
  return String(text || '')
    .split(/[，,]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function scopeToForm(scope: StandardScope) {
  return {
    stages_input: (scope.stages ?? []).join('，'),
    grades_input: (scope.grades ?? []).join('，'),
    subjects_input: (scope.subjects ?? []).join('，'),
    agents_input: scope.agents ?? [],
    kb_input: scope.knowledge_base_ids ?? [],
    textbook_input: (scope.textbook_versions ?? []).join('，'),
    scope_note: scope.note ?? '',
  }
}

function buildScope(values: Record<string, unknown>): StandardScope {
  const scope: StandardScope = {}
  const mapping: Array<[string, keyof StandardScope]> = [
    ['stages_input', 'stages'],
    ['grades_input', 'grades'],
    ['subjects_input', 'subjects'],
    ['textbook_input', 'textbook_versions'],
  ]
  for (const [field, key] of mapping) {
    const list = parseList(String(values[field] ?? ''))
    if (list.length) (scope as Record<string, unknown>)[key] = list
  }
  const bases = Array.isArray(values.kb_input)
    ? values.kb_input.map(String).filter(Boolean)
    : parseList(String(values.kb_input ?? ''))
  if (bases.length) scope.knowledge_base_ids = bases
  const agents = Array.isArray(values.agents_input)
    ? values.agents_input.map(String).filter(Boolean)
    : parseList(String(values.agents_input ?? ''))
  if (agents.length) scope.agents = agents
  if (values.scope_note) scope.note = String(values.scope_note)
  return scope
}

function scopeSummary(scope: StandardScope): string[] {
  const out: string[] = []
  if (scope.stages?.length) out.push(`学段：${scope.stages.join('、')}`)
  if (scope.grades?.length) out.push(`年级：${scope.grades.join('、')}`)
  if (scope.subjects?.length) out.push(`科目：${scope.subjects.join('、')}`)
  if (scope.textbook_versions?.length) out.push(`教材：${scope.textbook_versions.join('、')}`)
  if (scope.agents?.length) out.push(`Agent：${scope.agents.join('、')}`)
  if (scope.knowledge_base_ids?.length) out.push(`知识库：${scope.knowledge_base_ids.join('、')}`)
  if (scope.note) out.push(`备注：${scope.note}`)
  return out
}

export default function SceneStandards({ sceneId }: { sceneId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')

  const [items, setItems] = useState<KnowledgeStandard[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [filters, setFilters] = useState({ q: '', standard_type: '', status: '', review_status: '' })
  const [qInput, setQInput] = useState('')

  const [docs, setDocs] = useState<KnowledgeSceneDocumentSummary[]>([])
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [agentOptions, setAgentOptions] = useState<Array<{ value: string; label: string }>>([])

  const [createOpen, setCreateOpen] = useState(false)
  const [createForm] = Form.useForm()
  const docSource = Form.useWatch('doc_source', createForm) ?? 'existing'
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [creating, setCreating] = useState(false)

  const [editOpen, setEditOpen] = useState(false)
  const [editing, setEditing] = useState<KnowledgeStandard | null>(null)
  const [editForm] = Form.useForm()
  const [savingEdit, setSavingEdit] = useState(false)

  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<KnowledgeStandardDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  const docOptions = useMemo(
    () => docs
      .filter((d) => Boolean(d.knowledge_base_id)
        && bases.some((base) => base.id === d.knowledge_base_id && base.status === 'active')
        && (!editing || d.knowledge_base_id === editing.knowledge_base_id))
      .map((d) => ({
        value: d.id,
        label: `${d.file_name} · ${d.knowledge_base_name || '知识库'}（${DOC_STATUS_LABEL[d.status] ?? d.status}）`,
      })),
    [docs, editing, bases],
  )
  const baseOptions = useMemo(
    () => bases.filter((b) => b.status === 'active').map((b) => ({ value: b.id, label: b.name })),
    [bases],
  )
  const canManageStandard = (item: KnowledgeStandard) =>
    canManage && Boolean(item.knowledge_base_id) && bases.some((base) => base.id === item.knowledge_base_id && base.status === 'active')

  const loadStandards = useCallback(async () => {
    setLoading(true)
    try {
      const data = await knowledgeApi.listStandards(sceneId, {
        q: filters.q || undefined,
        standard_type: filters.standard_type || undefined,
        status: filters.status || undefined,
        review_status: filters.review_status || undefined,
        limit: 100,
      })
      setItems(data.items ?? [])
      setTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      message.error(errorMessage(err, '加载标准知识失败'))
    } finally {
      setLoading(false)
    }
  }, [sceneId, filters, message])

  const loadRefs = useCallback(async () => {
    try {
      const [docData, baseData, bindingData] = await Promise.all([
        knowledgeApi.listSceneDocuments(sceneId, { limit: 200 }),
        knowledgeApi.listBases(sceneId, { limit: 100 }),
        knowledgeApi.listAgentBindings(sceneId),
      ])
      setDocs(docData.items ?? [])
      setBases(baseData.items ?? [])
      setAgentOptions((bindingData.items ?? [])
        .filter(item => item.status === 'active')
        .map(item => ({ value: item.employee_id, label: item.employee_name ? `${item.employee_name}（${item.employee_id}）` : item.employee_id })))
    } catch {
      // 参考数据失败不阻塞列表
    }
  }, [sceneId])

  useEffect(() => { void loadStandards() }, [loadStandards])
  useEffect(() => { void loadRefs() }, [loadRefs])

  function openCreate() {
    setUploadFile(null)
    createForm.resetFields()
    createForm.setFieldsValue({
      doc_source: 'existing',
      standard_type: 'curriculum_standard',
    })
    setCreateOpen(true)
  }

  async function submitCreate() {
    let values
    try { values = await createForm.validateFields() } catch { return }
    setCreating(true)
    let documentId = String(values.document_id || '')
    try {
      if (values.doc_source === 'upload') {
        if (!uploadFile) {
          message.warning('请选择要上传的文档')
          setCreating(false)
          return
        }
        const metadata: Record<string, string> = {}
        for (const [field, key] of [
          ['upload_stage', 'stage'], ['upload_grade', 'grade'],
          ['upload_subject', 'subject'], ['upload_textbook_version', 'textbook_version'],
        ] as Array<[string, string]>) {
          if (values[field]) metadata[key] = String(values[field]).trim()
        }
        const uploaded = await knowledgeApi.uploadDocument(sceneId, String(values.upload_base_id || ''), uploadFile, {
          metadata,
        })
        documentId = uploaded.document_id
      }
      if (!documentId) {
        message.warning('请选择或上传绑定文档')
        setCreating(false)
        return
      }
      await knowledgeApi.createStandard(sceneId, {
        standard_type: values.standard_type,
        title: values.title,
        summary: values.summary || '',
        document_id: documentId,
        scope: buildScope(values),
        effective_from: values.effective_from || '',
        effective_to: values.effective_to || '',
      })
      message.success('标准知识已创建（草稿）')
      setCreateOpen(false)
      await Promise.all([loadStandards(), loadRefs()])
    } catch (err) {
      message.error(errorMessage(err, '创建标准知识失败'))
    } finally {
      setCreating(false)
    }
  }

  function openEdit(item: KnowledgeStandard) {
    if (!canManageStandard(item)) {
      message.info('历史未归属或所属知识库已停用的标准为只读')
      return
    }
    setEditing(item)
    editForm.setFieldsValue({
      title: item.title,
      summary: item.summary,
      standard_type: item.standard_type,
      document_id: item.document_id,
      effective_from: item.effective_from,
      effective_to: item.effective_to,
      ...scopeToForm(item.scope || {}),
    })
    setEditOpen(true)
  }

  async function submitEdit() {
    if (!editing || !canManageStandard(editing)) return
    let values
    try { values = await editForm.validateFields() } catch { return }
    setSavingEdit(true)
    try {
      await knowledgeApi.updateStandard(sceneId, editing.id, {
        title: values.title,
        summary: values.summary || '',
        standard_type: values.standard_type,
        document_id: values.document_id,
        scope: buildScope(values),
        effective_from: values.effective_from || '',
        effective_to: values.effective_to || '',
      })
      message.success('标准知识已更新')
      setEditOpen(false)
      await loadStandards()
    } catch (err) {
      message.error(errorMessage(err, '更新标准知识失败'))
    } finally {
      setSavingEdit(false)
    }
  }

  async function loadDetail(standardId: string) {
    setDetailOpen(true)
    setDetailLoading(true)
    setDetail(null)
    try {
      const data = await knowledgeApi.getStandard(sceneId, standardId)
      setDetail(data)
    } catch (err) {
      message.error(errorMessage(err, '加载标准详情失败'))
    } finally {
      setDetailLoading(false)
    }
  }

  async function runAction(item: KnowledgeStandard, action: string, okText: string) {
    if (!canManageStandard(item)) {
      message.info('历史未归属或所属知识库已停用的标准为只读')
      return
    }
    try {
      await knowledgeApi.standardAction(sceneId, item.id, { action }, `${STANDARD_TYPE_LABEL[item.standard_type] ?? item.standard_type}：${okText}`)
      message.success(okText)
      await loadStandards()
      if (detailOpen && detail?.id === item.id) await loadDetail(item.id)
    } catch (err) {
      message.error(errorMessage(err, `${okText}失败`))
      throw err
    }
  }

  const columns: ColumnsType<KnowledgeStandard> = [
    {
      title: '标准知识',
      key: 'title',
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <a onClick={() => void loadDetail(r.id)}>{r.title}</a>
          <span className="cq-ops-muted">{r.summary || '未填写说明'}</span>
        </div>
      ),
    },
    {
      title: '分类',
      dataIndex: 'standard_type',
      key: 'type',
      width: 150,
      render: (v: string) => <Tag>{STANDARD_TYPE_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '版本',
      key: 'version',
      width: 80,
      render: (_v, r) => <span className="cq-ops-code">v{r.version}</span>,
    },
    {
      title: '绑定文档',
      key: 'document',
      width: 210,
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <span>{r.document?.file_name || r.document_id}</span>
          {r.document && <span className="cq-ops-muted">{r.document.knowledge_base_name || r.document.knowledge_base_id} · {DOC_STATUS_LABEL[r.document.status] ?? r.document.status}</span>}
        </div>
      ),
    },
    {
      title: '适用范围',
      key: 'scope',
      width: 210,
      render: (_v, r) => {
        const parts = scopeSummary(r.scope || {})
        if (!parts.length) return <span className="cq-ops-muted">全部范围</span>
        return (
          <div className="cq-ops-tag-list">
            {parts.map((part) => <Tag key={part}>{part}</Tag>)}
          </div>
        )
      },
    },
    {
      title: '生效时间',
      key: 'effective',
      width: 190,
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <div>{effectiveTag(r)}</div>
          <span className="cq-ops-muted">
            {r.effective_from || '立即生效'} ~ {r.effective_to || '长期'}
          </span>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 150,
      render: (_v, r) => (
        <Space size={4} direction="vertical">
          {statusTag(r.status)}
          {reviewTag(r.review_status)}
        </Space>
      ),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated',
      width: 165,
      render: (v: string) => formatDateTime(v),
    },
    {
      title: '操作',
      key: 'actions',
      width: 280,
      fixed: 'right',
      render: (_v, r) => {
        const actions: ReactNode[] = [
          <Button key="detail" size="small" onClick={() => void loadDetail(r.id)}>详情</Button>,
        ]
        if (!canManageStandard(r)) return <Space wrap size={6}>{actions}</Space>
        if (r.status === 'draft') {
          actions.push(
            <Button key="edit" size="small" onClick={() => openEdit(r)}>编辑</Button>,
            <SensitiveAction
              key="submit"
              size="small"
              buttonText="提交审核"
              title="提交标准审核"
              description="提交后标准进入待审核状态，审核通过并发布后才会进入智能体检索。"
              onConfirm={() => runAction(r, 'submit_review', '已提交审核')}
            />,
          )
        }
        if (r.status === 'pending_review' && r.review_status === 'pending') {
          actions.push(
            <SensitiveAction
              key="approve"
              size="small"
              buttonText="审核通过"
              title="审核通过标准知识"
              description="确认标准内容、适用范围与生效时间无误。"
              onConfirm={() => runAction(r, 'approve', '已审核通过')}
            />,
            <SensitiveAction
              key="reject"
              size="small"
              danger
              buttonText="驳回"
              title="驳回标准知识"
              description="驳回后标准回到草稿状态，可修改后重新提交。"
              onConfirm={() => runAction(r, 'reject', '已驳回')}
            />,
          )
        }
        if (r.status === 'pending_review' && r.review_status === 'approved') {
          actions.push(
            <SensitiveAction
              key="publish"
              size="small"
              type="primary"
              buttonText="发布"
              title="发布标准知识"
              description="发布后按生效时间与适用范围进入智能体检索；同版本谱系其他已发布版本将自动归档。"
              confirmText="发布"
              onConfirm={() => runAction(r, 'publish', '已发布')}
            />,
          )
        }
        if (r.status === 'published' || r.status === 'archived') {
          actions.push(
            <SensitiveAction
              key="newver"
              size="small"
              buttonText="新建版本"
              title="新建标准版本"
              description="基于当前版本创建新的草稿版本，旧版本在草稿期间保持生效。"
              confirmText="新建版本"
              onConfirm={() => runAction(r, 'new_version', '已创建新版本草稿')}
            />,
          )
        }
        if (r.status !== 'archived') {
          actions.push(
            <SensitiveAction
              key="archive"
              size="small"
              danger
              buttonText="归档"
              title="归档标准知识"
              description="归档后该标准不再进入智能体检索结果，不可直接编辑（可新建版本）。"
              onConfirm={() => runAction(r, 'archive', '已归档')}
            />,
          )
        }
        return <Space wrap size={6}>{actions}</Space>
      },
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Card
        title="标准知识"
        extra={
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void loadStandards()} loading={loading}>刷新</Button>
            {canManage && (
              <Button type="primary" icon={<PlusOutlined />} onClick={openCreate} disabled={baseOptions.length === 0}>新建标准知识</Button>
            )}
          </Space>
        }
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 14 }}
          title="标准知识与文档库共用正文、切片与版本"
          description="标准发布并处于生效时间且适用范围匹配时，绑定的文档才会进入智能体检索；草稿、待审核、未生效或已归档标准绑定的文档不会被检索到。"
        />
        <div className="cq-ops-filter-bar" style={{ marginBottom: 14 }}>
          <div className="cq-ops-filter-item">
            <span>关键词</span>
            <Input
              allowClear
              placeholder="标题 / 说明"
              value={qInput}
              onChange={(e) => setQInput(e.target.value)}
              onPressEnter={() => setFilters((prev) => ({ ...prev, q: qInput.trim() }))}
              style={{ width: 200 }}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span>分类</span>
            <Select
              allowClear
              placeholder="全部类型"
              value={filters.standard_type || undefined}
              options={STANDARD_TYPE_OPTIONS}
              onChange={(value) => setFilters((prev) => ({ ...prev, standard_type: value || '' }))}
              style={{ width: 160 }}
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
              style={{ width: 130 }}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span>审核状态</span>
            <Select
              allowClear
              placeholder="全部审核状态"
              value={filters.review_status || undefined}
              options={Object.entries(REVIEW_LABEL).map(([value, label]) => ({ value, label }))}
              onChange={(value) => setFilters((prev) => ({ ...prev, review_status: value || '' }))}
              style={{ width: 130 }}
            />
          </div>
          <Button onClick={() => setFilters((prev) => ({ ...prev, q: qInput.trim() }))}>搜索</Button>
          <Button
            onClick={() => {
              setQInput('')
              setFilters({ q: '', standard_type: '', status: '', review_status: '' })
            }}
          >
            重置
          </Button>
        </div>
        {!loading && items.length === 0 ? (
          <EmptyState
            title="暂无标准知识"
            description={canManage ? '点击「新建标准知识」绑定或上传文档，创建课程标准/出题规范/教学规范等。' : '当前场景尚未配置标准知识。'}
          />
        ) : (
          <Table<KnowledgeStandard>
            rowKey="id"
            loading={loading}
            dataSource={items}
            columns={columns}
            pagination={{ pageSize: 20, total, showSizeChanger: false }}
            scroll={{ x: 1480 }}
          />
        )}
      </Card>

      <Modal
        open={createOpen}
        title="新建标准知识"
        width={720}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void submitCreate()}
        confirmLoading={creating}
        okText="创建草稿"
      >
        <Form form={createForm} layout="vertical" initialValues={{ doc_source: 'existing', standard_type: 'curriculum_standard' }}>
          <Form.Item name="title" label="标准标题" rules={[{ required: true, message: '请输入标准标题' }]}>
            <Input maxLength={200} placeholder="例如：高中数学课程标准（函数模块）" />
          </Form.Item>
          <Form.Item name="standard_type" label="分类" rules={[{ required: true, message: '请选择标准分类' }]}>
            <Select options={STANDARD_TYPE_OPTIONS} />
          </Form.Item>
          <Form.Item name="doc_source" label="正文来源（复用文档库）" rules={[{ required: true }]}>
            <Radio.Group>
              <Radio.Button value="existing">绑定已有文档</Radio.Button>
              <Radio.Button value="upload">上传新文档</Radio.Button>
            </Radio.Group>
          </Form.Item>
          {docSource === 'existing' ? (
            <Form.Item
              name="document_id"
              label="绑定文档"
              rules={[{ required: true, message: '请选择场景内文档' }]}
              extra="文档正文、切片与版本复用知识库文档；请先在知识库页签上传并完成加工。"
            >
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择场景内文档"
                options={docOptions}
                notFoundContent="当前场景暂无可绑定文档，请先在知识库页签上传"
              />
            </Form.Item>
          ) : (
            <>
              <Form.Item
                name="upload_base_id"
                label="上传到知识库"
                rules={[{ required: true, message: '请选择已启用的知识库' }]}
              >
                <Select placeholder="选择已启用知识库" options={baseOptions} notFoundContent="暂无已启用知识库" />
              </Form.Item>
              <Form.Item label="选择文档文件" required>
                <Upload
                  maxCount={1}
                  beforeUpload={(file) => {
                    setUploadFile(file)
                    return false
                  }}
                  onRemove={() => setUploadFile(null)}
                >
                  <Button icon={<UploadOutlined />}>选择文档</Button>
                </Upload>
                <div className="cq-ops-form-hint">
                  支持 txt / md / csv / json / yaml / pdf / docx / xlsx；上传后进入统一文档加工流水线。
                </div>
              </Form.Item>
              <Space wrap style={{ width: '100%' }}>
                <Form.Item name="upload_stage" label="学段（可选）"><Input placeholder="初中 / 高中" style={{ width: 130 }} /></Form.Item>
                <Form.Item name="upload_grade" label="年级（可选）"><Input placeholder="初中二年级" style={{ width: 150 }} /></Form.Item>
                <Form.Item name="upload_subject" label="科目（可选）"><Input placeholder="数学" style={{ width: 130 }} /></Form.Item>
                <Form.Item name="upload_textbook_version" label="教材版本（可选）"><Input placeholder="人教版八年级数学上册" style={{ width: 220 }} /></Form.Item>
              </Space>
            </>
          )}
          <Form.Item name="summary" label="说明">
            <Input.TextArea rows={2} maxLength={2000} placeholder="标准用途、版本说明等" />
          </Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="stages_input" label="适用学段（逗号分隔）"><Input placeholder="初中，高中" style={{ width: 200 }} /></Form.Item>
            <Form.Item name="grades_input" label="适用年级（逗号分隔）"><Input placeholder="初中二年级，高中一年级" style={{ width: 230 }} /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="subjects_input" label="适用科目（逗号分隔）"><Input placeholder="数学，物理" style={{ width: 200 }} /></Form.Item>
            <Form.Item name="agents_input" label="适用智能体（可选）"><Select mode="multiple" allowClear showSearch optionFilterProp="label" options={agentOptions} placeholder="留空表示全部智能体" style={{ minWidth: 260 }} /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="textbook_input" label="教材版本（逗号分隔，可选）"><Input placeholder="人教版八年级数学上册" style={{ width: 230 }} /></Form.Item>
            <Form.Item name="kb_input" label="适用知识库（可选）"><Select mode="multiple" allowClear showSearch optionFilterProp="label" options={baseOptions} placeholder="留空表示不限定" style={{ minWidth: 260 }} /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="effective_from" label="生效开始（YYYY-MM-DD，可空）"><Input placeholder="留空立即生效" style={{ width: 200 }} /></Form.Item>
            <Form.Item name="effective_to" label="生效结束（YYYY-MM-DD，可空）"><Input placeholder="留空长期有效" style={{ width: 200 }} /></Form.Item>
          </Space>
          <Form.Item name="scope_note" label="范围备注"><Input maxLength={500} /></Form.Item>
        </Form>
      </Modal>

      <Modal
        open={editOpen}
        title={`编辑标准知识${editing ? `（v${editing.version}）` : ''}`}
        width={720}
        onCancel={() => setEditOpen(false)}
        onOk={() => void submitEdit()}
        confirmLoading={savingEdit}
        okText="保存"
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="title" label="标准标题" rules={[{ required: true, message: '请输入标准标题' }]}>
            <Input maxLength={200} />
          </Form.Item>
          <Form.Item name="standard_type" label="分类" rules={[{ required: true }]}>
            <Select options={STANDARD_TYPE_OPTIONS} />
          </Form.Item>
          <Form.Item name="document_id" label="绑定文档" rules={[{ required: true, message: '请选择文档' }]}>
            <Select showSearch optionFilterProp="label" options={docOptions} />
          </Form.Item>
          <Form.Item name="summary" label="说明">
            <Input.TextArea rows={2} maxLength={2000} />
          </Form.Item>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="stages_input" label="适用学段"><Input placeholder="初中，高中" style={{ width: 200 }} /></Form.Item>
            <Form.Item name="grades_input" label="适用年级"><Input style={{ width: 230 }} /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="subjects_input" label="适用科目"><Input style={{ width: 200 }} /></Form.Item>
            <Form.Item name="agents_input" label="适用智能体"><Select mode="multiple" allowClear showSearch optionFilterProp="label" options={agentOptions} placeholder="留空表示全部智能体" style={{ minWidth: 260 }} /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="textbook_input" label="教材版本"><Input style={{ width: 230 }} /></Form.Item>
            <Form.Item name="kb_input" label="适用知识库"><Select mode="multiple" allowClear showSearch optionFilterProp="label" options={baseOptions} placeholder="留空表示不限定" style={{ minWidth: 260 }} /></Form.Item>
          </Space>
          <Space wrap style={{ width: '100%' }}>
            <Form.Item name="effective_from" label="生效开始（YYYY-MM-DD）"><Input style={{ width: 200 }} /></Form.Item>
            <Form.Item name="effective_to" label="生效结束（YYYY-MM-DD）"><Input style={{ width: 200 }} /></Form.Item>
          </Space>
          <Form.Item name="scope_note" label="范围备注"><Input maxLength={500} /></Form.Item>
        </Form>
      </Modal>

      <Drawer
        open={detailOpen}
        title={detail ? detail.title : '标准知识详情'}
        width={720}
        onClose={() => setDetailOpen(false)}
        loading={detailLoading}
      >
        {detail && (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              size="small"
              bordered
              items={[
                { key: 'type', label: '分类', children: STANDARD_TYPE_LABEL[detail.standard_type] ?? detail.standard_type },
                { key: 'base', label: '所属知识库', children: detail.document?.knowledge_base_name || detail.knowledge_base_id || '历史未归属' },
                { key: 'version', label: '当前版本', children: `v${detail.version}` },
                { key: 'status', label: '状态', children: <Space>{statusTag(detail.status)}{reviewTag(detail.review_status)}</Space> },
                { key: 'eff', label: '生效状态', children: effectiveTag(detail) },
                { key: 'from', label: '生效开始', children: detail.effective_from || '立即生效' },
                { key: 'to', label: '生效结束', children: detail.effective_to || '长期有效' },
                { key: 'doc', label: '绑定文档', children: detail.document ? `${detail.document.file_name}（${DOC_STATUS_LABEL[detail.document.status] ?? detail.document.status}）` : detail.document_id },
                { key: 'chapters', label: '章节数', children: detail.document?.chapter_count ?? 0 },
                { key: 'summary', label: '说明', span: 2, children: detail.summary || '—' },
                { key: 'scope', label: '适用范围', span: 2, children: scopeSummary(detail.scope || {}).length ? (
                  <div className="cq-ops-tag-list">
                    {scopeSummary(detail.scope || {}).map((part) => <Tag key={part}>{part}</Tag>)}
                  </div>
                ) : '全部范围' },
              ]}
            />
            <Card size="small" title="版本历史">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={detail.versions}
                columns={[
                  { title: '版本', dataIndex: 'version', width: 70, render: (v: number) => `v${v}` },
                  { title: '状态', dataIndex: 'status', width: 110, render: (v: string) => statusTag(v) },
                  { title: '审核', dataIndex: 'review_status', width: 100, render: (v: string) => reviewTag(v) },
                  { title: '生效开始', dataIndex: 'effective_from', render: (v: string) => v || '立即' },
                  { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                ]}
              />
            </Card>
            <Card size="small" title="来源追溯">
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={detail.sources}
                columns={[
                  { title: '来源类型', dataIndex: 'source_ref_type', render: (v: string, r) => `${v || r.source_type} / ${r.source_ref_id}` },
                  { title: '来源版本', dataIndex: 'source_version_id', render: (v: string) => v || '—' },
                  { title: '抽取器', dataIndex: 'extractor' },
                  { title: '置信度', dataIndex: 'confidence', width: 90, render: (v: number) => Number(v ?? 0).toFixed(2) },
                  { title: '记录时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                ]}
              />
            </Card>
            <Card size="small" title="审核与操作记录">
              {detail.reviews.length === 0 ? (
                <EmptyState title="暂无记录" />
              ) : (
                <Space direction="vertical" style={{ width: '100%' }}>
                  {detail.reviews.map((review) => (
                    <div key={review.id} className="cq-ops-provider-card" style={{ padding: 12 }}>
                      <Space wrap>
                        <Tag>{review.action}</Tag>
                        <span>{review.reviewer || '系统'}</span>
                        <span className="cq-ops-muted">{formatDateTime(review.created_at)}</span>
                      </Space>
                      <div className="cq-ops-muted" style={{ marginTop: 6 }}>{review.reason || '未填写原因'}</div>
                    </div>
                  ))}
                </Space>
              )}
            </Card>
            <div>
              <Button onClick={() => navigate(`/knowledge/${encodeURIComponent(sceneId)}/bases`)}>
                前往知识库文档页查看/加工绑定文档
              </Button>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  )
}
