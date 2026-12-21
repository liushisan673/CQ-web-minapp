import { useEffect, useState } from 'react'
import { ApiOutlined, RobotOutlined, SettingOutlined } from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { QRCodeSVG } from 'qrcode.react'
import { api } from '../api'
import type {
  ChannelAccount,
  ChannelConnectPayload,
  ChannelInfo,
  Employee,
  ProjectInfo,
  SetupField,
} from '../types'

type EnterprisePlatform = 'wecom' | 'feishu' | 'dingtalk'

const ENTERPRISE_CREDENTIAL_FIELDS: Record<EnterprisePlatform, string[]> = {
  wecom: ['corp_id', 'app_secret', 'agent_id', 'callback_token', 'encoding_aes_key'],
  feishu: ['app_id', 'app_secret', 'domain'],
  dingtalk: ['client_id', 'client_secret'],
}

const ENTERPRISE_PLATFORM_LABELS: Record<EnterprisePlatform, string> = {
  wecom: '企业微信',
  feishu: '飞书',
  dingtalk: '钉钉',
}

function isEnterprisePlatform(name: string): name is EnterprisePlatform {
  return name === 'wecom' || name === 'feishu' || name === 'dingtalk'
}

const WECOM_CALLBACK_PATH = '/api/channels/wecom/callback'

function defaultCallbackUrl(): string {
  return `${window.location.origin}${WECOM_CALLBACK_PATH}`
}

function fieldControl(field: SetupField, projects: ProjectInfo[] = []) {
  if (field.name === 'project_id') {
    return (
      <Select
        showSearch
        optionFilterProp="label"
        placeholder="选择工作区"
        options={projects.map((item) => ({
          value: item.id,
          label: `${item.name}（${item.id.slice(0, 8)}）`,
        }))}
      />
    )
  }
  if (field.type === 'secret') {
    return <Input.Password placeholder={field.placeholder ?? ''} autoComplete="new-password" />
  }
  if (field.type === 'number') {
    return <InputNumber style={{ width: '100%' }} placeholder={field.placeholder ?? ''} />
  }
  if (field.type === 'boolean') {
    return <Switch />
  }
  return <Input placeholder={field.placeholder ?? ''} />
}

