import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Form, Input, Modal, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type PaymentChannel } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import OperationHistory, { type OperationHistoryItem } from '../../components/common/OperationHistory'
import PageHeader from '../../components/common/PageHeader'
import RelatedLinks from '../../components/common/RelatedLinks'
import SummaryStrip from '../../components/common/SummaryStrip'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'
import { opsLink } from '../../utils/links'
import { channelLabel } from './billingMeta'

type ConfigState = {
  channel: PaymentChannel
  note: string
  reason: string
  error: string | null
}

type TestResult = {
  ok: boolean
  detail: string
  at: string
  available: boolean
}

function describeChanges(changes: Array<Record<string, unknown>> | undefined): { lines: string[]; raw: string } {
  const lines: string[] = []
  const raw = JSON.stringify(changes ?? [], null, 2)
  for (const change of changes ?? []) {
    if (!change || typeof change !== 'object') continue
    if (change.config_updated) {
      const fields = Array.isArray(change.fields) ? change.fields.map(String) : []
      lines.push(`更新凭据配置字段：${fields.length ? fields.join('、') : '（字段列表为空）'}（配置值不回显）`)
    }
    if (typeof change.enabled === 'boolean') {
      lines.push(`启用状态变更为：${change.enabled ? '已启用' : '未启用'}`)
    }
    for (const key of Object.keys(change)) {
      if (key === 'config_updated' || key === 'fields' || key === 'enabled') continue
      lines.push(`未识别字段变化：${key}`)
    }
  }
  return { lines, raw }
}

