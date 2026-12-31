import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Tree,
} from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type KnowledgeAsset,
  type KnowledgeAssetDetail,
  type KnowledgeDirectory,
  type KnowledgeBase,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime } from '../../utils/format'

const ASSET_TYPE_LABEL: Record<string, string> = {
  document: '知识文档', standard: '标准知识', image: '图片素材', exam_paper: '试卷',
  question: '试题', knowledge_point: '知识点', graph_entity: '图谱实体', custom: '自定义资产',
}
const ASSET_STATUS_LABEL: Record<string, string> = {
  draft: '草稿', processing: '处理中', ready: '可用', failed: '失败',
  pending_review: '待审核', published: '已发布', archived: '已归档',
}
const REVIEW_STATUS_LABEL: Record<string, string> = {
  none: '未审核', pending: '待审核', approved: '已通过', rejected: '已驳回',
}
const NODE_TYPE_LABEL: Record<string, string> = {
  stage: '学段目录', grade: '年级目录', subject: '科目目录', textbook: '教材目录', chapter: '章节目录', custom: '目录',
}
const RELATION_TYPE_OPTIONS = [
  { value: 'related_to', label: '相关' },
  { value: 'derived_from', label: '派生自' },
  { value: 'belongs_to_chapter', label: '属于章节' },
  { value: 'cites_standard', label: '引用标准' },
  { value: 'uses_image', label: '引用图片' },
  { value: 'tests_knowledge_point', label: '考查知识点' },
  { value: 'part_of_paper', label: '属于试卷' },
  { value: 'illustrates', label: '配图说明' },
]
const MANUAL_ASSET_TYPES = ['standard', 'image', 'exam_paper', 'question', 'knowledge_point', 'graph_entity', 'custom']

type DirTreeRow = KnowledgeDirectory & { children?: DirTreeRow[] }
type TreeDataNode = { title: ReactNode; key: string; children?: TreeDataNode[] }

function assetStatusTag(status: string) {
  const color = status === 'ready' || status === 'published' ? 'green'
    : status === 'failed' ? 'red' : status === 'pending_review' ? 'orange' : 'default'
  return <Tag color={color}>{ASSET_STATUS_LABEL[status] ?? status}</Tag>
}

function reviewStatusTag(status: string) {
  const color = status === 'approved' ? 'green' : status === 'rejected' ? 'red' : status === 'pending' ? 'orange' : 'default'
  return <Tag color={color}>{REVIEW_STATUS_LABEL[status] ?? status}</Tag>
}

function flattenDirs(items: KnowledgeDirectory[], prefix = ''): Array<{ value: string; label: string }> {
  const out: Array<{ value: string; label: string }> = []
  for (const item of items) {
    const label = prefix ? `${prefix} / ${item.name}` : item.name
    out.push({ value: item.id, label: `${label}${item.is_system ? '（默认）' : ''}` })
    if (item.children?.length) out.push(...flattenDirs(item.children, label))
  }
  return out
}

function findDir(items: KnowledgeDirectory[], id: string): KnowledgeDirectory | null {
  for (const item of items) {
    if (item.id === id) return item
    const hit = item.children?.length ? findDir(item.children, id) : null
    if (hit) return hit
  }
  return null
}

function toTreeNodes(items: KnowledgeDirectory[]): TreeDataNode[] {
  return items.map((item) => ({
    key: item.id,
    title: (
      <span>
        {item.name}
        <span className="cq-ops-page-desc" style={{ display: 'inline', marginLeft: 6 }}>
          ({item.asset_count ?? 0})
        </span>
        {item.is_system && <Tag style={{ marginLeft: 6 }}>默认</Tag>}
      </span>
    ),
    children: item.children?.length ? toTreeNodes(item.children) : undefined,
  }))
}

