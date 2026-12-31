import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, App, Button, Card, Descriptions, Empty, Input, Modal, Space, Spin, Statistic, Table, Tag, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { BookOutlined, DownloadOutlined, EyeOutlined, FileTextOutlined, ReloadOutlined, SearchOutlined, RobotOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import { knowledgeApi, type AgentBinding, type KnowledgeBase, type KnowledgeScene } from '../../api/knowledge'
import { agentKnowledgeApi, o5KnowledgeApi, opsAgentsApi, type AgentKnowledgeDocument } from '../../api/opsAgents'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'

type AgentKnowledgeRow = {
  employee_id: string
  employee_name: string
  base?: KnowledgeBase
  binding: AgentBinding
  packDocuments: AgentKnowledgeDocument[]
}

function healthTag(health?: string, reason?: string) {
  const value = health || 'pending'
  const color = value === 'healthy' ? 'green' : value === 'degraded' ? 'orange' : value === 'unavailable' ? 'red' : 'default'
  const label = value === 'healthy' ? '健康' : value === 'degraded' ? '降级' : value === 'unavailable' ? '不可用' : '待检查'
  return <Tooltip title={reason || undefined}><Tag color={color}>{label}</Tag></Tooltip>
}

export default function KnowledgeScenesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canRead = hasPerm('ops.knowledge.read')
  const canManage = hasPerm('ops.knowledge.manage')
  const [scene, setScene] = useState<KnowledgeScene | null>(null)
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [bindings, setBindings] = useState<AgentBinding[]>([])
  const [packDocuments, setPackDocuments] = useState<Record<string, AgentKnowledgeDocument[]>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [syncWarning, setSyncWarning] = useState('')
  const [keyword, setKeyword] = useState('')
  const [legacyDetail, setLegacyDetail] = useState<{ employeeId: string; document: AgentKnowledgeDocument } | null>(null)
  const [legacyDetailPayload, setLegacyDetailPayload] = useState<Record<string, unknown> | null>(null)
  const [legacyDetailLoading, setLegacyDetailLoading] = useState(false)

  async function openLegacyDetail(employeeId: string, document: AgentKnowledgeDocument) {
    setLegacyDetail({ employeeId, document })
    setLegacyDetailPayload(null)
    setLegacyDetailLoading(true)
    try {
      const payload = await agentKnowledgeApi.detail(employeeId, document.id)
      setLegacyDetailPayload(payload)
    } catch (err) {
      message.error(errorMessage(err, '读取场景包文件详情失败'))
    } finally {
      setLegacyDetailLoading(false)
    }
  }

  const load = useCallback(async (signal?: AbortSignal) => {
    if (!canRead) return
    setLoading(true)
    setError(null)
    setSyncWarning('')
    try {
      if (canManage) {
        try {
          await o5KnowledgeApi.syncAgents()
        } catch (err) {
          if (!signal?.aborted) setSyncWarning(errorMessage(err, '智能体知识空间同步暂不可用，已展示现有数据'))
        }
      }
      const result = await knowledgeApi.listScenes({ q: '智能体场景', limit: 20 })
      if (signal?.aborted) return
      const fixed = (result.items ?? []).find(item => item.scene_key === 'agent-knowledge')
        ?? (result.items ?? []).find(item => item.name === '智能体场景')
        ?? null
      setScene(fixed)
      if (!fixed) {
        setBases([])
        setBindings([])
        return
      }
      const [baseResult, bindingResult, agentResult] = await Promise.all([
        knowledgeApi.listBases(fixed.id, { limit: 200 }),
        knowledgeApi.listAgentBindings(fixed.id),
        opsAgentsApi.knowledgeAgents(),
      ])
      if (signal?.aborted) return
      const agents = agentResult.items ?? []
      const legacyDocs = await Promise.all(agents.map(async agent => {
        try {
          const result = await agentKnowledgeApi.documents(agent.employee_id)
          return [agent.employee_id, result.items ?? []] as const
        } catch {
          return [agent.employee_id, []] as const
        }
      }))
      if (signal?.aborted) return
      setBases(baseResult.items ?? [])
      setBindings((bindingResult.items ?? []).filter(item => item.status === 'active'))
      setPackDocuments(Object.fromEntries(legacyDocs))
    } catch (err) {
      if (!signal?.aborted) setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [canRead, canManage])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const rows = useMemo<AgentKnowledgeRow[]>(() => {
    const baseMap = new Map(bases.map(base => [base.id, base]))
    return bindings.map(binding => {
      const ids = Array.isArray(binding.retrieval_profile?.knowledge_base_ids)
        ? binding.retrieval_profile.knowledge_base_ids.map(String)
        : []
      const base = ids.length ? baseMap.get(ids[0]) : undefined
      return {
        employee_id: binding.employee_id,
        employee_name: binding.employee_name || binding.employee_id,
        base,
        binding,
        packDocuments: packDocuments[binding.employee_id] ?? [],
      }
    }).filter(row => {
      const q = keyword.trim().toLowerCase()
      return !q || [row.employee_name, row.employee_id, row.base?.name, row.base?.base_key]
        .some(value => String(value ?? '').toLowerCase().includes(q))
    })
  }, [bindings, bases, keyword, packDocuments])

  const totalDocuments = bases.reduce((sum, base) => sum + (base.document_count ?? 0), 0)
  const readyDocuments = bases.reduce((sum, base) => sum + (base.ready_document_count ?? 0), 0)
  const failedDocuments = bases.reduce((sum, base) => sum + (base.failed_document_count ?? 0), 0)

  const packDocumentColumns = (employeeId: string): ColumnsType<AgentKnowledgeDocument> => [
    { title: '文件名称', dataIndex: 'filename', key: 'filename', render: (value: string) => <Space><FileTextOutlined />{value}</Space> },
    { title: '类型', dataIndex: 'content_type', key: 'content_type', width: 150, render: (value?: string) => value || '场景包附带文件' },
    { title: '加工状态', dataIndex: 'ingest_status', key: 'ingest_status', width: 120, render: (value?: string) => <Tag color={['ready', 'completed', 'success'].includes(String(value || '').toLowerCase()) ? 'success' : ['failed', 'error'].includes(String(value || '').toLowerCase()) ? 'error' : 'processing'}>{value || '待处理'}</Tag> },
    { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', width: 180, render: (value?: string) => value ? formatDateTime(value) : '—' },
    {
      title: '操作',
      key: 'actions',
      width: 120,
      render: (_value, document) => (
        <Space size={4}>
          <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => void openLegacyDetail(employeeId, document)}>详情</Button>
          <Button type="link" size="small" icon={<DownloadOutlined />} onClick={() => window.open(agentKnowledgeApi.downloadUrl(employeeId, document.id), '_blank', 'noopener,noreferrer')}>下载</Button>
        </Space>
      ),
    },
  ]

  const columns: ColumnsType<AgentKnowledgeRow> = [
    {
      title: '智能体',
      key: 'agent',
      render: (_value, row) => (
        <Space direction="vertical" size={0}>
          <Space wrap><RobotOutlined /><strong>{row.employee_name}</strong>
            {Boolean(row.binding.retrieval_profile.pack_import_document_failed)
              ? <Tag color="error">场景包入库失败 · 兼容检索</Tag>
              : Boolean(row.binding.retrieval_profile.pack_import_pending)
                ? <Tag color="processing">场景包知识入库中</Tag>
                : Boolean(row.binding.retrieval_profile.pack_import_complete)
                  ? <Tag color="success">O5 检索已接管</Tag>
                  : <Tag>兼容检索模式</Tag>}
          </Space>
          <span className="cq-ops-code">{row.employee_id}</span>
        </Space>
      ),
    },
    {
      title: '专属知识库',
      key: 'base',
      render: (_value, row) => row.base ? (
        <Space direction="vertical" size={0}>
          <strong>{row.base.name}</strong>
          <span className="cq-ops-page-desc">{row.base.base_key}</span>
        </Space>
      ) : <Tag color="warning">知识库待同步</Tag>,
    },
    {
      title: '文档',
      key: 'documents',
      width: 130,
      render: (_value, row) => row.base
        ? <span>{row.base.ready_document_count ?? 0} / {row.base.document_count ?? 0} 可检索</span>
        : '—',
    },
    {
      title: '加工任务',
      key: 'jobs',
      width: 100,
      render: (_value, row) => row.base?.pending_job_count ?? 0,
    },
    {
      title: '检索健康',
      key: 'health',
      width: 110,
      render: (_value, row) => row.base ? healthTag(row.base.retrieval_health, row.base.retrieval_health_reason) : <Tag>待同步</Tag>,
    },
    {
      title: '操作',
      key: 'actions',
      width: 160,
      fixed: 'right',
      render: (_value, row) => (
        <Space size={4}>
          {row.base && <Button type="link" size="small" onClick={() => navigate(`/knowledge/${encodeURIComponent(scene!.id)}/bases/${encodeURIComponent(row.base!.id)}`)}>管理知识库</Button>}
          <Button type="link" size="small" onClick={() => navigate(`/agents/${encodeURIComponent(row.employee_id)}`)}>智能体详情</Button>
        </Space>
      ),
    },
  ]

  if (!canRead) {
    return <div className="cq-ops-page"><ErrorState title="无权限访问知识场景" message="当前运营账号缺少 ops.knowledge.read 权限。" /></div>
  }

  return (
    <div className="cq-ops-page cq-ops-knowledge-page cq-knowledge-scenes">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>智能体场景</h2>
          <p className="cq-ops-page-desc">全平台唯一固定知识场景。每个智能体自动拥有独立知识库，场景包附带知识与新增教育内容统一纳入该智能体的知识检索范围。</p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>同步并刷新</Button>
          {scene && <Button type="primary" icon={<BookOutlined />} onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/overview`)}>进入知识管理</Button>}
        </div>
      </div>

      {syncWarning && <Alert type="warning" showIcon message={syncWarning} style={{ marginBottom: 16 }} />}
      {Boolean(error) && <ErrorState title="加载智能体知识场景失败" message={String(errorMessage(error, '请稍后重试'))} onRetry={() => void load()} />}

      {!error && (
        <>
          <div className="cq-ops-stat-grid">
            <Card><Statistic title="统一知识场景" value={scene ? 1 : loading ? '—' : 0} /></Card>
            <Card><Statistic title="智能体专属知识库" value={loading ? '—' : bases.length} /></Card>
            <Card><Statistic title="文档总数" value={loading ? '—' : totalDocuments} /></Card>
            <Card><Statistic title="已完成加工" value={loading ? '—' : readyDocuments} /></Card>
            <Card><Statistic title="加工失败" value={loading ? '—' : failedDocuments} /></Card>
          </div>

          <Card
            title={<Space><BookOutlined />固定场景：智能体场景<Tag color="success">系统维护</Tag></Space>}
            extra={scene ? healthTag(scene.retrieval_health, scene.retrieval_health_reason) : null}
            loading={loading}
          >
            {scene ? (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                <div>{scene.description}</div>
                <Space wrap>
                  <Tag>教育知识场景</Tag>
                  <Tag color="success">启用中</Tag>
                  <span className="cq-ops-page-desc">创建于 {formatDateTime(scene.created_at)}</span>
                  <span className="cq-ops-page-desc">最近更新 {formatDateTime(scene.updated_at)}</span>
                </Space>
                <Button type="primary" onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/overview`)}>进入场景工作空间</Button>
              </Space>
            ) : (
              <Empty description={loading ? '正在初始化固定知识场景…' : '尚未初始化智能体场景；导入智能体后刷新，系统会自动创建。'} />
            )}
          </Card>

          <Card
            title="智能体知识库"
            extra={<Input allowClear prefix={<SearchOutlined />} placeholder="搜索智能体或知识库" value={keyword} onChange={event => setKeyword(event.target.value)} style={{ width: 260 }} />}
          >
            <Table<AgentKnowledgeRow>
              rowKey="employee_id"
              loading={loading}
              columns={columns}
              dataSource={rows}
              pagination={{ pageSize: 10, showSizeChanger: true }}
              scroll={{ x: 920 }}
              expandable={{
                expandedRowRender: row => {
                  const summary = row.binding.retrieval_profile.pack_import_summary as
                    | { documents?: number; images?: number; skipped?: number; failed?: number }
                    | undefined
                  return (
                    <Card size="small" title={`场景包/旧知识空间附带文件（${row.packDocuments.length}）`}>
                      {summary && (
                        <Space wrap style={{ marginBottom: 10 }}>
                          <Tag color="success">O5 文档：{summary.documents ?? 0}</Tag>
                          <Tag color="success">O5 图片：{summary.images ?? 0}</Tag>
                          <Tag>跳过：{summary.skipped ?? 0}</Tag>
                          {(summary.failed ?? 0) > 0 && <Tag color="error">失败：{summary.failed}</Tag>}
                        </Space>
                      )}
                      <Table<AgentKnowledgeDocument>
                        size="small"
                        rowKey="id"
                        pagination={false}
                        columns={packDocumentColumns(row.employee_id)}
                        dataSource={row.packDocuments}
                        locale={{ emptyText: <Empty description="该智能体暂无场景包附带文件" /> }}
                      />
                      <div className="cq-ops-page-desc">这些文件在导入时保留于原员工知识空间，同时复制到 O5 专属知识库；O5 加工全部成功后自动切换为 scene 检索，若加工失败则保持 hybrid，避免知识中断。</div>
                    </Card>
                  )
                },
              }}
              locale={{ emptyText: <Empty description="当前没有已同步的智能体知识库" /> }}
            />
          </Card>
          <Card title="场景包文件与知识使用方式">
            <Descriptions
              column={1}
              size="small"
              items={[
                { key: 'library', label: '文本知识文件', children: '场景包 knowledge.library 下的 Markdown/TXT 先进入原员工知识空间，再由产品层复制到 O5 专属库；O5 加工完成后自动切换 scene 检索，失败时保留 hybrid 兼容。' },
                { key: 'attachments', label: 'PDF / Word / Excel / 图片', children: '非文本附件由产品层导入该智能体的 O5 专属知识库，保存在“智能体标准知识”目录，经过解析加工后可检索或由 asset 工具读取。' },
                { key: 'onboarding', label: '上岗知识', children: 'knowledge.onboarding 写入智能体 official memory，作为运行时官方记忆上下文；它不是普通文件检索条目。' },
                { key: 'management', label: '教育内容管理', children: '标准知识、教材目录、题库/试卷、图片素材在内容管理中按目录和资产类型组织；知识点与关系在知识图谱中维护，不强制展示独立知识点菜单。' },
              ]}
            />
          </Card>
          <Modal
            open={Boolean(legacyDetail)}
            title={legacyDetail?.document.filename || '场景包文件详情'}
            footer={null}
            width={760}
            onCancel={() => { setLegacyDetail(null); setLegacyDetailPayload(null) }}
            destroyOnHidden
          >
            {legacyDetailLoading ? <Spin /> : legacyDetailPayload ? (
              <>
                <Descriptions
                  size="small"
                  column={2}
                  items={[
                    { key: 'source', label: '来源', children: String(legacyDetailPayload.source ?? '场景包') },
                    { key: 'chunks', label: '切片数', children: String(legacyDetailPayload.chunk_count ?? '—') },
                    { key: 'characters', label: '字符数', children: String(legacyDetailPayload.chars ?? '—') },
                    { key: 'folder', label: '目录', children: String(legacyDetailPayload.folder_id ?? '智能体标准知识') },
                  ]}
                />
                <pre className="cq-ops-json-pre" style={{ maxHeight: 480, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
                  {typeof legacyDetailPayload.content === 'string'
                    ? legacyDetailPayload.content
                    : JSON.stringify(legacyDetailPayload, null, 2)}
                </pre>
              </>
            ) : <Empty description="暂无详情内容" />}
          </Modal>
        </>
      )}
    </div>
  )
}
