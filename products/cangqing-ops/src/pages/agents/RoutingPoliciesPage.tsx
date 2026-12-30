import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  opsRoutingApi,
  type RoutePolicy,
  type RoutePolicyInput,
  type RoutePolicyRevision,
} from '../../api/opsRouting'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

type PolicyFormValues = {
  name: string
  priority: number
  target_type: string
  target_ref: string
  target_agent_version_id?: string
  enabled: boolean
  route_mode: string
  intent?: string
  keywords_any?: string
  keywords_all?: string
  exclude_keywords?: string
  clients: string[]
  reason: string
}

function splitWords(value?: string): string[] {
  if (!value) return []
  return value
    .split(/[\n,，]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  paused: '已暂停',
  delisted: '已下架',
}

export default function RoutingPoliciesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.routing.manage')
  const [form] = Form.useForm<PolicyFormValues>()
  const [items, setItems] = useState<RoutePolicy[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [filterEnabled, setFilterEnabled] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<RoutePolicy | null>(null)
  const [saving, setSaving] = useState(false)
  const [editorError, setEditorError] = useState<string | null>(null)
  const [revisionsOpen, setRevisionsOpen] = useState(false)
  const [revisions, setRevisions] = useState<RoutePolicyRevision[]>([])
  const [revisionTitle, setRevisionTitle] = useState('')

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const result = await opsRoutingApi.list(
        { enabled: filterEnabled, q: keyword.trim() || undefined },
        signal,
      )
      setItems(result.items ?? [])
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [filterEnabled, keyword])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function openEditor(record?: RoutePolicy) {
    setEditing(record ?? null)
    setEditorError(null)
    form.resetFields()
    if (record) {
      const match = record.match || {}
      form.setFieldsValue({
        name: record.name,
        priority: record.priority,
        target_type: record.target_type,
        target_ref: record.target_ref,
        target_agent_version_id: record.target_agent_version_id || '',
        enabled: record.enabled,
        route_mode: record.route_mode,
        intent: match.intent || '',
        keywords_any: (match.keywords_any || []).join('\n'),
        keywords_all: (match.keywords_all || []).join('\n'),
        exclude_keywords: (match.exclude_keywords || []).join('\n'),
        clients: match.clients && match.clients.length ? match.clients : [],
        reason: '',
      })
    } else {
      form.setFieldsValue({
        name: '',
        priority: 100,
        target_type: 'agent',
        target_ref: '',
        target_agent_version_id: '',
        enabled: false,
        route_mode: 'single_agent',
        intent: '',
        keywords_any: '',
        keywords_all: '',
        exclude_keywords: '',
        clients: [],
        reason: '',
      })
    }
    setEditorOpen(true)
  }

  async function savePolicy() {
    const reason = String(form.getFieldValue('reason') ?? '').trim()
    if (!reason) {
      setEditorError('请填写操作原因（将记入审计）')
      return
    }
    let values: PolicyFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const match: RoutePolicyInput['match'] = {}
    if (values.intent?.trim()) match.intent = values.intent.trim()
    const anyWords = splitWords(values.keywords_any)
    const allWords = splitWords(values.keywords_all)
    const exclude = splitWords(values.exclude_keywords)
    if (anyWords.length) match.keywords_any = anyWords
    if (allWords.length) match.keywords_all = allWords
    if (exclude.length) match.exclude_keywords = exclude
    if (values.clients?.length) match.clients = values.clients
    if (editing && editing.match?.team) match.team = editing.match.team
    const payload: RoutePolicyInput = {
      name: values.name.trim(),
      priority: Number(values.priority) || 100,
      match,
      target_type: values.target_type,
      target_ref: values.target_ref.trim(),
      target_agent_version_id: values.target_agent_version_id?.trim() || '',
      enabled: Boolean(values.enabled),
      route_mode: values.route_mode,
    }
    setSaving(true)
    setEditorError(null)
    try {
      if (editing) {
        await opsRoutingApi.update(editing.policy_id, payload, reason)
        message.success('路由策略已更新')
      } else {
        await opsRoutingApi.create(payload, reason)
        message.success('路由策略已创建')
      }
      setEditorOpen(false)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存路由策略失败'))
    } finally {
      setSaving(false)
    }
  }

  async function openRevisions(policy: RoutePolicy) {
    setRevisionTitle(`修订记录 · ${policy.name}`)
    setRevisionsOpen(true)
    try {
      const result = await opsRoutingApi.revisions(policy.policy_id)
      setRevisions(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载修订记录失败'))
      setRevisions([])
    }
  }

  const columns: ColumnsType<RoutePolicy> = [
    {
      title: '优先级',
      dataIndex: 'priority',
      width: 80,
    },
    {
      title: '策略名称',
      dataIndex: 'name',
      width: 200,
      render: (value: string, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <strong>{value}</strong>
          <span className="cq-ops-inline-muted">
            版本 v{record.version} · {record.route_mode === 'multi_agent' ? '多智能体' : '单智能体'}
          </span>
        </div>
      ),
    },
    {
      title: '匹配条件（白名单）',
      key: 'match',
      render: (_, record) => {
        const match = record.match || {}
        const parts: string[] = []
        if (match.intent) parts.push(`意图:${match.intent}`)
        if (match.keywords_any?.length) parts.push(`任一关键词:${match.keywords_any.join(' / ')}`)
        if (match.keywords_all?.length) parts.push(`全部关键词:${match.keywords_all.join(' + ')}`)
        if (match.exclude_keywords?.length) parts.push(`排除:${match.exclude_keywords.join(' / ')}`)
        if (match.clients?.length) parts.push(`端:${match.clients.join(', ')}`)
        return parts.length ? (
          <Tooltip title={parts.join('；')}>
            <span className="cq-ops-code">{parts.join('；').slice(0, 80)}</span>
          </Tooltip>
        ) : (
          <span className="cq-ops-inline-muted">未配置关键词（仅显式调用）</span>
        )
      },
    },
    {
      title: '目标',
      key: 'target',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span className="cq-ops-code">{record.target_ref}</span>
          <span className="cq-ops-inline-muted">
            {record.target_type}
            {record.target_agent_version_id ? ` · 版本 ${record.target_agent_version_id.slice(0, 8)}` : ''}
          </span>
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'enabled',
      width: 90,
      render: (value: boolean, record) => (
        <Space direction="vertical" size={2}>
          <Tag color={value ? 'green' : 'default'}>{value ? '启用' : '停用'}</Tag>
          {record.route_mode === 'multi_agent' && !record.multi_agent_whitelisted && (
            <Tag color="orange">多智能体未在白名单，将降级为单智能体</Tag>
          )}
        </Space>
      ),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 300,
      render: (_, record) => {
        if (!canManage) {
          return (
            <Button size="small" onClick={() => void openRevisions(record)}>
              修订记录
            </Button>
          )
        }
        return (
          <div className="cq-ops-table-actions">
            <Button size="small" onClick={() => openEditor(record)}>
              编辑
            </Button>
            <SensitiveAction
              buttonText={record.enabled ? '停用' : '启用'}
              title={`${record.enabled ? '停用' : '启用'}路由策略 · ${record.name}`}
              description="路由策略启停立即影响后续对话的自动路由；不向消费端暴露策略与候选集。"
              impact="启用后消息将按优先级与白名单条件匹配该策略；停用后不再命中。"
              size="small"
              onConfirm={async (reason) => {
                await opsRoutingApi.update(record.policy_id, { enabled: !record.enabled }, reason)
                message.success(record.enabled ? '已停用' : '已启用')
                await load()
              }}
            />
            <Button size="small" onClick={() => void openRevisions(record)}>
              修订
            </Button>
            <SensitiveAction
              buttonText="删除"
              title={`删除路由策略 · ${record.name}`}
              description="删除后不可恢复（修订记录保留）；需要二次验证与原因。"
              impact="依赖该策略的消息将回退默认助手兜底或澄清。"
              danger
              size="small"
              onConfirm={async (reason) => {
                await opsRoutingApi.remove(record.policy_id, reason)
                message.success('已删除')
                await load()
              }}
            />
          </div>
        )
      },
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>路由策略</h2>
          <p className="cq-ops-page-desc">
            内部自动路由策略（条件仅白名单枚举、目标仅内部智能体、不向消费端暴露）；消费端始终由后端自动路由按上架/安全状态/端适用/权限选择，不提供智能体选择入口。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor()}>
              新建路由策略
            </Button>
          ) : (
            <Tag>只读角色：不能修改路由策略</Tag>
          )}
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </div>
      </div>

      <Alert
        type="info"
        showIcon
        message="内部能力治理提示"
        description="路由只从已上架/启用/未紧急停用的内部智能体选择；未上架/停用/紧急停用的能力永不被选中。多智能体策略需先在环境白名单（CQ_ROUTE_MULTI_AGENT_WHITELIST）登记，否则自动降级为单智能体并记录原因。"
        style={{ marginBottom: 16 }}
      />

      <Card>
        <Space style={{ marginBottom: 12 }} wrap>
          <Select
            allowClear
            placeholder="启用状态"
            style={{ width: 140 }}
            value={filterEnabled}
            onChange={(value) => setFilterEnabled(value)}
            options={[
              { value: '1', label: '启用' },
              { value: '0', label: '停用' },
            ]}
          />
          <Input.Search
            allowClear
            placeholder="策略名称 / 目标 ID"
            style={{ width: 260 }}
            onSearch={(value) => setKeyword(value)}
            onChange={(event) => {
              if (!event.target.value) setKeyword('')
            }}
          />
        </Space>
        {error ? (
          <ErrorState
            title="路由策略加载失败"
            message={errorMessage(error)}
            onRetry={() => void load()}
          />
        ) : (
          <Table<RoutePolicy>
            rowKey="policy_id"
            size="middle"
            loading={loading}
            columns={columns}
            dataSource={items}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            scroll={{ x: 1160 }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="尚未配置路由策略：未命中策略的对话由默认助手兜底，或对模糊请求给出澄清提示。"
                />
              ),
            }}
          />
        )}
      </Card>

      <Modal
        open={editorOpen}
        title={editing ? `编辑路由策略 · ${editing.name}` : '新建路由策略'}
        onCancel={() => setEditorOpen(false)}
        onOk={() => void savePolicy()}
        confirmLoading={saving}
        width={720}
        destroyOnHidden
      >
        {editorError && (
          <Alert type="error" showIcon message={editorError} style={{ marginBottom: 12 }} />
        )}
        <Form form={form} layout="vertical">
          <Form.Item label="策略名称" name="name" rules={[{ required: true, message: '请输入策略名称' }]}>
            <Input maxLength={100} placeholder="例如：文档处理优先路由" />
          </Form.Item>
          <Space size={16} wrap>
            <Form.Item label="优先级（小在前）" name="priority" rules={[{ required: true }]}>
              <InputNumber min={1} max={1000} />
            </Form.Item>
            <Form.Item label="目标类型" name="target_type" rules={[{ required: true }]}>
              <Select
                style={{ width: 150 }}
                options={[
                  { value: 'agent', label: '内部智能体（执行）' },
                  { value: 'workflow', label: '工作流（暂不直接执行）' },
                  { value: 'team', label: '团队（需多智能体白名单）' },
                ]}
              />
            </Form.Item>
            <Form.Item label="路由模式" name="route_mode" rules={[{ required: true }]}>
              <Select
                style={{ width: 170 }}
                options={[
                  { value: 'single_agent', label: '单智能体' },
                  { value: 'multi_agent', label: '多智能体（白名单）' },
                ]}
              />
            </Form.Item>
            <Form.Item label="启用" name="enabled" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
          <Form.Item label="目标智能体 ID" name="target_ref" rules={[{ required: true, message: '请输入目标 ID' }]}>
            <Input placeholder="例如：employee-1" />
          </Form.Item>
          <Form.Item label="目标版本 ID（可空，默认当前 active 版本）" name="target_agent_version_id">
            <Input placeholder="留空则使用当前 active 版本" />
          </Form.Item>
          <Form.Item label="意图标识（可选，白名单枚举）" name="intent">
            <Input maxLength={64} placeholder="例如：document_process" />
          </Form.Item>
          <Form.Item label="任一关键词命中（每行一个，最多 20 项）" name="keywords_any">
            <Input.TextArea rows={3} placeholder="例如：\n文档\n简历\n报告" />
          </Form.Item>
          <Form.Item label="全部关键词命中（每行一个，最多 20 项）" name="keywords_all">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Form.Item label="排除关键词（每行一个，最多 20 项）" name="exclude_keywords">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Form.Item label="适用端（空=全部端）" name="clients">
            <Select
              mode="multiple"
              allowClear
              options={[
                { value: 'web', label: 'Web' },
                { value: 'miniapp', label: '小程序' },
                { value: 'wechat_channel', label: '微信 AI 渠道' },
              ]}
            />
          </Form.Item>
          <Form.Item label="操作原因（必填，记入审计）" name="reason" rules={[{ required: true, message: '请填写操作原因' }]}>
            <Input maxLength={200} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={revisionsOpen}
        title={revisionTitle}
        footer={null}
        width={760}
        onCancel={() => setRevisionsOpen(false)}
        destroyOnHidden
      >
        <Table<RoutePolicyRevision>
          rowKey="revision_id"
          size="small"
          pagination={{ pageSize: 8, hideOnSinglePage: true }}
          columns={[
            { title: '版本', dataIndex: 'version_no', width: 70 },
            { title: '动作', dataIndex: 'action', width: 90 },
            {
              title: '快照摘要',
              key: 'snapshot',
              render: (_, record) => (
                <span className="cq-ops-code">
                  {`${String(record.snapshot?.name || '')} · ${String(record.snapshot?.target_ref || '')} · ${
                    record.snapshot?.enabled ? '启用' : '停用'
                  }`}
                </span>
              ),
            },
            { title: '操作人', dataIndex: 'operator', width: 120 },
            { title: '原因', dataIndex: 'reason', width: 160 },
            {
              title: '时间',
              dataIndex: 'created_at',
              width: 170,
              render: (value: string) => formatDateTime(value),
            },
          ]}
          dataSource={revisions}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无修订记录" /> }}
        />
      </Modal>
    </div>
  )
}

export { STATUS_LABEL }
