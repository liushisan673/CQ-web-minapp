import '../../styles/knowledge-scenes.css'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, App, Button, Card, Empty, Input, Space, Statistic, Table, Tag, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { BookOutlined, FileTextOutlined, ReloadOutlined, RobotOutlined, SearchOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import { knowledgeApi, type AgentBinding, type KnowledgeBase, type KnowledgeScene } from '../../api/knowledge'
import { o5KnowledgeApi } from '../../api/opsAgents'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'

type AgentKnowledgeRow = {
  employee_id: string
  employee_name: string
  knowledgeBases: KnowledgeBase[]
}

function healthTag(health?: string, reason?: string) {
  const value = health || 'pending'
  const color = value === 'healthy' ? 'success' : value === 'degraded' ? 'warning' : value === 'unavailable' ? 'error' : 'default'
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
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [syncWarning, setSyncWarning] = useState('')
  const [keyword, setKeyword] = useState('')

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
          if (!signal?.aborted) setSyncWarning(errorMessage(err, '智能体知识空间同步暂不可用，当前展示已有数据'))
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
      const [baseResult, bindingResult] = await Promise.all([
        knowledgeApi.listBases(fixed.id, { limit: 200 }),
        knowledgeApi.listAgentBindings(fixed.id),
      ])
      if (signal?.aborted) return
      setBases(baseResult.items ?? [])
      setBindings((bindingResult.items ?? []).filter(item => item.status === 'active'))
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

  const baseMap = useMemo(() => new Map(bases.map(base => [base.id, base])), [bases])
  const agentRows = useMemo<AgentKnowledgeRow[]>(() => bindings.map(binding => {
    const ids = Array.isArray(binding.retrieval_profile?.knowledge_base_ids)
      ? binding.retrieval_profile.knowledge_base_ids.map(String)
      : []
    const knowledgeBases = ids.map(id => baseMap.get(id)).filter((base): base is KnowledgeBase => Boolean(base))
    return {
      employee_id: binding.employee_id,
      employee_name: binding.employee_name || binding.employee_id,
      knowledgeBases,
    }
  }).filter(row => {
    const q = keyword.trim().toLowerCase()
    return !q || [row.employee_name, ...row.knowledgeBases.map(base => base.name)]
      .some(value => value.toLowerCase().includes(q))
  }), [bindings, baseMap, keyword])

  const totalDocuments = bases.reduce((sum, base) => sum + (base.document_count ?? 0), 0)
  const readyDocuments = bases.reduce((sum, base) => sum + (base.ready_document_count ?? 0), 0)
  const failedDocuments = bases.reduce((sum, base) => sum + (base.failed_document_count ?? 0), 0)
  const pendingJobs = bases.reduce((sum, base) => sum + (base.pending_job_count ?? 0), 0)

  const baseColumns: ColumnsType<KnowledgeBase> = [
    {
      title: '知识库名称',
      dataIndex: 'name',
      key: 'name',
      render: (name: string, base) => (
        <Space direction="vertical" size={2}>
          <Button type="link" className="cq-ops-link-button" onClick={() => navigate(`/knowledge/${encodeURIComponent(scene!.id)}/bases/${encodeURIComponent(base.id)}`)}>{name}</Button>
          <span className="cq-ops-code">{base.base_key}</span>
        </Space>
      ),
    },
    { title: '文档', key: 'documents', width: 150, render: (_value, base) => <span>{base.ready_document_count ?? 0} / {base.document_count ?? 0} 可检索</span> },
    { title: '加工任务', dataIndex: 'pending_job_count', key: 'jobs', width: 100, render: (value?: number) => value ?? 0 },
    { title: '检索状态', key: 'health', width: 120, render: (_value, base) => healthTag(base.retrieval_health, base.retrieval_health_reason) },
    { title: '最近更新', dataIndex: 'updated_at', key: 'updated', width: 180, render: (value: string) => formatDateTime(value) },
    {
      title: '操作', key: 'actions', width: 130,
      render: (_value, base) => <Button type="link" onClick={() => navigate(`/knowledge/${encodeURIComponent(scene!.id)}/bases/${encodeURIComponent(base.id)}`)}>管理内容</Button>,
    },
  ]

  const agentColumns: ColumnsType<AgentKnowledgeRow> = [
    {
      title: '智能体',
      dataIndex: 'employee_name',
      key: 'agent',
      render: (name: string) => <Space><RobotOutlined /><strong>{name}</strong></Space>,
    },
    {
      title: '已绑定知识库',
      key: 'count',
      width: 150,
      render: (_value, row) => <Tag color={row.knowledgeBases.length ? 'blue' : 'default'}>{row.knowledgeBases.length} 个知识库</Tag>,
    },
    {
      title: '知识库名称',
      key: 'names',
      render: (_value, row) => row.knowledgeBases.length
        ? <Space size={[4, 6]} wrap>{row.knowledgeBases.map(base => <Tag key={base.id}>{base.name}</Tag>)}</Space>
        : <span className="cq-ops-page-desc">暂未绑定知识库</span>,
    },
  ]

  if (!canRead) {
    return <div className="cq-ops-page"><ErrorState title="无权限访问知识场景" message="当前运营账号缺少 ops.knowledge.read 权限。" /></div>
  }

  return (
    <div className="cq-ops-page cq-ops-knowledge-page cq-knowledge-scenes cq-o5-overview">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <div className="cq-o5-overview-eyebrow">O5 · KNOWLEDGE WORKSPACE</div>
          <h2>知识场景</h2>
          <p className="cq-ops-page-desc">统一查看教育知识资产、智能体知识库绑定与加工状态。平台固定使用「智能体场景」，知识库随智能体导入和同步自动维护。</p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>同步并刷新</Button>
          {scene && <Button type="primary" icon={<BookOutlined />} onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/overview`)}>进入知识管理</Button>}
        </div>
      </div>

      {syncWarning && <Alert type="warning" showIcon message={syncWarning} />}
      {Boolean(error) && <ErrorState title="知识场景加载失败" message={errorMessage(error, '请稍后重试')} onRetry={() => void load()} />}

      {!error && (
        <>
          <section className="cq-o5-overview-metrics">
            <Card><Statistic title="知识场景" value={scene ? 1 : loading ? '—' : 0} suffix="个固定场景" /></Card>
            <Card><Statistic title="智能体专属知识库" value={loading ? '—' : bases.length} suffix="个" /></Card>
            <Card><Statistic title="知识文档" value={loading ? '—' : totalDocuments} suffix="份" /></Card>
            <Card><Statistic title="可检索文档" value={loading ? '—' : readyDocuments} suffix="份" /></Card>
          </section>

          {scene ? (
            <>
              <Card
                className="cq-o5-scene-card"
                title={<Space><BookOutlined /><span>智能体场景</span><Tag color="success">系统自动维护</Tag></Space>}
                extra={healthTag(scene.retrieval_health, scene.retrieval_health_reason)}
                loading={loading}
              >
                <div className="cq-o5-scene-summary">
                  <div>
                    <strong>{scene.name}</strong>
                    <p>{scene.description || '全平台智能体统一使用的教育知识场景。'}</p>
                    <Space wrap>
                      <Tag>唯一固定场景</Tag>
                      <Tag color="success">启用中</Tag>
                      <span className="cq-ops-page-desc">最近更新：{formatDateTime(scene.updated_at)}</span>
                    </Space>
                  </div>
                  <Button type="primary" onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/overview`)}>打开场景工作空间</Button>
                </div>
              </Card>

              <section className="cq-o5-overview-section">
                <div className="cq-o5-overview-section-head">
                  <div><h3><FileTextOutlined /> 知识库概览</h3><p>每个智能体拥有独立知识库；标准知识、教材、题库、试卷与图片等内容在对应知识库内按目录管理。</p></div>
                  <Button type="link" onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/bases`)}>查看全部知识库</Button>
                </div>
                <Table<KnowledgeBase>
                  rowKey="id"
                  columns={baseColumns}
                  dataSource={bases}
                  loading={loading}
                  pagination={{ pageSize: 6, showSizeChanger: false }}
                  locale={{ emptyText: <Empty description="当前尚无智能体知识库；导入或同步智能体后将自动创建。" /> }}
                  scroll={{ x: 760 }}
                />
              </section>

              <section className="cq-o5-overview-section">
                <div className="cq-o5-overview-section-head">
                  <div><h3><RobotOutlined /> 智能体知识概览</h3><p>按当前有效绑定关系展示每个智能体实际可使用的知识库，不在此处重复提供授权配置。</p></div>
                  <Input allowClear prefix={<SearchOutlined />} placeholder="搜索智能体或知识库名称" value={keyword} onChange={event => setKeyword(event.target.value)} style={{ width: 260 }} />
                </div>
                <Table<AgentKnowledgeRow>
                  rowKey="employee_id"
                  columns={agentColumns}
                  dataSource={agentRows}
                  loading={loading}
                  pagination={{ pageSize: 8, showSizeChanger: false }}
                  locale={{ emptyText: <Empty description="当前没有有效的智能体知识库绑定。" /> }}
                />
              </section>

              <section className="cq-o5-governance-strip">
                <div><span>待处理加工任务</span><strong>{loading ? '—' : pendingJobs}</strong></div>
                <div><span>加工失败文档</span><strong className={failedDocuments ? 'is-warning' : ''}>{loading ? '—' : failedDocuments}</strong></div>
                <div><span>可检索覆盖</span><strong>{loading || !totalDocuments ? '—' : `${Math.round(readyDocuments / totalDocuments * 100)}%`}</strong></div>
                <Button onClick={() => navigate(`/knowledge/${encodeURIComponent(scene.id)}/jobs`)}>查看加工任务</Button>
              </section>
            </>
          ) : (
            <Card loading={loading}><Empty description="尚未初始化固定知识场景；导入智能体后系统会自动创建。" /></Card>
          )}
        </>
      )}
    </div>
  )
}
