import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Drawer,
  Empty,
  Form,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Tree,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined, SyncOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type ChapterTreeResponse,
  type DocumentChapter,
  type KnowledgeSceneDocumentSummary,
  type TextbookAsset,
  type TextbookNode,
  type TextbookTreeResponse,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import { formatDateTime } from '../../utils/format'

const NODE_TYPE_LABEL: Record<string, string> = {
  stage: '学段', grade: '年级', subject: '科目', textbook: '教材版本', chapter: '章节', custom: '自定义目录',
}

const DOC_STATUS_LABEL: Record<string, string> = {
  uploaded: '待处理', queued: '排队中', processing: '处理中', ready: '可检索',
  failed: '失败', paused: '已暂停', deleted: '已删除',
}

type TreeDataNode = { title: ReactNode; key: string; children?: TreeDataNode[] }

function findNode(nodes: TextbookNode[], id: string): TextbookNode | null {
  for (const node of nodes) {
    if (node.id === id) return node
    const hit = findNode(node.children || [], id)
    if (hit) return hit
  }
  return null
}

function flattenTextbooks(nodes: TextbookNode[], prefix = ''): TextbookNode[] {
  const out: TextbookNode[] = []
  for (const node of nodes) {
    const nextPrefix = prefix ? `${prefix} / ${node.name}` : node.name
    if (node.node_type === 'textbook') out.push({ ...node, path: nextPrefix })
    out.push(...flattenTextbooks(node.children || [], nextPrefix))
  }
  return out
}

function collectTextbookAssets(nodes: TextbookNode[]): Map<string, string> {
  const map = new Map<string, string>()
  const walk = (items: TextbookNode[]) => {
    for (const node of items) {
      if (node.node_type === 'textbook') {
        for (const asset of node.assets || []) {
          if (asset.document_id) map.set(asset.document_id, node.name)
        }
      }
      walk(node.children || [])
    }
  }
  walk(nodes)
  return map
}

function chapterPageLabel(chapter: DocumentChapter): string {
  if (!chapter.page_start && !chapter.page_end) return '页码未标注'
  if (chapter.page_start && chapter.page_end && chapter.page_start !== chapter.page_end) {
    return `p${chapter.page_start}-${chapter.page_end}`
  }
  return `p${chapter.page_start || chapter.page_end}`
}

function chaptersToTree(items: DocumentChapter[]): TreeDataNode[] {
  return items.map((item) => ({
    key: item.id,
    title: (
      <span>
        {item.title}
        <Tag style={{ marginLeft: 8 }}>{chapterPageLabel(item)}</Tag>
        <span className="cq-ops-muted" style={{ marginLeft: 6 }}>{item.block_count} 块</span>
      </span>
    ),
    children: item.children?.length ? chaptersToTree(item.children) : undefined,
  }))
}

function treeNodes(nodes: TextbookNode[]): TreeDataNode[] {
  return nodes.map((node) => ({
    key: node.id,
    title: (
      <span>
        {node.name}
        <Tag style={{ marginLeft: 6 }}>{NODE_TYPE_LABEL[node.node_type] ?? node.node_type}</Tag>
        {!node.parent_id && <Tag color="blue" style={{ marginLeft: 4 }}>{node.knowledge_base_name || '历史未归属'}</Tag>}
        {node.node_type === 'textbook' && (
          <span className="cq-ops-muted" style={{ marginLeft: 4 }}>({node.asset_count})</span>
        )}
      </span>
    ),
    children: node.children?.length ? treeNodes(node.children) : undefined,
  }))
}