/** 支付渠道：列表展示启用 / 可用 / 凭据三类独立状态，下方详情区集中展示配置、操作记录与关联入口。 */
export default function BillingChannelsPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.payment.manage')
  const url = useUrlQuery()
  const selectedKey = url.get('channel', '')

  const [channels, setChannels] = useState<PaymentChannel[]>([])
  const [loaded, setLoaded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [configState, setConfigState] = useState<ConfigState | null>(null)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, TestResult>>({})
  const [form] = Form.useForm()

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listChannels()
      setChannels(res.channels ?? [])
      setLoaded(true)
    } catch (err) {
      setError(errorMessage(err, '支付渠道加载失败'))
      setChannels([])
      setLoaded(false)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const selectedChannel = useMemo(
    () => channels.find((item) => item.channel === selectedKey) || null,
    [channels, selectedKey],
  )

  function selectChannel(channel: string) {
    url.setParams({ channel: channel === selectedKey ? undefined : channel })
  }

  function openConfig(channel: PaymentChannel) {
    form.resetFields()
    setConfigState({ channel, note: '', reason: '', error: null })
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
      const at = new Date().toISOString()
      setTestResults((prev) => ({
        ...prev,
        [channel.channel]: { ok: Boolean(res.ok), detail: res.detail || '', at, available: Boolean(res.available) },
      }))
      if (res.ok) message.success(res.detail || '渠道测试通过')
      else message.warning(res.detail || '渠道暂不可用')
      await load()
    } catch (err) {
      const detail = errorMessage(err, '渠道测试失败')
      setTestResults((prev) => ({
        ...prev,
        [channel.channel]: { ok: false, detail, at: new Date().toISOString(), available: false },
      }))
      message.error(detail)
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

  function unavailableReason(channel: PaymentChannel): string {
    const parts: string[] = []
    if (!channel.enabled) parts.push('渠道未启用')
    if (!channel.config_configured) parts.push('尚未配置凭据')
    if (channel.note) parts.push(channel.note)
    return parts.length ? parts.join('；') : '后端当前未返回可用性说明'
  }

  const columns: ColumnsType<PaymentChannel> = [
    {
      title: '渠道',
      key: 'channel',
      width: 230,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <strong>{channelLabel(record.channel)}</strong>
          <div className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.channel}</span>
          </div>
          <div className="cq-ops-inline-muted">{record.note || '—'}</div>
        </div>
      ),
    },
    {
      title: '启用状态',
      key: 'enabled',
      width: 110,
      render: (_, record) => (
        record.enabled ? <Tag color="green">已启用</Tag> : <Tag>未启用</Tag>
      ),
    },
    {
      title: '可用状态',
      key: 'available',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          {record.available ? <Tag color="blue">当前可用</Tag> : <Tag>不可用</Tag>}
          {!record.available && (
            <span className="cq-ops-inline-muted">{unavailableReason(record)}</span>
          )}
        </div>
      ),
    },
    {
      title: '凭据配置状态',
      key: 'config',
      width: 150,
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
      render: (value: string) => value || '—',
    },
    {
      title: '最近更新',
      key: 'updated',
      width: 180,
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
      width: 170,
      fixed: 'right',
      render: (_, record) => (
        <Space size={6} wrap>
          <Button
            size="small"
            type={record.channel === selectedKey ? 'primary' : 'default'}
            onClick={() => selectChannel(record.channel)}
          >
            {record.channel === selectedKey ? '收起详情' : '查看详情'}
          </Button>
          {canManage && (
            <Button size="small" onClick={() => openConfig(record)}>配置凭据</Button>
          )}
        </Space>
      ),
    },
  ]

  const fields = configState?.channel.schema?.fields ?? []
  const testResult = selectedChannel ? testResults[selectedChannel.channel] : undefined

  const historyItems: OperationHistoryItem[] = useMemo(() => {
    if (!selectedChannel) return []
    return [...(selectedChannel.change_log ?? [])].reverse().map((entry, index) => {
      const described = describeChanges(entry.changes)
      const title = described.lines.length > 0
        ? described.lines.join('；')
        : '渠道配置变更（未识别具体字段）'
      return {
        key: `${entry.at ?? 'entry'}-${index}`,
        time: entry.at,
        title,
        description: (
          <div className="cq-ops-stack-tight">
            {entry.change_note && <span>变更说明：{entry.change_note}</span>}
            <span>操作原因：{entry.reason || '—'}</span>
            <span>操作人：{entry.by || '—'}</span>
            <details>
              <summary className="cq-ops-muted">查看原始变更数据</summary>
              <pre className="cq-ops-code">{described.raw}</pre>
            </details>
          </div>
        ),
      }
    })
  }, [selectedChannel])

  const summary = useMemo(() => ({
    total: channels.length,
    enabled: channels.filter((item) => item.enabled).length,
    available: channels.filter((item) => item.available).length,
    configured: channels.filter((item) => item.config_configured).length,
  }), [channels])

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="支付渠道"
        description="平台支付渠道配置与运行状态：字段 schema 由后端下发，凭据加密存储且只写不回显；启用状态、可用状态、凭据配置状态为三个不同业务概念，分开展示。"
        actions={<Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>}
      />

      <Alert
        type="info"
        showIcon
        title="密钥只写不回显"
        description="配置提交后加密存储，页面与接口不回显明文；变更记录只保留谁在何时改了什么字段，不记录密钥内容；本页与微信登录 provider、微信 AI 渠道配置彼此独立。"
      />

      <SummaryStrip
        loading={loading && !loaded}
        items={[
          { key: 'total', label: '渠道数量', value: loaded ? summary.total : undefined, hint: '当前渠道配置条数', tone: 'primary' },
          { key: 'enabled', label: '已启用', value: loaded ? summary.enabled : undefined, hint: 'enabled = true' },
          { key: 'available', label: '当前可用', value: loaded ? summary.available : undefined, hint: '后端 channel_available 判定', tone: summary.available > 0 ? 'success' : 'default' },
          { key: 'configured', label: '凭据已配置', value: loaded ? summary.configured : undefined, hint: '仅显示是否已配置，不回显内容' },
        ]}
      />

      {error && <Alert type="error" showIcon title={error} />}

      <Table<PaymentChannel>
        rowKey="channel"
        loading={loading}
        columns={columns}
        dataSource={channels}
        pagination={false}
        scroll={{ x: 1200 }}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>暂无支付渠道配置</strong>
              <span>渠道配置数据来自后端渠道表；请确认后端已初始化渠道种子数据。</span>
            </div>
          ),
        }}
      />

      {selectedChannel && (
        <div className="cq-ops-stack">
          <DetailPanel
            title={`渠道详情：${channelLabel(selectedChannel.channel)}`}
            description={(
              <>
                渠道标识 <span className="cq-ops-code">{selectedChannel.channel}</span>
                {' '}· 当前查看来自列表选择（URL 参数 channel）
              </>
            )}
            extra={canManage ? (
              <Space wrap>
                <Button onClick={() => openConfig(selectedChannel)}>配置凭据</Button>
                <Button
                  loading={testing === selectedChannel.channel}
                  onClick={() => void handleTest(selectedChannel)}
                >
                  测试渠道
                </Button>
                {selectedChannel.enabled ? (
                  <SensitiveAction
                    buttonText="停用"
                    danger
                    title={`停用支付渠道：${channelLabel(selectedChannel.channel)}`}
                    description="停用后新支付下单/支付将不可用（已创建的支付交易仍按本地记录处理）。"
                    confirmText="确认停用"
                    onConfirm={(reason) => toggle(selectedChannel, false, reason)}
                  />
                ) : (
                  <Tooltip
                    title={selectedChannel.available ? undefined : '渠道资质未就绪或测试替身开关未开启，后端会拒绝启用'}
                  >
                    <span>
                      <SensitiveAction
                        buttonText="启用"
                        type="primary"
                        disabled={!selectedChannel.available && selectedChannel.channel !== 'mock'}
                        title={`启用支付渠道：${channelLabel(selectedChannel.channel)}`}
                        description="真实渠道须在资质就绪后由后端校验通过方可启用；当前启停只写入本地渠道表，不伪造真实支付。"
                        confirmText="确认启用"
                        onConfirm={(reason) => toggle(selectedChannel, true, reason)}
                      />
                    </span>
                  </Tooltip>
                )}
              </Space>
            ) : (
              <span className="cq-ops-inline-muted">只读（缺少 billing.payment.manage）</span>
            )}
          >
            <div className="cq-ops-stack">
              <Descriptions
                bordered
                size="small"
                column={2}
                items={[
                  { key: 'name', label: '渠道名称', children: channelLabel(selectedChannel.channel) },
                  { key: 'code', label: '渠道标识', children: <span className="cq-ops-code">{selectedChannel.channel}</span> },
                  {
                    key: 'enabled',
                    label: '启用状态',
                    children: selectedChannel.enabled ? <Tag color="green">已启用</Tag> : <Tag>未启用</Tag>,
                  },
                  {
                    key: 'available',
                    label: '可用状态',
                    children: (
                      <Space size={6} wrap>
                        {selectedChannel.available ? <Tag color="blue">当前可用</Tag> : <Tag>不可用</Tag>}
                        {!selectedChannel.available && (
                          <span className="cq-ops-muted">{unavailableReason(selectedChannel)}</span>
                        )}
                      </Space>
                    ),
                  },
                  {
                    key: 'config',
                    label: '凭据配置状态',
                    children: selectedChannel.config_configured
                      ? <Tag color="green">已配置（不回显）</Tag>
                      : <Tag>未配置</Tag>,
                  },
                  { key: 'merchant_scope', label: '商家范围', children: selectedChannel.merchant_scope || '—' },
                  {
                    key: 'pay_methods',
                    label: '支持的支付方式',
                    span: 2,
                    children: (
                      <span className="cq-ops-muted">
                        当前渠道接口未返回独立支付方式字段，仅返回渠道名称与商家范围；具体支付能力以后端渠道实现为准（接口缺口）。
                      </span>
                    ),
                  },
                  {
                    key: 'updated',
                    label: '最近更新',
                    children: `${formatDateTime(selectedChannel.updated_at)} · ${selectedChannel.updated_by || '—'}`,
                  },
                  { key: 'note', label: '说明', children: selectedChannel.note || '—' },
                ]}
              />

              <div className="cq-ops-section-title">配置参数（仅字段名，不展示值）</div>
              {(selectedChannel.schema?.fields ?? []).length > 0 ? (
                <div className="cq-ops-row">
                  {(selectedChannel.schema?.fields ?? []).map((field) => (
                    <Tag key={field} className="cq-ops-code">{field}</Tag>
                  ))}
                  <span className="cq-ops-muted">字段名由后端 schema 下发；提交后整体加密存储，页面不回显任何值。</span>
                </div>
              ) : (
                <div className="cq-ops-muted">
                  该渠道未定义配置字段（schema 为空）；{selectedChannel.config_configured ? '当前已有已配置凭据。' : '当前未配置凭据。'}
                </div>
              )}
            </div>
          </DetailPanel>

          <div className="cq-ops-split">
            <DetailPanel
              title="渠道测试"
              description="测试接口为即时请求，结果来自后端返回；后端未持久化测试历史，刷新页面后无法恢复本次记录。"
            >
              <div className="cq-ops-stack">
                {testResult ? (
                  <Alert
                    type={testResult.ok ? 'success' : 'warning'}
                    showIcon
                    title={testResult.ok ? '本次测试通过' : '本次测试未通过'}
                    description={(
                      <div className="cq-ops-stack-tight">
                        <span>{testResult.detail || '—'}</span>
                        <span className="cq-ops-inline-muted">
                          测试时间：{formatDateTime(testResult.at)} · 接口返回 available={String(testResult.available)}
                        </span>
                      </div>
                    )}
                  />
                ) : (
                  <div className="cq-ops-state-block">
                    <strong>尚未在本次会话测试该渠道</strong>
                    <span>{canManage ? '点击右上角「测试渠道」调用后端测试接口并展示真实返回结果。' : '当前账号缺少 billing.payment.manage 权限，不可执行测试。'}</span>
                  </div>
                )}
                <div className="cq-ops-form-hint">
                  接口缺口：渠道列表接口当前未返回最近测试时间/结果，也没有测试历史查询接口；仅能展示本次操作的即时反馈。
                </div>
              </div>
            </DetailPanel>

            <DetailPanel title="关联业务入口">
              <RelatedLinks
                items={[
                  {
                    key: 'orders',
                    title: '订单管理',
                    description: '按当前渠道筛选订单（订单列表接口支持 channel 精确筛选）',
                    meta: `channel=${selectedChannel.channel}`,
                    onClick: () => navigate(opsLink('/billing/orders', { channel: selectedChannel.channel })),
                  },
                  {
                    key: 'refunds',
                    title: '退款管理',
                    description: '进入退款列表（退款列表接口暂不支持按支付渠道筛选，不伪造渠道筛选效果）',
                    meta: '无渠道筛选参数',
                    onClick: () => navigate(opsLink('/billing/refunds')),
                  },
                ]}
              />
            </DetailPanel>
          </div>

          <DetailPanel
            title={`变更历史（最近 ${(selectedChannel.change_log ?? []).length} 条）`}
            description="来自渠道 change_log，仅保留操作人、时间、原因、说明与变更字段摘要，不含任何凭据明文。"
          >
            <OperationHistory items={historyItems} emptyText="暂无变更记录" />
          </DetailPanel>
        </div>
      )}

      <Modal
        open={Boolean(configState)}
        title={configState ? `配置支付渠道：${channelLabel(configState.channel.channel)}` : '配置支付渠道'}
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
              description="为避免部分覆盖导致密钥缺失，请填写全部字段后一次性提交；已保存的明文不会回显，留空字段不会被提交。变更会写入计费审计与渠道变更记录。"
            />
            <Form form={form} layout="vertical" autoComplete="off">
              {fields.length === 0 && (
                <div className="cq-ops-muted">该渠道未定义配置字段（schema 为空），当前无法通过此表单提交凭据。</div>
              )}
              {fields.map((field) => (
                <Form.Item
                  key={field}
                  label={`${field}（密钥/凭据，只写不回显）`}
                  name={field}
                >
                  <Input.Password autoComplete="new-password" placeholder="输入后提交保存，不会回显" />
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
    </div>
  )
}
