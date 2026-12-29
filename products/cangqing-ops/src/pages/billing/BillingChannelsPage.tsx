import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Drawer, Form, Input, Modal, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type PaymentChannel } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime } from '../../utils/format'

const CHANNEL_LABEL: Record<string, string> = {
  wechat_web: '微信支付（Web）',
  alipay_web: '支付宝（Web）',
  wechat_miniapp: '微信支付（小程序）',
  mock: '测试替身（仅非生产验证）',
}

type ConfigState = {
  channel: PaymentChannel
  values: Record<string, string>
  note: string
  reason: string
  error: string | null
}

export default function BillingChannelsPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.payment.manage')

  const [channels, setChannels] = useState<PaymentChannel[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [configState, setConfigState] = useState<ConfigState | null>(null)
  const [saving, setSaving] = useState(false)
  const [logChannel, setLogChannel] = useState<PaymentChannel | null>(null)
  const [testing, setTesting] = useState<string | null>(null)
  const [form] = Form.useForm()

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listChannels()
      setChannels(res.channels ?? [])
    } catch (err) {
      setError(errorMessage(err, '支付渠道加载失败'))
      setChannels([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  function openConfig(channel: PaymentChannel) {
    setConfigState({
      channel,
      values: {},
      note: '',
      reason: '',
      error: null,
    })
    form.resetFields()
  }

  async function submitConfig() {
    if (!configState) return
    const reason = configState.reason.trim()
    if (!reason) {
      setConfigState({ ...configState, error: '请填写操作原因（将记入计费审计）' })
      return
    }
    const fields = configState.channel.schema?.fields ?? []
    const config: Record<string, string> = {}
    for (const field of fields) {
      const value = String(form.getFieldValue(field) ?? '').trim()
      if (value) config[field] = value
    }
    if (Object.keys(config).length === 0) {
      setConfigState({ ...configState, error: '请至少填写一个配置字段；提交会整体替换已保存的配置' })
      return
    }
    setSaving(true)
    setConfigState({ ...configState, error: null })
    try {
      await billingOpsApi.updateChannel(
        configState.channel.channel,
        { config, change_note: configState.note.trim() },
        reason,
      )
      message.success('渠道配置已保存（加密存储，不回显明文）')
      setConfigState(null)
      await load()
    } catch (err) {
      setConfigState((prev) => (prev ? { ...prev, error: errorMessage(err, '配置保存失败') } : prev))
    } finally {
      setSaving(false)
    }
  }

  async function handleTest(channel: PaymentChannel) {
    setTesting(channel.channel)
    try {
      const res = await billingOpsApi.testChannel(channel.channel)
      if (res.ok) {
        message.success(res.detail || '渠道测试通过')
      } else {
        message.warning(res.detail || '渠道暂不可用')
      }
      await load()
    } catch (err) {
      message.error(errorMessage(err, '渠道测试失败'))
    } finally {
      setTesting(null)
    }
  }

  async function toggle(channel: PaymentChannel, enabled: boolean, reason: string) {
    try {
      if (enabled) {
        await billingOpsApi.enableChannel(channel.channel, reason)
        message.success('渠道已启用')
      } else {
        await billingOpsApi.disableChannel(channel.channel, reason)
        message.success('渠道已停用')
      }
      await load()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
      throw err
    }
  }

  const columns: ColumnsType<PaymentChannel> = [
    {
      title: '渠道',
      key: 'channel',
      width: 220,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <strong>{CHANNEL_LABEL[record.channel] ?? record.name}</strong>
          <div className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.channel}</span>
          </div>
          <div className="cq-ops-inline-muted">{record.note}</div>
        </div>
      ),
    },
    {
      title: '启用状态',
      key: 'enabled',
      width: 130,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          {record.enabled ? <Tag color="green">已启用</Tag> : <Tag>未启用</Tag>}
          {record.available ? <Tag color="blue">当前可用</Tag> : <Tag>不可用</Tag>}
        </div>
      ),
    },
    {
      title: '密钥/凭据配置',
      key: 'config',
      width: 160,
      render: (_, record) => (
        record.config_configured
          ? <Tag color="green">已配置（不回显）</Tag>
          : <Tag>未配置</Tag>
      ),
    },
    {
      title: '商家范围',
      dataIndex: 'merchant_scope',
      key: 'merchant_scope',
      width: 110,
    },
    {
      title: '最近更新',
      key: 'updated',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{formatDateTime(record.updated_at)}</span>
          <span className="cq-ops-inline-muted">{record.updated_by || '—'}</span>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 280,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读（缺少 billing.payment.manage）</span>
        return (
          <Space size={6} wrap className="cq-ops-table-actions">
            <Button size="small" onClick={() => openConfig(record)}>配置</Button>
            <Button size="small" onClick={() => setLogChannel(record)}>变更记录</Button>
            <Button
              size="small"
              loading={testing === record.channel}
              onClick={() => void handleTest(record)}
            >
              测试
            </Button>
            {record.enabled ? (
              <SensitiveAction
                buttonText="停用"
                size="small"
                danger
                title={`停用支付渠道：${CHANNEL_LABEL[record.channel] ?? record.channel}`}
                description="停用后新支付下单/支付将不可用（已创建的支付交易仍按本地记录处理）。"
                confirmText="确认停用"
                onConfirm={(reason) => toggle(record, false, reason)}
              />
            ) : (
              <Tooltip
                title={record.available ? undefined : '渠道资质未就绪或测试替身开关未开启，后端会拒绝启用'}
              >
                <span>
                  <SensitiveAction
                    buttonText="启用"
                    size="small"
                    type="primary"
                    disabled={!record.available && record.channel !== 'mock'}
                    title={`启用支付渠道：${CHANNEL_LABEL[record.channel] ?? record.channel}`}
                    description="真实渠道须在资质就绪后由后端校验通过方可启用；当前启停只写入本地渠道表，不伪造真实支付。"
                    confirmText="确认启用"
                    onConfirm={(reason) => toggle(record, true, reason)}
                  />
                </span>
              </Tooltip>
            )}
          </Space>
        )
      },
    },
  ]

  const fields = configState?.channel.schema?.fields ?? []

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>支付渠道</h2>
          <p className="cq-ops-page-desc">
            平台支付渠道配置：字段 schema 由后端下发，密钥类凭据提交后加密存储且只写不回显；真实支付渠道资质（M-03）
            未就绪时不可启用，测试替身仅在非生产验证时通过环境变量 + 启用开关同时生效。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <Alert
        type="info"
        showIcon
        title="密钥只写不回显"
        description="渠道配置提交后经加密存储，页面与接口不回显密钥明文；变更记录只保留谁在何时改了什么字段，不记录密钥内容。与微信登录 provider、微信 AI 渠道配置彼此独立。"
      />
      {error && <Alert type="error" showIcon title={error} />}

      <Table<PaymentChannel>
        rowKey="channel"
        loading={loading}
        columns={columns}
        dataSource={channels}
        pagination={false}
        scroll={{ x: 1200 }}
      />

      <Modal
        open={Boolean(configState)}
        title={configState ? `配置支付渠道：${CHANNEL_LABEL[configState.channel.channel] ?? configState.channel.channel}` : '配置支付渠道'}
        okText="保存配置"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => { if (!saving) setConfigState(null) }}
        onOk={() => void submitConfig()}
        destroyOnHidden
      >
        {configState && (
          <div className="cq-ops-stack">
            {configState.error && <Alert type="error" showIcon title={configState.error} />}
            <Alert
              type="warning"
              showIcon
              title="提交将整体替换该渠道已保存的配置"
              description="为避免部分覆盖导致密钥缺失，请填写全部字段后一次性提交；已保存的明文不会回显，留空字段不会被提交。"
            />
            <Form form={form} layout="vertical">
              {fields.length === 0 && (
                <div className="cq-ops-muted">该渠道未定义配置字段（schema 为空）。</div>
              )}
              {fields.map((field) => (
                <Form.Item
                  key={field}
                  label={`${field}（密钥/凭据，只写不回显）`}
                  name={field}
                >
                  <Input.Password autoComplete="off" placeholder="输入后提交保存，不会回显" />
                </Form.Item>
              ))}
              <Form.Item label="变更说明（可选）">
                <Input
                  maxLength={200}
                  value={configState.note}
                  onChange={(event) => setConfigState({ ...configState, note: event.target.value })}
                  placeholder="例如：初始化测试环境凭据"
                />
              </Form.Item>
              <Form.Item label="操作原因（必填，将记入计费审计）">
                <Input.TextArea
                  rows={2}
                  maxLength={500}
                  value={configState.reason}
                  onChange={(event) => setConfigState({ ...configState, reason: event.target.value })}
                  placeholder="例如：渠道资质审核通过后配置凭据"
                />
              </Form.Item>
            </Form>
          </div>
        )}
      </Modal>

      <Drawer
        open={Boolean(logChannel)}
        title={logChannel ? `变更记录：${CHANNEL_LABEL[logChannel.channel] ?? logChannel.channel}` : '变更记录'}
        width={560}
        onClose={() => setLogChannel(null)}
        destroyOnHidden
      >
        {logChannel && (
          <div className="cq-ops-stack">
            {(logChannel.change_log ?? []).length === 0 && (
              <div className="cq-ops-muted">暂无变更记录。</div>
            )}
            {[...(logChannel.change_log ?? [])].reverse().map((entry, index) => (
              <div key={`${entry.at ?? 'entry'}-${index}`} className="cq-ops-provider-card">
                <div className="cq-ops-provider-card-body">
                  <div className="cq-ops-provider-card-name">
                    {formatDateTime(entry.at)} · {entry.by || '—'}
                  </div>
                  {entry.change_note && (
                    <div className="cq-ops-provider-card-desc">{entry.change_note}</div>
                  )}
                  {entry.reason && (
                    <div className="cq-ops-muted">原因：{entry.reason}</div>
                  )}
                  <pre className="cq-ops-code">
                    {JSON.stringify(entry.changes ?? [], null, 2)}
                  </pre>
                </div>
              </div>
            ))}
          </div>
        )}
      </Drawer>
    </div>
  )
}
