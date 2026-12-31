import '../../styles/knowledge-scenes.css'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, Button, Card, Empty, Input, Space, Spin, Tag, Typography } from 'antd'
import { ReloadOutlined, SearchOutlined, RobotOutlined, FolderOpenOutlined, FileTextOutlined, SettingOutlined } from '@ant-design/icons'
import { opsAgentsApi, type OpsAgent } from '../../api/opsAgents'
import { navigate } from '../../router/hash'

const { Title, Text } = Typography
type KnowledgeOverview = {
  folders: { items: Array<{ id: string; name: string }> }
  documents: { items: Array<{ id: string; filename: string; folder_id?: string; ingest_status?: string }>; total: number }
}
type AgentKnowledge = { agent: OpsAgent; overview?: KnowledgeOverview; error?: string }

export default function KnowledgeOverviewPage() {
  const [rows, setRows] = useState<AgentKnowledge[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [keyword, setKeyword] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await opsAgentsApi.knowledgeAgents()
      const agents = result.items ?? []
      const data = await Promise.all(agents.map(async agent => {
        try {
          const overview = await opsAgentsApi.knowledgeOverview(agent.employee_id)
          return { agent, overview }
        } catch (err) {
          return { agent, error: err instanceof Error ? err.message : '知识文件读取失败' }
        }
      }))
      setRows(data)
    } catch (err) {
      setRows([])
      setError(err instanceof Error ? err.message : '智能体数据加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const filtered = useMemo(() => rows.filter(row => {
    const q = keyword.trim().toLowerCase()
    return !q || [row.agent.name, row.agent.display_name, row.agent.employee_id, row.agent.pack_id]
      .some(value => String(value ?? '').toLowerCase().includes(q))
  }), [rows, keyword])

  const documentTotal = rows.reduce((sum, row) => sum + (row.overview?.documents.total ?? 0), 0)
  const folderTotal = rows.reduce((sum, row) => sum + (row.overview?.folders.items.length ?? 0), 0)

  return <div className="cq-ops-page cq-knowledge-scenes">
    <div className="cq-ops-page-heading">
      <div>
        <Text type="secondary">O5 · KNOWLEDGE OPERATIONS</Text>
        <Title level={2}>知识场景</Title>
        <Text type="secondary">统一管理智能体场景包导入的附带知识文件。</Text>
      </div>
      <Space>
        <Button icon={<SettingOutlined />} onClick={() => navigate('/knowledge/scenes')}>场景管理</Button>
        <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>刷新数据</Button>
      </Space>
    </div>

    <Card className="cq-knowledge-scene-summary">
      <div className="cq-knowledge-scene-summary-title">
        <div><RobotOutlined /><Title level={4}>智能体场景</Title><Tag color="blue">统一场景</Tag></div>
        <Text type="secondary">所有智能体共用此场景；每个智能体的知识库按智能体名称展示。</Text>
      </div>
      <div className="cq-ops-stat-grid">
        <div><Text type="secondary">智能体</Text><Title level={3}>{loading ? '—' : rows.length}</Title></div>
        <div><Text type="secondary">知识目录</Text><Title level={3}>{loading ? '—' : folderTotal}</Title></div>
        <div><Text type="secondary">附带文件</Text><Title level={3}>{loading ? '—' : documentTotal}</Title></div>
      </div>
    </Card>

    <Card title="智能体知识库" extra={<Input allowClear prefix={<SearchOutlined />} placeholder="搜索智能体" value={keyword} onChange={event => setKeyword(event.target.value)} style={{ width: 230 }} />}>
      {loading ? <div style={{ padding: 40, textAlign: 'center' }}><Spin tip="正在读取智能体附带文件…" /></div>
        : error ? <Alert type="error" showIcon message="知识文件读取失败" description={error} action={<Button onClick={() => void load()}>重试</Button>} />
        : filtered.length === 0 ? <Empty description="暂无智能体或匹配结果" />
        : <div className="cq-knowledge-agent-list">
          {filtered.map(({ agent, overview, error: sourceError }) => {
            const documents = overview?.documents.items ?? []
            const folders = overview?.folders.items ?? []
            return <section className="cq-knowledge-agent-row" key={agent.employee_id}>
              <div className="cq-knowledge-agent-avatar"><RobotOutlined /></div>
              <div className="cq-knowledge-agent-main">
                <div className="cq-knowledge-agent-title">
                  <strong>{agent.display_name || agent.name}</strong>
                  <Text type="secondary">{agent.employee_id}</Text>
                  <Tag color={agent.status === 'active' ? 'success' : 'default'}>{agent.status}</Tag>
                </div>
                <div className="cq-knowledge-agent-sources">
                  <Text type="secondary">知识库：{agent.display_name || agent.name}</Text>
                  {sourceError ? <Text type="danger">{sourceError}</Text> : <>
                    {folders.map(folder => <Tag key={folder.id} icon={<FolderOpenOutlined />}>{folder.name}</Tag>)}
                    <Text type="secondary">{overview?.documents.total ?? 0} 份附带文件</Text>
                  </>}
                </div>
                {!sourceError && documents.length > 0 && <ul className="cq-knowledge-document-list">
                  {documents.map(document => <li key={document.id}>
                    <FileTextOutlined />
                    <span>{document.filename}</span>
                    {document.ingest_status && <Tag>{document.ingest_status}</Tag>}
                  </li>)}
                </ul>}
                {!sourceError && documents.length === 0 && <Text type="secondary">该智能体暂无已导入的附带文件</Text>}
              </div>
            </section>
          })}
        </div>}
    </Card>

    <Alert type="info" showIcon message="知识文件来源" description="此处展示智能体场景包导入的知识文件及其目录。文件正文和索引仍由现有智能体知识能力管理；本页面不重复创建场景、不改变智能体执行逻辑。" />
  </div>
}
