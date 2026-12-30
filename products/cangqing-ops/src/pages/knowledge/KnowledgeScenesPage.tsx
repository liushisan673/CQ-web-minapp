import { useCallback, useEffect, useState } from 'react'
import {
  App,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import { knowledgeApi, type KnowledgeScene } from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'draft', label: '草稿' },
  { value: 'active', label: '已启用' },
  { value: 'disabled', label: '已停用' },
  { value: 'archived', label: '已归档' },
]

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  active: '已启用',
  disabled: '已停用',
  archived: '已归档',
}

function statusTag(status: string) {
  const color = status === 'active' ? 'green' : status === 'draft' ? 'blue' : status === 'disabled' ? 'orange' : 'default'
  return <Tag color={color}>{STATUS_LABEL[status] ?? status}</Tag>
}

function healthTag(health?: string, reason?: string) {
  const value = health || 'pending'
  const color = value === 'healthy' ? 'green' : value === 'degraded' ? 'orange' : value === 'unavailable' ? 'red' : 'default'
  const label = value === 'healthy' ? '健康' : value === 'degraded' ? '降级' : value === 'unavailable' ? '不可用' : '待检查'
  return (
    <Tooltip title={reason || undefined}>
      <Tag color={color}>{label}</Tag>
    </Tooltip>
  )
}

type SceneFormValues = {
  scene_key: string
  name: string
  description?: string
  icon?: string
  metadata_schema_text?: string
  retrieval_config_text?: string
}

