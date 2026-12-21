import { useEffect, useRef, useState } from 'react'
import type { DragEvent, ReactNode } from 'react'
import {
  BookOutlined,
  CloudUploadOutlined,
  DeleteOutlined,
  DownloadOutlined,
  FolderAddOutlined,
  FolderOutlined,
  MoreOutlined,
  SearchOutlined,
  SettingOutlined,
  SyncOutlined,
} from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Card,
  Divider,
  Empty,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Pagination,
  Popconfirm,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Tree,
  Typography,
  Upload,
} from 'antd'
import { api } from '../api'
import type {
  Employee,
  KnowledgeDocument,
  KnowledgeDocumentDetail,
  KnowledgeFolder,
  KnowledgeSearchResult,
  KnowledgeSources,
  RetrievalSettings,
} from '../types'

const ROOT_FOLDER_KEY = '__root__'

const FOLDER_LEVEL_LABELS: Record<number, string> = {
  1: '一级分类',
  2: '二级文件夹',
  3: '三级子文件夹',
}

interface FolderTreeNode {
  key: string
  title: ReactNode
  children?: FolderTreeNode[]
}

interface RetrievalForm {
  embedding_provider: string
  embedding_model?: string
  embedding_model_dir?: string
  embedding_max_tokens?: number
  embedding_base_url?: string
  embedding_timeout?: number
  vector_backend: string
  vector_url?: string
  vector_timeout?: number
  hybrid_enabled: boolean
  rerank_enabled: boolean
  rerank_api_url?: string
  rerank_api_key?: string
  rerank_model?: string
  rerank_timeout?: number
}