export default function ChannelsPage({
  canManage = true,
  canDepartmentManage = false,
  canLegacyManage,
  onGoRobotsApps,
}: {
  canManage?: boolean
  canDepartmentManage?: boolean
  canLegacyManage?: boolean
  onGoRobotsApps?: () => void
}) {
  const { message } = App.useApp()
  const legacyManage = canLegacyManage ?? (canManage || canDepartmentManage)
  const [channels, setChannels] = useState<ChannelInfo[]>([])
  const [accounts, setAccounts] = useState<ChannelAccount[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [editing, setEditing] = useState<ChannelInfo | null>(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const [configChannel, setConfigChannel] = useState<ChannelInfo | null>(null)
  const [configSaving, setConfigSaving] = useState(false)
  const [configForm] = Form.useForm()
  const [connectChannel, setConnectChannel] = useState<ChannelInfo | null>(null)
  const [connect, setConnect] = useState<ChannelConnectPayload | null>(null)
  const [connectBusy, setConnectBusy] = useState(false)
  const [connectError, setConnectError] = useState<string | null>(null)
  const [verifyCode, setVerifyCode] = useState('')
  const [domain, setDomain] = useState<'feishu' | 'lark'>('feishu')

  async function load() {
    setLoading(true)
    try {
      const [result, employeeResult, projectResult] = await Promise.all([
        api.channels(),
        api.employees().catch(() => ({ items: [] as Employee[] })),
        api.projects().catch(() => ({ items: [] as ProjectInfo[] })),
      ])
      setChannels(result.channels)
      setAccounts(result.accounts ?? [])
      setEmployees(employeeResult.items)
      setProjects(projectResult.items)
    } catch (error) {
      message.error(`加载渠道失败：${(error as Error).message}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  async function toggle(channel: ChannelInfo, enabled: boolean) {
    try {
      await api.updateChannel(channel.name, { enabled })
      message.success(`${channel.display_name} 已${enabled ? '启用' : '停用'}`)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function openQrConnect(channel: ChannelInfo) {
    setConnectChannel(channel)
    setConnect(null)
    setConnectError(null)
    setVerifyCode('')
    setDomain('feishu')
    void startConnect(channel)
  }

  async function startConnect(channel: ChannelInfo, force = false) {
    setConnectBusy(true)
    setConnectError(null)
    try {
      const payload = await api.startChannelConnect(channel.name, {
        force,
        domain: channel.name === 'feishu' ? domain : undefined,
      })
      setConnect(payload)
      if (payload.status === 'succeeded') {
        message.success(payload.message || `${channel.display_name} 已连接`)
        await load()
      }
    } catch (error) {
      setConnectError((error as Error).message)
    } finally {
      setConnectBusy(false)
    }
  }

  async function pollConnect(sessionId: string, code?: string) {
    if (!connectChannel) return
    setConnectBusy(true)
    try {
      const payload = await api.pollChannelConnect(connectChannel.name, sessionId, code)
      setConnect((prev) => ({
        ...(prev ?? payload),
        ...payload,
        qr_url: payload.qr_url ?? prev?.qr_url,
        challenge: payload.challenge,
      }))
      if (payload.status === 'succeeded') {
        message.success(payload.message || `${connectChannel.display_name} 已连接`)
        setVerifyCode('')
        await load()
      }
    } catch (error) {
      setConnectError((error as Error).message)
    } finally {
      setConnectBusy(false)
    }
  }

  useEffect(() => {
    if (!connectChannel || !connect?.session_id || connect.status !== 'pending' || connect.challenge) return
    const sessionId = connect.session_id
    const timer = window.setInterval(() => {
      void pollConnect(sessionId)
    }, Math.max(2000, connect.interval_ms ?? 2000))
    return () => window.clearInterval(timer)
  }, [connectChannel?.name, connect?.session_id, connect?.status, connect?.challenge])

  async function cancelConnect() {
    if (connectChannel && connect?.session_id) {
      try {
        await api.cancelChannelConnect(connectChannel.name, connect.session_id)
      } catch {
        /* 忽略取消失败 */
      }
    }
    setConnectChannel(null)
    setConnect(null)
    setConnectError(null)
  }

  function enterpriseAppAccount(platform: EnterprisePlatform) {
    return accounts.find(
      (item) => item.channel_name === platform && item.mode === 'app'
        && (item.scope || 'company') === 'company',
    ) ?? accounts.find((item) => item.channel_name === platform && item.mode === 'app')
  }

  function openEnterpriseConfig(channel: ChannelInfo) {
    if (!isEnterprisePlatform(channel.name)) return
    const account = enterpriseAppAccount(channel.name)
    setConfigChannel(channel)
    configForm.resetFields()
    configForm.setFieldsValue({
      enabled: account?.enabled ?? true,
      ...(channel.name === 'wecom'
        ? {
          employee_id: account?.employee_id || undefined,
          callback_url: String(
            (account?.extra ?? {}).callback_url || defaultCallbackUrl(),
          ),
        }
        : {}),
    })
  }

  async function saveEnterpriseConfig() {
    if (!configChannel || !isEnterprisePlatform(configChannel.name)) return
    const platform = configChannel.name
    const values = await configForm.validateFields()
    const fieldNames = ENTERPRISE_CREDENTIAL_FIELDS[platform]
    const credentials = Object.fromEntries(
      Object.entries(values).filter(
        ([key, value]) => fieldNames.includes(key)
          && value !== undefined && value !== null && value !== '',
      ),
    )
    const account = enterpriseAppAccount(platform)
    const extra = { ...(account?.extra ?? {}) }
    if (platform === 'wecom') {
      const callbackUrl = String(values.callback_url || '').trim()
      if (callbackUrl) extra.callback_url = callbackUrl
    }
    setConfigSaving(true)
    try {
      if (account) {
        await api.updateChannelAccount(account.id, {
          enabled: values.enabled,
          extra,
          ...(platform === 'wecom' ? { employee_id: values.employee_id || '' } : {}),
          ...(Object.keys(credentials).length ? { credentials } : {}),
        })
      } else {
        await api.createChannelAccount({
          channel_name: platform,
          label: `${ENTERPRISE_PLATFORM_LABELS[platform]}自建应用`,
          mode: 'app',
          scope: 'company',
          employee_id: platform === 'wecom' ? (values.employee_id || '') : '',
          enabled: values.enabled ?? true,
          credentials,
          extra,
        })
      }
      message.success(`${ENTERPRISE_PLATFORM_LABELS[platform]}企业配置已保存`)
      setConfigChannel(null)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setConfigSaving(false)
    }
  }

  function openConfig(channel: ChannelInfo) {
    setEditing(channel)
    form.resetFields()
    const current = channel.public_config ?? {}
    const initial: Record<string, string> = {}
    if (channel.name !== 'web' && current.employee_id) {
      initial.employee_id = current.employee_id
    }
    if (
      channel.setup.fields.some((field) => field.name === 'project_id')
      && current.project_id
    ) {
      initial.project_id = current.project_id
    }
    if (Object.keys(initial).length > 0) form.setFieldsValue(initial)
  }

  async function saveConfig() {
    if (!editing) return
    const values = await form.validateFields()
    const credentials = Object.fromEntries(
      Object.entries(values).filter(
        ([, value]) => value !== undefined && value !== null && value !== '',
      ),
    )
    setSaving(true)
    try {
      const body: { enabled: boolean; credentials?: Record<string, unknown> } = {
        enabled: editing.enabled,
      }
      if (Object.keys(credentials).length > 0) body.credentials = credentials
      await api.updateChannel(editing.name, body)
      message.success('渠道配置已保存')
      setEditing(null)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSaving(false)
    }
  }

  async function clearCredentials() {
    if (!editing) return
    setSaving(true)
    try {
      await api.updateChannel(editing.name, {
        enabled: editing.enabled,
        credentials: {},
      })
      message.success('渠道凭据已清除')
      setEditing(null)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSaving(false)
    }
  }

  const columns: TableColumnsType<ChannelInfo> = [
    {
      title: '渠道',
      dataIndex: 'name',
      key: 'name',
      width: 130,
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          <Space size={4}>
            <Typography.Text strong>{record.display_name}</Typography.Text>
            {record.connected && (
              <Tag color={record.runtime_ready ? 'green' : 'orange'}>
                {record.runtime_ready ? '已连接' : '已配置'}
              </Tag>
            )}
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {record.name}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'enabled',
      key: 'enabled',
      width: 100,
      render: (_, record) => (
        <Switch
          checked={record.enabled}
          checkedChildren="启用"
          unCheckedChildren="停用"
          disabled={!legacyManage}
          onChange={(checked) => void toggle(record, checked)}
        />
      ),
    },
    {
      title: '配置项',
      dataIndex: 'credential_keys',
      key: 'credential_keys',
      render: (_, record) => (
        <Space size={4} wrap>
          {(record.credential_keys ?? []).length === 0 ? (
            <Typography.Text type="secondary">未设置</Typography.Text>
          ) : (
            record.credential_keys!.map((key) => <Tag key={key}>{key}</Tag>)
          )}
        </Space>
      ),
    },
    {
      title: '说明',
      key: 'notes',
      render: (_, record) => (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {record.setup.notes ?? '—'}
        </Typography.Text>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 220,
      render: (_, record) => {
        if (record.name === 'weixin') {
          return (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              个人号请在用户端「我的机器人」扫码绑定
            </Typography.Text>
          )
        }
        const enterprise = isEnterprisePlatform(record.name)
        return (
          <Space size={0}>
            {!enterprise && record.connectable && record.connect_kind === 'qr' && (
              <Tooltip title={legacyManage ? '扫码连接' : '只读角色不能连接渠道'}>
                <Button
                  type="link"
                  size="small"
                  icon={<ApiOutlined />}
                  disabled={!legacyManage}
                  onClick={() => openQrConnect(record)}
                >
                  扫码连接
                </Button>
              </Tooltip>
            )}
            <Tooltip title={enterprise ? '' : (legacyManage ? '' : '只读角色不能修改渠道配置')}>
              <Button
                type="link"
                size="small"
                icon={<SettingOutlined />}
                disabled={enterprise ? !canManage : !legacyManage}
                onClick={() => (
                  enterprise ? openEnterpriseConfig(record) : openConfig(record)
                )}
              >
                配置
              </Button>
            </Tooltip>
          </Space>
        )
      },
    },
  ]

  return (
    <div>
      <h2 className="cq-page-title">渠道管理</h2>
      <p className="cq-page-desc">
        四个外部平台行的「配置」管理平台企业配置（自建应用凭据、回调等）；机器人实例请在「机器人与应用」中按平台管理。
      </p>
      <Card>
        <div className="cq-toolbar">
          <div className="cq-toolbar-left">
            <Tag icon={<ApiOutlined />} color="blue">
              共 {channels.length} 个渠道
            </Tag>
          </div>
          <div className="cq-toolbar-right">
            <Button icon={<RobotOutlined />} onClick={() => onGoRobotsApps?.()}>
              机器人与应用
            </Button>
            <Button onClick={() => void load()} loading={loading}>
              刷新
            </Button>
          </div>
        </div>
        <Table
          rowKey="name"
          loading={loading}
          columns={columns}
          dataSource={channels}
          pagination={false}
        />
      </Card>

      <Modal
        title={configChannel ? `${configChannel.display_name}企业配置` : '企业配置'}
        open={Boolean(configChannel)}
        onCancel={() => setConfigChannel(null)}
        onOk={() => void saveEnterpriseConfig()}
        confirmLoading={configSaving}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
      >
        {configChannel && isEnterprisePlatform(configChannel.name) && (() => {
          const platform = configChannel.name as EnterprisePlatform
          const account = enterpriseAppAccount(platform)
          return (
            <Space direction="vertical" size={12} style={{ width: '100%' }}>
              <Alert
                type="info"
                showIcon
                message="企业配置用于该平台的公司级能力（如回调、组织通讯录同步）；凭据加密保存、不回显明文。"
              />
              {account && (
                <Space size={4} wrap>
                  <Tag color="green">已配置</Tag>
                  {account.credential_keys.map((key) => <Tag key={key}>{key}</Tag>)}
                </Space>
              )}
              <Form form={configForm} layout="vertical">
                {platform === 'wecom' && (
                  <>
                    <Form.Item
                      name="callback_url"
                      label="对外回调地址"
                      extra="填到企微管理后台「接收消息服务器配置」"
                    >
                      <Input
                        placeholder={defaultCallbackUrl()}
                        addonAfter={(
                          <Button
                            type="link"
                            size="small"
                            style={{ padding: 0 }}
                            onClick={() => configForm.setFieldsValue({
                              callback_url: defaultCallbackUrl(),
                            })}
                          >
                            用当前地址
                          </Button>
                        )}
                      />
                    </Form.Item>
                    <Form.Item name="corp_id" label="企业 ID（corp_id）">
                      <Input placeholder={account ? '留空保留已保存值' : 'ww...'} />
                    </Form.Item>
                    <Form.Item name="app_secret" label="应用 Secret">
                      <Input.Password placeholder="留空保留已保存值" autoComplete="new-password" />
                    </Form.Item>
                    <Form.Item name="agent_id" label="应用 AgentId">
                      <Input placeholder={account ? '留空保留已保存值' : '1000002'} />
                    </Form.Item>
                    <Form.Item name="callback_token" label="回调 Token">
                      <Input.Password placeholder="留空保留已保存值" autoComplete="new-password" />
                    </Form.Item>
                    <Form.Item name="encoding_aes_key" label="回调 EncodingAESKey（43 位）">
                      <Input.Password placeholder="留空保留已保存值" autoComplete="new-password" />
                    </Form.Item>
                    <Form.Item name="employee_id" label="回调执行员工">
                      <Select
                        allowClear
                        showSearch
                        optionFilterProp="label"
                        placeholder="留空回退第一个上岗员工"
                        options={employees.map((item) => ({
                          value: item.employee_id,
                          label: `${item.display_name}（${item.employee_id}）`,
                        }))}
                      />
                    </Form.Item>
                  </>
                )}
                {platform === 'feishu' && (
                  <>
                    <Form.Item name="app_id" label="App ID">
                      <Input placeholder={account ? '留空保留已保存值' : 'cli_...'} />
                    </Form.Item>
                    <Form.Item name="app_secret" label="App Secret">
                      <Input.Password placeholder="留空保留已保存值" autoComplete="new-password" />
                    </Form.Item>
                    <Form.Item name="domain" label="域名">
                      <Select
                        options={[
                          { value: 'feishu', label: '飞书（open.feishu.cn）' },
                          { value: 'lark', label: 'Lark（open.larksuite.com）' },
                        ]}
                      />
                    </Form.Item>
                  </>
                )}
                {platform === 'dingtalk' && (
                  <>
                    <Form.Item name="client_id" label="Client ID">
                      <Input placeholder={account ? '留空保留已保存值' : 'AppKey / Client ID'} />
                    </Form.Item>
                    <Form.Item name="client_secret" label="Client Secret">
                      <Input.Password placeholder="留空保留已保存值" autoComplete="new-password" />
                    </Form.Item>
                  </>
                )}
                <Form.Item name="enabled" label="启用企业配置" valuePropName="checked">
                  <Switch />
                </Form.Item>
              </Form>
            </Space>
          )
        })()}
      </Modal>

      <Modal
        title={editing ? `渠道配置 · ${editing.display_name}` : '渠道配置'}
        open={Boolean(editing)}
        onCancel={() => setEditing(null)}
        onOk={() => void saveConfig()}
        confirmLoading={saving}
        okText="保存"
        cancelText="取消"
        footer={(_, { OkBtn, CancelBtn }) => (
          <>
            <Button danger onClick={() => void clearCredentials()} loading={saving}>
              清除凭据
            </Button>
            <CancelBtn />
            <OkBtn />
          </>
        )}
      >
        {editing && (
          <>
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 16 }}
              message={editing.setup.notes || '凭据加密落库，不回显明文'}
              description="留空保存会保留已保存的配置。"
            />
            <Form form={form} layout="vertical" className="cq-channel-form">
              {editing.name !== 'web' && (
                <Form.Item
                  name="employee_id"
                  label="绑定员工"
                  extra="留空保持当前绑定；未绑定时回退第一个上岗员工"
                >
                  <Select
                    allowClear
                    showSearch
                    optionFilterProp="label"
                    placeholder="选择渠道会话使用的员工"
                    options={employees.map((item) => ({
                      value: item.employee_id,
                      label: `${item.display_name}（${item.employee_id}）`,
                    }))}
                  />
                </Form.Item>
              )}
              {editing.setup.fields.map((field) => (
                <Form.Item
                  key={field.name}
                  name={field.name}
                  label={field.label}
                  extra={field.help}
                  valuePropName={field.type === 'boolean' ? 'checked' : 'value'}
                  rules={
                    field.required || field.name === 'project_id'
                      ? [{ required: true, message: `请填写 ${field.label}` }]
                      : undefined
                  }
                >
                  {fieldControl(field, projects)}
                </Form.Item>
              ))}
              {editing.setup.fields.length === 0 && (
                <Typography.Text type="secondary">该渠道没有可配置的凭据字段。</Typography.Text>
              )}
            </Form>
          </>
        )}
      </Modal>

      <Modal
        title={connectChannel ? `连接${connectChannel.display_name}` : '连接渠道'}
        open={Boolean(connectChannel)}
        onCancel={() => void cancelConnect()}
        footer={null}
        width={480}
        destroyOnClose
      >
        {connectChannel && (
          <div style={{ textAlign: 'center' }}>
            {connect?.status === 'succeeded' ? (
              <>
                <Typography.Title level={4} style={{ marginTop: 12 }}>
                  已连接
                </Typography.Title>
                <Typography.Paragraph type="secondary">
                  {connect.message || `${connectChannel.display_name} 授权成功，凭据已加密保存。`}
                </Typography.Paragraph>
                <Button type="primary" onClick={() => void cancelConnect()}>
                  完成
                </Button>
              </>
            ) : (
              <>
                {connect?.status === 'pending' && (
                  <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
                    {connect.message || '请扫码…'}
                  </Typography.Paragraph>
                )}
                {connect?.qr_url ? (
                  <div className="cq-qr-code" style={{ display: 'flex', justifyContent: 'center', margin: '8px 0 16px' }}>
                    <QRCodeSVG value={connect.qr_url} size={220} />
                  </div>
                ) : (
                  <div style={{ padding: 48 }}>
                    <Spin tip={connect === null ? '正在获取二维码…' : '二维码刷新中…'} />
                  </div>
                )}
                {connect?.challenge === 'verify_code' && (
                  <Space.Compact style={{ width: '100%', marginBottom: 12 }}>
                    <Input
                      value={verifyCode}
                      onChange={(event) => setVerifyCode(event.target.value)}
                      placeholder="输入微信里显示的数字验证码"
                      onPressEnter={() =>
                        connect?.session_id && void pollConnect(connect.session_id, verifyCode)
                      }
                    />
                    <Button
                      type="primary"
                      loading={connectBusy}
                      onClick={() =>
                        connect?.session_id && void pollConnect(connect.session_id, verifyCode)
                      }
                    >
                      提交验证码
                    </Button>
                  </Space.Compact>
                )}
                {connect && connect.status !== 'pending' && (
                  <Alert
                    type="warning"
                    showIcon
                    message={connect?.message || '连接未完成'}
                    style={{ marginBottom: 12, textAlign: 'left' }}
                  />
                )}
                {connectError && (
                  <Alert
                    type="error"
                    showIcon
                    message={connectError}
                    style={{ marginBottom: 12, textAlign: 'left' }}
                  />
                )}
                <Space style={{ display: 'flex', justifyContent: 'center', marginTop: 12 }}>
                  <Button onClick={() => void cancelConnect()}>取消</Button>
                  <Button
                    loading={connectBusy}
                    onClick={() => void startConnect(connectChannel, true)}
                  >
                    重新生成二维码
                  </Button>
                </Space>
              </>
            )}
          </div>
        )}
      </Modal>
    </div>
  )
}
