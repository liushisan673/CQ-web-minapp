import '../../styles/knowledge-scenes.css'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useAuth } from '../../auth/AuthContext'
import {
  Alert, Button, Card, Descriptions, Empty, Input, message, Modal, Select, Table,
  Spin, Tag, Typography, Drawer, Space, Tooltip,
} from 'antd'
import {
  ReloadOutlined, SearchOutlined, RobotOutlined, FolderOpenOutlined,
  FileTextOutlined, PlusOutlined, UploadOutlined, DeleteOutlined,
  EyeOutlined, SyncOutlined, SettingOutlined, DownloadOutlined,
} from '@ant-design/icons'
import {
  agentKnowledgeApi, o5KnowledgeApi, opsAgentsApi, type AgentKnowledgeDocument,
  type AgentKnowledgeFolder, type OpsAgent,
} from '../../api/opsAgents'

const { Title, Text, Paragraph } = Typography

type KnowledgeOverview = {
  folders: { items: AgentKnowledgeFolder[] }
  documents: { items: AgentKnowledgeDocument[]; total: number }
}
type AgentKnowledge = { agent: OpsAgent; overview?: KnowledgeOverview; error?: string }

function statusLabel(status?: string) {
  const value = String(status || '').toLowerCase()
  if (['ready', 'completed', 'success'].includes(value)) return <Tag color="success">加工完成</Tag>
  if (['failed', 'error'].includes(value)) return <Tag color="error">加工失败</Tag>
  if (['indexing', 'processing', 'pending'].includes(value)) return <Tag color="processing">处理中</Tag>
  return <Tag>{status || '待处理'}</Tag>
}

