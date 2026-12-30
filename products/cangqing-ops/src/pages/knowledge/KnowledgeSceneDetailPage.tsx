import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Collapse,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Radio,
  Select,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type AgentBinding,
  type KnowledgeBase,
  type KnowledgeChunk,
  type KnowledgeDocument,
  type KnowledgeIngestRun,
  type KnowledgeScene,
  type KnowledgeVersion,
  type MetadataSchemaResponse,
  type RetrievalConfigResponse,
  type RetrievalHealth,
  type RetrievalTestResult,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'

type SectionKey = 'overview' | 'bases' | 'jobs' | 'retrieval-test' | 'agents' | 'settings' | 'quality'

const SECTIONS: Array<{ key: SectionKey; label: string }> = [
  { key: 'overview', label: '概览' },
  { key: 'bases', label: '知识库' },
  { key: 'jobs', label: '加工任务' },
  { key: 'retrieval-test', label: '检索测试' },
  { key: 'agents', label: '智能体关联' },
  { key: 'settings', label: '场景设置' },
  { key: 'quality', label: '质量与审计' },
]

const SCENE_STATUS_LABEL: Record<string, string> = {
  draft: '草稿', active: '已启用', disabled: '已停用', archived: '已归档',
}
const BASE_STATUS_LABEL: Record<string, string> = {
  active: '已启用', disabled: '已停用', archived: '已归档',
}
const DOC_STATUS_LABEL: Record<string, string> = {
  uploaded: '待处理', queued: '排队中', processing: '处理中', ready: '可检索',
  failed: '失败', paused: '已暂停', deleted: '已删除',
}
const RUN_STATUS_LABEL: Record<string, string> = {
  queued: '排队中', parsing: '解析中', chunking: '切片中', embedding: '向量化中',
  indexing: '索引中', succeeded: '已完成', failed: '失败', cancelled: '已取消', dead_letter: '死信',
}
const HEALTH_LABEL: Record<string, string> = {
  healthy: '健康', degraded: '降级', unavailable: '不可用', pending: '待检查',
}

