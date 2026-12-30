import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Empty,
  Form,
  Input,
  InputNumber,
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
import {
  opsMcpApi,
  type McpMeta,
  type McpProfile,
  type McpProfileInput,
  type McpProfileRevision,
  type McpTestResult,
} from '../../api/opsMcp'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

type McpFormValues = {
  display_name: string
  description?: string
  category?: string
  transport_type: string
  endpoint_url: string
  auth_mode: string
  allowed_domains?: string
  visible_clients: string[]
  allowed_tools?: string
  denied_tools?: string
  require_confirm_tools?: string
  timeout_seconds?: number
  max_calls_per_minute?: number
  headers_json?: string
  env_json?: string
  reason: string
}

type CredentialFormValues = {
  headers_json?: string
  env_json?: string
  reason: string
}

function splitLines(value?: string): string[] {
  if (!value) return []
  return value
    .split(/[\n,，]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function parseObjectJson(value?: string): Record<string, string> | undefined {
  const raw = String(value ?? '').trim()
  if (!raw) return undefined
  const parsed = JSON.parse(raw)
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('须为 JSON 对象（键值对）')
  }
  const out: Record<string, string> = {}
  for (const [key, val] of Object.entries(parsed as Record<string, unknown>)) {
    out[key] = String(val)
  }
  return out
}

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  paused: '已暂停',
  delisted: '已下架',
}

function statusColor(status: string): string {
  if (status === 'published') return 'green'
  if (status === 'paused') return 'orange'
  if (status === 'delisted') return 'default'
  return 'default'
}