export default function SceneTextbooks({ sceneId }: { sceneId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')

  const [tree, setTree] = useState<TextbookTreeResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [selectedId, setSelectedId] = useState('')
  const [docs, setDocs] = useState<KnowledgeSceneDocumentSummary[]>([])
  const [classifyingAll, setClassifyingAll] = useState(false)

  const [moveTarget, setMoveTarget] = useState<{ documentId: string; fileName: string; knowledgeBaseId: string } | null>(null)
  const [moveForm] = Form.useForm()
  const [moving, setMoving] = useState(false)

  const [chapterDoc, setChapterDoc] = useState<{ documentId: string; fileName: string } | null>(null)
  const [chapters, setChapters] = useState<ChapterTreeResponse | null>(null)
  const [chapterLoading, setChapterLoading] = useState(false)
  const [rebuilding, setRebuilding] = useState(false)

  const loadTree = useCallback(async () => {
    setLoading(true)
    try {
      const [treeData, docsData] = await Promise.all([
        knowledgeApi.getTextbookTree(sceneId),
        knowledgeApi.listSceneDocuments(sceneId, { limit: 200 }),
      ])
      setTree(treeData)
      setDocs(docsData.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载教材目录失败'))
    } finally {
      setLoading(false)
    }
  }, [sceneId, message])

  useEffect(() => { void loadTree() }, [loadTree])

  const selectedNode = useMemo(
    () => (tree && selectedId ? findNode(tree.items, selectedId) : null),
    [tree, selectedId],
  )
  const textbookOptions = useMemo(() => {
    if (!tree) return []
    return flattenTextbooks(tree.items)
      .filter((node) => !moveTarget || node.knowledge_base_id === moveTarget.knowledgeBaseId)
      .map((node) => ({
        value: node.id,
        label: `${node.path}（${node.asset_count} 篇文档）`,
      }))
  }, [tree, moveTarget])
  const classifiedMap = useMemo(
    () => (tree ? collectTextbookAssets(tree.items) : new Map<string, string>()),
    [tree],
  )
  const unclassifiedDocs = useMemo(
    () => docs.filter((doc) => !classifiedMap.has(doc.id)),
    [docs, classifiedMap],
  )

  async function runClassifyAll() {
    setClassifyingAll(true)
    try {
      const result = await knowledgeApi.classifySceneDocuments(sceneId, { force: false })
      message.success(`自动归类完成：已归类 ${String(result.classified ?? 0)} 篇，跳过 ${String(result.skipped ?? 0)} 篇`)
      await loadTree()
    } catch (err) {
      message.error(errorMessage(err, '批量自动归类失败'))
    } finally {
      setClassifyingAll(false)
    }
  }

  async function classifyOne(docId: string, force: boolean) {
    const sourceDoc = docs.find((doc) => doc.id === docId)
    if (!sourceDoc?.knowledge_base_id) {
      message.info('历史未归属知识库的文档为只读，不能自动归类')
      return
    }
    try {
      const result = await knowledgeApi.classifyDocument(sceneId, docId, { mode: 'auto', force })
      if (result.classified) {
        message.success(`已归类到：${String(result.directory_path || '')}`)
      } else if (result.reason === 'manual_override') {
        message.warning('该文档已人工归类，自动归类未覆盖；如需按 metadata 重新归类请使用「调整归类」或强制归类')
      } else if (result.reason === 'missing_metadata') {
        message.warning(`缺少教材 metadata 字段：${(result.missing as string[] | undefined)?.join('、') || '未知'}`)
      } else {
        message.info('未归类：请检查文档 metadata 是否包含 grade/subject/textbook_version')
      }
      await loadTree()
    } catch (err) {
      message.error(errorMessage(err, '自动归类失败'))
    }
  }

  function openMove(documentId: string, fileName: string, knowledgeBaseId: string) {
    if (!knowledgeBaseId) {
      message.info('历史未归属知识库的文档为只读，不能调整归类')
      return
    }
    moveForm.resetFields()
    moveForm.setFieldsValue({ directory_id: undefined })
    setMoveTarget({ documentId, fileName, knowledgeBaseId })
  }

  async function submitMove() {
    if (!moveTarget) return
    let values
    try { values = await moveForm.validateFields() } catch { return }
    setMoving(true)
    try {
      const result = await knowledgeApi.classifyDocument(sceneId, moveTarget.documentId, {
        mode: 'manual',
        directory_id: values.directory_id,
      })
      message.success(`已调整归类到：${String(result.directory_path || '')}`)
      setMoveTarget(null)
      await loadTree()
    } catch (err) {
      message.error(errorMessage(err, '调整归类失败'))
    } finally {
      setMoving(false)
    }
  }

  async function openChapters(documentId: string, fileName: string) {
    setChapterDoc({ documentId, fileName })
    setChapterLoading(true)
    setChapters(null)
    try {
      const data = await knowledgeApi.listDocumentChapters(sceneId, documentId)
      setChapters(data)
    } catch (err) {
      message.error(errorMessage(err, '加载章节失败'))
    } finally {
      setChapterLoading(false)
    }
  }

  async function rebuildChapters() {
    if (!chapterDoc) return
    setRebuilding(true)
    try {
      const result = await knowledgeApi.rebuildChapters(sceneId, chapterDoc.documentId)
      message.success(`章节已重建：${String(result.chapter_count ?? 0)} 个章节`)
      const data = await knowledgeApi.listDocumentChapters(sceneId, chapterDoc.documentId)
      setChapters(data)
      await loadTree()
    } catch (err) {
      message.error(errorMessage(err, '重建章节失败'))
    } finally {
      setRebuilding(false)
    }
  }

  const assetColumns: ColumnsType<TextbookAsset> = [
    {
      title: '文档',
      key: 'doc',
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <span>{r.document?.file_name || r.title}</span>
          <span className="cq-ops-muted cq-ops-code">{r.document_id || '—'}</span>
        </div>
      ),
    },
    {
      title: '加工状态',
      key: 'status',
      width: 110,
      render: (_v, r) => {
        const status = r.document?.status || r.status
        return <Tag color={status === 'ready' ? 'green' : status === 'failed' ? 'red' : 'default'}>{DOC_STATUS_LABEL[status] ?? status}</Tag>
      },
    },
    { title: '章节数', dataIndex: 'chapter_count', width: 90 },
    {
      title: '更新时间',
      key: 'updated',
      width: 165,
      render: (_v, r) => formatDateTime(r.document?.updated_at || r.updated_at),
    },
    {
      title: '操作',
      key: 'actions',
      width: 300,
      render: (_v, r) => (
        <Space wrap size={6}>
          <Button
            size="small"
            onClick={() => void openChapters(r.document_id, r.document?.file_name || r.title)}
          >
            查看章节
          </Button>
          {canManage && Boolean(r.document?.knowledge_base_id) && (
            <>
              <Button size="small" onClick={() => openMove(r.document_id, r.document?.file_name || r.title, r.document?.knowledge_base_id || '')}>调整归类</Button>
              <Button size="small" onClick={() => void classifyOne(r.document_id, true)}>按元数据重新归类</Button>
            </>
          )}
        </Space>
      ),
    },
  ]

  const unclassifiedColumns: ColumnsType<KnowledgeSceneDocumentSummary> = [
    {
      title: '文档',
      key: 'doc',
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <span>{r.file_name}</span>
          <span className="cq-ops-muted">{r.knowledge_base_name || r.knowledge_base_id}</span>
        </div>
      ),
    },
    {
      title: '加工状态',
      dataIndex: 'status',
      width: 110,
      render: (v: string) => <Tag color={v === 'ready' ? 'green' : v === 'failed' ? 'red' : 'default'}>{DOC_STATUS_LABEL[v] ?? v}</Tag>,
    },
    {
      title: 'metadata',
      key: 'meta',
      render: (_v, r) => {
        const meta = r.metadata || {}
        const parts = ['stage', 'grade', 'subject', 'textbook_version']
          .filter((key) => meta[key])
          .map((key) => `${key}=${String(meta[key])}`)
        return parts.length ? <span className="cq-ops-code">{parts.join(' / ')}</span> : <span className="cq-ops-muted">未填写教材 metadata</span>
      },
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 165,
      render: (v: string) => formatDateTime(v),
    },
    {
      title: '操作',
      key: 'actions',
      width: 260,
      render: (_v, r) => (
        <Space wrap size={6}>
          {canManage && Boolean(r.knowledge_base_id) && (
            <>
              <Button size="small" onClick={() => void classifyOne(r.id, false)}>自动归类</Button>
              <Button size="small" onClick={() => openMove(r.id, r.file_name, r.knowledge_base_id)}>调整归类</Button>
            </>
          )}
          <Button size="small" onClick={() => void openChapters(r.id, r.file_name)}>查看章节</Button>
        </Space>
      ),
    },
  ]

  const totals = tree?.totals
  const selectedTextbook = selectedNode?.node_type === 'textbook' ? selectedNode : null

  return (
    <div className="cq-ops-stack">
      <div className="cq-ops-stat-grid">
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">教材版本节点</span><strong>{totals?.textbooks ?? 0}</strong></div></Card>
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">场景文档</span><strong>{totals?.documents_total ?? 0}</strong></div></Card>
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">已归类文档</span><strong>{totals?.documents_classified ?? 0}</strong></div></Card>
        <Card size="small"><div className="cq-ops-stack-tight"><span className="cq-ops-muted">未归类文档</span><strong>{totals?.documents_unclassified ?? 0}</strong></div></Card>
      </div>
      <Alert
        type="info"
        showIcon
        title="文档 metadata 约定字段：stage / grade / subject / textbook_version"
        description="文档上传或入库时若 metadata 含上述字段，将自动匹配/创建「学段→年级→科目→教材版本」目录并归类文档资产；人工调整后自动归类默认不覆盖，可在此页强制按元数据重新归类。"
      />
      <div className="cq-ops-asset-layout">
        <Card
          title="教材目录树"
          loading={loading && !tree}
          extra={<Button icon={<ReloadOutlined />} size="small" onClick={() => void loadTree()}>刷新</Button>}
        >
          {tree && tree.items.length > 0 ? (
            <Tree
              treeData={treeNodes(tree.items)}
              defaultExpandAll
              selectedKeys={selectedId ? [selectedId] : []}
              onSelect={(keys) => setSelectedId(String(keys[0] || ''))}
            />
          ) : (
            <Empty description="暂无教材目录；请先配置场景 metadata schema 并上传带教材元数据的文档" />
          )}
          <div className="cq-ops-stack" style={{ marginTop: 14 }}>
            <Button
              icon={<SyncOutlined />}
              loading={classifyingAll}
              disabled={!canManage}
              onClick={() => void runClassifyAll()}
            >
              按元数据自动归类全部文档
            </Button>
            {!canManage && <span className="cq-ops-muted">需要 ops.knowledge.manage 权限才能调整归类</span>}
          </div>
        </Card>
        <div className="cq-ops-stack">
          <Card
            title={selectedTextbook ? `教材：${selectedTextbook.path} · ${selectedTextbook.knowledge_base_name || '历史未归属'}` : '教材文档与章节'}
            extra={selectedTextbook && (
              <Space>
                <Tag>{selectedTextbook.asset_count} 篇文档</Tag>
                <Button size="small" onClick={() => setSelectedId('')}>查看未归类文档</Button>
              </Space>
            )}
          >
            {selectedTextbook ? (
              selectedTextbook.assets && selectedTextbook.assets.length > 0 ? (
                <Table<TextbookAsset>
                  rowKey={(r) => r.asset_id}
                  size="small"
                  pagination={false}
                  dataSource={selectedTextbook.assets}
                  columns={assetColumns}
                />
              ) : (
                <EmptyState title="该教材版本暂无归类文档" description="可在左侧选择其他节点，或查看未归类文档并调整归类。" />
              )
            ) : (
              <div className="cq-ops-stack">
                <div className="cq-ops-muted">
                  {selectedNode ? `当前选中「${selectedNode.path}」（${NODE_TYPE_LABEL[selectedNode.node_type] ?? selectedNode.node_type}），请选择教材版本节点查看文档与章节。` : '请在左侧选择教材版本节点；下方列出尚未归类的场景文档。'}
                </div>
                <Table<KnowledgeSceneDocumentSummary>
                  rowKey="id"
                  size="small"
                  loading={loading}
                  pagination={{ pageSize: 10, showSizeChanger: false }}
                  dataSource={unclassifiedDocs}
                  columns={unclassifiedColumns}
                  locale={{ emptyText: '暂无未归类文档' }}
                />
              </div>
            )}
          </Card>
          {selectedTextbook && unclassifiedDocs.length > 0 && (
            <Card size="small" title={`未归类文档（${unclassifiedDocs.length}）`}>
              <Table<KnowledgeSceneDocumentSummary>
                rowKey="id"
                size="small"
                pagination={{ pageSize: 5, showSizeChanger: false }}
                dataSource={unclassifiedDocs}
                columns={unclassifiedColumns}
              />
            </Card>
          )}
        </div>
      </div>

      <Modal
        open={Boolean(moveTarget)}
        title={`调整归类${moveTarget ? `：${moveTarget.fileName}` : ''}`}
        onCancel={() => setMoveTarget(null)}
        onOk={() => void submitMove()}
        confirmLoading={moving}
        okText="确认调整"
      >
        <Form form={moveForm} layout="vertical">
          <Form.Item
            name="directory_id"
            label="目标目录（建议选择教材版本节点）"
            rules={[{ required: true, message: '请选择目标目录' }]}
            extra="人工调整后会替换该文档在教材/章节节点上的归类关联，后续自动归类默认不会覆盖。"
          >
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="选择目标教材版本目录"
              options={textbookOptions}
            />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        open={Boolean(chapterDoc)}
        title={chapterDoc ? `章节结构：${chapterDoc.fileName}` : '章节结构'}
        width={640}
        onClose={() => { setChapterDoc(null); setChapters(null) }}
        loading={chapterLoading}
        extra={canManage && (
          <Button size="small" loading={rebuilding} onClick={() => void rebuildChapters()}>重建章节</Button>
        )}
      >
        {chapters ? (
          <div className="cq-ops-stack">
            <Space wrap>
              <Tag>{chapters.total} 个章节</Tag>
              <Tag>最大层级 {chapters.max_level}</Tag>
              <span className="cq-ops-muted cq-ops-code">版本 {chapters.document_version_id || '—'}</span>
            </Space>
            {chapters.items.length > 0 ? (
              <Tree treeData={chaptersToTree(chapters.items)} defaultExpandAll showLine />
            ) : (
              <EmptyState
                title="暂无章节结构"
                description="章节由解析结构化产物物化生成；请确认文档已加工完成，或点击右上角「重建章节」。"
              />
            )}
          </div>
        ) : (
          <Empty description="暂无章节数据" />
        )}
      </Drawer>
    </div>
  )
}