export default function KnowledgePage({ canManage = true }: { canManage?: boolean }) {
  const { message } = App.useApp()
  const [employees, setEmployees] = useState<Employee[]>([])
  const [employeeId, setEmployeeId] = useState<string | undefined>(undefined)
  const [sources, setSources] = useState<KnowledgeSources | null>(null)
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([])
  const [docTotal, setDocTotal] = useState(0)
  const [allDocTotal, setAllDocTotal] = useState(0)
  const [docPage, setDocPage] = useState(1)
  const [docPageSize, setDocPageSize] = useState(10)
  const [fileKeyword, setFileKeyword] = useState('')
  const [docKeyword, setDocKeyword] = useState('')
  const [folders, setFolders] = useState<KnowledgeFolder[]>([])
  const [folderId, setFolderId] = useState('')
  const [folderModalOpen, setFolderModalOpen] = useState(false)
  const [folderCreating, setFolderCreating] = useState(false)
  const [folderForm] = Form.useForm<{ name: string; parent_id?: string }>()
  const [moveTarget, setMoveTarget] = useState<KnowledgeDocument | null>(null)
  const [moveFolderId, setMoveFolderId] = useState('')
  const [moving, setMoving] = useState(false)
  const [draggingDocId, setDraggingDocId] = useState<string | null>(null)
  const [dragOverFolderId, setDragOverFolderId] = useState<string | null>(null)
  const draggingDocRef = useRef<string | null>(null)
  const [query, setQuery] = useState('')
  const [result, setResult] = useState<KnowledgeSearchResult | null>(null)
  const [searching, setSearching] = useState(false)
  const [searchModalOpen, setSearchModalOpen] = useState(false)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewDoc, setPreviewDoc] = useState<KnowledgeDocumentDetail | null>(null)
  const [rebuilding, setRebuilding] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [retrievalForm] = Form.useForm<RetrievalForm>()
  const [retrieval, setRetrieval] = useState<RetrievalSettings | null>(null)
  const [retrievalOpen, setRetrievalOpen] = useState(false)
  const [retrievalSaving, setRetrievalSaving] = useState(false)
  const [retrievalTesting, setRetrievalTesting] = useState(false)
  const [rebuildAllLoading, setRebuildAllLoading] = useState(false)
  const [needsRebuild, setNeedsRebuild] = useState(false)

  useEffect(() => {
    void (async () => {
      try {
        const list = await api.employees()
        setEmployees(list.items)
        const first = list.items[0]
        if (first) setEmployeeId(first.employee_id)
      } catch (error) {
        message.error(`加载员工失败：${(error as Error).message}`)
      }
    })()
  }, [])

  useEffect(() => {
    if (!employeeId) return
    setFolderId('')
    setDocPage(1)
    setFileKeyword('')
    setDocKeyword('')
    void (async () => {
      try {
        const [sourceResult, docsResult, folderResult] = await Promise.all([
          api.knowledgeSources(employeeId),
          api.knowledgeDocuments(employeeId, '', 1, docPageSize),
          api.knowledgeFolders(employeeId),
        ])
        setSources(sourceResult)
        setDocuments(docsResult.items)
        setDocTotal(docsResult.total)
        setAllDocTotal(docsResult.all_total ?? docsResult.total)
        setFolders(folderResult.items)
      } catch (error) {
        message.error((error as Error).message)
      }
    })()
    setResult(null)
  }, [employeeId])

  async function loadRetrieval() {
    try {
      const data = await api.retrievalSettings()
      setRetrieval(data)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  useEffect(() => {
    if (!canManage) return
    void loadRetrieval()
  }, [canManage])

  function openRetrievalModal() {
    if (retrieval) {
      retrievalForm.setFieldsValue({
        embedding_provider: retrieval.embedding.provider,
        embedding_model: retrieval.embedding.model,
        embedding_model_dir: retrieval.embedding.model_dir || '',
        embedding_max_tokens: retrieval.embedding.max_tokens ?? 256,
        embedding_base_url: retrieval.embedding.base_url,
        embedding_timeout: retrieval.embedding.timeout,
        vector_backend: retrieval.vector.backend,
        vector_url: retrieval.vector.url,
        vector_timeout: retrieval.vector.timeout,
        hybrid_enabled: retrieval.hybrid?.enabled ?? true,
        rerank_enabled: retrieval.rerank?.enabled ?? false,
        rerank_api_url: retrieval.rerank?.api_url || '',
        rerank_api_key: '',
        rerank_model: retrieval.rerank?.model || '',
        rerank_timeout: retrieval.rerank?.timeout ?? 10,
      })
    }
    setRetrievalOpen(true)
  }

  async function saveRetrieval(values: RetrievalForm) {
    setRetrievalSaving(true)
    try {
      const data = await api.saveRetrievalSettings({
        embedding_provider: values.embedding_provider,
        embedding_model: values.embedding_model || '',
        embedding_model_dir: values.embedding_model_dir || '',
        embedding_max_tokens: values.embedding_max_tokens ?? 256,
        embedding_base_url: values.embedding_base_url || '',
        embedding_timeout: values.embedding_timeout ?? 20,
        vector_backend: values.vector_backend,
        vector_url: values.vector_url || '',
        vector_timeout: values.vector_timeout ?? 30,
        hybrid_enabled: values.hybrid_enabled,
        rerank_enabled: values.rerank_enabled,
        rerank_api_url: values.rerank_api_url || '',
        rerank_api_key: values.rerank_api_key || '',
        rerank_model: values.rerank_model || '',
        rerank_timeout: values.rerank_timeout ?? 10,
      })
      setRetrieval(data)
      setNeedsRebuild(true)
      setRetrievalOpen(false)
      message.success('检索配置已保存；切换嵌入模型或向量库后请重建索引')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setRetrievalSaving(false)
    }
  }

  async function testRetrieval() {
    setRetrievalTesting(true)
    try {
      const data = await api.testRetrieval()
      message.success(
        `嵌入 ${data.embedding.active}（${data.embedding.dim} 维，${data.embedding.ms}ms）；` +
          `向量库 ${data.vector.backend}${data.vector.healthy ? ' 正常' : ' 不可用'}；` +
          `关键词索引${data.keyword.healthy ? ` 正常（${data.keyword.entries} 条）` : ' 不可用（已降级为纯向量）'}；` +
          `重排${data.rerank.enabled ? ' 已启用' : ' 未启用'}`,
      )
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setRetrievalTesting(false)
    }
  }

  async function rebuildAll() {
    setRebuildAllLoading(true)
    try {
      const data = await api.rebuildAllKnowledge()
      setNeedsRebuild(false)
      await loadRetrieval()
      const keywordText =
        data.keyword_entries !== undefined ? `，关键词索引 ${data.keyword_entries} 条` : ''
      message.success(
        `已重建 ${data.employees} 个员工的知识索引，共 ${data.indexed} 篇${keywordText}`,
      )
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setRebuildAllLoading(false)
    }
  }

  async function fetchDocuments(
    empId: string,
    targetFolderId: string | null,
    page: number,
    pageSize: number,
    keyword = docKeyword,
  ) {
    const data = await api.knowledgeDocuments(
      empId,
      targetFolderId,
      page,
      pageSize,
      keyword,
    )
    setDocuments(data.items)
    setDocTotal(data.total)
    setAllDocTotal(data.all_total ?? data.total)
    setDocPage(data.page || page)
  }

  async function reloadDocuments() {
    if (!employeeId) return
    const targetFolder = docKeyword ? null : folderId
    await fetchDocuments(employeeId, targetFolder, docPage, docPageSize)
  }

  function selectFolder(nextFolderId: string) {
    setFolderId(nextFolderId)
    setDocPage(1)
    setFileKeyword('')
    setDocKeyword('')
    if (employeeId) void fetchDocuments(employeeId, nextFolderId, 1, docPageSize, '')
  }

  function changePage(page: number, pageSize: number) {
    if (!employeeId) return
    const targetFolder = docKeyword ? null : folderId
    setDocPage(page)
    setDocPageSize(pageSize)
    void fetchDocuments(employeeId, targetFolder, page, pageSize, docKeyword)
  }

  function searchFiles(value: string) {
    if (!employeeId) return
    const keyword = value.trim()
    setFileKeyword(value)
    setDocKeyword(keyword)
    setDocPage(1)
    void fetchDocuments(employeeId, keyword ? null : folderId, 1, docPageSize, keyword)
  }

  function handleFileKeywordChange(value: string) {
    setFileKeyword(value)
    if (!value.trim() && docKeyword && employeeId) {
      setDocKeyword('')
      setDocPage(1)
      void fetchDocuments(employeeId, folderId, 1, docPageSize, '')
    }
  }

  async function openPreview(doc: KnowledgeDocument) {
    if (!employeeId) return
    setPreviewOpen(true)
    setPreviewDoc(null)
    setPreviewLoading(true)
    try {
      setPreviewDoc(await api.knowledgeDocumentPreview(doc.id, employeeId))
    } catch (error) {
      message.error((error as Error).message)
      setPreviewOpen(false)
    } finally {
      setPreviewLoading(false)
    }
  }

  const folderById = new Map(folders.map((folder) => [folder.id, folder]))

  function folderLabel(id?: string) {
    if (!id) return ''
    const parts: string[] = []
    const visited = new Set<string>()
    let current = folderById.get(id)
    while (current && !visited.has(current.id)) {
      visited.add(current.id)
      parts.unshift(current.name)
      current = current.parent_id ? folderById.get(current.parent_id) : undefined
    }
    return parts.join(' / ')
  }

  function dropTitle(
    label: string,
    targetFolderId: string,
    folder?: KnowledgeFolder,
  ): ReactNode {
    const active = draggingDocId !== null && dragOverFolderId === targetFolderId
    return (
      <span
        className={`cq-kb-tree-title${active ? ' is-dragover' : ''}`}
        onDragEnter={(event) => handleFolderDragOver(event, targetFolderId)}
        onDragOver={(event) => handleFolderDragOver(event, targetFolderId)}
        onDragLeave={() => handleFolderDragLeave(targetFolderId)}
        onDrop={(event) => handleFolderDrop(event, targetFolderId)}
      >
        <span className="cq-kb-tree-name">{label}</span>
        {folder && canManage && (
          <span className="cq-kb-tree-actions" onClick={(event) => event.stopPropagation()}>
            <Popconfirm
              title="删除该目录？"
              description="子目录会一并删除，目录内文档将移动到上级目录。"
              okText="删除"
              cancelText="取消"
              okButtonProps={{ danger: true }}
              onConfirm={() => void deleteFolder(folder.id)}
            >
              <Button
                type="text"
                size="small"
                icon={<MoreOutlined />}
                className="cq-kb-tree-more"
                title="更多操作"
              />
            </Popconfirm>
          </span>
        )}
      </span>
    )
  }

  function buildFolderNodes(parentId: string): FolderTreeNode[] {
    return folders
      .filter((folder) => (folder.parent_id || '') === parentId)
      .map((folder) => {
        const children = buildFolderNodes(folder.id)
        const title = dropTitle(folder.name, folder.id, folder)
        return children.length > 0
          ? { key: folder.id, title, children }
          : { key: folder.id, title }
      })
  }

  function openCreateFolder() {
    folderForm.resetFields()
    folderForm.setFieldsValue({ parent_id: '' })
    setFolderModalOpen(true)
  }

  async function createFolder(values: { name: string; parent_id?: string }) {
    if (!employeeId) return
    const name = values.name.trim()
    if (!name) {
      message.error('请输入目录名称')
      return
    }
    setFolderCreating(true)
    try {
      const result = await api.createKnowledgeFolder(employeeId, name, values.parent_id || '')
      setFolders(result.items)
      setFolderId(result.folder.id)
      setFolderModalOpen(false)
      message.success(`已创建目录：${result.folder.name}`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setFolderCreating(false)
    }
  }

  async function deleteFolder(targetId: string) {
    if (!employeeId) return
    const target = folderById.get(targetId)
    if (!target) return
    const parentId = target.parent_id || ''
    const ancestorIds: string[] = []
    const visited = new Set<string>()
    let current = folderId ? folderById.get(folderId) : undefined
    while (current && !visited.has(current.id)) {
      visited.add(current.id)
      ancestorIds.push(current.id)
      current = current.parent_id ? folderById.get(current.parent_id) : undefined
    }
    const currentInsideDeleted = ancestorIds.includes(targetId)
    try {
      await api.deleteKnowledgeFolder(targetId, employeeId)
      const folderResult = await api.knowledgeFolders(employeeId)
      setFolders(folderResult.items)
      const nextFolderId = currentInsideDeleted ? parentId : folderId
      if (currentInsideDeleted) setFolderId(parentId)
      setDocPage(1)
      await fetchDocuments(employeeId, nextFolderId, 1, docPageSize)
      message.success(`已删除目录：${target.name}`)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function openMoveDocument(doc: KnowledgeDocument) {
    setMoveTarget(doc)
    setMoveFolderId(doc.folder_id || '')
  }

  async function moveDocumentToFolder(doc: KnowledgeDocument, targetFolderId: string) {
    if (!employeeId) return
    try {
      await api.moveKnowledgeDocument(doc.id, employeeId, targetFolderId)
      const targetName = targetFolderId ? folderLabel(targetFolderId) : '苍擎'
      if (moveTarget?.id === doc.id) setMoveTarget(null)
      const targetFolder = docKeyword ? null : folderId
      if (documents.length <= 1 && docPage > 1) {
        const nextPage = docPage - 1
        setDocPage(nextPage)
        await fetchDocuments(employeeId, targetFolder, nextPage, docPageSize)
      } else {
        await fetchDocuments(employeeId, targetFolder, docPage, docPageSize)
      }
      message.success(`已移动 ${doc.filename} 到「${targetName}」`)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function submitMoveDocument() {
    if (!moveTarget) return
    setMoving(true)
    try {
      await moveDocumentToFolder(moveTarget, moveFolderId)
    } finally {
      setMoving(false)
    }
  }

  function handleDocumentDragStart(event: DragEvent<HTMLDivElement>, doc: KnowledgeDocument) {
    if (!canManage) return
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', doc.id)
    draggingDocRef.current = doc.id
    setDraggingDocId(doc.id)
  }

  function handleDocumentDragEnd() {
    draggingDocRef.current = null
    setDraggingDocId(null)
    setDragOverFolderId(null)
  }

  function handleFolderDragOver(event: DragEvent<HTMLSpanElement>, targetFolderId: string) {
    const hasDoc =
      draggingDocRef.current !== null ||
      Array.from(event.dataTransfer.types || []).includes('text/plain')
    if (!hasDoc) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    if (dragOverFolderId !== targetFolderId) setDragOverFolderId(targetFolderId)
  }

  function handleFolderDragLeave(targetFolderId: string) {
    if (dragOverFolderId === targetFolderId) setDragOverFolderId(null)
  }

  function handleFolderDrop(event: DragEvent<HTMLSpanElement>, targetFolderId: string) {
    event.preventDefault()
    const docId =
      draggingDocRef.current || draggingDocId || event.dataTransfer.getData('text/plain')
    draggingDocRef.current = null
    setDraggingDocId(null)
    setDragOverFolderId(null)
    if (!docId) return
    const doc = documents.find((item) => item.id === docId)
    if (!doc) return
    if ((doc.folder_id || '') === targetFolderId) return
    void moveDocumentToFolder(doc, targetFolderId)
  }

  async function downloadDocument(doc: { id: string; filename: string }) {
    if (!employeeId) return
    try {
      const blob = await api.knowledgeDownload(doc.id, employeeId)
      const filename = doc.filename.split('/').pop() || doc.filename || 'download'
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = filename
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function upload(file: File) {
    if (!employeeId) return
    if (!/\.(md|txt)$/i.test(file.name)) {
      message.error('仅支持 .md / .txt 知识文档')
      return
    }
    setUploading(true)
    try {
      await api.knowledgeUpload(employeeId, file, folderId)
      setFileKeyword('')
      setDocKeyword('')
      setDocPage(1)
      await fetchDocuments(employeeId, folderId, 1, docPageSize, '')
      const target = folderLabel(folderId)
      message.success(`已上传 ${file.name}${target ? `到「${target}」` : ''}，资料已更新`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setUploading(false)
    }
  }

  async function rebuild() {
    if (!employeeId) return
    setRebuilding(true)
    try {
      const result = await api.knowledgeRebuild(employeeId)
      setFileKeyword('')
      setDocKeyword('')
      setDocPage(1)
      await fetchDocuments(employeeId, folderId, 1, docPageSize, '')
      message.success(`资料已重新整理：${result.indexed} 篇`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setRebuilding(false)
    }
  }

  async function removeDocument(doc: KnowledgeDocument) {
    if (!employeeId) return
    try {
      await api.knowledgeDelete(doc.id)
      const targetFolder = docKeyword ? null : folderId
      if (documents.length <= 1 && docPage > 1) {
        const nextPage = docPage - 1
        setDocPage(nextPage)
        await fetchDocuments(employeeId, targetFolder, nextPage, docPageSize)
      } else {
        await fetchDocuments(employeeId, targetFolder, docPage, docPageSize)
      }
      message.success(`已删除 ${doc.filename}`)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function search() {
    if (!employeeId || !query.trim()) return
    setSearching(true)
    try {
      setResult(await api.knowledgeSearch(employeeId, query.trim(), 5))
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSearching(false)
    }
  }

  return (
    <div>
      <Space style={{ width: '100%', justifyContent: 'space-between' }} align="start">
        <div>
          <h2 className="cq-page-title">知识库</h2>
          <p className="cq-page-desc">
            查看和补充员工可用的资料，并维护检索方式。上传后员工就能在对话中检索这些内容。
          </p>
        </div>
        <Space>
          <Button
            icon={<SearchOutlined />}
            disabled={!employeeId}
            onClick={() => setSearchModalOpen(true)}
          >
            知识库检索测试
          </Button>
          {canManage && (
            <Button icon={<SettingOutlined />} onClick={openRetrievalModal}>
              知识库设置
            </Button>
          )}
        </Space>
      </Space>

      {canManage && retrieval && (
        <Space size={[6, 6]} wrap style={{ marginBottom: 14 }}>
          <Tag color="blue">嵌入：{retrieval.embedding.active}</Tag>
          <Tag color={retrieval.vector.healthy ? 'green' : 'red'}>
            向量库：{retrieval.vector.active_backend}
            {retrieval.vector.healthy ? '' : '（不可用）'}
          </Tag>
          <Tag color={retrieval.keyword?.healthy ? 'green' : 'orange'}>
            关键词索引：
            {retrieval.keyword?.healthy
              ? `正常（${retrieval.keyword.entries} 条）`
              : '不可用（已降级为纯向量）'}
          </Tag>
          <Tag color={retrieval.hybrid?.enabled ? 'blue' : 'default'}>
            混合检索：{retrieval.hybrid?.enabled ? '开启' : '关闭'}
          </Tag>
          <Tag color={retrieval.rerank?.enabled ? 'purple' : 'default'}>
            重排：{retrieval.rerank?.enabled ? '已启用' : '未启用'}
          </Tag>
          {needsRebuild && <Tag color="warning">需重建索引</Tag>}
        </Space>
      )}

      {needsRebuild && (
        <Alert
          style={{ marginBottom: 14 }}
          type="warning"
          showIcon
          message="检索配置已变更，请点击右上角「知识库设置」并执行「重建全部索引」"
        />
      )}

      <Card className="cq-kb-card">
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          <Space wrap>
            <Select
              style={{ width: 300 }}
              placeholder="选择员工，检索其资料库"
              value={employeeId}
              onChange={setEmployeeId}
              options={employees.map((employee) => ({
                value: employee.employee_id,
                label: employee.display_name,
              }))}
            />
            {employeeId && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                员工 ID：{employeeId}
              </Typography.Text>
            )}
            <Input.Search
              style={{ width: 420 }}
              placeholder="输入文件名搜索当前智能体知识库"
              allowClear
              enterButton={
                <Button type="primary" icon={<SearchOutlined />}>
                  搜索
                </Button>
              }
              value={fileKeyword}
              onChange={(event) => handleFileKeywordChange(event.target.value)}
              onSearch={(value) => searchFiles(value)}
            />
          </Space>

          {sources && (
            <Space size={8} wrap>
              <Tag icon={<BookOutlined />} color="blue">
                资料目录：{sources.library ?? '未设置'}
              </Tag>
              <Tag>上岗知识：{sources.onboarding ?? '未设置'}</Tag>
            </Space>
          )}

          <Divider style={{ margin: '4px 0' }} />
          <div className="cq-kb-layout">
            <aside className="cq-kb-folders">
              <div className="cq-kb-folder-head">
                <Typography.Text strong>知识库目录</Typography.Text>
                {canManage && (
                  <Button
                    size="small"
                    icon={<FolderAddOutlined />}
                    disabled={!employeeId}
                    onClick={openCreateFolder}
                  >
                    新建目录
                  </Button>
                )}
              </div>
              <Tree
                key={`kb-folders-${employeeId ?? ''}-${folders.map((item) => item.id).join(',')}`}
                blockNode
                defaultExpandAll
                selectedKeys={docKeyword ? [] : [folderId || ROOT_FOLDER_KEY]}
                treeData={[
                  {
                    key: ROOT_FOLDER_KEY,
                    title: dropTitle('苍擎', ''),
                    children: buildFolderNodes(''),
                  },
                ]}
                onSelect={(keys) => {
                  const key = keys[0]
                  if (key === undefined) return
                  selectFolder(key === ROOT_FOLDER_KEY ? '' : String(key))
                }}
              />
            </aside>

            <div className="cq-kb-content">
              <Space wrap>
                <Upload
                  accept=".md,.txt"
                  showUploadList={false}
                  disabled={!canManage || !employeeId || uploading}
                  beforeUpload={(file) => {
                    void upload(file as File)
                    return false
                  }}
                >
                  <Button icon={<CloudUploadOutlined />} loading={uploading} disabled={!canManage}>
                    上传知识文档
                  </Button>
                </Upload>
                <Button
                  icon={<SyncOutlined />}
                  loading={rebuilding}
                  disabled={!canManage || !employeeId}
                  onClick={() => void rebuild()}
                >
                   重新整理资料
                </Button>
                <Tag color={folderId ? 'geekblue' : 'default'}>
                  上传到：{folderLabel(folderId) || '苍擎'}
                </Tag>
                <Tag>{docKeyword ? `搜索结果 ${docTotal} 篇` : `当前目录 ${docTotal} 篇`}</Tag>
                <Tag>全部 {allDocTotal} 篇</Tag>
                {docKeyword && <Tag color="blue">全库搜索：{docKeyword}</Tag>}
                {!canManage && <Tag>只读角色</Tag>}
              </Space>

              <div className="cq-kb-scroll">
                {documents.length > 0 && (
                  <List
                    size="small"
                    dataSource={documents}
                    renderItem={(doc) => (
                      <List.Item
                        actions={[
                          <Button
                            key="download"
                            type="link"
                            size="small"
                            icon={<DownloadOutlined />}
                            onClick={() => void downloadDocument(doc)}
                          >
                            下载
                          </Button>,
                          ...(canManage
                            ? [
                                <Button
                                  key="move"
                                  type="link"
                                  size="small"
                                  icon={<FolderOutlined />}
                                  onClick={() => openMoveDocument(doc)}
                                >
                                  移动
                                </Button>,
                                <Popconfirm
                                  key="delete"
                                  title="删除这篇知识文档？"
                                  description="删除后会重新整理资料。"
                                  onConfirm={() => void removeDocument(doc)}
                                >
                                  <Button type="link" size="small" danger icon={<DeleteOutlined />}>
                                    删除
                                  </Button>
                                </Popconfirm>,
                              ]
                            : []),
                        ]}
                      >
                        <div
                          className={`cq-kb-doc-drag${draggingDocId === doc.id ? ' is-dragging' : ''}`}
                          draggable={canManage}
                          onDragStart={(event) => handleDocumentDragStart(event, doc)}
                          onDragEnd={handleDocumentDragEnd}
                          title={canManage ? '拖拽到左侧目录可移动' : undefined}
                        >
                          <Space size={8} wrap>
                            <Typography.Link strong onClick={() => void openPreview(doc)}>
                              {doc.filename}
                            </Typography.Link>
                            <Tag color={doc.source === 'pack' ? 'blue' : doc.source === 'project_file' ? 'purple' : 'green'}>
                              {doc.source === 'pack' ? '场景包' : doc.source === 'project_file' ? '项目附件' : '上传'}
                            </Tag>
                            {folderLabel(doc.folder_id) && (
                              <Tag icon={<FolderOutlined />} color="gold">
                                {folderLabel(doc.folder_id)}
                              </Tag>
                            )}
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              {doc.chars} 字符
                              {(doc.chunk_count ?? 0) > 0 ? ` · ${doc.chunk_count} 段` : ''}
                            </Typography.Text>
                          </Space>
                        </div>
                      </List.Item>
                    )}
                  />
                )}
              </div>

              <div className="cq-kb-pagination">
                <Pagination
                  current={docPage}
                  pageSize={docPageSize}
                  total={docTotal}
                  showSizeChanger
                  pageSizeOptions={[5, 10, 20, 50]}
                  showTotal={(total) => `共 ${total} 篇`}
                  onChange={changePage}
                />
              </div>
            </div>
          </div>
        </Space>
      </Card>

      <Modal
        title="新建知识库目录"
        open={folderModalOpen}
        onCancel={() => setFolderModalOpen(false)}
        onOk={() => folderForm.submit()}
        confirmLoading={folderCreating}
        okText="创建"
        cancelText="取消"
        destroyOnHidden
        width={420}
      >
        <Form
          form={folderForm}
          layout="vertical"
          initialValues={{ parent_id: '' }}
          onFinish={(values) => void createFolder(values)}
        >
          <Form.Item
            name="name"
            label="目录名称"
            rules={[
              { required: true, whitespace: true, message: '请输入目录名称' },
              { max: 50, message: '目录名称不能超过 50 个字符' },
              {
                validator: async (_, value) => {
                  const name = String(value || '').trim()
                  if (name.includes('/') || name.includes('\\')) {
                    throw new Error('目录名称不能包含斜杠')
                  }
                },
              },
            ]}
          >
            <Input placeholder="如：合同模板" maxLength={50} />
          </Form.Item>
          <Form.Item
            name="parent_id"
            label="上级目录"
            extra="层级：一级分类 → 二级文件夹 → 三级子文件夹"
          >
            <Select
              options={[
                { value: '', label: '苍擎' },
                ...folders
                  .filter((folder) => folder.depth < 3)
                  .map((folder) => ({
                    value: folder.id,
                    label: `${folderLabel(folder.id)}（${FOLDER_LEVEL_LABELS[folder.depth] || '目录'}）`,
                  })),
              ]}
            />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="移动知识文档"
        open={Boolean(moveTarget)}
        onCancel={() => setMoveTarget(null)}
        onOk={() => void submitMoveDocument()}
        okText="移动"
        cancelText="取消"
        confirmLoading={moving}
        okButtonProps={{
          disabled:
            !moveTarget || moveFolderId === (moveTarget.folder_id || ''),
        }}
        destroyOnHidden
        width={460}
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Typography.Text>
            文档：<Typography.Text strong>{moveTarget?.filename}</Typography.Text>
          </Typography.Text>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              目标目录
            </Typography.Text>
            <Select
              style={{ width: '100%', marginTop: 6 }}
              value={moveFolderId}
              onChange={setMoveFolderId}
              options={[
                { value: '', label: '苍擎' },
                ...folders.map((folder) => ({
                  value: folder.id,
                  label: `${folderLabel(folder.id)}（${FOLDER_LEVEL_LABELS[folder.depth] || '目录'}）`,
                })),
              ]}
            />
          </div>
        </Space>
      </Modal>

      <Modal
        title="文档预览"
        open={previewOpen}
        onCancel={() => setPreviewOpen(false)}
        footer={[
          <Button
            key="download"
            icon={<DownloadOutlined />}
            disabled={!previewDoc}
            onClick={() => previewDoc && void downloadDocument(previewDoc)}
          >
            下载
          </Button>,
          <Button key="close" onClick={() => setPreviewOpen(false)}>
            关闭
          </Button>,
        ]}
        width={860}
        destroyOnHidden
      >
        {previewLoading ? (
          <div className="cq-kb-preview-loading">
            <Spin />
          </div>
        ) : previewDoc ? (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Space size={8} wrap>
              <Typography.Text strong>{previewDoc.filename}</Typography.Text>
              <Tag
                color={
                  previewDoc.source === 'pack'
                    ? 'blue'
                    : previewDoc.source === 'project_file'
                      ? 'purple'
                      : 'green'
                }
              >
                {previewDoc.source === 'pack'
                  ? '场景包'
                  : previewDoc.source === 'project_file'
                    ? '项目附件'
                    : '上传'}
              </Tag>
              {folderLabel(previewDoc.folder_id) && (
                <Tag icon={<FolderOutlined />} color="gold">
                  {folderLabel(previewDoc.folder_id)}
                </Tag>
              )}
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {previewDoc.chars} 字符
              </Typography.Text>
            </Space>
            <pre className="cq-kb-preview">{previewDoc.content}</pre>
          </Space>
        ) : null}
      </Modal>

      <Modal
        title="知识库检索测试"
        open={searchModalOpen}
        onCancel={() => setSearchModalOpen(false)}
        footer={null}
        width={760}
        destroyOnHidden
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Input.Search
            placeholder="输入检索词，如：付款条款 风险"
            enterButton={
              <Button type="primary" icon={<SearchOutlined />} loading={searching}>
                检索
              </Button>
            }
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onSearch={() => void search()}
            loading={searching}
            allowClear
          />
          {result && result.backend === 'in-memory' && (
            <Alert
              type="warning"
              showIcon
              message="向量库暂不可用，正在使用临时内存索引"
              description="请检查 CQ_CHROMA_DIR 目录权限/磁盘空间，或到「知识库设置」确认向量库配置；临时索引在服务重启后丢失。"
            />
          )}
          {result ? (
            <List
              dataSource={result.items}
              locale={{
                emptyText: (
                  <Empty description="没有命中资料" image={Empty.PRESENTED_IMAGE_SIMPLE} />
                ),
              }}
              renderItem={(hit) => (
                <Card size="small" className="cq-kb-hit" title={hit.file ?? hit.id}>
                  <Space size={8} wrap style={{ marginBottom: 8 }}>
                    <Tag color="cyan">匹配度 {Math.round((hit.score || 0) * 100)}%</Tag>
                  </Space>
                  <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
                    {hit.excerpt}
                  </Typography.Paragraph>
                </Card>
              )}
            />
          ) : (
            <Typography.Text type="secondary">
              输入关键词测试当前员工资料库的语义与关键词检索
            </Typography.Text>
          )}
        </Space>
      </Modal>

      <Modal
        title="知识库设置"
        open={retrievalOpen}
        onCancel={() => setRetrievalOpen(false)}
        width={720}
        className="cq-config-modal"
        destroyOnHidden
        footer={[
          <Button
            key="test"
            loading={retrievalTesting}
            onClick={() => void testRetrieval()}
          >
            测试连接
          </Button>,
          <Button
            key="rebuild"
            loading={rebuildAllLoading}
            onClick={() => void rebuildAll()}
          >
            重建全部索引
          </Button>,
          <Button key="cancel" onClick={() => setRetrievalOpen(false)}>
            取消
          </Button>,
          <Button
            key="save"
            type="primary"
            loading={retrievalSaving}
            onClick={() => retrievalForm.submit()}
          >
            保存配置
          </Button>,
        ]}
      >
        <Form
          form={retrievalForm}
          layout="vertical"
          onFinish={(values) => void saveRetrieval(values)}
          initialValues={{
            embedding_provider: 'local_onnx',
            embedding_model: 'all-MiniLM-L6-v2',
            embedding_model_dir: '',
            embedding_max_tokens: 256,
            embedding_base_url: 'http://localhost:11434',
            embedding_timeout: 20,
            vector_backend: 'chroma',
            vector_timeout: 30,
            hybrid_enabled: true,
            rerank_enabled: false,
            rerank_model: '',
            rerank_timeout: 10,
          }}
        >
          <Typography.Paragraph type="secondary" style={{ margin: '0 0 12px', lineHeight: 1.7 }}>
            默认使用内置本地 ONNX 嵌入（all-MiniLM-L6-v2，384 维，离线）+ Chroma 持久化向量库 +
            本地关键词索引（BM25），零配置即可检索；混合检索会把向量与关键词两路结果用 RRF 融合，
            任一路异常自动降级为另一路。也可以接入本地 Ollama 嵌入、Qdrant 与可选 HTTP 重排。
          </Typography.Paragraph>

          <Divider titlePlacement="start" plain>嵌入模型</Divider>
          <div className="cq-form-grid">
            <Form.Item name="embedding_provider" label="服务">
              <Select
                options={(retrieval?.embedding.providers || []).map((item) => ({
                  value: item.id,
                  label: item.name,
                }))}
              />
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(prev, next) => prev.embedding_provider !== next.embedding_provider}
            >
              {({ getFieldValue }) =>
                getFieldValue('embedding_provider') === 'ollama' ? (
                  <Form.Item
                    name="embedding_model"
                    label="模型名"
                    rules={[{ required: true, message: '如 nomic-embed-text' }]}
                  >
                    <Input placeholder="nomic-embed-text" />
                  </Form.Item>
                ) : (
                  <Form.Item name="embedding_model" label="模型名">
                    <Input placeholder="all-MiniLM-L6-v2" />
                  </Form.Item>
                )
              }
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(prev, next) => prev.embedding_provider !== next.embedding_provider}
            >
              {({ getFieldValue }) =>
                getFieldValue('embedding_provider') === 'local_onnx' ? (
                  <>
                    <Form.Item
                      name="embedding_model_dir"
                      label="模型目录（可选）"
                      tooltip="留空使用部署模型目录；也可用环境变量 CQ_KB_MODEL_DIR 指定"
                    >
                      <Input placeholder="留空使用默认离线模型目录" />
                    </Form.Item>
                    <Form.Item
                      name="embedding_max_tokens"
                      label="最大 token 数"
                      tooltip="all-MiniLM-L6-v2 默认 256；也可用 CQ_KB_EMBED_MAX_TOKENS 覆盖"
                    >
                      <InputNumber min={16} max={512} style={{ width: '100%' }} />
                    </Form.Item>
                  </>
                ) : null
              }
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(prev, next) => prev.embedding_provider !== next.embedding_provider}
            >
              {({ getFieldValue }) =>
                getFieldValue('embedding_provider') === 'ollama' ? (
                  <>
                    <Form.Item name="embedding_base_url" label="Ollama 地址">
                      <Input placeholder="http://localhost:11434" />
                    </Form.Item>
                    <Form.Item name="embedding_timeout" label="超时（秒）">
                      <InputNumber min={3} max={120} style={{ width: '100%' }} />
                    </Form.Item>
                  </>
                ) : null
              }
            </Form.Item>
          </div>

          <Divider titlePlacement="start" plain>向量库</Divider>
          <div className="cq-form-grid">
            <Form.Item name="vector_backend" label="后端">
              <Select
                options={(retrieval?.vector.backends || []).map((item) => ({
                  value: item.id,
                  label: item.name,
                }))}
              />
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(prev, next) => prev.vector_backend !== next.vector_backend}
            >
              {({ getFieldValue }) =>
                getFieldValue('vector_backend') === 'qdrant' ? (
                  <>
                    <Form.Item
                      name="vector_url"
                      label="Qdrant 地址"
                      rules={[{ required: true, message: '如 http://localhost:6333' }]}
                    >
                      <Input placeholder="http://localhost:6333" />
                    </Form.Item>
                    <Form.Item name="vector_timeout" label="超时（秒）">
                      <InputNumber min={3} max={120} style={{ width: '100%' }} />
                    </Form.Item>
                  </>
                ) : null
              }
            </Form.Item>
          </div>

          <Divider titlePlacement="start" plain>混合检索与重排（可选）</Divider>
          <div className="cq-form-grid">
            <Form.Item
              name="hybrid_enabled"
              label="启用混合检索（向量 + 关键词 BM25）"
              valuePropName="checked"
              tooltip="关闭后仅使用向量检索；开启后关键词路异常自动降级为纯向量，向量路异常时仅用关键词结果"
            >
              <Switch />
            </Form.Item>
            <Form.Item
              name="rerank_enabled"
              label="启用重排"
              valuePropName="checked"
              tooltip="未启用或调用失败时自动沿用 RRF 排序，不影响检索可用性"
            >
              <Switch />
            </Form.Item>
          </div>
          <Form.Item
            noStyle
            shouldUpdate={(prev, next) => prev.rerank_enabled !== next.rerank_enabled}
          >
            {({ getFieldValue }) =>
              getFieldValue('rerank_enabled') ? (
                <div className="cq-form-grid">
                  <Form.Item
                    name="rerank_api_url"
                    label="接口地址"
                    rules={[{ required: true, message: '如 https://api.siliconflow.cn/v1/rerank' }]}
                  >
                    <Input placeholder="https://api.siliconflow.cn/v1/rerank" />
                  </Form.Item>
                  <Form.Item name="rerank_model" label="模型名（可选）">
                    <Input placeholder="BAAI/bge-reranker-v2-m3" />
                  </Form.Item>
                  <Form.Item
                    name="rerank_api_key"
                    label={`API Key（可选）${retrieval?.rerank?.api_key_set ? '（已配置，留空不修改）' : ''}`}
                  >
                    <Input.Password placeholder="粘贴 API Key" autoComplete="new-password" />
                  </Form.Item>
                  <Form.Item name="rerank_timeout" label="超时（秒）">
                    <InputNumber min={3} max={120} style={{ width: '100%' }} />
                  </Form.Item>
                </div>
              ) : null
            }
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