function parseJsonObject(text: string | undefined, label: string): Record<string, unknown> {
  const raw = (text || '').trim()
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

export default function KnowledgeScenesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')
  const canRead = hasPerm('ops.knowledge.read')
  const [items, setItems] = useState<KnowledgeScene[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<KnowledgeScene | null>(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm<SceneFormValues>()

  const load = useCallback(async (signal?: AbortSignal) => {
    if (!canRead) return
    setLoading(true)
    setError(null)
    try {
      const result = await knowledgeApi.listScenes({ q: q.trim() || undefined, status: status || undefined, limit: 20 })
      if (signal?.aborted) return
      setItems(result.items ?? [])
      setTotal(result.page?.total ?? result.items.length)
    } catch (err) {
      if (!signal?.aborted) setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [canRead, q, status])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function openCreate() {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      metadata_schema_text: '{"fields":[]}',
      retrieval_config_text: '{}',
    })
    setModalOpen(true)
  }

  function openEdit(scene: KnowledgeScene) {
    setEditing(scene)
    form.setFieldsValue({
      scene_key: scene.scene_key,
      name: scene.name,
      description: scene.description,
      icon: scene.icon,
      metadata_schema_text: JSON.stringify(scene.metadata_schema ?? { fields: [] }, null, 2),
      retrieval_config_text: JSON.stringify(scene.retrieval_config ?? {}, null, 2),
    })
    setModalOpen(true)
  }

  async function handleSave() {
    let values: SceneFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    let metadataSchema: Record<string, unknown>
    let retrievalConfig: Record<string, unknown>
    try {
      metadataSchema = parseJsonObject(values.metadata_schema_text, 'metadata_schema')
      retrievalConfig = parseJsonObject(values.retrieval_config_text, 'retrieval_config')
    } catch (err) {
      message.warning(err instanceof Error ? err.message : 'JSON 配置不合法')
      return
    }
    setSaving(true)
    try {
      if (editing) {
        await knowledgeApi.updateScene(editing.id, {
          name: values.name.trim(),
          description: values.description || '',
          icon: values.icon || '',
          metadata_schema: metadataSchema,
          retrieval_config: retrievalConfig,
        })
        message.success('场景已更新')
      } else {
        await knowledgeApi.createScene({
          scene_key: values.scene_key.trim(),
          name: values.name.trim(),
          description: values.description || '',
          icon: values.icon || '',
          metadata_schema: metadataSchema,
          retrieval_config: retrievalConfig,
        })
        message.success('场景已创建')
      }
      setModalOpen(false)
      await load()
    } catch (err) {
      message.error(errorMessage(err, editing ? '更新场景失败' : '创建场景失败'))
    } finally {
      setSaving(false)
    }
  }

  async function runAction(action: () => Promise<unknown>, successText: string) {
    try {
      await action()
      message.success(successText)
      await load()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
    }
  }

  const columns: ColumnsType<KnowledgeScene> = [
    {
      title: '场景',
      dataIndex: 'name',
      key: 'name',
      render: (_value, record) => (
        <div className="cq-ops-stack cq-ops-gap-1">
          <Button
            type="link"
            className="cq-ops-link-button"
            onClick={() => navigate(`/knowledge/${encodeURIComponent(record.id)}/overview`)}
          >
            {record.name}
          </Button>
          <span className="cq-ops-code">{record.scene_key}</span>
        </div>
      ),
    },
    { title: '状态', dataIndex: 'status', key: 'status', width: 110, render: (value: string) => statusTag(value) },
    {
      title: '知识库 / 文档',
      key: 'counts',
      width: 150,
      render: (_value, record) => (
        <span>
          {record.base_count ?? 0} 库 / {record.ready_document_count ?? 0} 可用 / {record.document_count ?? 0} 总
        </span>
      ),
    },
    { title: '失败', dataIndex: 'failed_document_count', key: 'failed', width: 80, render: (v?: number) => v ?? 0 },
    { title: 'Agent', dataIndex: 'active_agent_count', key: 'agents', width: 80, render: (v?: number) => v ?? 0 },
    {
      title: '检索健康',
      key: 'health',
      width: 100,
      render: (_value, record) => healthTag(record.retrieval_health, record.retrieval_health_reason),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
  ]

  if (!canRead) {
    return (
      <div className="cq-ops-page">
        <ErrorState
          title="无权限访问知识场景"
          message="当前运营账号缺少 ops.knowledge.read 权限。"
        />
      </div>
    )
  }

  return (
    <div className="cq-ops-page cq-ops-knowledge-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>知识场景</h2>
          <p className="cq-ops-page-desc">
            通用知识场景工作空间：场景是逻辑容器，内部可创建多个知识库并配置元数据与检索策略；独立领域表与旧员工知识库隔离。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          {canManage && (
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              创建场景
            </Button>
          )}
        </div>
      </div>

      <Card>
        <div className="cq-ops-toolbar">
          <Input.Search
            allowClear
            placeholder="搜索场景名称 / scene_key"
            style={{ maxWidth: 320 }}
            onSearch={(value) => {
              setQ(value)
              setPage(1)
            }}
          />
          <Select
            value={status}
            options={STATUS_OPTIONS}
            style={{ width: 150 }}
            onChange={(value) => {
              setStatus(value)
              setPage(1)
            }}
          />
          <span className="cq-ops-page-desc">共 {total} 个场景</span>
        </div>
      </Card>

      {error ? (
        <ErrorState title="加载知识场景失败" message={errorMessage(error, '请稍后重试')} onRetry={() => void load()} />
      ) : (
        <Card>
          <Table<KnowledgeScene>
            rowKey="id"
            loading={loading}
            columns={[
              ...columns,
              {
                title: '操作',
                key: 'actions',
                width: 300,
                fixed: 'right',
                render: (_value, record) => (
                  <Space size={4} wrap>
                    <Button
                      type="link"
                      size="small"
                      onClick={() => navigate(`/knowledge/${encodeURIComponent(record.id)}/overview`)}
                    >
                      进入
                    </Button>
                    {canManage && (
                      <Button type="link" size="small" onClick={() => openEdit(record)}>
                        编辑
                      </Button>
                    )}
                    {canManage && ['draft', 'disabled'].includes(record.status) && (
                      <Tooltip title={(record.base_count ?? 0) === 0 ? '请先创建并启用知识库、上传文档并完成加工' : undefined}>
                        <span>
                          <SensitiveAction
                            buttonText="启用"
                            title={`启用场景「${record.name}」`}
                            description="启用后 Agent 可检索该场景；要求至少一个可用知识库且具备有效可检索内容。"
                            confirmText="确认启用"
                            type="link"
                            size="small"
                            disabled={(record.base_count ?? 0) === 0}
                            onConfirm={async (reason) => {
                              await runAction(() => knowledgeApi.activateScene(record.id, reason), '场景已启用')
                            }}
                          />
                        </span>
                      </Tooltip>
                    )}
                    {canManage && record.status === 'active' && (
                      <SensitiveAction
                        buttonText="停用"
                        title={`停用场景「${record.name}」`}
                        description="停用后新的 Agent 检索立即被拒绝，已有数据与配置保留。"
                        impact="Agent 下一次检索将无法访问该场景"
                        confirmText="确认停用"
                        danger
                        type="link"
                        size="small"
                        onConfirm={async (reason) => {
                          await runAction(() => knowledgeApi.disableScene(record.id, reason), '场景已停用')
                        }}
                      />
                    )}
                    {canManage && record.status === 'disabled' && (
                      <SensitiveAction
                        buttonText="归档"
                        title={`归档场景「${record.name}」`}
                        description="归档后场景只读；存在活跃 Agent 绑定或运行中任务时会拒绝。"
                        requireReason={false}
                        confirmText="确认归档"
                        danger
                        type="link"
                        size="small"
                        onConfirm={async (reason) => {
                          await runAction(() => knowledgeApi.archiveScene(record.id, reason), '场景已归档')
                        }}
                      />
                    )}
                  </Space>
                ),
              },
            ] as ColumnsType<KnowledgeScene>}
            dataSource={items}
            locale={{
              emptyText: (
                <EmptyState
                  title="暂无知识场景"
                  description={canManage ? '点击右上角「创建场景」开始搭建知识场景。' : '暂无可见的知识场景。'}
                />
              ),
            }}
            pagination={{
              current: page,
              pageSize: 20,
              total,
              showSizeChanger: false,
              onChange: setPage,
            }}
            scroll={{ x: 1080 }}
            size="middle"
          />
        </Card>
      )}

      <Modal
        open={modalOpen}
        title={editing ? '编辑知识场景' : '创建知识场景'}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleSave()}
        confirmLoading={saving}
        okText={editing ? '保存' : '创建'}
        width={720}
        destroyOnHidden
      >
        <Form form={form} layout="vertical">
          <Form.Item
            name="scene_key"
            label="scene_key"
            rules={[
              { required: true, message: '请输入 scene_key' },
              { pattern: /^[a-z0-9][a-z0-9_-]{1,63}$/, message: '2-64 位小写字母、数字、- 或 _' },
            ]}
          >
            <Input disabled={Boolean(editing)} placeholder="例如 high-school-math" />
          </Form.Item>
          <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入场景名称' }]}>
            <Input placeholder="例如 高中数学" maxLength={100} />
          </Form.Item>
          <Form.Item name="description" label="说明">
            <Input.TextArea rows={2} maxLength={2000} placeholder="场景用途说明" />
          </Form.Item>
          <Form.Item name="icon" label="图标 key">
            <Input placeholder="例如 calculator" maxLength={64} />
          </Form.Item>
          <Form.Item name="metadata_schema_text" label="metadata_schema（JSON）" extra="字段由场景配置，非固定教育字段">
            <Input.TextArea rows={5} className="cq-ops-code-input" />
          </Form.Item>
          <Form.Item name="retrieval_config_text" label="retrieval_config 覆盖项（JSON）">
            <Input.TextArea rows={4} className="cq-ops-code-input" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
