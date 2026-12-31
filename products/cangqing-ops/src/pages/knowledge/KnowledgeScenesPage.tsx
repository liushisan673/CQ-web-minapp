import '../../styles/knowledge-scenes.css'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, Button, Card, Empty, Input, Space, Spin, Tag, Typography } from 'antd'
import { ReloadOutlined, SearchOutlined, RobotOutlined, FolderOpenOutlined, BookOutlined } from '@ant-design/icons'
import { request } from '../../api/client'
import { opsAgentsApi, type OpsAgent } from '../../api/opsAgents'

const { Title, Text } = Typography
type KnowledgeSources = { employee_id: string; library?: unknown; onboarding?: unknown }
type AgentKnowledge = { agent: OpsAgent; sources?: KnowledgeSources; error?: string }

function sourceNames(value: unknown): string[] {
  if (!value) return []
  if (typeof value === 'string') return [value]
  if (Array.isArray(value)) return value.flatMap(sourceNames)
  if (typeof value === 'object') {
    const obj = value as Record<string, unknown>
    const name = obj.name ?? obj.title ?? obj.path ?? obj.file ?? obj.id
    if (typeof name === 'string' && name.trim()) return [name]
    return Object.values(obj).flatMap(sourceNames)
  }
  return []
}

export default function KnowledgeScenesPage() {
  const [rows, setRows] = useState<AgentKnowledge[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [keyword, setKeyword] = useState('')
  const load = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const result = await opsAgentsApi.list()
      const agents = result.items ?? []
      const data = await Promise.all(agents.map(async agent => {
        try {
          const sources = await request<KnowledgeSources>(`/api/knowledge/sources?employee_id=${encodeURIComponent(agent.employee_id)}`)
          return { agent, sources }
        } catch (err) {
          return { agent, error: err instanceof Error ? err.message : '知识来源读取失败' }
        }
      }))
      setRows(data)
    } catch (err) {
      setRows([])
      setError(err instanceof Error ? err.message : '智能体数据加载失败')
    } finally { setLoading(false) }
  }, [])
  useEffect(() => { void load() }, [load])
  const filtered = useMemo(() => rows.filter(row => {
    const q = keyword.trim().toLowerCase()
    return !q || [row.agent.name, row.agent.display_name, row.agent.employee_id, row.agent.pack_id].some(v => String(v ?? '').toLowerCase().includes(q))
  }), [rows, keyword])
  const totalKnowledge = rows.reduce((sum, row) => sum + new Set([...sourceNames(row.sources?.library), ...sourceNames(row.sources?.onboarding)]).size, 0)
  const ready = rows.filter(row => !row.error).length

  return <div className="cq-ops-page cq-knowledge-scenes">
    <div className="cq-ops-page-heading">
      <div><Text type="secondary">O5 · KNOWLEDGE OPERATIONS</Text><Title level={2}>知识场景</Title><Text type="secondary">统一查看教育知识资产与智能体实际使用的知识来源。</Text></div>
      <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>刷新数据</Button>
    </div>
    <Alert type="info" showIcon message="知识资产统一归属知识场景" description="教材、课程标准、题库、图库素材及智能体标准知识均在知识场景体系内组织。智能体知识概览读取当前实际场景包知识来源；尚未接入的管理能力不会以模拟数据呈现。" />
    <div className="cq-ops-stat-grid">
      <Card><Text type="secondary">智能体总数</Text><Title level={2}>{loading ? '—' : rows.length}</Title></Card>
      <Card><Text type="secondary">知识来源读取成功</Text><Title level={2}>{loading ? '—' : ready}</Title></Card>
      <Card><Text type="secondary">已识别知识项</Text><Title level={2}>{loading ? '—' : totalKnowledge}</Title></Card>
    </div>
    <Card title={<Space><RobotOutlined />智能体知识使用概览</Space>} extra={<Input allowClear prefix={<SearchOutlined />} placeholder="搜索智能体" value={keyword} onChange={e => setKeyword(e.target.value)} style={{width:220}} />}>
      {loading ? <div style={{padding:40,textAlign:'center'}}><Spin tip="正在读取智能体及知识来源…" /></div> : error ? <Alert type="error" showIcon message="智能体数据加载失败" description={error} action={<Button onClick={() => void load()}>重试</Button>} /> : filtered.length === 0 ? <Empty description="暂无匹配的智能体" /> :
        <div className="cq-knowledge-agent-list">{filtered.map(({agent,sources,error:sourceError}) => {
          const names = [...new Set([...sourceNames(sources?.library), ...sourceNames(sources?.onboarding)])]
          return <div className="cq-knowledge-agent-row" key={agent.employee_id}>
            <div className="cq-knowledge-agent-avatar"><RobotOutlined /></div>
            <div className="cq-knowledge-agent-main">
              <div className="cq-knowledge-agent-title"><strong>{agent.display_name || agent.name}</strong><Text type="secondary">{agent.employee_id}</Text><Tag color={agent.status === 'active' ? 'success' : 'default'}>{agent.status}</Tag></div>
              <div className="cq-knowledge-agent-sources">
                <Text type="secondary">知识库/知识来源：{sourceError ? '读取失败' : names.length}</Text>
                {sourceError ? <Text type="danger">{sourceError}</Text> : names.length ? names.map(name => <Tag key={name} icon={<BookOutlined />}>{name}</Tag>) : <Text type="secondary">未配置知识来源</Text>}
              </div>
            </div>
          </div>
        })}
        </div>}
    </Card>
    <Card title={<Space><FolderOpenOutlined />知识资产管理</Space>}>
      <div className="cq-knowledge-asset-grid">
        <div><BookOutlined /><strong>教材与课程标准</strong><Text type="secondary">教材版本、章节结构、课程标准及配套文档</Text></div>
        <div><FolderOpenOutlined /><strong>题库与试卷</strong><Text type="secondary">按知识场景和知识库目录组织题目、试卷与解析</Text></div>
        <div><FolderOpenOutlined /><strong>图库与素材</strong><Text type="secondary">素材文件、版权信息、标签及使用范围</Text></div>
        <div><RobotOutlined /><strong>智能体标准知识</strong><Text type="secondary">作为智能体生成、组稿及输出约束的知识资产</Text></div>
      </div>
      <Text type="secondary">知识资产管理入口将随对应后端能力接入显示；当前页面不虚构尚未落地的操作按钮或处理状态。</Text>
    </Card>
  </div>
}