export default function KnowledgeScenesPage() {
  const { hasAnyPerm } = useAuth()
  const [rows, setRows] = useState<AgentKnowledge[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [keyword, setKeyword] = useState('')
  const [expanded, setExpanded] = useState<string>('')
  const [busyAgent, setBusyAgent] = useState('')
  const [folderModal, setFolderModal] = useState<{ employeeId: string; name: string } | null>(null)
  const [detail, setDetail] = useState<{ employeeId: string; documentId: string; data?: Record<string, unknown> } | null>(null)
  const [retrieval, setRetrieval] = useState<{ employeeId: string; data?: Record<string, unknown> } | null>(null)
  const [folderName, setFolderName] = useState('')
  const [query, setQuery] = useState('')
  const [testResult, setTestResult] = useState<Record<string, unknown> | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const [uploadTarget, setUploadTarget] = useState<{ employeeId: string; folderId?: string } | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      if (hasAnyPerm(['ops.knowledge.manage'])) {
        try { await o5KnowledgeApi.syncAgents() }
        catch { message.warning('智能体场景自动同步暂不可用，当前仍展示已读取的知识文件') }
      }
      const result = await opsAgentsApi.knowledgeAgents()
      const agents = result.items ?? []
      const data = await Promise.all(agents.map(async agent => {
        try {
          const overview = await opsAgentsApi.knowledgeOverview(agent.employee_id)
          const documents = await agentKnowledgeApi.documents(agent.employee_id)
          return { agent, overview: { ...overview, documents } }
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
  }, [hasAnyPerm])

  useEffect(() => { void load() }, [load])

  const filtered = useMemo(() => rows.filter(row => {
    const q = keyword.trim().toLowerCase()
    return !q || [row.agent.name, row.agent.display_name, row.agent.employee_id, row.agent.pack_id]
      .some(value => String(value ?? '').toLowerCase().includes(q))
  }), [rows, keyword])

  const documentTotal = rows.reduce((sum, row) => sum + (row.overview?.documents.total ?? 0), 0)
  const folderTotal = rows.reduce((sum, row) => sum + (row.overview?.folders.items.length ?? 0), 0)

  const refreshAgent = async (employeeId: string) => {
    setBusyAgent(employeeId)
    try {
      const [overview, documents] = await Promise.all([
        opsAgentsApi.knowledgeOverview(employeeId),
        agentKnowledgeApi.documents(employeeId),
      ])
      setRows(current => current.map(row => row.agent.employee_id === employeeId
        ? { agent: row.agent, overview: { ...overview, documents } } : row))
    } catch (err) {
      message.error(err instanceof Error ? err.message : '刷新知识文件失败')
    } finally {
      setBusyAgent('')
    }
  }

  const createFolder = async () => {
    if (!folderModal || !folderName.trim()) return
    try {
      await agentKnowledgeApi.createFolder(folderModal.employeeId, folderName.trim())
      message.success('目录已创建')
      setFolderModal(null)
      setFolderName('')
      await refreshAgent(folderModal.employeeId)
    } catch (err) { message.error(err instanceof Error ? err.message : '创建目录失败') }
  }

  const uploadFile = async (file: File) => {
    if (!uploadTarget) return
    const employeeId = uploadTarget.employeeId
    setBusyAgent(employeeId)
    try {
      await agentKnowledgeApi.upload(employeeId, file, uploadTarget.folderId)
      message.success('文件已提交，后台将继续解析和建立索引')
      await refreshAgent(employeeId)
    } catch (err) { message.error(err instanceof Error ? err.message : '上传失败') }
    finally { setBusyAgent(''); setUploadTarget(null) }
  }

  const openDetail = async (employeeId: string, doc: AgentKnowledgeDocument) => {
    setDetail({ employeeId, documentId: doc.id })
    try {
      const data = await agentKnowledgeApi.detail(employeeId, doc.id)
      setDetail({ employeeId, documentId: doc.id, data })
    } catch (err) { message.error(err instanceof Error ? err.message : '读取文档详情失败') }
  }

  const removeDocument = (employeeId: string, doc: AgentKnowledgeDocument) => {
    Modal.confirm({
      title: '删除知识文件',
      content: `确定删除“${doc.filename}”吗？删除后该文件将不再参与智能体知识检索。`,
      okButtonProps: { danger: true },
      onOk: async () => {
        await agentKnowledgeApi.removeDocument(employeeId, doc.id)
        message.success('文件已删除')
        await refreshAgent(employeeId)
      },
    })
  }

  const moveDocument = async (employeeId: string, documentId: string, folderId?: string) => {
    try {
      await agentKnowledgeApi.move(employeeId, documentId, folderId)
      message.success('文件目录已更新')
      await refreshAgent(employeeId)
    } catch (err) { message.error(err instanceof Error ? err.message : '移动文件失败') }
  }

  const removeFolder = (employeeId: string, folder: AgentKnowledgeFolder) => {
    Modal.confirm({
      title: '删除知识目录',
      content: '确定删除目录“' + folder.name + '”吗？',
      okButtonProps: { danger: true },
      onOk: async () => {
        await agentKnowledgeApi.removeFolder(employeeId, folder.id)
        message.success('目录已删除')
        await refreshAgent(employeeId)
      },
    })
  }
  const rebuild = async (employeeId: string) => {
    setBusyAgent(employeeId)
    try {
      await agentKnowledgeApi.rebuild(employeeId)
      message.success('索引重建任务已提交')
      await refreshAgent(employeeId)
    } catch (err) { message.error(err instanceof Error ? err.message : '提交重建失败') }
    finally { setBusyAgent('') }
  }

  const openRetrieval = async (employeeId: string) => {
    setRetrieval({ employeeId })
    try {
      const data = await agentKnowledgeApi.retrieval(employeeId)
      setRetrieval({ employeeId, data })
    } catch (err) { message.error(err instanceof Error ? err.message : '读取检索配置失败') }
  }

  const testRetrieval = async () => {
    if (!retrieval || !query.trim()) return
    try {
      setTestResult(await agentKnowledgeApi.testRetrieval(retrieval.employeeId, query.trim()))
    } catch (err) { message.error(err instanceof Error ? err.message : '检索测试失败') }
  }

  return <div className="cq-ops-page cq-knowledge-scenes">
    <div className="cq-ops-page-heading">
      <div>
        <Text type="secondary">O5 · KNOWLEDGE OPERATIONS</Text>
        <Title level={2}>知识场景</Title>
        <Text type="secondary">统一管理智能体场景包导入的知识文件、目录和检索状态（当前既有上传接口支持 UTF-8 Markdown / TXT）。</Text>
      </div>
      <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>刷新数据</Button>
    </div>

    <Card className="cq-knowledge-scene-summary">
      <div className="cq-knowledge-scene-summary-title">
        <div><RobotOutlined /><Title level={4}>智能体场景</Title><Tag color="blue">全平台统一</Tag></div>
        <Text type="secondary">所有智能体共用固定场景；每个智能体的附带知识文件按智能体名称归组。</Text>
      </div>
      <div className="cq-ops-stat-grid">
        <div><Text type="secondary">智能体</Text><Title level={3}>{loading ? '—' : rows.length}</Title></div>
        <div><Text type="secondary">知识目录</Text><Title level={3}>{loading ? '—' : folderTotal}</Title></div>
        <div><Text type="secondary">附带文件</Text><Title level={3}>{loading ? '—' : documentTotal}</Title></div>
      </div>
    </Card>

    <Card title="智能体知识库" extra={<Input allowClear prefix={<SearchOutlined />} placeholder="搜索智能体名称 / ID" value={keyword} onChange={event => setKeyword(event.target.value)} style={{ width: 250 }} />}>
      {loading ? <div style={{ padding: 40, textAlign: 'center' }}><Spin tip="正在读取智能体附带文件…" /></div>
        : error ? <Alert type="error" showIcon message="知识文件读取失败" description={error} action={<Button onClick={() => void load()}>重试</Button>} />
        : filtered.length === 0 ? <Empty description="暂无智能体或匹配结果" />
        : <div className="cq-knowledge-agent-list">
          {filtered.map(({ agent, overview, error: sourceError }) => {
            const documents = overview?.documents.items ?? []
            const folders = overview?.folders.items ?? []
            const isExpanded = expanded === agent.employee_id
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
                    <Text type="secondary">{folders.length} 个目录</Text>
                    <Text type="secondary">{overview?.documents.total ?? 0} 份文件</Text>
                    <Text type="secondary">场景包：{agent.pack_id || '未记录'}</Text>
                  </>}
                </div>
                {!sourceError && <Space wrap size={[8, 8]} className="cq-knowledge-actions">
                  <Button size="small" type="link" onClick={() => setExpanded(isExpanded ? '' : agent.employee_id)}>{isExpanded ? '收起管理' : '管理知识文件'}</Button>
                  <Button size="small" icon={<PlusOutlined />} onClick={() => setFolderModal({ employeeId: agent.employee_id, name: agent.display_name || agent.name })}>新建目录</Button>
                  <Button size="small" icon={<UploadOutlined />} onClick={() => { setUploadTarget({ employeeId: agent.employee_id }); fileInput.current?.click() }}>上传文件</Button>
                  <Button size="small" icon={<SyncOutlined />} loading={busyAgent === agent.employee_id} onClick={() => void rebuild(agent.employee_id)}>重建索引</Button>
                  <Button size="small" icon={<SettingOutlined />} onClick={() => void openRetrieval(agent.employee_id)}>检索配置</Button>
                  <Button size="small" icon={<ReloadOutlined />} loading={busyAgent === agent.employee_id} onClick={() => void refreshAgent(agent.employee_id)}>刷新</Button>
                </Space>}
                {!sourceError && isExpanded && <div className="cq-knowledge-agent-detail">
                  <div className="cq-knowledge-folder-strip">
                    <Text strong><FolderOpenOutlined /> 知识目录</Text>
                    {folders.length ? folders.map(folder => <Space key={folder.id} size={4}><Tag>{folder.name}</Tag><Button size="small" type="link" onClick={() => { setUploadTarget({ employeeId: agent.employee_id, folderId: folder.id }); fileInput.current?.click() }}>上传到此目录</Button><Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={() => removeFolder(agent.employee_id, folder)} /></Space>) : <Text type="secondary">暂无目录</Text>}
                  </div>
                  <div className="cq-knowledge-doc-head"><Text strong>文件列表</Text><Text type="secondary">显示该智能体知识空间内的文件和加工状态</Text></div>
                  {documents.length ? <div className="cq-knowledge-document-list">
                    {documents.map(doc => <div className="cq-knowledge-document-row" key={doc.id}>
                      <FileTextOutlined />
                      <div className="cq-knowledge-document-meta">
                        <strong>{doc.filename}</strong>
                        <Text type="secondary">{doc.content_type || '知识文件'}{doc.size_bytes ? ` · ${(doc.size_bytes / 1024 / 1024).toFixed(2)} MB` : ''}</Text>
                      </div>
                      {statusLabel(doc.ingest_status)}
                      <Space size={4}>
                        <Select size="small" allowClear value={doc.folder_id || undefined} placeholder="移动到目录" style={{ width: 132 }} options={folders.map(folder => ({ value: folder.id, label: folder.name }))} onChange={value => void moveDocument(agent.employee_id, doc.id, value || undefined)} />
                        <Tooltip title="查看详情"><Button type="text" size="small" icon={<EyeOutlined />} onClick={() => void openDetail(agent.employee_id, doc)} /></Tooltip>
                        <Tooltip title="下载原文件"><Button type="text" size="small" icon={<DownloadOutlined />} onClick={() => window.open(agentKnowledgeApi.downloadUrl(agent.employee_id, doc.id), '_blank', 'noopener,noreferrer')} /></Tooltip>
                        <Tooltip title="删除"><Button danger type="text" size="small" icon={<DeleteOutlined />} onClick={() => removeDocument(agent.employee_id, doc)} /></Tooltip>
                      </Space>
                    </div>)}
                  </div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该智能体暂无已导入文件" />}
                </div>}
              </div>
            </section>
          })}
        </div>}
    </Card>

    <Card title="智能体知识使用概览">
      <Paragraph type="secondary">只读汇总当前各智能体的知识空间、标准知识目录与文件加工状态；不在此处重复配置授权。</Paragraph>
      <Table
        size="small"
        rowKey="employeeId"
        pagination={false}
        scroll={{ x: 680 }}
        dataSource={rows.map(({ agent, overview, error: rowError }) => {
          const folders = overview?.folders.items ?? []
          const docs = overview?.documents.items ?? []
          return {
            employeeId: agent.employee_id,
            agentName: agent.display_name || agent.name,
            baseName: agent.display_name || agent.name,
            standardKnowledge: folders.some(folder => folder.name === '智能体标准知识'),
            documentCount: overview?.documents.total ?? 0,
            readyCount: docs.filter(doc => ['ready', 'completed', 'success'].includes(String(doc.ingest_status || '').toLowerCase())).length,
            status: rowError ? '读取异常' : '正常',
          }
        })}
        columns={[
          { title: '智能体', dataIndex: 'agentName', width: 180 },
          { title: '知识库', dataIndex: 'baseName', width: 180 },
          { title: '标准知识', dataIndex: 'standardKnowledge', width: 110, render: (value: boolean) => value ? <Tag color="success">已归档</Tag> : <Tag>暂无</Tag> },
          { title: '文件数', dataIndex: 'documentCount', width: 90 },
          { title: '已就绪', dataIndex: 'readyCount', width: 90 },
          { title: '状态', dataIndex: 'status', width: 100, render: (value: string) => value === '正常' ? <Tag color="success">{value}</Tag> : <Tag color="error">{value}</Tag> },
        ]}
      />
    </Card>

    <input ref={fileInput} type="file" accept=".md,.txt,text/markdown,text/plain" hidden onChange={event => {
      const file = event.target.files?.[0]
      if (file) void uploadFile(file)
      event.target.value = ''
    }} />
    <Alert type="info" showIcon message="知识文件与智能体执行" description="场景包附带文件导入后进入对应智能体现有知识空间，智能体通过既有知识检索能力使用已入库内容；本页面不创建重复场景，也不修改 Core 共享层。" />

    <Modal title={`为「${folderModal?.name || ''}」新建知识目录`} open={!!folderModal} onCancel={() => setFolderModal(null)} onOk={() => void createFolder()} okText="创建">
      <Input autoFocus value={folderName} onChange={event => setFolderName(event.target.value)} placeholder="请输入目录名称" onPressEnter={() => void createFolder()} />
    </Modal>

    <Drawer title="知识文件详情" width={560} open={!!detail} onClose={() => setDetail(null)}>
      {detail?.data ? <Descriptions bordered column={1} size="small">
        {Object.entries(detail.data).map(([key, value]) => <Descriptions.Item key={key} label={key}>{typeof value === 'object' ? JSON.stringify(value) : String(value ?? '—')}</Descriptions.Item>)}
      </Descriptions> : <Spin />}
    </Drawer>

    <Drawer title="检索配置与测试" width={560} open={!!retrieval} onClose={() => { setRetrieval(null); setTestResult(null) }}>
      {retrieval?.data ? <><Paragraph type="secondary">当前底层检索配置由既有服务全局共享，并非独立知识库级配置；此处仅展示实际配置并提供连通性测试。</Paragraph>
        <Descriptions bordered column={1} size="small">
          {Object.entries(retrieval.data).map(([key, value]) => <Descriptions.Item key={key} label={key}>{typeof value === 'object' ? JSON.stringify(value) : String(value ?? '—')}</Descriptions.Item>)}
        </Descriptions>
        <Title level={5} style={{ marginTop: 24 }}>检索测试</Title>
        <Input.Search value={query} onChange={event => setQuery(event.target.value)} onSearch={() => void testRetrieval()} enterButton="测试检索" placeholder="输入一个知识问题" />
        {testResult && <pre className="cq-knowledge-test-result">{JSON.stringify(testResult, null, 2)}</pre>}
      </> : <Spin />}
    </Drawer>
  </div>
}