export default function McpProfilesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.mcp.manage')
  const canEmergency = hasPerm('ops.mcp.emergency_manage')
  const [items, setItems] = useState<McpProfile[]>([])
  const [meta, setMeta] = useState<McpMeta | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<McpProfile | null>(null)
  const [saving, setSaving] = useState(false)
  const [editorError, setEditorError] = useState<string | null>(null)
  const [credOpen, setCredOpen] = useState(false)
  const [credTarget, setCredTarget] = useState<McpProfile | null>(null)
  const [credSaving, setCredSaving] = useState(false)
  const [credError, setCredError] = useState<string | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailTarget, setDetailTarget] = useState<McpProfile | null>(null)
  const [revisions, setRevisions] = useState<McpProfileRevision[]>([])
  const [lastTest, setLastTest] = useState<McpTestResult | null>(null)
  const [form] = Form.useForm<McpFormValues>()
  const [credForm] = Form.useForm<CredentialFormValues>()

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [metaResult, listResult] = await Promise.all([
        opsMcpApi.meta(signal),
        opsMcpApi.list(
          { listing_status: statusFilter, q: keyword.trim() || undefined },
          signal,
        ),
      ])
      setMeta(metaResult)
      setItems(listResult.items ?? [])
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [statusFilter, keyword])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function openEditor(record?: McpProfile) {
    setEditing(record ?? null)
    setEditorError(null)
    form.resetFields()
    if (record) {
      const policy = record.tool_policy || {}
      form.setFieldsValue({
        display_name: record.display_name,
        description: record.description,
        category: record.category,
        transport_type: record.transport_type,
        endpoint_url: record.endpoint_url,
        auth_mode: record.auth_mode,
        allowed_domains: (record.allowed_domains || []).join('\n'),
        visible_clients: record.visible_clients || [],
        allowed_tools: (record.allowed_tools || []).join('\n'),
        denied_tools: ((policy.denied_tools as string[]) || []).join('\n'),
        require_confirm_tools: ((policy.require_confirm_tools as string[]) || []).join('\n'),
        timeout_seconds: Number(policy.timeout_seconds || 30),
        max_calls_per_minute: Number(policy.max_calls_per_minute || 60),
        headers_json: '',
        env_json: '',
        reason: '',
      })
    } else {
      form.setFieldsValue({
        display_name: '',
        description: '',
        category: '',
        transport_type: 'sse',
        endpoint_url: '',
        auth_mode: 'none',
        allowed_domains: (meta?.global_allowed_domains || []).join('\n'),
        visible_clients: ['web', 'miniapp', 'wechat_channel'],
        allowed_tools: '',
        denied_tools: '',
        require_confirm_tools: '',
        timeout_seconds: 30,
        max_calls_per_minute: 60,
        headers_json: '',
        env_json: '',
        reason: '',
      })
    }
    setEditorOpen(true)
  }

  async function saveProfile() {
    const reason = String(form.getFieldValue('reason') ?? '').trim()
    if (!reason) {
      setEditorError('请填写操作原因（将记入审计）')
      return
    }
    let values: McpFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    let headers: Record<string, string> | undefined
    let env: Record<string, string> | undefined
    try {
      headers = parseObjectJson(values.headers_json)
      env = parseObjectJson(values.env_json)
    } catch (err) {
      setEditorError(`凭证 JSON 解析失败：${(err as Error).message}`)
      return
    }
    const toolPolicy: Record<string, unknown> = {}
    const denied = splitLines(values.denied_tools)
    const confirmTools = splitLines(values.require_confirm_tools)
    if (denied.length) toolPolicy.denied_tools = denied
    if (confirmTools.length) toolPolicy.require_confirm_tools = confirmTools
    if (values.timeout_seconds) toolPolicy.timeout_seconds = Number(values.timeout_seconds)
    if (values.max_calls_per_minute) toolPolicy.max_calls_per_minute = Number(values.max_calls_per_minute)
    const payload: McpProfileInput = {
      display_name: values.display_name.trim(),
      description: values.description?.trim() || '',
      category: values.category?.trim() || '',
      transport_type: values.transport_type,
      endpoint_url: values.endpoint_url.trim(),
      auth_mode: values.auth_mode,
      allowed_domains: splitLines(values.allowed_domains),
      visible_clients: values.visible_clients || [],
      allowed_tools: splitLines(values.allowed_tools),
      tool_policy: toolPolicy,
    }
    setSaving(true)
    setEditorError(null)
    try {
      if (editing) {
        await opsMcpApi.update(
          editing.profile_id,
          { ...payload, headers, env },
          reason,
        )
        message.success('平台 MCP 配置已更新')
      } else {
        await opsMcpApi.create({ ...payload, headers, env }, reason)
        message.success('平台 MCP 配置已创建（草稿）')
      }
      form.setFieldsValue({ headers_json: '', env_json: '' })
      setEditorOpen(false)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存平台 MCP 配置失败'))
    } finally {
      setSaving(false)
    }
  }

  function openCredentials(record: McpProfile) {
    setCredTarget(record)
    setCredError(null)
    credForm.resetFields()
    setCredOpen(true)
  }

  async function saveCredentials() {
    if (!credTarget) return
    const reason = String(credForm.getFieldValue('reason') ?? '').trim()
    if (!reason) {
      setCredError('请填写操作原因（将记入审计）')
      return
    }
    let values: CredentialFormValues
    try {
      values = await credForm.validateFields()
    } catch {
      return
    }
    let headers: Record<string, string> | undefined
    let env: Record<string, string> | undefined
    try {
      headers = parseObjectJson(values.headers_json)
      env = parseObjectJson(values.env_json)
    } catch (err) {
      setCredError(`凭证 JSON 解析失败：${(err as Error).message}`)
      return
    }
    if (!headers && !env) {
      setCredError('需填写 headers 或 env（仅写入，不回显）')
      return
    }
    setCredSaving(true)
    setCredError(null)
    try {
      await opsMcpApi.writeCredentials(credTarget.profile_id, { headers, env }, reason)
      credForm.setFieldsValue({ headers_json: '', env_json: '' })
      message.success('凭证已加密保存（不回显）')
      setCredOpen(false)
      await load()
    } catch (err) {
      setCredError(errorMessage(err, '凭证保存失败'))
    } finally {
      setCredSaving(false)
    }
  }

  async function openDetail(record: McpProfile) {
    setDetailTarget(record)
    setDetailOpen(true)
    try {
      const [detailResult, revisionResult] = await Promise.all([
        opsMcpApi.detail(record.profile_id),
        opsMcpApi.revisions(record.profile_id),
      ])
      setDetailTarget(detailResult.profile)
      setRevisions(revisionResult.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载详情失败'))
      setRevisions([])
    }
  }

  const columns: ColumnsType<McpProfile> = [
    {
      title: '名称',
      dataIndex: 'display_name',
      width: 220,
      render: (value: string, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <strong>{value}</strong>
          <span className="cq-ops-inline-muted">
            {record.category || '未分类'} · v{record.version}
          </span>
        </div>
      ),
    },
    {
      title: '传输 / 端点',
      key: 'transport',
      width: 230,
      render: (_, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <Tag>{record.transport_type.toUpperCase()}</Tag>
          <Tooltip title={record.endpoint_url}>
            <span className="cq-ops-code">{record.endpoint_url}</span>
          </Tooltip>
        </div>
      ),
    },
    {
      title: '认证 / 凭证',
      key: 'credentials',
      width: 170,
      render: (_, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>{record.auth_mode}</span>
          {record.credentials?.configured ? (
            <span className="cq-ops-inline-muted">
              已配置 · {formatDateTime(record.credentials.updated_at)}
            </span>
          ) : (
            <Tag>未配置</Tag>
          )}
        </div>
      ),
    },
    {
      title: '工具白名单',
      dataIndex: 'allowed_tools',
      width: 180,
      render: (tools: string[]) =>
        tools?.length ? (
          <span className="cq-ops-code">{tools.slice(0, 3).join(', ')}{tools.length > 3 ? ' …' : ''}</span>
        ) : (
          <span className="cq-ops-inline-muted">未配置工具（默认拒绝）</span>
        ),
    },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Tag color={statusColor(record.listing_status)}>
            {STATUS_LABEL[record.listing_status] || record.listing_status}
          </Tag>
          {record.safety_status === 'emergency_suspended' && (
            <Tag color="red">紧急停用</Tag>
          )}
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 400,
      render: (_, record) => {
        const suspended = record.safety_status === 'emergency_suspended'
        return (
          <div className="cq-ops-table-actions">
            <Button size="small" onClick={() => void openDetail(record)}>
              详情
            </Button>
            {canManage && (
              <>
                <SensitiveAction
                  buttonText="测试"
                  title={`连通性测试 · ${record.display_name}`}
                  description="服务端对端点做探活（域名白名单 + SSRF 校验；不跟随未校验重定向；不回显响应正文与凭证）。"
                  impact="仅记录测试结果与审计，不修改发布状态。"
                  size="small"
                  onConfirm={async (reason) => {
                    const result = await opsMcpApi.test(record.profile_id, reason)
                    setLastTest(result)
                    if (result.ok) message.success(result.message || '测试通过')
                    else message.warning(result.message || '测试未通过')
                  }}
                />
                {record.listing_status === 'draft' && !suspended && (
                  <Button size="small" onClick={() => openEditor(record)}>
                    编辑
                  </Button>
                )}
                {record.listing_status !== 'published' && (
                  <SensitiveAction
                    buttonText="发布"
                    title={`发布平台 MCP · ${record.display_name}`}
                    description="发布后用户授权可用；需二次验证与原因。发布前要求端点通过域名白名单/SSRF 校验、认证凭证已配置。"
                    impact="发布后该平台 MCP 进入可授权状态；下架/紧急停用后立即阻断新调用。"
                    size="small"
                    disabled={suspended}
                    onConfirm={async (reason) => {
                      await opsMcpApi.publish(record.profile_id, reason)
                      message.success('已发布')
                      await load()
                    }}
                  />
                )}
                {record.listing_status === 'published' && !suspended && (
                  <SensitiveAction
                    buttonText="暂停"
                    title={`暂停平台 MCP · ${record.display_name}`}
                    description="暂停后不再对新调用开放，可恢复。"
                    size="small"
                    onConfirm={async (reason) => {
                      await opsMcpApi.pause(record.profile_id, reason)
                      message.success('已暂停')
                      await load()
                    }}
                  />
                )}
                {record.listing_status === 'paused' && !suspended && (
                  <SensitiveAction
                    buttonText="恢复"
                    title={`恢复平台 MCP · ${record.display_name}`}
                    description="恢复为已发布状态（需人工确认可能存在的风险变更）。"
                    size="small"
                    onConfirm={async (reason) => {
                      await opsMcpApi.resume(record.profile_id, reason)
                      message.success('已恢复发布')
                      await load()
                    }}
                  />
                )}
                <SensitiveAction
                  buttonText="写凭证"
                  title={`写入凭证 · ${record.display_name}`}
                  description="凭证仅服务端加密保存，接口不回显明文、不进入 DOM/日志/审计详情/URL。"
                  impact="凭证更新立即生效；响应仅返回已配置字段名。"
                  size="small"
                  disabled={suspended}
                  onConfirm={() => openCredentials(record)}
                />
                {record.listing_status !== 'delisted' && record.listing_status !== 'draft' && (
                  <SensitiveAction
                    buttonText="下架"
                    title={`下架平台 MCP · ${record.display_name}`}
                    description="下架后禁止新调用，需二次验证与原因。"
                    danger
                    size="small"
                    onConfirm={async (reason) => {
                      await opsMcpApi.delist(record.profile_id, reason)
                      message.success('已下架')
                      await load()
                    }}
                  />
                )}
                {record.listing_status === 'draft' && (
                  <SensitiveAction
                    buttonText="删除"
                    title={`删除平台 MCP · ${record.display_name}`}
                    description="仅草稿可删除；凭证连接器一并清理。"
                    danger
                    size="small"
                    onConfirm={async (reason) => {
                      await opsMcpApi.remove(record.profile_id, reason)
                      message.success('已删除')
                      await load()
                    }}
                  />
                )}
              </>
            )}
            {canEmergency && (
              suspended ? (
                <SensitiveAction
                  buttonText="解除紧急停用"
                  title={`解除紧急停用 · ${record.display_name}`}
                  description="解除后安全状态恢复 normal，但不会自动重新上架（listing_status 保持暂停/原非发布状态）。"
                  impact="解除后仍需运营人员单独执行发布/恢复。"
                  size="small"
                  onConfirm={async (reason) => {
                    await opsMcpApi.emergencyResume(record.profile_id, reason)
                    message.success('已解除紧急停用（未自动上架）')
                    await load()
                  }}
                />
              ) : (
                <SensitiveAction
                  buttonText="紧急停用"
                  title={`紧急停用平台 MCP · ${record.display_name}`}
                  description="最高优先级安全停用：暂停发布、阻止新调用；需独立权限、二次验证与原因。"
                  impact="立即阻断该 MCP 的授权使用；解除不会自动上架。"
                  danger
                  size="small"
                  onConfirm={async (reason) => {
                    await opsMcpApi.emergencySuspend(record.profile_id, reason)
                    message.success('已紧急停用')
                    await load()
                  }}
                />
              )
            )}
          </div>
        )
      },
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>能力配置（平台 MCP）</h2>
          <p className="cq-ops-page-desc">
            平台 MCP 仅运营配置与发布，用户授权后使用；第一版仅支持 HTTP(S)/SSE 远程连接 + 域名白名单 + SSRF 防护，不开放 stdio/本地命令/IP 直连；凭证只写不回显，不进 DOM/日志/审计详情。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor()}>
              新建平台 MCP
            </Button>
          ) : (
            <Tag>只读角色：不能修改平台 MCP</Tag>
          )}
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </div>
      </div>

      {meta && (
        <Alert
          type="info"
          showIcon
          message="平台 MCP 安全边界"
          description={`${meta.transport_note} 全局域名白名单：${meta.global_allowed_domains.length ? meta.global_allowed_domains.join(', ') : '未配置（可在 profile 配置或 CQ_MCP_ALLOWED_DOMAINS）'}。${meta.credentials_note}`}
          style={{ marginBottom: 16 }}
        />
      )}

      {lastTest && (
        <Alert
          type={lastTest.ok ? 'success' : 'warning'}
          showIcon
          closable
          onClose={() => setLastTest(null)}
          message={`最近一次测试：${lastTest.ok ? '通过' : '未通过'}${lastTest.code ? `（${lastTest.code}）` : ''}`}
          description={`${lastTest.message}${lastTest.status_code ? ` · HTTP ${lastTest.status_code}` : ''}${lastTest.latency_ms != null ? ` · ${lastTest.latency_ms}ms` : ''}`}
          style={{ marginBottom: 16 }}
        />
      )}

      <Card>
        <Space style={{ marginBottom: 12 }} wrap>
          <Select
            allowClear
            placeholder="发布状态"
            style={{ width: 150 }}
            value={statusFilter}
            onChange={(value) => setStatusFilter(value)}
            options={(meta?.listing_statuses || ['draft', 'published', 'paused', 'delisted']).map((value) => ({
              value,
              label: STATUS_LABEL[value] || value,
            }))}
          />
          <Input.Search
            allowClear
            placeholder="名称 / 连接器 / 分类"
            style={{ width: 260 }}
            onSearch={(value) => setKeyword(value)}
            onChange={(event) => {
              if (!event.target.value) setKeyword('')
            }}
          />
        </Space>
        {error ? (
          <ErrorState
            title="平台 MCP 加载失败"
            message={errorMessage(error)}
            onRetry={() => void load()}
          />
        ) : (
          <Table<McpProfile>
            rowKey="profile_id"
            size="middle"
            loading={loading}
            columns={columns}
            dataSource={items}
            scroll={{ x: 1400 }}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="尚未配置平台 MCP；配置需满足 HTTP(S)/SSE + 域名白名单，凭证仅服务端加密保存。"
                />
              ),
            }}
          />
        )}
      </Card>

      <Modal
        open={editorOpen}
        title={editing ? `编辑平台 MCP · ${editing.display_name}` : '新建平台 MCP'}
        onCancel={() => {
          form.setFieldsValue({ headers_json: '', env_json: '' })
          setEditorOpen(false)
        }}
        onOk={() => void saveProfile()}
        confirmLoading={saving}
        width={760}
        destroyOnHidden
      >
        {editorError && (
          <Alert type="error" showIcon message={editorError} style={{ marginBottom: 12 }} />
        )}
        <Form form={form} layout="vertical">
          <Space size={16} wrap>
            <Form.Item label="显示名称" name="display_name" rules={[{ required: true, message: '请输入名称' }]}>
              <Input maxLength={100} style={{ width: 260 }} />
            </Form.Item>
            <Form.Item label="分类" name="category">
              <Input maxLength={64} style={{ width: 180 }} />
            </Form.Item>
          </Space>
          <Form.Item label="简介" name="description">
            <Input.TextArea rows={2} maxLength={1000} />
          </Form.Item>
          <Space size={16} wrap>
            <Form.Item label="传输类型（仅 http/sse）" name="transport_type" rules={[{ required: true }]}>
              <Select
                style={{ width: 150 }}
                disabled={editing?.listing_status === 'published'}
                options={[
                  { value: 'sse', label: 'SSE' },
                  { value: 'http', label: 'HTTP(S)' },
                ]}
              />
            </Form.Item>
            <Form.Item label="认证方式" name="auth_mode" rules={[{ required: true }]}>
              <Select
                style={{ width: 150 }}
                options={[
                  { value: 'none', label: '无认证' },
                  { value: 'header', label: 'Header 凭证' },
                  { value: 'env', label: 'Env 凭证' },
                ]}
              />
            </Form.Item>
          </Space>
          <Form.Item label="端点 URL（http/https，仅域名白名单内）" name="endpoint_url" rules={[{ required: true, message: '请输入端点 URL' }]}>
            <Input placeholder="https://mcp.example.com/sse" />
          </Form.Item>
          <Form.Item label="允许域名（每行一个；与全局白名单取并集）" name="allowed_domains">
            <Input.TextArea rows={2} placeholder="mcp.example.com" />
          </Form.Item>
          <Form.Item label="适用端（消费端不展示 MCP 配置）" name="visible_clients">
            <Checkbox.Group
              options={[
                { value: 'web', label: 'Web' },
                { value: 'miniapp', label: '小程序' },
                { value: 'wechat_channel', label: '微信 AI 渠道' },
              ]}
            />
          </Form.Item>
          <Form.Item label="工具白名单（每行一个；空=默认拒绝全部工具）" name="allowed_tools">
            <Input.TextArea rows={3} placeholder="search_docs" />
          </Form.Item>
          <Space size={16} wrap>
            <Form.Item label="禁止工具（每行一个）" name="denied_tools">
              <Input.TextArea rows={2} style={{ width: 220 }} />
            </Form.Item>
            <Form.Item label="需用户确认工具（每行一个）" name="require_confirm_tools">
              <Input.TextArea rows={2} style={{ width: 220 }} />
            </Form.Item>
            <Form.Item label="超时（秒）" name="timeout_seconds">
              <InputNumber min={1} max={3600} />
            </Form.Item>
            <Form.Item label="每分钟调用上限" name="max_calls_per_minute">
              <InputNumber min={1} max={3600} />
            </Form.Item>
          </Space>
          <Form.Item label="Header 凭证（JSON 对象，仅写入；不回显）" name="headers_json">
            <Input.TextArea rows={2} className="cq-ops-code-input" placeholder='{"Authorization":"Bearer ..."}' autoComplete="off" />
          </Form.Item>
          <Form.Item label="环境变量凭证（JSON 对象，仅写入；不回显）" name="env_json">
            <Input.TextArea rows={2} className="cq-ops-code-input" placeholder='{"API_TOKEN":"..."}' autoComplete="off" />
          </Form.Item>
          <Form.Item label="操作原因（必填，记入审计）" name="reason" rules={[{ required: true, message: '请填写操作原因' }]}>
            <Input maxLength={200} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={credOpen}
        title={`写入凭证 · ${credTarget?.display_name || ''}`}
        onCancel={() => {
          credForm.setFieldsValue({ headers_json: '', env_json: '' })
          setCredOpen(false)
        }}
        onOk={() => void saveCredentials()}
        confirmLoading={credSaving}
        destroyOnHidden
      >
        {credError && (
          <Alert type="error" showIcon message={credError} style={{ marginBottom: 12 }} />
        )}
        <Alert
          type="warning"
          showIcon
          message="凭证只写不回显"
          description="提交后输入框清空，前端不缓存/不写入 localStorage/URL；响应仅返回已配置字段名与更新时间。"
          style={{ marginBottom: 12 }}
        />
        <Form form={credForm} layout="vertical">
          <Form.Item label="Header 凭证（JSON 对象）" name="headers_json">
            <Input.TextArea rows={3} className="cq-ops-code-input" placeholder='{"Authorization":"Bearer ..."}' autoComplete="off" />
          </Form.Item>
          <Form.Item label="环境变量凭证（JSON 对象）" name="env_json">
            <Input.TextArea rows={3} className="cq-ops-code-input" placeholder='{"API_TOKEN":"..."}' autoComplete="off" />
          </Form.Item>
          <Form.Item label="操作原因（必填）" name="reason" rules={[{ required: true, message: '请填写操作原因' }]}>
            <Input maxLength={200} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={detailOpen}
        title={`平台 MCP 详情 · ${detailTarget?.display_name || ''}`}
        footer={null}
        width={760}
        onCancel={() => setDetailOpen(false)}
        destroyOnHidden
      >
        {detailTarget && (
          <Space direction="vertical" style={{ width: '100%' }} size={16}>
            <Descriptions column={2} size="small" bordered>
              <Descriptions.Item label="连接器">{detailTarget.connector_name}</Descriptions.Item>
              <Descriptions.Item label="版本">v{detailTarget.version}</Descriptions.Item>
              <Descriptions.Item label="发布状态">{STATUS_LABEL[detailTarget.listing_status] || detailTarget.listing_status}</Descriptions.Item>
              <Descriptions.Item label="安全状态">{detailTarget.safety_status}</Descriptions.Item>
              <Descriptions.Item label="端点" span={2}>
                <span className="cq-ops-code">{detailTarget.endpoint_url}</span>
              </Descriptions.Item>
              <Descriptions.Item label="发布人/时间" span={2}>
                {detailTarget.published_by || '—'} · {formatDateTime(detailTarget.published_at || '')}
              </Descriptions.Item>
              <Descriptions.Item label="凭证状态" span={2}>
                {detailTarget.credentials?.configured
                  ? `已配置：${(detailTarget.credentials.credential_keys || []).join(', ') || '—'} · ${formatDateTime(detailTarget.credentials.updated_at)}`
                  : '未配置（不回显明文）'}
              </Descriptions.Item>
              {detailTarget.suspended_reason && (
                <Descriptions.Item label="停用原因" span={2}>{detailTarget.suspended_reason}</Descriptions.Item>
              )}
            </Descriptions>
            <Table<McpProfileRevision>
              rowKey="revision_id"
              size="small"
              pagination={{ pageSize: 6, hideOnSinglePage: true }}
              dataSource={revisions}
              columns={[
                { title: '版本', dataIndex: 'version_no', width: 70 },
                { title: '动作', dataIndex: 'action', width: 190 },
                { title: '操作人', dataIndex: 'operator', width: 130 },
                { title: '原因', dataIndex: 'reason' },
                {
                  title: '时间',
                  dataIndex: 'created_at',
                  width: 170,
                  render: (value: string) => formatDateTime(value),
                },
              ]}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无修订记录" /> }}
            />
          </Space>
        )}
      </Modal>
    </div>
  )
}
