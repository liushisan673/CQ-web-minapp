import '../../styles/knowledge-scenes.css'
import DashboardPage from '../DashboardPage'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, Button, Card, Empty, Input, Modal, Select, Space, Spin, Tag, Typography, message } from 'antd'
import { ReloadOutlined, SearchOutlined, RobotOutlined, FolderOpenOutlined, BookOutlined } from '@ant-design/icons'
import { opsAgentsApi, o5KnowledgeApi, type OpsAgent, type O5KnowledgeBase, type O5KnowledgeScene } from '../../api/opsAgents'

const { Title, Text } = Typography
type KnowledgeOverview = { folders: { items: Array<{ id: string; name: string }> }; documents: { items: Array<{ id: string; filename: string; folder_id?: string }>; total: number } }
type AgentKnowledge = { agent: OpsAgent; overview?: KnowledgeOverview; error?: string }

export default function KnowledgeScenesPage() {
  const [rows, setRows] = useState<AgentKnowledge[]>([])
  const [scenes, setScenes] = useState<O5KnowledgeScene[]>([])
  const [sceneModal, setSceneModal] = useState(false)
  const [sceneName, setSceneName] = useState('')
  const [sceneDescription, setSceneDescription] = useState('')
  const [sceneSaving, setSceneSaving] = useState(false)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [sceneDetail, setSceneDetail] = useState<Awaited<ReturnType<typeof o5KnowledgeApi.scene>> | null>(null)
  const [allBases, setAllBases] = useState<O5KnowledgeBase[]>([])
  const [selectedKbIds, setSelectedKbIds] = useState<string[]>([])
  const [selectedAgentIds, setSelectedAgentIds] = useState<string[]>([])
  const [accessMode, setAccessMode] = useState<'legacy' | 'scene' | 'hybrid'>('scene')
  const [bindingSaving, setBindingSaving] = useState(false)
  const [baseModal, setBaseModal] = useState(false)
  const [baseName, setBaseName] = useState('')
  const [baseOwner, setBaseOwner] = useState('')
  const [baseSaving, setBaseSaving] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [keyword, setKeyword] = useState('')
  const loadScenes = useCallback(async () => {
    try { const result = await o5KnowledgeApi.scenes(); setScenes(result.items ?? []) }
    catch { setScenes([]) }
  }, [])
  const openScene = useCallback(async (sceneId: string) => {
    setDetailOpen(true); setDetailLoading(true)
    try {
      const [detail, bases] = await Promise.all([o5KnowledgeApi.scene(sceneId), o5KnowledgeApi.knowledgeBases()])
      setSceneDetail(detail); setAllBases(bases.items ?? [])
      setSelectedKbIds(detail.knowledge_bases.map(item => item.knowledge_base_id))
      setSelectedAgentIds(detail.agents.map(item => item.employee_id))
      setAccessMode(detail.agents[0]?.knowledge_access_mode ?? 'scene')
    } catch (err) { message.error(err instanceof Error ? err.message : '场景详情读取失败'); setDetailOpen(false) }
    finally { setDetailLoading(false) }
  }, [])
  const createBase = useCallback(async () => {
    if (!baseName.trim() || !baseOwner) { message.warning('请填写知识库名称并选择所属智能体'); return }
    setBaseSaving(true)
    try { const result = await o5KnowledgeApi.createKnowledgeBase({ name: baseName.trim(), storage_scope: 'employee_legacy', owner_employee_id: baseOwner }); const refreshedBases = await o5KnowledgeApi.knowledgeBases(); setAllBases(refreshedBases.items ?? []); setSelectedKbIds(items => [...items, result.knowledge_base_id]); setBaseModal(false); setBaseName(''); message.success('知识库已创建并加入当前场景') }
    catch (err) { message.error(err instanceof Error ? err.message : '知识库创建失败') }
    finally { setBaseSaving(false) }
  }, [baseName, baseOwner])
  const activateScene = useCallback(async () => {
    if (!sceneDetail) return
    try { await o5KnowledgeApi.setSceneStatus(sceneDetail.scene.scene_id, 'active'); message.success('知识场景已启用'); const detail = await o5KnowledgeApi.scene(sceneDetail.scene.scene_id); setSceneDetail(detail); await loadScenes() }
    catch (err) { message.error(err instanceof Error ? err.message : '启用失败，请检查知识库是否已完成索引') }
  }, [sceneDetail, loadScenes])
  const saveBindings = useCallback(async () => {
    if (!sceneDetail) return
    setBindingSaving(true)
    try {
      await o5KnowledgeApi.setSceneKnowledgeBases(sceneDetail.scene.scene_id, selectedKbIds)
      await o5KnowledgeApi.setSceneAgents(sceneDetail.scene.scene_id, selectedAgentIds.map(employee_id => ({ employee_id, knowledge_access_mode: accessMode })))
      message.success('场景知识库与智能体授权已保存')
      const detail = await o5KnowledgeApi.scene(sceneDetail.scene.scene_id); setSceneDetail(detail); await loadScenes()
    } catch (err) { message.error(err instanceof Error ? err.message : '保存授权失败') }
    finally { setBindingSaving(false) }
  }, [sceneDetail, selectedKbIds, selectedAgentIds, accessMode, loadScenes])
  const createScene = useCallback(async () => {
    if (!sceneName.trim()) { message.warning('请填写知识场景名称'); return }
    setSceneSaving(true)
    try { await o5KnowledgeApi.createScene({ name: sceneName.trim(), description: sceneDescription.trim() }); message.success('知识场景已创建'); setSceneModal(false); setSceneName(''); setSceneDescription(''); await loadScenes() }
    catch (err) { message.error(err instanceof Error ? err.message : '创建失败') }
    finally { setSceneSaving(false) }
  }, [sceneName, sceneDescription, loadScenes])
  const load = useCallback(async () => {
    setLoading(true); setError('')
    try {
      await loadScenes()
      const result = await opsAgentsApi.knowledgeAgents()
      const agents = result.items ?? []
      const data = await Promise.all(agents.map(async agent => {
        try {
          const overview = await opsAgentsApi.knowledgeOverview(agent.employee_id)
          return { agent, overview }
        } catch (err) {
          return { agent, error: err instanceof Error ? err.message : '知识来源读取失败' }
        }
      }))
      setRows(data)
    } catch (err) {
      setRows([])
      setError(err instanceof Error ? err.message : '智能体数据加载失败')
    } finally { setLoading(false) }
  }, [loadScenes])
  useEffect(() => { void load() }, [load])
  const filtered = useMemo(() => rows.filter(row => {
    const q = keyword.trim().toLowerCase()
    return !q || [row.agent.name, row.agent.display_name, row.agent.employee_id, row.agent.pack_id].some(v => String(v ?? '').toLowerCase().includes(q))
  }), [rows, keyword])
  const totalKnowledge = rows.reduce((sum, row) => sum + (row.overview?.documents.total ?? 0), 0)
  const ready = rows.filter(row => !row.error).length

  return <div className="cq-ops-page cq-knowledge-scenes">
    <div className="cq-ops-page-heading">
      <div><Text type="secondary">O5 · KNOWLEDGE OPERATIONS</Text><Title level={2}>知识场景</Title><Text type="secondary">统一查看教育知识资产，以及每个智能体知识库中的实际目录与文档。</Text></div>
      <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>刷新数据</Button>
    </div>
    <Alert type="info" showIcon message="知识资产统一归属知识场景" description="教材、课程标准、题库、图库素材及智能体标准知识均在知识场景体系内组织。智能体知识概览读取当前知识库目录与文档；尚未接入的管理能力不会以模拟数据呈现。" />
    <Card title="已配置知识场景" extra={<Button type="primary" onClick={() => setSceneModal(true)}>新建场景</Button>}>
      {loading ? <Spin /> : scenes.length ? <div className="cq-knowledge-asset-grid">{scenes.map(scene => <div key={scene.scene_id} role="button" tabIndex={0} onClick={() => void openScene(scene.scene_id)} onKeyDown={event => { if (event.key === 'Enter') void openScene(scene.scene_id) }} style={{cursor:'pointer'}}>
        <strong>{scene.name}</strong><Tag color={scene.status === 'active' ? 'success' : 'default'}>{scene.status === 'active' ? '已启用' : '草稿'}</Tag>
        <Text type="secondary">{scene.description || '暂无描述'}</Text>
        <Text type="secondary">知识库 {scene.knowledge_base_count} 个 · 授权智能体 {scene.agent_count} 个</Text>
        <Text type="secondary">点击配置知识库与智能体授权</Text>
      </div>)}</div> : <Empty description="尚未创建知识场景" />}
    </Card>
    <Modal title="新建知识场景" open={sceneModal} onCancel={() => setSceneModal(false)} onOk={() => void createScene()} confirmLoading={sceneSaving} okText="创建">
      <Space direction="vertical" style={{width:'100%'}}>
        <Input maxLength={80} placeholder="场景名称，例如：初中数学" value={sceneName} onChange={e => setSceneName(e.target.value)} />
        <Input.TextArea maxLength={500} rows={3} placeholder="场景说明（选填）" value={sceneDescription} onChange={e => setSceneDescription(e.target.value)} />
      </Space>
    </Modal>
    <Modal title={sceneDetail?.scene.name || '知识场景配置'} open={detailOpen} onCancel={() => setDetailOpen(false)} width={680} footer={<Button type="primary" loading={bindingSaving} onClick={() => void saveBindings()}>保存关联与授权</Button>}>
      {detailLoading ? <Spin /> : sceneDetail ? <Space direction="vertical" style={{width:'100%'}} size="large">
        <div><Space style={{width:"100%",justifyContent:"space-between"}}><Text strong>关联知识库</Text><Button size="small" onClick={() => setBaseModal(true)}>新建知识库</Button></Space><Select mode="multiple" style={{width:'100%',marginTop:8}} placeholder="选择场景可使用的知识库" value={selectedKbIds} onChange={setSelectedKbIds} options={allBases.map(item => ({label:`${item.name}（已索引 ${item.indexed_document_count ?? 0}/${item.document_count ?? 0}）`,value:item.knowledge_base_id}))} /></div>
        <div><Text strong>授权智能体</Text><Select mode="multiple" style={{width:'100%',marginTop:8}} placeholder="选择允许访问该场景的智能体" value={selectedAgentIds} onChange={setSelectedAgentIds} options={rows.map(item => ({label:item.agent.display_name || item.agent.name,value:item.agent.employee_id}))} /></div>
        <div><Text strong>知识访问模式</Text><Select style={{width:'100%',marginTop:8}} value={accessMode} onChange={setAccessMode} options={[{label:'仅使用场景知识库',value:'scene'},{label:'仅使用智能体原有知识',value:'legacy'},{label:'场景知识 + 智能体原有知识',value:'hybrid'}]} /></div>
        <Space><Button onClick={() => void activateScene()} disabled={sceneDetail.scene.status === "active"}>启用场景</Button><Tag>{sceneDetail.scene.status === "active" ? "已启用" : "草稿"}</Tag></Space><Text type="secondary">当前知识库沿用智能体现有隔离存储；新建知识库需指定所属智能体。独立共享存储尚未开放，避免出现配置成功但检索仍串用旧数据的情况。</Text>
      </Space> : null}
    </Modal>
    <Modal title="新建知识库" open={baseModal} onCancel={() => setBaseModal(false)} onOk={() => void createBase()} confirmLoading={baseSaving} okText="创建并关联">
      <Space direction="vertical" style={{width:'100%'}}>
        <Input maxLength={80} placeholder="知识库名称" value={baseName} onChange={e => setBaseName(e.target.value)} />
        <Select style={{width:'100%'}} placeholder="选择知识库所属智能体" value={baseOwner || undefined} onChange={setBaseOwner} options={rows.filter(item => !allBases.some(base => base.owner_employee_id === item.agent.employee_id)).map(item => ({label:item.agent.display_name || item.agent.name,value:item.agent.employee_id}))} />
        <Text type="secondary">此类型复用该智能体现有知识存储与权限边界。</Text>
      </Space>
    </Modal>
    <div className="cq-ops-stat-grid">
      <Card><Text type="secondary">智能体总数</Text><Title level={2}>{loading ? '—' : rows.length}</Title></Card>
      <Card><Text type="secondary">知识库数据读取成功</Text><Title level={2}>{loading ? '—' : ready}</Title></Card>
      <Card><Text type="secondary">知识文档总数</Text><Title level={2}>{loading ? '—' : totalKnowledge}</Title></Card>
    </div>
    <Card title={<Space><RobotOutlined />智能体知识使用概览</Space>} extra={<Input allowClear prefix={<SearchOutlined />} placeholder="搜索智能体" value={keyword} onChange={e => setKeyword(e.target.value)} style={{width:220}} />}>
      {loading ? <div style={{padding:40,textAlign:'center'}}><Spin tip="正在读取智能体及知识来源…" /></div> : error ? <Alert type="error" showIcon message="智能体数据加载失败" description={error} action={<Button onClick={() => void load()}>重试</Button>} /> : filtered.length === 0 ? <Empty description="暂无匹配的智能体" /> :
        <div className="cq-knowledge-agent-list">{filtered.map(({agent,overview,error:sourceError}) => {
          const folders = overview?.folders.items ?? []
          const documentCount = overview?.documents.total ?? 0
          return <div className="cq-knowledge-agent-row" key={agent.employee_id}>
            <div className="cq-knowledge-agent-avatar"><RobotOutlined /></div>
            <div className="cq-knowledge-agent-main">
              <div className="cq-knowledge-agent-title"><strong>{agent.display_name || agent.name}</strong><Text type="secondary">{agent.employee_id}</Text><Tag color={agent.status === 'active' ? 'success' : 'default'}>{agent.status}</Tag></div>
              <div className="cq-knowledge-agent-sources">
                <Text type="secondary">知识库文档：{sourceError ? '读取失败' : documentCount} 份</Text>
                {sourceError ? <Text type="danger">{sourceError}</Text> : folders.length ? folders.map(folder => <Tag key={folder.id} icon={<BookOutlined />}>{folder.name}</Tag>) : <Text type="secondary">暂无知识目录</Text>}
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
