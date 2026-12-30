import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Empty,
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
import {
  wechatChannelsApi,
  type WechatChannel,
  type WechatChannelMeta,
  type WechatChannelStatusSummary,
  type WechatChannelTestResult,
} from '../../api/wechatChannels'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

type ChannelFormValues = {
  name: string
  provider_id?: string
  app_id: string
  app_secret?: string
  token?: string
  aes_key?: string
  reason: string
}

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  enabled: '已启用',
  disabled: '已停用',
}

function availabilityTag(record: WechatChannel) {
  if (record.status === 'enabled' && record.available) {
    return <Tag color="green">已启用 · 可用</Tag>
  }
  if (record.status === 'enabled') {
    return <Tag color="orange">已启用 · 待资质不可用</Tag>
  }
  if (record.status === 'disabled') return <Tag>已停用</Tag>
  return <Tag>草稿</Tag>
}

export default function WechatChannelsPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.channel.manage')
  const [items, setItems] = useState<WechatChannel[]>([])
  const [meta, setMeta] = useState<WechatChannelMeta | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<WechatChannel | null>(null)
  const [saving, setSaving] = useState(false)
  const [editorError, setEditorError] = useState<string | null>(null)
  const [lastTest, setLastTest] = useState<WechatChannelTestResult | null>(null)
  const [summaryOpen, setSummaryOpen] = useState(false)
  const [summary, setSummary] = useState<WechatChannelStatusSummary | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<WechatChannel | null>(null)
  const [form] = Form.useForm<ChannelFormValues>()

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [metaResult, listResult] = await Promise.all([
        wechatChannelsApi.meta(signal),
        wechatChannelsApi.list(
          { status: statusFilter, q: keyword.trim() || undefined },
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

  function openEditor(record?: WechatChannel) {
    setEditing(record ?? null)
    setEditorError(null)
    form.resetFields()
    if (record) {
      form.setFieldsValue({
        name: record.name,
        provider_id: record.provider_id,
        app_id: record.app_id,
        app_secret: '',
        token: '',
        aes_key: '',
        reason: '',
      })
    } else {
      form.setFieldsValue({
        name: '',
        provider_id: '',
        app_id: '',
        app_secret: '',
        token: '',
        aes_key: '',
        reason: '',
      })
    }
    setEditorOpen(true)
  }

  async function saveChannel() {
    const reason = String(form.getFieldValue('reason') ?? '').trim()
    if (!reason) {
      setEditorError('请填写操作原因（将记入审计）')
      return
    }
    let values: ChannelFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const credentials: Record<string, string> = {}
    if (values.app_secret?.trim()) credentials.app_secret = values.app_secret.trim()
    if (values.token?.trim()) credentials.token = values.token.trim()
    if (values.aes_key?.trim()) credentials.aes_key = values.aes_key.trim()
    const hasCreds = Object.keys(credentials).length > 0
    setSaving(true)
    setEditorError(null)
    try {
      if (editing) {
        const payload: Record<string, unknown> = {
          name: values.name.trim(),
          provider_id: values.provider_id?.trim() || '',
        }
        if (values.app_id !== editing.app_id && editing.status === 'draft') {
          payload.app_id = values.app_id.trim()
        }
        if (hasCreds) payload.credentials = credentials
        await wechatChannelsApi.update(editing.channel_id, payload, reason)
        message.success('渠道配置已更新')
      } else {
        await wechatChannelsApi.create(
          {
            name: values.name.trim(),
            provider_id: values.provider_id?.trim() || '',
            app_id: values.app_id.trim(),
            ...(hasCreds ? { credentials } : {}),
          },
          reason,
        )
        message.success('微信渠道已创建（草稿）')
      }
      form.setFieldsValue({ app_secret: '', token: '', aes_key: '' })
      setEditorOpen(false)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存微信渠道配置失败'))
    } finally {
      setSaving(false)
    }
  }

  async function openSummary(record: WechatChannel) {
    setSummaryOpen(true)
    setSummary(null)
    try {
      const result = await wechatChannelsApi.statusSummary(record.channel_id)
      setSummary(result)
    } catch (err) {
      message.error(errorMessage(err, '加载状态摘要失败'))
      setSummaryOpen(false)
    }
  }

  async function openDetail(record: WechatChannel) {
    setDetailOpen(true)
    setDetail(record)
    try {
      const result = await wechatChannelsApi.detail(record.channel_id)
      setDetail(result.channel)
    } catch (err) {
      message.error(errorMessage(err, '加载渠道详情失败'))
    }
  }

  const columns: ColumnsType<WechatChannel> = [
    {
      title: '渠道',
      dataIndex: 'name',
      width: 220,
      render: (value: string, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <strong>{value}</strong>
          <span className="cq-ops-inline-muted">
            {record.channel_type} · AppID {record.app_id}
          </span>
        </div>
      ),
    },
    {
      title: '凭证（只写不回显）',
      key: 'credentials',
      width: 190,
      render: (_, record) => {
        const creds = record.credentials
        const configured = [
          creds.app_secret ? 'AppSecret' : '',
          creds.token ? 'Token' : '',
          creds.aes_key ? 'AesKey' : '',
        ].filter(Boolean)
        return (
          <div className="cq-ops-stack cq-ops-stack-tight">
            {configured.length ? (
              <span>{configured.join(' / ')} 已配置</span>
            ) : (
              <Tag>未配置</Tag>
            )}
            <span className="cq-ops-inline-muted">
              {configured.length ? formatDateTime(creds.updated_at) : ''}
            </span>
          </div>
        )
      },
    },
    {
      title: '回调地址（只读）',
      dataIndex: 'callback_url',
      width: 260,
      render: (value: string) => (
        <Tooltip title={value}>
          <span className="cq-ops-code">{value}</span>
        </Tooltip>
      ),
    },
    {
      title: '状态 / 可用性',
      key: 'status',
      width: 180,
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          {availabilityTag(record)}
          {record.status === 'enabled' && !record.qualification_ready && (
            <span className="cq-ops-inline-muted">M-08 资质未确认：仅内部配置/测试可用</span>
          )}
          <span className="cq-ops-inline-muted">v{record.version}</span>
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 430,
      render: (_, record) => (
        <div className="cq-ops-table-actions">
          <Button size="small" onClick={() => void openDetail(record)}>
            详情
          </Button>
          {canManage && (
            <>
              <SensitiveAction
                buttonText="测试"
                title={`渠道自检 · ${record.name}`}
                description="服务端校验配置完整性与回调签名算法（本地自检，不声称真实微信连通性）；资质未就绪时如实说明不可用。"
                impact="仅写测试结果与审计，不改配置。"
                size="small"
                onConfirm={async (reason) => {
                  const result = await wechatChannelsApi.test(record.channel_id, reason)
                  setLastTest(result)
                  if (result.ok) message.success(result.message)
                  else message.warning(result.message)
                }}
              />
              <Button size="small" onClick={() => openEditor(record)}>
                编辑
              </Button>
              {record.status !== 'enabled' && (
                <SensitiveAction
                  buttonText="启用"
                  title={`启用微信渠道 · ${record.name}`}
                  description="启用前需配置 AppID、AppSecret 与 Token；启用需二次验证与原因。"
                  impact="启用后回调可按验签进入处理；M-08 资质未确认时可用性仍显示不可用。"
                  size="small"
                  disabled={!record.credentials.app_secret || !record.credentials.token}
                  onConfirm={async (reason) => {
                    await wechatChannelsApi.enable(record.channel_id, reason)
                    message.success('已启用')
                    await load()
                  }}
                />
              )}
              {record.status === 'enabled' && (
                <SensitiveAction
                  buttonText="停用"
                  title={`停用微信渠道 · ${record.name}`}
                  description="停用后回调拒绝执行 AI，已有绑定保留但停止入站处理。"
                  danger
                  size="small"
                  onConfirm={async (reason) => {
                    await wechatChannelsApi.disable(record.channel_id, reason)
                    message.success('已停用')
                    await load()
                  }}
                />
              )}
              <Button size="small" onClick={() => void openSummary(record)}>
                状态摘要
              </Button>
              {record.status === 'draft' && (
                <SensitiveAction
                  buttonText="删除"
                  title={`删除微信渠道 · ${record.name}`}
                  description="仅草稿且无活跃绑定时可删除；需二次验证与原因。"
                  danger
                  size="small"
                  onConfirm={async (reason) => {
                    await wechatChannelsApi.remove(record.channel_id, reason)
                    message.success('已删除')
                    await load()
                  }}
                />
              )}
            </>
          )}
          {!canManage && (
            <Button size="small" onClick={() => void openSummary(record)}>
              状态摘要
            </Button>
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>微信渠道</h2>
          <p className="cq-ops-page-desc">
            微信 AI 渠道（首版公众号）配置、测试与回调状态摘要；与微信登录、微信支付严格分离（独立表/接口/权限/凭证）。凭证密文只写不回显，摘要不含消息正文与完整 OpenID。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor()}>
              新建微信渠道
            </Button>
          ) : (
            <Tag>只读角色：不能修改微信渠道</Tag>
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
          message="渠道资质与分离说明"
          description={`${meta.qualification_note} ${meta.separation_note} 回调路径模板：${meta.callback_path_template}`}
          style={{ marginBottom: 16 }}
        />
      )}

      {lastTest && (
        <Alert
          type={lastTest.ok ? 'success' : 'warning'}
          showIcon
          closable
          onClose={() => setLastTest(null)}
          message={`最近一次测试：${lastTest.ok ? '自检通过' : '未通过'} · ${lastTest.scope}`}
          description={`${lastTest.message} 可用性：${lastTest.available ? '可用' : `不可用（${lastTest.unavailable_reason}）`}`}
          style={{ marginBottom: 16 }}
        />
      )}

      <Card>
        <Space style={{ marginBottom: 12 }} wrap>
          <Select
            allowClear
            placeholder="渠道状态"
            style={{ width: 150 }}
            value={statusFilter}
            onChange={(value) => setStatusFilter(value)}
            options={(meta?.statuses || ['draft', 'enabled', 'disabled']).map((value) => ({
              value,
              label: STATUS_LABEL[value] || value,
            }))}
          />
          <Input.Search
            allowClear
            placeholder="名称 / AppID"
            style={{ width: 260 }}
            onSearch={(value) => setKeyword(value)}
            onChange={(event) => {
              if (!event.target.value) setKeyword('')
            }}
          />
        </Space>
        {error ? (
          <ErrorState
            title="微信渠道加载失败"
            message={errorMessage(error)}
            onRetry={() => void load()}
          />
        ) : (
          <Table<WechatChannel>
            rowKey="channel_id"
            size="middle"
            loading={loading}
            columns={columns}
            dataSource={items}
            scroll={{ x: 1320 }}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="尚未配置微信 AI 渠道；资质未确认前仅支持内部配置与本地回调自检，不宣称已上线。"
                />
              ),
            }}
          />
        )}
      </Card>

      <Modal
        open={editorOpen}
        title={editing ? `编辑微信渠道 · ${editing.name}` : '新建微信渠道'}
        onCancel={() => {
          form.setFieldsValue({ app_secret: '', token: '', aes_key: '' })
          setEditorOpen(false)
        }}
        onOk={() => void saveChannel()}
        confirmLoading={saving}
        width={640}
        destroyOnHidden
      >
        {editorError && (
          <Alert type="error" showIcon message={editorError} style={{ marginBottom: 12 }} />
        )}
        <Alert
          type="warning"
          showIcon
          message="凭证只写不回显"
          description="AppSecret / Token / AesKey 提交后加密保存，接口只返回「已配置」与更新时间/操作人；留空表示保持不变，输入框提交后清空。"
          style={{ marginBottom: 12 }}
        />
        <Form form={form} layout="vertical">
          <Form.Item label="渠道名称" name="name" rules={[{ required: true, message: '请输入渠道名称' }]}>
            <Input maxLength={100} />
          </Form.Item>
          <Form.Item label="AppID（公众号）" name="app_id" rules={[{ required: true, message: '请输入 AppID' }]}>
            <Input maxLength={64} />
          </Form.Item>
          <Form.Item label="Provider ID（可选，内部标识）" name="provider_id">
            <Input maxLength={64} />
          </Form.Item>
          <Form.Item label="AppSecret（仅写入）" name="app_secret">
            <Input.Password autoComplete="new-password" placeholder={editing?.credentials.app_secret ? '已配置（留空保持不变）' : ''} />
          </Form.Item>
          <Form.Item label="Token（回调验签，仅写入）" name="token">
            <Input.Password autoComplete="new-password" placeholder={editing?.credentials.token ? '已配置（留空保持不变）' : ''} />
          </Form.Item>
          <Form.Item label="EncodingAESKey（可选，仅写入）" name="aes_key">
            <Input.Password autoComplete="new-password" placeholder={editing?.credentials.aes_key ? '已配置（留空保持不变）' : ''} />
          </Form.Item>
          <Form.Item label="操作原因（必填，记入审计）" name="reason" rules={[{ required: true, message: '请填写操作原因' }]}>
            <Input maxLength={200} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={summaryOpen}
        title="渠道状态摘要（仅聚合，不含消息正文/完整 OpenID）"
        footer={null}
        width={640}
        onCancel={() => setSummaryOpen(false)}
        destroyOnHidden
      >
        {summary ? (
          <Descriptions column={1} size="small" bordered>
            <Descriptions.Item label="可用性">
              {summary.available ? '可用' : `不可用（${summary.unavailable_reason}）`}
            </Descriptions.Item>
            <Descriptions.Item label="活跃绑定数">{summary.active_bindings}</Descriptions.Item>
            <Descriptions.Item label="入站总数">{summary.inbound_total}</Descriptions.Item>
            <Descriptions.Item label="按状态">
              {Object.keys(summary.inbound_by_status).length
                ? Object.entries(summary.inbound_by_status).map(([key, value]) => `${key}: ${value}`).join(' / ')
                : '暂无'}
            </Descriptions.Item>
            <Descriptions.Item label="按消息类型">
              {Object.keys(summary.inbound_by_msg_type).length
                ? Object.entries(summary.inbound_by_msg_type).map(([key, value]) => `${key}: ${value}`).join(' / ')
                : '暂无'}
            </Descriptions.Item>
            <Descriptions.Item label="最近入站时间">{formatDateTime(summary.last_inbound_at)}</Descriptions.Item>
            <Descriptions.Item label="出站 Outbox 状态">
              {Object.keys(summary.outbox_by_status).length
                ? Object.entries(summary.outbox_by_status).map(([key, value]) => `${key}: ${value}`).join(' / ')
                : '暂无'}
            </Descriptions.Item>
            <Descriptions.Item label="说明">{summary.note}</Descriptions.Item>
          </Descriptions>
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="正在加载状态摘要…" />
        )}
      </Modal>

      <Modal
        open={detailOpen}
        title={`渠道详情 · ${detail?.name || ''}`}
        footer={null}
        width={720}
        onCancel={() => setDetailOpen(false)}
        destroyOnHidden
      >
        {detail && (
          <Space direction="vertical" style={{ width: '100%' }} size={16}>
            <Descriptions column={2} size="small" bordered>
              <Descriptions.Item label="AppID">{detail.app_id}</Descriptions.Item>
              <Descriptions.Item label="状态">{STATUS_LABEL[detail.status] || detail.status}</Descriptions.Item>
              <Descriptions.Item label="回调地址" span={2}>
                <span className="cq-ops-code">{detail.callback_url}</span>
              </Descriptions.Item>
              <Descriptions.Item label="凭证配置" span={2}>
                {detail.credentials.app_secret ? 'AppSecret 已配置；' : 'AppSecret 未配置；'}
                {detail.credentials.token ? 'Token 已配置；' : 'Token 未配置；'}
                {detail.credentials.aes_key ? 'AesKey 已配置' : 'AesKey 未配置'}
              </Descriptions.Item>
              <Descriptions.Item label="更新时间" span={2}>
                {formatDateTime(detail.credentials.updated_at)} · {detail.credentials.updated_by || '—'}
              </Descriptions.Item>
            </Descriptions>
            <Table
              rowKey="audit_id"
              size="small"
              pagination={{ pageSize: 6, hideOnSinglePage: true }}
              dataSource={detail.changes || []}
              columns={[
                { title: '动作', dataIndex: 'action', width: 200 },
                { title: '操作人', dataIndex: 'operator', width: 130 },
                { title: '原因', dataIndex: 'reason' },
                {
                  title: '时间',
                  dataIndex: 'created_at',
                  width: 170,
                  render: (value: string) => formatDateTime(value),
                },
              ]}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无变更记录" /> }}
            />
          </Space>
        )}
      </Modal>
    </div>
  )
}