export default function SceneAssets({ sceneId, bases }: { sceneId: string; bases: KnowledgeBase[] }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')

  const [baseId, setBaseId] = useState<string | null>(null)
  const activeBaseId = baseId ?? ''
  const activeBase = bases.find((base) => base.id === activeBaseId)
  const canManageBase = canManage && Boolean(baseId) && activeBase?.status === 'active'
  const [dirs, setDirs] = useState<KnowledgeDirectory[]>([])
  const dirRequestId = useRef(0)
  const assetRequestId = useRef(0)
  const detailRequestId = useRef(0)
  const [dirLoading, setDirLoading] = useState(false)
  const [selectedDirId, setSelectedDirId] = useState('')
  const [unassigned, setUnassigned] = useState(0)

  const [assets, setAssets] = useState<KnowledgeAsset[]>([])
  const [assetTotal, setAssetTotal] = useState(0)
  const [assetLoading, setAssetLoading] = useState(false)
  const [filters, setFilters] = useState({ q: '', asset_type: '', status: '', review_status: '' })
  const [qInput, setQInput] = useState('')

  const [dirModal, setDirModal] = useState<{ open: boolean; mode: 'create' | 'edit'; target?: KnowledgeDirectory }>({ open: false, mode: 'create' })
  const [dirForm] = Form.useForm()
  const [deleteDir, setDeleteDir] = useState<{ target: KnowledgeDirectory; reason: string } | null>(null)

  const [assetModalOpen, setAssetModalOpen] = useState(false)
  const [assetForm] = Form.useForm()

  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<KnowledgeAssetDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [linkDirId, setLinkDirId] = useState('')
  const [relationForm] = Form.useForm()
  const [reviewModal, setReviewModal] = useState<{ action: string; reason: string } | null>(null)
  const [editModal, setEditModal] = useState(false)
  const [editForm] = Form.useForm()

  const dirOptions = useMemo(() => flattenDirs(dirs), [dirs])
  const selectedDir = useMemo(() => (selectedDirId ? findDir(dirs, selectedDirId) : null), [dirs, selectedDirId])

  useEffect(() => {
    if (baseId === null && bases.length) setBaseId(bases[0].id)
    if (baseId && !bases.some((base) => base.id === baseId)) setBaseId(bases[0]?.id ?? '')
  }, [baseId, bases])

  useEffect(() => {
    // 切换知识库后清空旧目录、资产与详情，并使前一个知识库的在途响应失效。
    dirRequestId.current += 1
    assetRequestId.current += 1
    detailRequestId.current += 1
    setDirs([])
    setUnassigned(0)
    setAssets([])
    setAssetTotal(0)
    setSelectedDirId('')
    setDirLoading(false)
    setAssetLoading(false)
    setDetail(null)
    setDetailOpen(false)
    setDetailLoading(false)
    setDirModal({ open: false, mode: 'create' })
    setDeleteDir(null)
    setAssetModalOpen(false)
    setReviewModal(null)
    setEditModal(false)
    setLinkDirId('')
  }, [activeBaseId])

  const loadDirs = useCallback(async () => {
    const requestId = ++dirRequestId.current
    setDirLoading(true)
    try {
      const data = await knowledgeApi.getDirectories(sceneId, activeBaseId)
      if (requestId !== dirRequestId.current) return
      setDirs(data.items ?? [])
      setUnassigned(data.unassigned_assets ?? 0)
    } catch (err) {
      if (requestId === dirRequestId.current) message.error(errorMessage(err, '加载目录失败'))
    } finally {
      if (requestId === dirRequestId.current) setDirLoading(false)
    }
  }, [sceneId, activeBaseId, message])

  const loadAssets = useCallback(async () => {
    const requestId = ++assetRequestId.current
    setAssetLoading(true)
    try {
      const data = await knowledgeApi.listAssets(sceneId, {
        knowledge_base_id: activeBaseId || undefined,
        q: filters.q || undefined,
        asset_type: filters.asset_type || undefined,
        status: filters.status || undefined,
        review_status: filters.review_status || undefined,
        directory_id: selectedDirId || undefined,
        limit: 50,
      })
      if (requestId !== assetRequestId.current) return
      setAssets(data.items ?? [])
      setAssetTotal(data.page?.total ?? data.items?.length ?? 0)
    } catch (err) {
      if (requestId === assetRequestId.current) message.error(errorMessage(err, '加载资产失败'))
    } finally {
      if (requestId === assetRequestId.current) setAssetLoading(false)
    }
  }, [sceneId, activeBaseId, filters, selectedDirId, message])

  const refreshAll = useCallback(async () => {
    // 资产列表会先同步文档资产，再刷新目录计数与未归类数量。
    await loadAssets()
    await loadDirs()
  }, [loadDirs, loadAssets])

  useEffect(() => { void refreshAll() }, [refreshAll])

  const loadDetail = useCallback(async (assetId: string) => {
    const requestId = ++detailRequestId.current
    setDetailLoading(true)
    try {
      const data = await knowledgeApi.getAsset(sceneId, assetId, activeBaseId)
      if (requestId !== detailRequestId.current) return
      setDetail(data)
      editForm.setFieldsValue({ title: data.title, description: data.description })
    } catch (err) {
      if (requestId === detailRequestId.current) message.error(errorMessage(err, '加载资产详情失败'))
    } finally {
      if (requestId === detailRequestId.current) setDetailLoading(false)
    }
  }, [sceneId, activeBaseId, editForm, message])

  function openDirModal(mode: 'create' | 'edit', target?: KnowledgeDirectory) {
    setDirModal({ open: true, mode, target })
    if (mode === 'edit' && target) {
      dirForm.setFieldsValue({ name: target.name, node_type: target.node_type, parent_id: target.parent_id || undefined, order_index: target.order_index })
    } else {
      dirForm.setFieldsValue({ name: '', node_type: 'custom', parent_id: selectedDirId || undefined, order_index: 0 })
    }
  }

  async function submitDir() {
    if (!baseId) { message.warning('历史未归属知识库的数据为只读，请先选择一个知识库'); return }
    let values
    try { values = await dirForm.validateFields() } catch { return }
    try {
      if (dirModal.mode === 'create') {
        await knowledgeApi.createDirectory(sceneId, {
          name: values.name,
          knowledge_base_id: activeBaseId || undefined,
          node_type: values.node_type,
          parent_id: values.parent_id || '',
          order_index: values.order_index ?? 0,
        })
        message.success('目录已创建')
      } else if (dirModal.target) {
        await knowledgeApi.updateDirectory(sceneId, dirModal.target.id, {
          name: values.name,
          node_type: values.node_type,
          parent_id: values.parent_id || '',
          order_index: values.order_index ?? 0,
        }, activeBaseId)
        message.success('目录已更新')
      }
      setDirModal({ open: false, mode: 'create' })
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '保存目录失败'))
    }
  }

  async function submitDeleteDir() {
    if (!baseId || !deleteDir) return
    if (!deleteDir.reason.trim()) { message.warning('请填写删除原因'); return }
    try {
      await knowledgeApi.deleteDirectory(sceneId, deleteDir.target.id, deleteDir.reason.trim(), activeBaseId)
      message.success('目录已删除')
      if (selectedDirId === deleteDir.target.id) setSelectedDirId('')
      setDeleteDir(null)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '删除目录失败'))
    }
  }

  async function submitCreateAsset() {
    if (!baseId) { message.warning('请先选择一个知识库'); return }
    let values
    try { values = await assetForm.validateFields() } catch { return }
    try {
      await knowledgeApi.createAsset(sceneId, {
        knowledge_base_id: baseId || undefined,
        asset_type: values.asset_type,
        knowledge_base_id: activeBaseId,
        title: values.title,
        description: values.description || '',
      })
      message.success('资产已创建')
      setAssetModalOpen(false)
      assetForm.resetFields()
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '创建资产失败'))
    }
  }

  async function linkAsset() {
    if (!baseId || !detail || !linkDirId) return
    try {
      await knowledgeApi.linkDirectoryAsset(sceneId, linkDirId, detail.id, activeBaseId)
      message.success('已加入目录')
      setLinkDirId('')
      await loadDetail(detail.id)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '关联目录失败'))
    }
  }

  async function unlinkAsset(directoryId: string) {
    if (!baseId || !detail) return
    try {
      await knowledgeApi.unlinkDirectoryAsset(sceneId, directoryId, detail.id, activeBaseId)
      message.success('已移出目录')
      await loadDetail(detail.id)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '解除目录关联失败'))
    }
  }

  async function submitReview() {
    if (!baseId || !detail || !reviewModal) return
    if (!reviewModal.reason.trim()) { message.warning('请填写审核原因'); return }
    try {
      await knowledgeApi.reviewAsset(sceneId, detail.id, { action: reviewModal.action, reason: reviewModal.reason.trim() }, reviewModal.reason.trim(), activeBaseId)
      message.success('审核已提交')
      setReviewModal(null)
      await loadDetail(detail.id)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '审核操作失败'))
    }
  }

  async function submitEdit() {
    if (!baseId || !detail) return
    let values
    try { values = await editForm.validateFields() } catch { return }
    try {
      await knowledgeApi.updateAsset(sceneId, detail.id, { title: values.title, description: values.description || '' }, activeBaseId)
      message.success('资产已更新')
      setEditModal(false)
      await loadDetail(detail.id)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '更新资产失败'))
    }
  }

  async function submitRelation() {
    if (!baseId || !detail) return
    let values
    try { values = await relationForm.validateFields() } catch { return }
    try {
      await knowledgeApi.addAssetRelation(sceneId, detail.id, {
        to_asset_id: values.to_asset_id,
        relation_type: values.relation_type,
      }, activeBaseId)
      message.success('关联已添加')
      relationForm.resetFields()
      await loadDetail(detail.id)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '添加关联失败'))
    }
  }

  async function deleteRelation(relationId: string) {
    if (!baseId || !detail) return
    try {
      await knowledgeApi.deleteAssetRelation(sceneId, detail.id, relationId, activeBaseId)
      message.success('关联已删除')
      await loadDetail(detail.id)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '删除关联失败'))
    }
  }

  const dirColumns = (record: KnowledgeDirectory) => {
    const canEdit = canManageBase && Boolean(baseId)
    return (
      <Space size={4} wrap>
        {canEdit && <Button size="small" type="link" onClick={() => openDirModal('edit', record)}>编辑</Button>}
        {canEdit && record.is_system && record.id === selectedDirId && <span className="cq-ops-page-desc">默认目录</span>}
        {canEdit && !record.is_system && (
          <Button size="small" type="link" danger onClick={() => setDeleteDir({ target: record, reason: '' })}>删除</Button>
        )}
      </Space>
    )
  }

  return (
    <div className="cq-ops-asset-layout">
      <Card size="small" title="当前知识库">
        <Select
          value={baseId ?? undefined}
          placeholder="选择知识库或历史目录"
          style={{ width: '100%', maxWidth: 360 }}
          options={[{ value: '', label: '历史未归属知识库的目录/资产（只读）' }, ...bases.map((base) => ({ value: base.id, label: base.status === 'active' ? base.name : `${base.name}（已停用）` }))]}
          onChange={(value) => { setBaseId(value); setSelectedDirId('') }}
          notFoundContent="请先创建知识库"
        />
      </Card>
      {!baseId && (
        <Alert
          type="info"
          showIcon
          title="当前查看的是历史未归属知识库的数据"
          description="这些目录和资产保留原有场景级归属，仅供查看；新建、移动和关联操作请先选择一个知识库。"
        />
      )}
      {baseId && activeBase?.status !== 'active' && (
        <Alert type="warning" showIcon message="当前知识库已停用，资产仅支持查看" />
      )}
      <Card
        size="small"
        title="目录树"
        loading={dirLoading}
        extra={canManageBase && (
          <Button size="small" type="primary" icon={<PlusOutlined />} disabled={!baseId} onClick={() => openDirModal('create')}>新建目录</Button>
        )}
      >
        <div className="cq-ops-stack-tight">
          <Button
            size="small"
            type={selectedDirId === '' ? 'primary' : 'default'}
            onClick={() => setSelectedDirId('')}
          >
            全部资产（{assetTotal}）
          </Button>
          {dirs.length ? (
            <Tree
              blockNode
              defaultExpandAll
              treeData={toTreeNodes(dirs)}
              selectedKeys={selectedDirId ? [selectedDirId] : []}
              onSelect={(keys) => setSelectedDirId(keys.length ? String(keys[0]) : '')}
            />
          ) : (
            <Empty description="暂无目录" image={Empty.PRESENTED_IMAGE_SIMPLE} />
          )}
          {selectedDir && (
            <div className="cq-ops-page-desc">
              当前目录：{selectedDir.path || selectedDir.name} · {NODE_TYPE_LABEL[selectedDir.node_type] ?? selectedDir.node_type}
              <br />关联资产 {(selectedDir.asset_count ?? 0)} 个{unassigned > 0 ? `，未归类资产 ${unassigned} 个` : ''}
              {canManageBase && <div>{dirColumns(selectedDir)}</div>}
            </div>
          )}
        </div>
      </Card>

      <div className="cq-ops-stack">
        <Card
          size="small"
          title={`资产列表${selectedDir ? ` · ${selectedDir.name}` : ''}`}
          extra={(
            <Space wrap>
              <Input.Search
                allowClear
                size="small"
                placeholder="搜索标题/描述"
                value={qInput}
                onChange={(e) => setQInput(e.target.value)}
                onSearch={(value) => setFilters((f) => ({ ...f, q: value.trim() }))}
                style={{ width: 200 }}
              />
              <Select
                size="small"
                allowClear
                placeholder="资产类型"
                value={filters.asset_type || undefined}
                options={Object.entries(ASSET_TYPE_LABEL).map(([value, label]) => ({ value, label }))}
                onChange={(value) => setFilters((f) => ({ ...f, asset_type: value ?? '' }))}
                style={{ width: 130 }}
              />
              <Select
                size="small"
                allowClear
                placeholder="状态"
                value={filters.status || undefined}
                options={Object.entries(ASSET_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                onChange={(value) => setFilters((f) => ({ ...f, status: value ?? '' }))}
                style={{ width: 110 }}
              />
              <Select
                size="small"
                allowClear
                placeholder="审核状态"
                value={filters.review_status || undefined}
                options={Object.entries(REVIEW_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
                onChange={(value) => setFilters((f) => ({ ...f, review_status: value ?? '' }))}
                style={{ width: 110 }}
              />
              <Button size="small" icon={<ReloadOutlined />} onClick={() => void refreshAll()}>刷新</Button>
              {canManageBase && (
                <Button size="small" type="primary" icon={<PlusOutlined />} disabled={!baseId} onClick={() => { assetForm.resetFields(); setAssetModalOpen(true) }}>
                  新建资产
                </Button>
              )}
            </Space>
          )}
        >
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            title="统一资产与目录说明"
            description="当前知识库中的文档会自动生成统一资产并随加工状态同步；目录由运营人员按教材、课程或业务结构自定义创建，资产只能归入当前知识库的目录。"
          />
          <Table<KnowledgeAsset>
            rowKey="id"
            loading={assetLoading}
            dataSource={assets}
            size="small"
            pagination={false}
            scroll={{ x: 980 }}
            locale={{ emptyText: <Empty description="暂无资产；上传文档或新建资产后会显示在这里" image={Empty.PRESENTED_IMAGE_SIMPLE} /> }}
            columns={[
              {
                title: '资产', dataIndex: 'title', key: 'title',
                render: (_v, record) => (
                  <Button type="link" style={{ padding: 0 }} onClick={() => { setDetailOpen(true); setDetail(null); void loadDetail(record.id) }}>
                    {record.title || '(未命名)'}
                  </Button>
                ),
              },
              { title: '类型', dataIndex: 'asset_type', key: 'type', render: (v: string) => ASSET_TYPE_LABEL[v] ?? v },
              { title: '状态', dataIndex: 'status', key: 'status', render: (v: string) => assetStatusTag(v) },
              { title: '审核', dataIndex: 'review_status', key: 'review', render: (v: string) => reviewStatusTag(v) },
              {
                title: '来源/关联', key: 'source',
                render: (_v, record) => record.document?.file_name || record.source_ref_id || record.source_type || '—',
              },
              {
                title: '目录', key: 'dirs',
                render: (_v, record) => (
                  record.directories?.length
                    ? record.directories.map((d) => <Tag key={d.id}>{d.path || d.name}</Tag>)
                    : <span className="cq-ops-page-desc">未归类</span>
                ),
              },
              { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', render: (v: string) => formatDateTime(v) },
            ]}
          />
          <div className="cq-ops-page-desc" style={{ marginTop: 8 }}>
            共 {assetTotal} 个资产{assetTotal > assets.length ? `（当前显示前 ${assets.length} 个，可用筛选缩小范围）` : ''}
          </div>
        </Card>
      </div>

      <Modal
        open={dirModal.open}
        title={dirModal.mode === 'create' ? '新建目录' : '编辑目录'}
        onCancel={() => setDirModal({ open: false, mode: 'create' })}
        onOk={() => void submitDir()}
        destroyOnHidden
      >
        <Form form={dirForm} layout="vertical">
          <Form.Item name="name" label="目录名称" rules={[{ required: true, message: '请输入目录名称' }]}>
            <Input maxLength={80} placeholder="例如：人教版八年级物理" />
          </Form.Item>
          <div className="cq-ops-form-hint">
            目录仅用于组织资料，支持任意名称、层级与父子关系；无需选择固定的教育分类。
          </div>
          <Form.Item name="parent_id" label="上级目录">
            <Select allowClear placeholder="不选=顶层目录" options={dirOptions} />
          </Form.Item>
          <Form.Item name="order_index" label="排序值（越小越靠前）">
            <InputNumber min={0} max={99999} style={{ width: '100%' }} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={!!deleteDir}
        title={`删除目录「${deleteDir?.target.name ?? ''}」`}
        onCancel={() => setDeleteDir(null)}
        onOk={() => void submitDeleteDir()}
        okButtonProps={{ danger: true }}
        destroyOnHidden
      >
        <Alert type="warning" showIcon title="仅空目录可删除；系统默认目录不可删除。" style={{ marginBottom: 12 }} />
        <Input.TextArea
          rows={3}
          placeholder="请填写删除原因（必填，将写入操作审计）"
          value={deleteDir?.reason ?? ''}
          onChange={(e) => setDeleteDir((prev) => (prev ? { ...prev, reason: e.target.value } : prev))}
        />
      </Modal>

      <Modal
        open={assetModalOpen}
        title="新建自定义资产"
        onCancel={() => setAssetModalOpen(false)}
        onOk={() => void submitCreateAsset()}
        destroyOnHidden
      >
        <Form form={assetForm} layout="vertical">
          <Form.Item name="asset_type" label="资产类型" rules={[{ required: true, message: '请选择资产类型' }]}>
            <Select options={MANUAL_ASSET_TYPES.map((value) => ({ value, label: ASSET_TYPE_LABEL[value] ?? value }))} />
          </Form.Item>
          <Form.Item name="title" label="资产标题" rules={[{ required: true, message: '请输入标题' }]}>
            <Input maxLength={200} />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={3} maxLength={2000} />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        width={720}
        title={detail?.title || '资产详情'}
        extra={detail && (
          <Space wrap>
            {canManageBase && <Button size="small" onClick={() => setEditModal(true)}>编辑</Button>}
            {canManageBase && detail?.status === 'ready' && detail.review_status !== 'pending' && detail.review_status !== 'approved' && (
              <Button size="small" type="primary" onClick={() => setReviewModal({ action: 'submit_review', reason: '' })}>提交审核</Button>
            )}
          </Space>
        )}
      >
        {detailLoading || !detail ? (
          <div className="cq-ops-stack"><Card loading /></div>
        ) : (
          <div className="cq-ops-stack">
            <Space wrap>
              <Tag>{ASSET_TYPE_LABEL[detail.asset_type] ?? detail.asset_type}</Tag>
              {assetStatusTag(detail.status)}
              {reviewStatusTag(detail.review_status)}
              <span className="cq-ops-code">v{detail.version}</span>
            </Space>
            <Descriptions
              column={2}
              size="small"
              items={[
                { key: 'id', label: '资产 ID', children: <span className="cq-ops-code">{detail.id}</span> },
                { key: 'source', label: '来源类型', children: detail.source_type },
                { key: 'ref', label: '来源对象', children: detail.source_ref_id ? `${detail.source_ref_type}: ${detail.source_ref_id}` : '—' },
                { key: 'updated', label: '更新时间', children: formatDateTime(detail.updated_at) },
                ...(detail.document ? [
                  { key: 'doc', label: '关联文档状态', children: detail.document.status || '—' },
                  { key: 'chunks', label: '切片数', children: detail.chunk_count ?? 0 },
                ] : []),
              ]}
            />
            {detail.document && (
              <Card size="small" title="关联文档">
                <Descriptions
                  column={2}
                  size="small"
                  items={[
                    { key: 'name', label: '文件名', children: detail.document.file_name },
                    { key: 'status', label: '文档状态', children: detail.document.status },
                    { key: 'version', label: '当前版本', children: detail.document.current_version_id || '—' },
                    { key: 'kb', label: '知识库', children: detail.document.knowledge_base_id || '—' },
                  ]}
                />
              </Card>
            )}
            <Card
              size="small"
              title="所属目录"
              extra={canManageBase && (
                <Space>
                  <Select
                    size="small"
                    placeholder="选择目录"
                    value={linkDirId || undefined}
                    onChange={setLinkDirId}
                    options={dirOptions}
                    style={{ width: 200 }}
                  />
                  <Button size="small" onClick={() => void linkAsset()} disabled={!baseId || !linkDirId}>加入目录</Button>
                </Space>
              )}
            >
              {detail.directories?.length ? (
                <Space wrap>
                  {detail.directories.map((d) => (
                    <Tag key={d.id} closable={canManageBase && Boolean(baseId)} onClose={(e) => { e.preventDefault(); void unlinkAsset(d.id) }}>
                      {d.path || d.name}
                    </Tag>
                  ))}
                </Space>
              ) : <Empty description="未归类到任何目录" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
            </Card>
            <Card size="small" title="来源追溯">
              {detail.sources?.length ? (
                <Table
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={detail.sources}
                  columns={[
                    { title: '来源类型', dataIndex: 'source_type' },
                    { title: '对象', render: (_v, r) => `${String(r.source_ref_type || '')}: ${String(r.source_ref_id || '')}` },
                    { title: '版本', dataIndex: 'source_version_id', render: (v: unknown) => String(v || '—') },
                    { title: '页码/定位', render: (_v, r) => `${String(r.page_start ?? 0)}-${String(r.page_end ?? 0)} ${String(r.locator || '')}` },
                    { title: '抽取器', render: (_v, r) => `${String(r.extractor || '')} ${String(r.extractor_version || '')}` },
                  ]}
                />
              ) : <Empty description="暂无来源记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
            </Card>
            <Card size="small" title="资产关联">
              {canManageBase && (
                <Form form={relationForm} layout="inline" style={{ marginBottom: 12 }}>
                  <Form.Item name="to_asset_id" rules={[{ required: true, message: '请选择关联资产' }]}>
                    <Select
                      placeholder="关联资产"
                      style={{ width: 240 }}
                      showSearch
                      optionFilterProp="label"
                      options={assets.filter((a) => a.id !== detail.id).map((a) => ({
                        value: a.id,
                        label: `${a.title}（${ASSET_TYPE_LABEL[a.asset_type] ?? a.asset_type}）`,
                      }))}
                    />
                  </Form.Item>
                  <Form.Item name="relation_type" initialValue="related_to">
                    <Select options={RELATION_TYPE_OPTIONS} style={{ width: 160 }} />
                  </Form.Item>
                  <Button size="small" onClick={() => void submitRelation()}>添加关联</Button>
                </Form>
              )}
              {detail.relations?.length ? (
                <Table
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={detail.relations}
                  columns={[
                    { title: '方向', render: (_v, r) => (r.direction === 'out' ? '指向' : '被引用') },
                    {
                      title: '关联资产', key: 'related',
                      render: (_v, r) => (
                        <Button
                          type="link"
                          size="small"
                          style={{ padding: 0 }}
                          onClick={() => { void loadDetail(r.related_asset?.id || '') }}
                          disabled={!r.related_asset}
                        >
                          {r.related_asset?.title || r.related_asset?.id || '—'}
                        </Button>
                      ),
                    },
                    { title: '关系', render: (_v, r) => RELATION_TYPE_OPTIONS.find((o) => o.value === r.relation_type)?.label || r.relation_type },
                    { title: '时间', dataIndex: 'created_at', render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      render: (_v, r) => canManageBase && (
                        <Button size="small" type="link" danger onClick={() => void deleteRelation(r.id)}>删除</Button>
                      ),
                    },
                  ]}
                />
              ) : <Empty description="暂无资产关联" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
            </Card>
            <Card size="small" title="审核记录">
              {detail.reviews?.length ? (
                <Table
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={detail.reviews}
                  columns={[
                    { title: '动作', dataIndex: 'action' },
                    { title: '审核人', dataIndex: 'reviewer' },
                    { title: '结果状态', dataIndex: 'status', render: (v: string) => assetStatusTag(v) },
                    { title: '原因', dataIndex: 'reason', render: (v: string) => v || '—' },
                    { title: '时间', dataIndex: 'created_at', render: (v: string) => formatDateTime(v) },
                  ]}
                />
              ) : <Empty description="暂无审核记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
            </Card>
            {canManageBase && (
              <Space wrap>
                {[
                  ...(detail.status === 'ready' && !['pending', 'approved'].includes(detail.review_status)
                    ? [['submit_review', '提交审核']]
                    : []),
                  ...(detail.status === 'pending_review' && detail.review_status === 'pending'
                    ? [['approve', '审核通过'], ['reject', '驳回']]
                    : []),
                  ...(detail.status === 'ready' && detail.review_status === 'approved'
                    ? [['publish', '正式发布']]
                    : []),
                  ...(detail.status !== 'archived' ? [['archive', '归档']] : []),
                  ...(detail.asset_type === 'document' ? [['quality_check', '质量检查记录']] : []),
                ].map(([action, label]) => (
                  <Button key={action} size="small" type={action === 'publish' ? 'primary' : 'default'} onClick={() => setReviewModal({ action, reason: '' })}>{label}</Button>
                ))}
              </Space>
            )}
          </div>
        )}
      </Drawer>

      <Modal
        open={!!reviewModal}
        title={`审核操作：${reviewModal?.action ?? ''}`}
        onCancel={() => setReviewModal(null)}
        onOk={() => void submitReview()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <Select
            value={reviewModal?.action}
            onChange={(value) => setReviewModal((prev) => (prev ? { ...prev, action: value } : prev))}
            options={[
              { value: 'submit_review', label: '提交审核' },
              { value: 'approve', label: '审核通过' },
              { value: 'reject', label: '驳回' },
              { value: 'publish', label: '发布（需先审核通过）' },
              { value: 'archive', label: '归档' },
              { value: 'quality_check', label: '质量检查记录' },
            ]}
          />
          <Input.TextArea
            rows={3}
            placeholder="请填写审核/操作原因（必填，将写入审核记录与操作审计）"
            value={reviewModal?.reason ?? ''}
            onChange={(e) => setReviewModal((prev) => (prev ? { ...prev, reason: e.target.value } : prev))}
          />
        </div>
      </Modal>

      <Modal
        open={editModal}
        title="编辑资产"
        onCancel={() => setEditModal(false)}
        onOk={() => void submitEdit()}
        destroyOnHidden
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="title" label="资产标题" rules={[{ required: true, message: '请输入标题' }]}>
            <Input maxLength={200} />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={3} maxLength={2000} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