function parseJsonObject(text: string, label: string): Record<string, unknown> {
  const raw = text.trim()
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

function sceneStatusTag(status: string) {
  const color = status === 'active' ? 'green' : status === 'draft' ? 'blue' : status === 'disabled' ? 'orange' : 'default'
  return <Tag color={color}>{SCENE_STATUS_LABEL[status] ?? status}</Tag>
}

function baseStatusTag(status: string) {
  const color = status === 'active' ? 'green' : status === 'disabled' ? 'orange' : 'default'
  return <Tag color={color}>{BASE_STATUS_LABEL[status] ?? status}</Tag>
}

function healthTag(health?: string) {
  const value = health || 'pending'
  const color = value === 'healthy' ? 'green' : value === 'degraded' ? 'orange' : value === 'unavailable' ? 'red' : 'default'
  return <Tag color={color}>{HEALTH_LABEL[value] ?? value}</Tag>
}

function formatBytes(size?: number): string {
  const value = Number(size || 0)
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / 1024 / 1024).toFixed(2)} MB`
}

type PageProps = {
  sceneId: string
  baseId?: string
  section: string
}

export default function KnowledgeSceneDetailPage({ sceneId, baseId, section }: PageProps) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')
  const canRead = hasPerm('ops.knowledge.read')
  const [scene, setScene] = useState<KnowledgeScene | null>(null)
  const [health, setHealth] = useState<RetrievalHealth | null>(null)
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)

  const loadScene = useCallback(async (signal?: AbortSignal) => {
    if (!canRead) return
    setLoading(true)
    setError(null)
    try {
      const [sceneData, healthData, baseData] = await Promise.all([
        knowledgeApi.getScene(sceneId, signal),
        knowledgeApi.getSceneHealth(sceneId).catch(() => null),
        knowledgeApi.listBases(sceneId, { limit: 100 }),
      ])
      if (signal?.aborted) return
      setScene(sceneData)
      setHealth(healthData)
      setBases(baseData.items ?? [])
    } catch (err) {
      if (!signal?.aborted) setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [canRead, sceneId])

  useEffect(() => {
    const controller = new AbortController()
    void loadScene(controller.signal)
    return () => controller.abort()
  }, [loadScene])

  const refresh = () => void loadScene()

  if (!canRead) {
    return (
      <div className="cq-ops-page">
        <ErrorState title="无权限访问" message="当前运营账号缺少 ops.knowledge.read 权限。" />
      </div>
    )
  }
  if (loading && !scene) {
    return (
      <div className="cq-ops-page">
        <Card loading />
      </div>
    )
  }
  if (error && !scene) {
    return (
      <div className="cq-ops-page">
        <ErrorState title="加载场景失败" message={errorMessage(error, '请稍后重试')} onRetry={refresh} />
      </div>
    )
  }
  if (!scene) {
    return (
      <div className="cq-ops-page">
        <EmptyState title="场景不存在" description="请返回知识场景列表重新选择。" />
      </div>
    )
  }

  const sectionKey: SectionKey = SECTIONS.some((item) => item.key === section) ? (section as SectionKey) : 'overview'
  const go = (key: SectionKey) => navigate(`/knowledge/${encodeURIComponent(sceneId)}/${key}`)

  async function runAction(action: () => Promise<unknown>, okText: string) {
    try {
      await action()
      message.success(okText)
      refresh()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
    }
  }

  return (
    <div className="cq-ops-page cq-ops-knowledge-detail-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <Space align="center" wrap>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/knowledge')}>返回</Button>
            <h2>{scene.name}</h2>
            {sceneStatusTag(scene.status)}
            {healthTag(scene.retrieval_health)}
            <span className="cq-ops-code">{scene.scene_key}</span>
          </Space>
          <p className="cq-ops-page-desc">{scene.description || '未填写场景说明'}</p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={refresh} loading={loading}>刷新</Button>
          {canManage && ['draft', 'disabled'].includes(scene.status) && (
            <SensitiveAction
              buttonText="启用场景"
              title={`启用场景「${scene.name}」`}
              description="启用要求至少一个 active 知识库且具备有效可检索内容；成功后可被 Agent 检索。"
              type="primary"
              onConfirm={async (reason) => {
                await runAction(() => knowledgeApi.activateScene(scene.id, reason), '场景已启用')
              }}
            />
          )}
          {canManage && scene.status === 'active' && (
            <SensitiveAction
              buttonText="停用场景"
              title={`停用场景「${scene.name}」`}
              description="停用后新的 Agent 检索立即被拒绝，数据和配置保留。"
              danger
              onConfirm={async (reason) => {
                await runAction(() => knowledgeApi.disableScene(scene.id, reason), '场景已停用')
              }}
            />
          )}
          {canManage && scene.status === 'disabled' && (
            <SensitiveAction
              buttonText="归档场景"
              title={`归档场景「${scene.name}」`}
              description="归档后场景只读；存在活跃 Agent 绑定或运行中任务时会拒绝。"
              requireReason={false}
              danger
              onConfirm={async (reason) => {
                await runAction(() => knowledgeApi.archiveScene(scene.id, reason), '场景已归档')
              }}
            />
          )}
        </div>
      </div>

      <Tabs
        activeKey={sectionKey}
        onChange={(key) => go(key as SectionKey)}
        items={SECTIONS.map((item) => ({ key: item.key, label: item.label }))}
      />

      {sectionKey === 'overview' && (
        <SceneOverview scene={scene} health={health} bases={bases} onGo={go} />
      )}
      {sectionKey === 'bases' && (
        <SceneBases scene={scene} bases={bases} baseId={baseId} reloadAll={refresh} reloadBases={refresh} />
      )}
      {sectionKey === 'jobs' && <SceneJobs sceneId={sceneId} bases={bases} />}
      {sectionKey === 'retrieval-test' && <SceneRetrievalTest scene={scene} bases={bases} />}
      {sectionKey === 'agents' && <SceneAgents sceneId={sceneId} />}
      {sectionKey === 'settings' && <SceneSettings scene={scene} bases={bases} reloadAll={refresh} />}
      {sectionKey === 'quality' && <SceneQuality health={health} bases={bases} onGo={go} />}
    </div>
  )
}

// ---------------------------------------------------------------- overview
function SceneOverview({ scene, health, bases, onGo }: {
  scene: KnowledgeScene
  health: RetrievalHealth | null
  bases: KnowledgeBase[]
  onGo: (key: SectionKey) => void
}) {
  return (
    <div className="cq-ops-stack">
      <div className="cq-ops-kpi-grid">
        <Card><Statistic title="知识库" value={scene.base_count ?? bases.length} /></Card>
        <Card><Statistic title="文档总数" value={scene.document_count ?? 0} /></Card>
        <Card><Statistic title="可检索文档" value={scene.ready_document_count ?? 0} /></Card>
        <Card><Statistic title="失败文档" value={scene.failed_document_count ?? 0} valueStyle={{ color: 'var(--cq-color-danger)' }} /></Card>
        <Card><Statistic title="已授权 Agent" value={scene.active_agent_count ?? 0} /></Card>
        <Card><Statistic title="处理中任务" value={scene.pending_job_count ?? 0} /></Card>
      </div>
      {health && (
        <Alert
          type={health.retrieval_health === 'healthy' ? 'success' : health.retrieval_health === 'degraded' ? 'warning' : 'error'}
          showIcon
          title={`检索健康：${HEALTH_LABEL[health.retrieval_health] ?? health.retrieval_health}（${health.retrieval_mode}）`}
          description={
            <div className="cq-ops-stack">
              <span>
                向量索引：{health.vector_available ? '可用' : '不可用'}；关键词 FTS：{health.fts_available ? '可用' : '不可用'}
                {health.reason ? `；原因：${health.reason}` : ''}
              </span>
              {health.affected_kb_ids && health.affected_kb_ids.length > 0 && (
                <span>受影响知识库：{health.affected_kb_ids.join('、')}</span>
              )}
              <span>最近检查：{formatDateTime(health.last_checked_at)}；最近成功索引：{formatDateTime(health.last_success_at)}</span>
            </div>
          }
        />
      )}
      <Card title="场景信息" extra={<Button onClick={() => onGo('settings')}>前往场景设置</Button>}>
        <Descriptions
          column={2}
          items={[
            { key: 'key', label: 'scene_key', children: <span className="cq-ops-code">{scene.scene_key}</span> },
            { key: 'status', label: '生命周期', children: sceneStatusTag(scene.status) },
            { key: 'schema', label: '元数据 Schema 版本', children: `v${scene.metadata_schema_version}（${(scene.metadata_schema.fields as unknown[] | undefined)?.length ?? 0} 个字段）` },
            { key: 'config', label: '检索配置版本', children: `v${scene.retrieval_config_version}` },
            { key: 'created', label: '创建时间', children: formatDateTime(scene.created_at) },
            { key: 'updated', label: '更新时间', children: formatDateTime(scene.updated_at) },
          ]}
        />
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------- bases + documents
function SceneBases({ scene, bases, baseId, reloadAll, reloadBases }: {
  scene: KnowledgeScene
  bases: KnowledgeBase[]
  baseId?: string
  reloadAll: () => void
  reloadBases: () => void
}) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')
  const canProcess = hasPerm('ops.knowledge.process')
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [form] = Form.useForm<{ base_key: string; name: string; description?: string; base_type: string }>()

  async function runAction(action: () => Promise<unknown>, okText: string) {
    try {
      await action()
      message.success(okText)
      reloadAll()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
    }
  }

  async function handleCreate() {
    let values
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setCreating(true)
    try {
      await knowledgeApi.createBase(scene.id, {
        base_key: values.base_key.trim(),
        name: values.name.trim(),
        description: values.description || '',
        base_type: values.base_type,
      })
      message.success('知识库已创建')
      setCreateOpen(false)
      form.resetFields()
      reloadBases()
    } catch (err) {
      message.error(errorMessage(err, '创建知识库失败'))
    } finally {
      setCreating(false)
    }
  }

  const columns: ColumnsType<KnowledgeBase> = [
    {
      title: '知识库',
      key: 'name',
      render: (_v, record) => (
        <div className="cq-ops-stack cq-ops-gap-1">
          <Button
            type="link"
            className="cq-ops-link-button"
            onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/bases/${encodeURIComponent(record.id)}`)}
          >
            {record.name}
          </Button>
          <span className="cq-ops-code">{record.base_key}</span>
        </div>
      ),
    },
    { title: '类型', dataIndex: 'base_type', key: 'type', width: 100 },
    { title: '状态', dataIndex: 'status', key: 'status', width: 100, render: (v: string) => baseStatusTag(v) },
    {
      title: '文档（可用 / 总 / 失败）',
      key: 'docs',
      width: 180,
      render: (_v, r) => `${r.ready_document_count ?? 0} / ${r.document_count ?? 0} / ${r.failed_document_count ?? 0}`,
    },
    { title: '检索健康', key: 'health', width: 110, render: (_v, r) => healthTag(r.retrieval_health) },
    { title: '更新时间', dataIndex: 'updated_at', key: 'updated', width: 170, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 280,
      render: (_v, record) => (
        <Space size={4} wrap>
          <Button
            type="link"
            size="small"
            onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/bases/${encodeURIComponent(record.id)}`)}
          >
            管理文档
          </Button>
          {canManage && record.status === 'disabled' && (
            <SensitiveAction
              buttonText="启用"
              title={`启用知识库「${record.name}」`}
              description="启用前需具备有效可检索内容；向量可用、FTS 不可用时允许降级启用。"
              type="link"
              size="small"
              onConfirm={(reason) => runAction(() => knowledgeApi.activateBase(scene.id, record.id, reason), '知识库已启用')}
            />
          )}
          {canManage && record.status === 'active' && (
            <SensitiveAction
              buttonText="停用"
              title={`停用知识库「${record.name}」`}
              description="停用后立即从后续检索集合剔除。"
              danger
              type="link"
              size="small"
              onConfirm={(reason) => runAction(() => knowledgeApi.disableBase(scene.id, record.id, reason), '知识库已停用')}
            />
          )}
          {canManage && record.status !== 'archived' && (
            <SensitiveAction
              buttonText="归档"
              title={`归档知识库「${record.name}」`}
              description="归档后不可写入或检索；有运行中任务时会拒绝。"
              requireReason={false}
              danger
              type="link"
              size="small"
              onConfirm={(reason) => runAction(() => knowledgeApi.archiveBase(scene.id, record.id, reason), '知识库已归档')}
            />
          )}
          {canProcess && record.status !== 'archived' && (
            <Button
              type="link"
              size="small"
              onClick={() => {
                Modal.confirm({
                  title: `重建知识库「${record.name}」索引`,
                  content: '将构建临时索引并校验后切换，期间旧索引持续可用；不会删除文档。',
                  onOk: () => runAction(() => knowledgeApi.rebuildBase(scene.id, record.id), '重建任务已入队'),
                })
              }}
            >
              重建索引
            </Button>
          )}
        </Space>
      ),
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Card
        title="场景内知识库"
        extra={canManage && (
          <Button type="primary" onClick={() => {
            form.setFieldsValue({ base_type: 'document' })
            setCreateOpen(true)
          }}>新建知识库</Button>
        )}
      >
        <Table<KnowledgeBase>
          rowKey="id"
          columns={columns}
          dataSource={bases}
          pagination={false}
          locale={{ emptyText: <EmptyState title="暂无知识库" description="创建知识库后即可上传文档并加工索引。" /> }}
          scroll={{ x: 1000 }}
        />
      </Card>

      {baseId && (
        <BaseWorkspace
          sceneId={scene.id}
          baseId={baseId}
          bases={bases}
          onChanged={reloadAll}
        />
      )}

      <Modal
        open={createOpen}
        title="新建知识库"
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreate()}
        confirmLoading={creating}
        destroyOnHidden
      >
        <Form form={form} layout="vertical">
          <Form.Item name="base_key" label="base_key" rules={[
            { required: true, message: '请输入 base_key' },
            { pattern: /^[a-z0-9][a-z0-9_-]{1,63}$/, message: '2-64 位小写字母、数字、- 或 _' },
          ]}>
            <Input placeholder="例如 textbooks" />
          </Form.Item>
          <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如 教材资料库" />
          </Form.Item>
          <Form.Item name="base_type" label="类型" initialValue="document">
            <Select options={[
              { value: 'document', label: 'document（文档）' },
              { value: 'structured', label: 'structured（结构化）' },
              { value: 'mixed', label: 'mixed（混合）' },
            ]} />
          </Form.Item>
          <Form.Item name="description" label="说明">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}

function BaseWorkspace({ sceneId, baseId, bases, onChanged }: {
  sceneId: string
  baseId: string
  bases: KnowledgeBase[]
  onChanged: () => void
}) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canProcess = hasPerm('ops.knowledge.process')
  const canDelete = hasPerm('ops.knowledge.delete')
  const [base, setBase] = useState<KnowledgeBase | null>(null)
  const [items, setItems] = useState<KnowledgeDocument[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [source, setSource] = useState('')
  const [uploadOpen, setUploadOpen] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [uploadPreview, setUploadPreview] = useState<string>('')
  const [uploadNonce, setUploadNonce] = useState(0)
  const [drawerDocId, setDrawerDocId] = useState<string>('')
  const [uploadForm] = Form.useForm<{
    source: string; content_type?: string; metadata_text?: string; duplicate_mode: string;
  }>()

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [baseData, docData] = await Promise.all([
        knowledgeApi.getBase(sceneId, baseId),
        knowledgeApi.listDocuments(sceneId, baseId, {
          q: q.trim() || undefined,
          status: status || undefined,
          source: source || undefined,
          limit: 50,
        }),
      ])
      if (signal?.aborted) return
      setBase(baseData)
      setItems(docData.items ?? [])
    } catch (err) {
      if (!signal?.aborted) setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [sceneId, baseId, q, status, source])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const hasPending = useMemo(
    () => items.some((item) => ['queued', 'processing', 'uploaded'].includes(item.status)
      || ['queued', 'parsing', 'chunking', 'embedding', 'indexing'].includes(item.latest_ingest_status || '')),
    [items],
  )
  useEffect(() => {
    if (!hasPending) return undefined
    const timer = window.setInterval(() => void load(), 4000)
    return () => window.clearInterval(timer)
  }, [hasPending, load])

  async function handleUpload() {
    if (!uploadFile) {
      message.warning('请选择要上传的文件')
      return
    }
    let values
    try {
      values = await uploadForm.validateFields()
    } catch {
      return
    }
    let metadata: Record<string, unknown>
    try {
      metadata = parseJsonObject(values.metadata_text || '', 'metadata')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'metadata 不合法')
      return
    }
    setUploading(true)
    try {
      await knowledgeApi.uploadDocument(sceneId, baseId, uploadFile, {
        source: values.source || 'upload',
        content_type: values.content_type || '',
        metadata,
        duplicate_mode: values.duplicate_mode || 'new_version',
      })
      message.success('上传成功，已进入加工队列')
      setUploadOpen(false)
      setUploadFile(null)
      setUploadPreview('')
      uploadForm.resetFields()
      await load()
      onChanged()
    } catch (err) {
      message.error(errorMessage(err, '上传失败'))
    } finally {
      setUploading(false)
    }
  }

  async function runAction(action: () => Promise<unknown>, okText: string) {
    try {
      await action()
      message.success(okText)
      await load()
      onChanged()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
    }
  }

  const columns: ColumnsType<KnowledgeDocument> = [
    {
      title: '文件名',
      dataIndex: 'file_name',
      key: 'file_name',
      render: (_v, record) => (
        <Button type="link" className="cq-ops-link-button" onClick={() => setDrawerDocId(record.id)}>
          {record.file_name}
        </Button>
      ),
    },
    { title: '来源', dataIndex: 'source', key: 'source', width: 90 },
    { title: '内容类型', dataIndex: 'content_type', key: 'content_type', width: 110, render: (v: string) => v || '—' },
    {
      title: '当前版本',
      key: 'version',
      width: 90,
      render: (_v, record) => (record.current_version ? `v${record.current_version.version_no}` : '—'),
    },
    {
      title: '大小',
      key: 'size',
      width: 100,
      render: (_v, record) => formatBytes(record.current_version?.file_size),
    },
    {
      title: '文档状态',
      dataIndex: 'status',
      key: 'status',
      width: 110,
      render: (value: string) => {
        const color = value === 'ready' ? 'green' : value === 'failed' ? 'red' : value === 'processing' || value === 'queued' ? 'blue' : 'default'
        return <Tag color={color}>{DOC_STATUS_LABEL[value] ?? value}</Tag>
      },
    },
    {
      title: '最近加工',
      dataIndex: 'latest_ingest_status',
      key: 'latest_ingest',
      width: 110,
      render: (value?: string) => (value ? (RUN_STATUS_LABEL[value] ?? value) : '—'),
    },
    {
      title: '检索健康',
      key: 'health',
      width: 100,
      render: (_v, record) => healthTag(record.retrieval_health),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated',
      width: 165,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 230,
      fixed: 'right',
      render: (_v, record) => (
        <Space size={4} wrap>
          <Button type="link" size="small" onClick={() => setDrawerDocId(record.id)}>详情</Button>
          {record.current_version && (
            <Button
              type="link"
              size="small"
              onClick={() => window.open(
                knowledgeApi.documentDownloadUrl(sceneId, baseId, record.id, record.current_version!.id),
                '_blank',
                'noopener',
              )}
            >
              下载
            </Button>
          )}
          {canProcess && (record.status === 'failed' || record.latest_ingest_status === 'failed') && (
            <Button
              type="link"
              size="small"
              onClick={() => void runAction(() => knowledgeApi.retryDocument(sceneId, baseId, record.id), '已重新入队加工')}
            >
              重试
            </Button>
          )}
          {canDelete && record.status !== 'deleted' && (
            <SensitiveAction
              buttonText="删除"
              title={`删除文档「${record.file_name}」`}
              description="逻辑删除后立即从检索结果排除，并异步清理向量、FTS 与文件对象；不可恢复。"
              danger
              type="link"
              size="small"
              onConfirm={(reason) => runAction(() => knowledgeApi.deleteDocument(sceneId, baseId, record.id, reason), '文档已删除并进入清理队列')}
            />
          )}
        </Space>
      ),
    },
  ]

  return (
    <Card
      title={
        <Space wrap>
          <span>知识库文档：{base?.name ?? bases.find((b) => b.id === baseId)?.name ?? baseId}</span>
          {base && baseStatusTag(base.status)}
          {base && healthTag(base.retrieval_health)}
        </Space>
      }
      extra={<Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>刷新</Button>}
    >
      {base?.retrieval_health === 'degraded' && (
        <Alert
          className="cq-ops-mb-3"
          type="warning"
          showIcon
          title="当前知识库处于降级检索（vector_only）"
          description={`FTS 关键词索引不可用${base.retrieval_health_reason ? `（${base.retrieval_health_reason}）` : ''}；向量检索仍可用，恢复后自动回到混合检索。`}
        />
      )}
      <div className="cq-ops-toolbar">
        <Input.Search
          allowClear
          placeholder="搜索文件名"
          style={{ maxWidth: 260 }}
          onSearch={setQ}
        />
        <Select
          value={status}
          style={{ width: 140 }}
          onChange={setStatus}
          options={[
            { value: '', label: '全部状态' },
            ...Object.entries(DOC_STATUS_LABEL).map(([value, label]) => ({ value, label })),
          ]}
        />
        <Select
          value={source}
          style={{ width: 140 }}
          onChange={setSource}
          options={[
            { value: '', label: '全部来源' },
            { value: 'upload', label: 'upload' },
            { value: 'import', label: 'import' },
            { value: 'url', label: 'url' },
            { value: 'api', label: 'api' },
            { value: 'system', label: 'system' },
          ]}
        />
        {canProcess && (
          <Button
            type="primary"
            icon={<UploadOutlined />}
            onClick={() => {
              setUploadFile(null)
              setUploadPreview('')
              setUploadNonce((value) => value + 1)
              uploadForm.setFieldsValue({ source: 'upload', duplicate_mode: 'new_version', metadata_text: '{}' })
              setUploadOpen(true)
            }}
          >
            上传文档
          </Button>
        )}
      </div>
      {error ? (
        <ErrorState title="加载文档失败" message={errorMessage(error, '请稍后重试')} onRetry={() => void load()} />
      ) : (
        <Table<KnowledgeDocument>
          rowKey="id"
          loading={loading}
          columns={columns}
          dataSource={items}
          pagination={false}
          locale={{ emptyText: <EmptyState title="暂无文档" description="上传文档后将自动进入加工队列；失败文档不会被隐藏。" /> }}
          scroll={{ x: 1220 }}
          size="middle"
        />
      )}

      <Modal
        open={uploadOpen}
        title="上传文档"
        onCancel={() => setUploadOpen(false)}
        onOk={() => void handleUpload()}
        confirmLoading={uploading}
        okText="上传"
        destroyOnHidden
      >
        <Form form={uploadForm} layout="vertical">
          <Form.Item label="文件" required>
            <Upload
              key={uploadNonce}
              beforeUpload={(file) => {
                setUploadFile(file as File)
                setUploadPreview(`${file.name}（${formatBytes(file.size)}）`)
                return false
              }}
              onRemove={() => {
                setUploadFile(null)
                setUploadPreview('')
              }}
              maxCount={1}
            >
              <Button icon={<UploadOutlined />}>选择文件</Button>
            </Upload>
            {uploadPreview && <div className="cq-ops-page-desc">已选择：{uploadPreview}</div>}
            <div className="cq-ops-page-desc">支持 .md/.txt/.csv/.json/.yaml/.pdf/.docx/.xlsx（PDF 无 OCR，扫描件会失败）</div>
          </Form.Item>
          <div className="cq-ops-form-grid">
            <Form.Item name="source" label="来源" initialValue="upload">
              <Select options={[
                { value: 'upload', label: 'upload（运营上传）' },
                { value: 'import', label: 'import（导入）' },
                { value: 'url', label: 'url（网页采集）' },
                { value: 'api', label: 'api（外部 API）' },
                { value: 'system', label: 'system（系统生成）' },
              ]} />
            </Form.Item>
            <Form.Item name="content_type" label="内容类型（可选）">
              <Input placeholder="例如 textbook / question" maxLength={64} />
            </Form.Item>
          </div>
          <Form.Item name="duplicate_mode" label="同名文件处理" initialValue="new_version">
            <Radio.Group>
              <Radio value="new_version">创建新版本（保留历史版本）</Radio>
              <Radio value="new_document">作为新文档</Radio>
            </Radio.Group>
          </Form.Item>
          <Form.Item name="metadata_text" label="文档元数据（JSON，按当前 Schema 校验）">
            <Input.TextArea rows={3} className="cq-ops-code-input" />
          </Form.Item>
        </Form>
      </Modal>

      <DocumentDrawer
        sceneId={sceneId}
        baseId={baseId}
        documentId={drawerDocId}
        open={Boolean(drawerDocId)}
        onClose={() => setDrawerDocId('')}
        onChanged={() => void load()}
      />
    </Card>
  )
}

function DocumentDrawer({ sceneId, baseId, documentId, open, onClose, onChanged }: {
  sceneId: string
  baseId: string
  documentId: string
  open: boolean
  onClose: () => void
  onChanged: () => void
}) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canProcess = hasPerm('ops.knowledge.process')
  const [doc, setDoc] = useState<KnowledgeDocument | null>(null)
  const [versions, setVersions] = useState<KnowledgeVersion[]>([])
  const [versionId, setVersionId] = useState('')
  const [chunks, setChunks] = useState<KnowledgeChunk[]>([])
  const [chunkCursor, setChunkCursor] = useState<string | null>(null)
  const [chunkHasMore, setChunkHasMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [chunkLoading, setChunkLoading] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const loadChunks = useCallback(async (vid: string, cursor?: string) => {
    if (!vid) return
    setChunkLoading(true)
    try {
      const result = await knowledgeApi.listChunks(sceneId, baseId, documentId, vid, { limit: 20, cursor })
      setChunks((prev) => (cursor ? [...prev, ...result.items] : result.items))
      setChunkCursor(result.page?.next_cursor ?? null)
      setChunkHasMore(Boolean(result.page?.has_more))
    } catch (err) {
      message.error(errorMessage(err, '加载切片失败'))
    } finally {
      setChunkLoading(false)
    }
  }, [sceneId, baseId, documentId, message])

  useEffect(() => {
    if (!open || !documentId) return
    let cancelled = false
    setLoading(true)
    setError(null)
    setChunks([])
    setChunkCursor(null)
    setChunkHasMore(false)
    ;(async () => {
      try {
        const [detail, versionData] = await Promise.all([
          knowledgeApi.getDocument(sceneId, baseId, documentId),
          knowledgeApi.listVersions(sceneId, baseId, documentId),
        ])
        if (cancelled) return
        setDoc(detail)
        setVersions(versionData.versions ?? [])
        const preferred = detail.current_version_id || versionData.versions?.[0]?.id || ''
        setVersionId(preferred)
        if (preferred) await loadChunks(preferred)
      } catch (err) {
        if (!cancelled) setError(err)
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [open, documentId, sceneId, baseId, loadChunks])

  const versionColumns: ColumnsType<KnowledgeVersion> = [
    { title: '版本', dataIndex: 'version_no', key: 'no', width: 70, render: (v: number) => `v${v}` },
    { title: '文件名', dataIndex: 'file_name', key: 'file_name' },
    { title: '大小', dataIndex: 'file_size', key: 'size', width: 95, render: (v: number) => formatBytes(v) },
    { title: '状态', dataIndex: 'status', key: 'status', width: 105, render: (v: string) => <Tag>{v}</Tag> },
    { title: '创建时间', dataIndex: 'created_at', key: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_v, record) => (
        <Space size={4}>
          <Button type="link" size="small" onClick={() => window.open(knowledgeApi.documentDownloadUrl(sceneId, baseId, documentId, record.id), '_blank', 'noopener')}>
            下载
          </Button>
          <Button
            type="link"
            size="small"
            onClick={() => {
              setVersionId(record.id)
              setChunks([])
              void loadChunks(record.id)
            }}
          >
            查看切片
          </Button>
        </Space>
      ),
    },
  ]

  return (
    <Drawer
      open={open}
      onClose={onClose}
      width={860}
      title={doc ? `文档：${doc.file_name}` : '文档详情'}
      destroyOnHidden
    >
      {error ? (
        <ErrorState title="加载文档详情失败" message={errorMessage(error, '请稍后重试')} />
      ) : (
        <div className="cq-ops-stack">
          {doc && (
            <Descriptions
              column={2}
              items={[
                { key: 'status', label: '状态', children: <Tag>{DOC_STATUS_LABEL[doc.status] ?? doc.status}</Tag> },
                { key: 'source', label: '来源 / 内容类型', children: `${doc.source}${doc.content_type ? ` / ${doc.content_type}` : ''}` },
                { key: 'mime', label: 'MIME', children: doc.mime_type || '—' },
                { key: 'schema', label: '元数据 Schema 版本', children: `v${doc.metadata_schema_version}` },
                { key: 'meta', label: '元数据', children: <span className="cq-ops-code">{JSON.stringify(doc.metadata ?? {})}</span> },
                { key: 'updated', label: '更新时间', children: formatDateTime(doc.updated_at) },
              ]}
            />
          )}
          {doc?.latest_ingest_run?.error_code || doc?.latest_ingest_run?.error_message ? (
            <Alert
              type="error"
              showIcon
              title={`加工错误：${doc?.latest_ingest_run?.error_code || '失败'}`}
              description={doc?.latest_ingest_run?.error_message || ''}
            />
          ) : null}
          {doc?.status === 'failed' && canProcess && (
            <div>
              <Button onClick={async () => {
                try {
                  await knowledgeApi.retryDocument(sceneId, baseId, documentId)
                  message.success('已重新入队加工')
                  onChanged()
                } catch (err) {
                  message.error(errorMessage(err, '重试失败'))
                }
              }}>重试加工</Button>
            </div>
          )}
          <Card title="版本历史" size="small" loading={loading}>
            <Table<KnowledgeVersion>
              rowKey="id"
              size="small"
              columns={versionColumns}
              dataSource={versions}
              pagination={false}
              locale={{ emptyText: <EmptyState title="暂无版本" /> }}
            />
          </Card>
          <Card
            title={`切片预览${versionId ? `（版本 ${versions.find((v) => v.id === versionId)?.version_no ?? ''}）` : ''}`}
            size="small"
          >
            {chunks.length === 0 && !chunkLoading ? (
              <EmptyState title="暂无切片" description="文档尚未完成加工或该版本切片为空。" />
            ) : (
              <List
                loading={chunkLoading}
                dataSource={chunks}
                renderItem={(item) => (
                  <List.Item>
                    <div className="cq-ops-stack">
                      <Space wrap>
                        <Tag>#{item.chunk_no}</Tag>
                        <Tag>{item.kind}</Tag>
                        {item.heading_path && <span className="cq-ops-page-desc">{item.heading_path}</span>}
                        {item.locator && <span className="cq-ops-page-desc">{item.locator}</span>}
                      </Space>
                      <div className="cq-ops-chunk-text">{item.text}</div>
                    </div>
                  </List.Item>
                )}
              />
            )}
            {chunkHasMore && (
              <Button loading={chunkLoading} onClick={() => void loadChunks(versionId, chunkCursor ?? undefined)}>
                加载更多切片
              </Button>
            )}
          </Card>
        </div>
      )}
    </Drawer>
  )
}

// ---------------------------------------------------------------- jobs
function SceneJobs({ sceneId, bases }: { sceneId: string; bases: KnowledgeBase[] }) {
  const [items, setItems] = useState<KnowledgeIngestRun[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [status, setStatus] = useState('')
  const [baseId, setBaseId] = useState('')
  const baseName = useMemo(() => new Map(bases.map((b) => [b.id, b.name])), [bases])

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const result = await knowledgeApi.listJobs(sceneId, { status: status || undefined, base_id: baseId || undefined, limit: 50 })
      if (!signal?.aborted) setItems(result.items ?? [])
    } catch (err) {
      if (!signal?.aborted) setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [sceneId, status, baseId])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const columns: ColumnsType<KnowledgeIngestRun> = [
    { title: '任务', dataIndex: 'id', key: 'id', width: 120, render: (v: string) => <span className="cq-ops-code">{v.slice(0, 10)}…</span> },
    { title: '知识库', dataIndex: 'knowledge_base_id', key: 'kb', width: 150, render: (v: string) => baseName.get(v) || v },
    { title: '状态', dataIndex: 'status', key: 'status', width: 100, render: (v: string) => <Tag>{RUN_STATUS_LABEL[v] ?? v}</Tag> },
    { title: '阶段', dataIndex: 'stage', key: 'stage', width: 100 },
    { title: '进度', dataIndex: 'progress', key: 'progress', width: 80, render: (v: number) => `${v}%` },
    { title: '尝试', dataIndex: 'attempt', key: 'attempt', width: 65 },
    {
      title: '计数（切片/向量/FTS）',
      key: 'counts',
      width: 180,
      render: (_v, r) => `${r.chunk_count} / ${r.vector_indexed_count} / ${r.fts_indexed_count}`,
    },
    { title: '检索健康', dataIndex: 'retrieval_health', key: 'health', width: 100, render: (v: string) => healthTag(v) },
    {
      title: '错误',
      key: 'error',
      render: (_v, r) => (r.error_code ? `${r.error_code}${r.error_message ? `：${r.error_message}` : ''}` : '—'),
    },
    { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 160, render: (v: string) => formatDateTime(v) },
  ]

  return (
    <Card
      title="加工任务"
      extra={<Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>刷新</Button>}
    >
      <div className="cq-ops-toolbar">
        <Select
          value={status}
          style={{ width: 150 }}
          onChange={setStatus}
          options={[
            { value: '', label: '全部状态' },
            ...Object.entries(RUN_STATUS_LABEL).map(([value, label]) => ({ value, label })),
          ]}
        />
        <Select
          value={baseId}
          style={{ width: 200 }}
          onChange={setBaseId}
          options={[{ value: '', label: '全部知识库' }, ...bases.map((b) => ({ value: b.id, label: b.name }))]}
        />
        <span className="cq-ops-page-desc">死信重放与租约恢复在「操作审计 → 后台任务治理」中处理；此处只读展示加工运行记录。</span>
      </div>
      {error ? (
        <ErrorState title="加载加工任务失败" message={errorMessage(error, '请稍后重试')} onRetry={() => void load()} />
      ) : (
        <Table<KnowledgeIngestRun>
          rowKey="id"
          loading={loading}
          columns={columns}
          dataSource={items}
          pagination={false}
          scroll={{ x: 1250 }}
          locale={{ emptyText: <EmptyState title="暂无加工任务" /> }}
          size="middle"
        />
      )}
    </Card>
  )
}

// ---------------------------------------------------------------- retrieval test
function SceneRetrievalTest({ scene, bases }: { scene: KnowledgeScene; bases: KnowledgeBase[] }) {
  const { message } = App.useApp()
  const [form] = Form.useForm<{ query: string; knowledge_base_ids?: string[]; top_k?: number; filters_text?: string }>()
  const [result, setResult] = useState<RetrievalTestResult | null>(null)
  const [running, setRunning] = useState(false)

  async function handleRun() {
    let values
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    let filters: Record<string, unknown> | undefined
    try {
      const raw = (values.filters_text || '').trim()
      if (raw) {
        const parsed = JSON.parse(raw)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('filters 必须为对象')
        filters = parsed as Record<string, unknown>
      }
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'filters 不合法')
      return
    }
    setRunning(true)
    try {
      const data = await knowledgeApi.retrievalTest(scene.id, {
        query: values.query.trim(),
        knowledge_base_ids: values.knowledge_base_ids,
        top_k: values.top_k,
        filters,
      })
      setResult(data)
    } catch (err) {
      setResult(null)
      message.error(errorMessage(err, '检索测试失败'))
    } finally {
      setRunning(false)
    }
  }

  return (
    <div className="cq-ops-stack">
      <Card title="检索测试">
        <Form form={form} layout="vertical" initialValues={{ top_k: 8, filters_text: '' }}>
          <Form.Item name="query" label="测试问题" rules={[{ required: true, message: '请输入检索问题' }]}>
            <Input.TextArea rows={2} placeholder="例如：函数单调性如何判断？" />
          </Form.Item>
          <div className="cq-ops-form-grid">
            <Form.Item name="knowledge_base_ids" label="限定知识库（不选则检索场景全部 active KB）">
              <Select
                mode="multiple"
                allowClear
                placeholder="选择知识库"
                options={bases.filter((b) => b.status === 'active').map((b) => ({ value: b.id, label: b.name }))}
              />
            </Form.Item>
            <Form.Item name="top_k" label="top_k">
              <InputNumber min={1} max={20} />
            </Form.Item>
          </div>
          <Form.Item name="filters_text" label="metadata 过滤（JSON，字段需已在 Schema 登记）">
            <Input.TextArea rows={2} className="cq-ops-code-input" placeholder='例如 {"grade":"高一"}' />
          </Form.Item>
          <Button type="primary" loading={running} onClick={() => void handleRun()}>执行检索测试</Button>
        </Form>
      </Card>
      {result && (
        <Card title="检索结果">
          <div className="cq-ops-stack">
            <Space wrap>
              {healthTag(result.retrieval_health)}
              <Tag>{result.retrieval_mode}</Tag>
              {result.reason && <span className="cq-ops-page-desc">原因：{result.reason}</span>}
              {result.warnings?.map((w) => <Tag key={w} color="orange">{w}</Tag>)}
            </Space>
            {result.results.length === 0 ? (
              <EmptyState title="无命中结果" description="可检查文档是否 ready、KB 是否 active，或降低过滤条件。" />
            ) : (
              <List
                dataSource={result.results}
                renderItem={(item, index) => (
                  <List.Item>
                    <div className="cq-ops-stack cq-ops-result-item">
                      <Space wrap>
                        <Tag color="blue">#{index + 1}</Tag>
                        <span className="cq-ops-code">score {item.score}</span>
                        <span>{item.source.file_name}</span>
                        {item.source.heading_path && <span className="cq-ops-page-desc">{item.source.heading_path}</span>}
                        {item.source.locator && <Tag>{item.source.locator}</Tag>}
                        <span className="cq-ops-page-desc">
                          KB {item.source.knowledge_base_id.slice(0, 8)} · 文档 {item.source.document_id.slice(0, 8)} · 版本 {item.source.document_version_id.slice(0, 8)}
                        </span>
                      </Space>
                      <div className="cq-ops-chunk-text">{item.text}</div>
                    </div>
                  </List.Item>
                )}
              />
            )}
            {result.per_kb && result.per_kb.length > 0 && (
              <Collapse
                size="small"
                items={[{
                  key: 'trace',
                  label: '每 KB trace 与配置版本',
                  children: <pre className="cq-ops-json-pre">{JSON.stringify({ per_kb: result.per_kb, config_versions: result.config_versions }, null, 2)}</pre>,
                }]}
              />
            )}
          </div>
        </Card>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- agents
function SceneAgents({ sceneId }: { sceneId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canBind = hasPerm('ops.knowledge.bind_agent')
  const [items, setItems] = useState<AgentBinding[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [employeeId, setEmployeeId] = useState('')
  const [lookupId, setLookupId] = useState('')
  const [lookupResult, setLookupResult] = useState<{ employee_id: string; knowledge_access_mode: string; items: Array<Record<string, unknown>> } | null>(null)
  const [lookupLoading, setLookupLoading] = useState(false)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const data = await knowledgeApi.listAgentBindings(sceneId)
      if (!signal?.aborted) setItems(data.items ?? [])
    } catch (err) {
      if (!signal?.aborted) setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [sceneId])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  async function lookup() {
    const target = lookupId.trim()
    if (!target) {
      message.warning('请输入 Agent（employee_id）')
      return
    }
    setLookupLoading(true)
    try {
      const data = await knowledgeApi.getAgentKnowledgeScenes(target)
      setLookupResult(data)
    } catch (err) {
      setLookupResult(null)
      message.error(errorMessage(err, '查询 Agent 知识访问模式失败'))
    } finally {
      setLookupLoading(false)
    }
  }

  const columns: ColumnsType<AgentBinding> = [
    { title: 'Agent', key: 'agent', render: (_v, r) => `${r.employee_name || '—'}（${r.employee_id}）` },
    { title: '访问模式', dataIndex: 'access_mode', key: 'access_mode', width: 100 },
    { title: '状态', dataIndex: 'status', key: 'status', width: 100, render: (v: string) => <Tag color={v === 'active' ? 'green' : 'default'}>{v === 'active' ? '已授权' : '已撤销'}</Tag> },
    { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 165, render: (v: string) => formatDateTime(v) },
    { title: '撤销时间', dataIndex: 'revoked_at', key: 'revoked', width: 165, render: (v?: string | null) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 130,
      render: (_v, record) => canBind && record.status === 'active' ? (
        <SensitiveAction
          buttonText="撤销授权"
          title={`撤销 Agent「${record.employee_name || record.employee_id}」的场景授权`}
          description="撤销后下一次检索立即失效，不会回退到旧员工知识库。"
          danger
          type="link"
          size="small"
          onConfirm={async (reason) => {
            try {
              await knowledgeApi.revokeAgentBinding(sceneId, record.id, reason)
              message.success('已撤销授权')
              await load()
            } catch (err) {
              message.error(errorMessage(err, '撤销失败'))
            }
          }}
        />
      ) : '—',
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Card title="Agent 场景授权（绑定身份，不绑定版本）">
        {canBind && (
          <div className="cq-ops-toolbar">
            <Input
              placeholder="输入 Agent 的 employee_id"
              value={employeeId}
              onChange={(event) => setEmployeeId(event.target.value)}
              style={{ maxWidth: 300 }}
            />
            <SensitiveAction
              buttonText="授权 Agent"
              title="授权 Agent 使用当前场景"
              description="绑定 Agent 身份（tenant_id + employee_id）；新发布版本自动继承授权。"
              type="primary"
              disabled={!employeeId.trim()}
              onConfirm={async (reason) => {
                try {
                  await knowledgeApi.createAgentBinding(sceneId, { employee_id: employeeId.trim() }, reason)
                  message.success('授权成功')
                  setEmployeeId('')
                  await load()
                } catch (err) {
                  message.error(errorMessage(err, '授权失败'))
                  throw err
                }
              }}
            />
          </div>
        )}
        {error ? (
          <ErrorState title="加载授权列表失败" message={errorMessage(error, '请稍后重试')} onRetry={() => void load()} />
        ) : (
          <Table<AgentBinding>
            rowKey="id"
            loading={loading}
            columns={columns}
            dataSource={items}
            pagination={false}
            locale={{ emptyText: <EmptyState title="暂无授权" description="未授权的 Agent 无法检索该场景。" /> }}
          />
        )}
      </Card>
      <Card title="Agent 知识访问模式">
        <Alert
          className="cq-ops-mb-3"
          type="info"
          showIcon
          title="知识访问模式：legacy（仅旧员工知识库）/ scene（仅已授权 O5 场景）/ hybrid（显式双路）"
          description="未配置的存量 Agent 默认 legacy；禁止隐式回退。"
        />
        <div className="cq-ops-toolbar">
          <Input
            placeholder="输入 employee_id 查询"
            value={lookupId}
            onChange={(event) => setLookupId(event.target.value)}
            style={{ maxWidth: 300 }}
          />
          <Button loading={lookupLoading} onClick={() => void lookup()}>查询</Button>
        </div>
        {lookupResult && (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              items={[
                { key: 'agent', label: 'Agent', children: lookupResult.employee_id },
                { key: 'mode', label: '当前知识访问模式', children: <Tag color="blue">{lookupResult.knowledge_access_mode}</Tag> },
              ]}
            />
            {canBind && (
              <Space wrap>
                <span>设置模式：</span>
                <Select
                  style={{ width: 200 }}
                  placeholder="选择知识访问模式"
                  options={[
                    { value: 'legacy', label: 'legacy（旧员工知识库）' },
                    { value: 'scene', label: 'scene（仅已授权 O5 场景）' },
                    { value: 'hybrid', label: 'hybrid（显式双路）' },
                  ]}
                  onChange={async (value) => {
                    try {
                      const data = await knowledgeApi.setAgentAccessMode(lookupResult.employee_id, value)
                      message.success(`访问模式已从 ${data.before} 更新为 ${data.knowledge_access_mode}`)
                      await lookup()
                    } catch (err) {
                      message.error(errorMessage(err, '更新知识访问模式失败'))
                    }
                  }}
                />
              </Space>
            )}
            <Table
              rowKey={(record) => String(record.binding_id)}
              size="small"
              pagination={false}
              dataSource={lookupResult.items}
              columns={[
                { title: '场景', dataIndex: 'scene_name', key: 'scene' },
                { title: '状态', dataIndex: 'status', key: 'status' },
                { title: '授权', dataIndex: 'access_mode', key: 'mode' },
              ]}
              locale={{ emptyText: <EmptyState title="该 Agent 暂无场景授权" /> }}
            />
          </div>
        )}
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------- settings
function SceneSettings({ scene, bases, reloadAll }: {
  scene: KnowledgeScene
  bases: KnowledgeBase[]
  reloadAll: () => void
}) {
  const { message } = App.useApp()
  const [schemaData, setSchemaData] = useState<MetadataSchemaResponse | null>(null)
  const [schemaText, setSchemaText] = useState('')
  const [configData, setConfigData] = useState<RetrievalConfigResponse | null>(null)
  const [configText, setConfigText] = useState('')
  const [baseId, setBaseId] = useState('')
  const [baseConfig, setBaseConfig] = useState<RetrievalConfigResponse | null>(null)
  const [baseConfigText, setBaseConfigText] = useState('')
  const [loading, setLoading] = useState(false)
  const [editForm] = Form.useForm<{ name: string; description?: string; icon?: string }>()

  const loadSchema = useCallback(async () => {
    setLoading(true)
    try {
      const data = await knowledgeApi.getMetadataSchema(scene.id)
      setSchemaData(data)
      setSchemaText(JSON.stringify(data.schema ?? { fields: [] }, null, 2))
    } catch (err) {
      message.error(errorMessage(err, '加载元数据 Schema 失败'))
    } finally {
      setLoading(false)
    }
  }, [scene.id, message])

  const loadConfig = useCallback(async () => {
    try {
      const data = await knowledgeApi.getRetrievalConfig(scene.id)
      setConfigData(data)
      setConfigText(JSON.stringify(data.overrides ?? {}, null, 2))
    } catch (err) {
      message.error(errorMessage(err, '加载检索配置失败'))
    }
  }, [scene.id, message])

  useEffect(() => {
    editForm.setFieldsValue({ name: scene.name, description: scene.description, icon: scene.icon })
    void loadSchema()
    void loadConfig()
  }, [scene.id]) // eslint-disable-line react-hooks/exhaustive-deps

  async function saveBaseConfig() {
    if (!baseId) return
    let parsed: Record<string, unknown>
    try {
      parsed = parseJsonObject(baseConfigText, '知识库检索覆盖配置')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : '配置不合法')
      return
    }
    try {
      const data = await knowledgeApi.putRetrievalConfig(scene.id, baseId, parsed)
      setBaseConfig(data)
      setBaseConfigText(JSON.stringify(data.overrides ?? {}, null, 2))
      message.success('知识库检索覆盖配置已更新')
    } catch (err) {
      message.error(errorMessage(err, '保存失败'))
    }
  }

  async function loadBaseConfig(targetBaseId: string) {
    setBaseId(targetBaseId)
    if (!targetBaseId) {
      setBaseConfig(null)
      setBaseConfigText('')
      return
    }
    try {
      const data = await knowledgeApi.getRetrievalConfig(scene.id, targetBaseId)
      setBaseConfig(data)
      setBaseConfigText(JSON.stringify(data.overrides ?? {}, null, 2))
    } catch (err) {
      message.error(errorMessage(err, '加载知识库检索配置失败'))
    }
  }

  return (
    <div className="cq-ops-stack">
      <Card title="场景基础信息">
        <Form
          form={editForm}
          layout="vertical"
          onFinish={async (values) => {
            try {
              await knowledgeApi.updateScene(scene.id, {
                name: values.name.trim(),
                description: values.description || '',
                icon: values.icon || '',
              })
              message.success('场景基础信息已更新')
              reloadAll()
            } catch (err) {
              message.error(errorMessage(err, '保存失败'))
            }
          }}
        >
          <div className="cq-ops-form-grid">
            <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input maxLength={100} />
            </Form.Item>
            <Form.Item name="icon" label="图标 key">
              <Input maxLength={64} />
            </Form.Item>
          </div>
          <Form.Item name="description" label="说明">
            <Input.TextArea rows={2} maxLength={2000} />
          </Form.Item>
          <Button type="primary" htmlType="submit">保存基础信息</Button>
        </Form>
      </Card>

      <Card
        title={`元数据 Schema（当前 v${schemaData?.version ?? scene.metadata_schema_version}）`}
        loading={loading}
      >
        <div className="cq-ops-stack">
          <Input.TextArea
            rows={10}
            className="cq-ops-code-input"
            value={schemaText}
            onChange={(event) => setSchemaText(event.target.value)}
          />
          <Space wrap>
            <Button
              type="primary"
              onClick={async () => {
                let parsed: Record<string, unknown>
                try {
                  parsed = parseJsonObject(schemaText, 'metadata_schema')
                } catch (err) {
                  message.warning(err instanceof Error ? err.message : 'Schema 不合法')
                  return
                }
                try {
                  await knowledgeApi.putMetadataSchema(scene.id, parsed)
                  message.success('metadata_schema 已更新（新版本）')
                  await loadSchema()
                  reloadAll()
                } catch (err) {
                  message.error(errorMessage(err, '保存 Schema 失败'))
                }
              }}
            >
              保存为新版本
            </Button>
            <span className="cq-ops-page-desc">字段更新会校验已有文档元数据兼容性；不兼容会拒绝并列出文档。</span>
          </Space>
          <Table
            rowKey={(record) => String(record.version)}
            size="small"
            pagination={false}
            dataSource={schemaData?.history ?? []}
            columns={[
              { title: '版本', dataIndex: 'version', key: 'version', width: 70, render: (v: number) => `v${v}` },
              { title: '变更原因', dataIndex: 'change_reason', key: 'reason' },
              { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 165, render: (v: string) => formatDateTime(v) },
              {
                title: '操作',
                key: 'actions',
                width: 100,
                render: (_v, record) => (
                  <Button
                    type="link"
                    size="small"
                    onClick={async () => {
                      try {
                        await knowledgeApi.rollbackMetadataSchema(scene.id, record.version)
                        message.success(`已回滚到 v${record.version}（生成新版本）`)
                        await loadSchema()
                        reloadAll()
                      } catch (err) {
                        message.error(errorMessage(err, '回滚失败'))
                      }
                    }}
                  >
                    回滚到此版本
                  </Button>
                ),
              },
            ]}
          />
        </div>
      </Card>

      <Card title={`场景检索配置（当前 v${configData?.version ?? scene.retrieval_config_version}）`}>
        <div className="cq-ops-stack">
          <Input.TextArea
            rows={8}
            className="cq-ops-code-input"
            value={configText}
            onChange={(event) => setConfigText(event.target.value)}
          />
          <Space wrap>
            <Button
              type="primary"
              onClick={async () => {
                let parsed: Record<string, unknown>
                try {
                  parsed = parseJsonObject(configText, '场景检索配置')
                } catch (err) {
                  message.warning(err instanceof Error ? err.message : '配置不合法')
                  return
                }
                try {
                  const data = await knowledgeApi.putRetrievalConfig(scene.id, undefined, parsed)
                  setConfigData(data)
                  setConfigText(JSON.stringify(data.overrides ?? {}, null, 2))
                  message.success('场景检索配置已更新')
                } catch (err) {
                  message.error(errorMessage(err, '保存失败'))
                }
              }}
            >
              保存为新版本
            </Button>
            <span className="cq-ops-page-desc">层级：平台默认 → 场景 → 知识库 → Agent 单次调用参数；未知字段会被拒绝。</span>
          </Space>
          {configData && (
            <Collapse
              size="small"
              items={[{
                key: 'effective',
                label: '当前生效配置（合并平台默认与场景覆盖）',
                children: <pre className="cq-ops-json-pre">{JSON.stringify(configData.effective, null, 2)}</pre>,
              }]}
            />
          )}
          <Table
            rowKey={(record) => String(record.version)}
            size="small"
            pagination={false}
            dataSource={configData?.history ?? []}
            columns={[
              { title: '版本', dataIndex: 'version', key: 'version', width: 70, render: (v: number) => `v${v}` },
              { title: '变更原因', dataIndex: 'change_reason', key: 'reason' },
              { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 165, render: (v: string) => formatDateTime(v) },
              {
                title: '操作',
                key: 'actions',
                width: 110,
                render: (_v, record) => (
                  <Button
                    type="link"
                    size="small"
                    onClick={async () => {
                      try {
                        await knowledgeApi.rollbackRetrievalConfig(scene.id, undefined, record.version)
                        message.success(`已回滚检索配置到 v${record.version}`)
                        await loadConfig()
                      } catch (err) {
                        message.error(errorMessage(err, '回滚失败'))
                      }
                    }}
                  >
                    回滚到此版本
                  </Button>
                ),
              },
            ]}
          />
        </div>
      </Card>

      <Card title="知识库级检索覆盖">
        <div className="cq-ops-stack">
          <Select
            style={{ maxWidth: 320 }}
            value={baseId}
            placeholder="选择知识库"
            onChange={(value) => void loadBaseConfig(value)}
            options={bases.map((b) => ({ value: b.id, label: b.name }))}
          />
          {baseConfig && (
            <>
              <Input.TextArea
                rows={6}
                className="cq-ops-code-input"
                value={baseConfigText}
                onChange={(event) => setBaseConfigText(event.target.value)}
              />
              <Space wrap>
                <Button type="primary" onClick={() => void saveBaseConfig()}>保存知识库覆盖</Button>
                <span className="cq-ops-page-desc">当前版本 v{baseConfig.version}；只能覆盖场景允许项。</span>
              </Space>
              <pre className="cq-ops-json-pre">{JSON.stringify(baseConfig.effective, null, 2)}</pre>
            </>
          )}
        </div>
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------- quality
function SceneQuality({ health, bases, onGo }: {
  health: RetrievalHealth | null
  bases: KnowledgeBase[]
  onGo: (key: SectionKey) => void
}) {
  return (
    <div className="cq-ops-stack">
      <Card
        title="检索健康与索引状态"
        extra={<Button onClick={() => onGo('retrieval-test')}>去检索测试</Button>}
      >
        {health ? (
          <div className="cq-ops-stack">
            <Space wrap>
              {healthTag(health.retrieval_health)}
              <Tag>{health.retrieval_mode}</Tag>
              {health.reason && <span>原因：{health.reason}</span>}
            </Space>
            <Descriptions
              column={2}
              items={[
                { key: 'vector', label: '向量索引', children: health.vector_available ? '可用' : '不可用' },
                { key: 'fts', label: '关键词 FTS', children: health.fts_available ? '可用' : '不可用' },
                { key: 'last_ok', label: '最近成功索引', children: formatDateTime(health.last_success_at) },
                { key: 'checked', label: '最近检查时间', children: formatDateTime(health.last_checked_at) },
              ]}
            />
            <Table
              rowKey={(record) => String(record.knowledge_base_id)}
              size="small"
              pagination={false}
              dataSource={health.bases ?? []}
              columns={[
                { title: '知识库', key: 'kb', render: (_v, r) => bases.find((b) => b.id === r.knowledge_base_id)?.name || r.knowledge_base_id },
                { title: '检索健康', dataIndex: 'retrieval_health', key: 'health', render: (v: string) => healthTag(v) },
                { title: '检索模式', dataIndex: 'retrieval_mode', key: 'mode' },
                { title: '可用文档', dataIndex: 'documents_ready', key: 'docs' },
                { title: '原因', dataIndex: 'reason', key: 'reason', render: (v?: string) => v || '—' },
              ]}
            />
          </div>
        ) : (
          <EmptyState title="健康状态暂不可用" />
        )}
      </Card>
      <Alert
        type="info"
        showIcon
        title="质量评估与检索评估集属于后续阶段（P6）"
        description="当前页面只展示真实检索健康、降级原因与加工状态；未实现的评估指标、图谱质量与人工审核队列不会伪造展示。"
      />
    </div>
  )
}
