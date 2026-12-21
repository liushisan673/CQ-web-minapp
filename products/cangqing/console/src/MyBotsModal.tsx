import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ApiOutlined,
  ArrowLeftOutlined,
  EditOutlined,
  MessageOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  TeamOutlined,
} from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Empty,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Popconfirm,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd'
import { QRCodeSVG } from 'qrcode.react'
import dayjs from 'dayjs'
import { api } from './api'
import type {
  ChannelAccount,
  ChannelAccountGrant,
  ChannelConnectPayload,
  ChannelInfo,
  ChannelSessionItem,
  Department,
  DirectoryUser,
  Employee,
  ProjectInfo,
  SetupField,
} from './types'

interface StreamMessage {
  id?: string
  role: string
  content: string
  created_at?: string
}

interface MyBotsModalProps {
  open: boolean
  onClose: () => void
}

const roleLabel: Record<string, string> = {
  admin: '管理员',
  owner: '归属人',
  manager: '管理员成员',
  member: '成员',
}

const scopeLabel: Record<string, string> = {
  company: '公司级',
  department: '部门级',
  personal: '个人级',
}

const scopeColor: Record<string, string> = {
  company: 'geekblue',
  department: 'purple',
  personal: 'green',
}

function fieldControl(field: SetupField, projects: ProjectInfo[] = []) {
  if (field.name === 'project_id') {
    return (
      <Select
        allowClear
        showSearch
        optionFilterProp="label"
        placeholder="不绑定项目（仅对话，不产出文件）"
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

/** 我的机器人（弹窗）：普通成员自助创建/编辑/扫码连接/授权/启停个人机器人，并查看会话。 */
export default function MyBotsModal({ open, onClose }: MyBotsModalProps) {
  const { message } = App.useApp()
  const [accounts, setAccounts] = useState<ChannelAccount[]>([])
  const [channels, setChannels] = useState<ChannelInfo[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [users, setUsers] = useState<DirectoryUser[]>([])
  const [loading, setLoading] = useState(false)
  const [active, setActive] = useState<ChannelAccount | null>(null)
  const [sessions, setSessions] = useState<ChannelSessionItem[]>([])
  const [sessionsLoading, setSessionsLoading] = useState(false)
  const [current, setCurrent] = useState<ChannelSessionItem | null>(null)
  const [messages, setMessages] = useState<StreamMessage[]>([])
  const [messagesLoading, setMessagesLoading] = useState(false)
  const streamRef = useRef<EventSource | null>(null)

  const [accountOpen, setAccountOpen] = useState(false)
  const [accountEditing, setAccountEditing] = useState<ChannelAccount | null>(null)
  const [accountSaving, setAccountSaving] = useState(false)
  const [accountForm] = Form.useForm()
  const accountChannelName = Form.useWatch('channel_name', accountForm) as string | undefined
  const accountChannel = channels.find((item) => item.name === accountChannelName)

  const [grantAccount, setGrantAccount] = useState<ChannelAccount | null>(null)
  const [grants, setGrants] = useState<ChannelAccountGrant[]>([])
  const [grantOpen, setGrantOpen] = useState(false)
  const [grantSaving, setGrantSaving] = useState(false)
  const [grantForm] = Form.useForm()
  const grantPrincipalType = Form.useWatch('principal_type', grantForm) as string | undefined

  const [connectAccount, setConnectAccount] = useState<ChannelAccount | null>(null)
  const [connect, setConnect] = useState<ChannelConnectPayload | null>(null)
  const [connectBusy, setConnectBusy] = useState(false)
  const [connectError, setConnectError] = useState<string | null>(null)
  const [verifyCode, setVerifyCode] = useState('')
  const [domain, setDomain] = useState<'feishu' | 'lark'>('feishu')

  const closeStream = useCallback(() => {
    streamRef.current?.close()
    streamRef.current = null
  }, [])

  const loadAccounts = useCallback(async () => {
    setLoading(true)
    try {
      const result = await api.channels()
      setAccounts(result.accounts ?? [])
      setChannels(result.channels)
    } catch (error) {
      message.error((error as Error).message || '机器人列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [message])

  const loadMetadata = useCallback(async () => {
    const [employeeResult, projectResult, deptResult, userResult] = await Promise.all([
      api.employees().catch(() => ({ items: [], total: 0 })),
      api.projects().catch(() => ({ items: [], total: 0 })),
      api.departments().catch(() => ({ items: [], flat: [], total: 0 })),
      api.authUsers().catch(() => ({ items: [], total: 0 })),
    ])
    setEmployees(employeeResult.items)
    setProjects(projectResult.items)
    setDepartments(deptResult.flat)
    setUsers(userResult.items)
  }, [])

  useEffect(() => {
    if (open) {
      void loadAccounts()
      void loadMetadata()
    } else {
      setActive(null)
      setCurrent(null)
      setSessions([])
      setMessages([])
      closeStream()
      setAccountOpen(false)
      setGrantOpen(false)
      setConnectAccount(null)
      setConnect(null)
    }
  }, [open, loadAccounts, loadMetadata, closeStream])

  useEffect(() => () => closeStream(), [closeStream])

  const loadSessions = useCallback(async (account: ChannelAccount) => {
    setSessionsLoading(true)
    try {
      const result = await api.mySessions({ account_id: account.id })
      setSessions(result.items)
    } catch (error) {
      message.error((error as Error).message || '会话列表加载失败')
    } finally {
      setSessionsLoading(false)
    }
  }, [message])

  function openSessions(account: ChannelAccount) {
    setActive(account)
    setCurrent(null)
    void loadSessions(account)
  }

  function toggleAccount(account: ChannelAccount, enabled: boolean) {
    setAccounts((prev) =>
      prev.map((item) => (item.id === account.id ? { ...item, enabled } : item)),
    )
    void (async () => {
      try {
        await api.updateChannelAccount(account.id, { enabled })
      } catch (error) {
        message.error((error as Error).message || '操作失败')
        setAccounts((prev) =>
          prev.map((item) =>
            item.id === account.id ? { ...item, enabled: !enabled } : item,
          ),
        )
      }
    })()
  }

  function openAccount(account?: ChannelAccount) {
    setAccountEditing(account ?? null)
    const channelName = account?.channel_name
      ?? channels.find((item) => item.runtime_ready && item.name !== 'web')?.name
      ?? 'wecom'
    accountForm.resetFields()
    accountForm.setFieldsValue({
      channel_name: channelName,
      label: account?.label ?? '',
      employee_id: account?.employee_id ?? employees[0]?.employee_id,
      project_id: String((account?.extra ?? {}).project_id || '') || undefined,
      enabled: account?.enabled ?? true,
      unauth_reply: account?.unauth_reply ?? '',
    })
    setAccountOpen(true)
  }

  async function saveAccount() {
    const values = await accountForm.validateFields()
    const credentialNames = (accountChannel?.setup.fields ?? [])
      .map((field) => field.name)
      .filter((name) => name !== 'project_id')
    const credentials = Object.fromEntries(
      Object.entries(values).filter(
        ([key, value]) => credentialNames.includes(key) &&
          value !== undefined && value !== null && value !== '',
      ),
    )
    const projectId = String(values.project_id || '').trim()
    setAccountSaving(true)
    try {
      if (accountEditing) {
        await api.updateChannelAccount(accountEditing.id, {
          label: values.label,
          employee_id: values.employee_id,
          enabled: values.enabled,
          unauth_reply: values.unauth_reply ?? '',
          project_id: projectId,
          ...(Object.keys(credentials).length ? { credentials } : {}),
        })
        message.success('机器人已保存')
      } else {
        await api.createChannelAccount({
          channel_name: values.channel_name,
          label: values.label || values.channel_name,
          employee_id: values.employee_id,
          enabled: values.enabled,
          mode: 'bot',
          visibility: 'private',
          scope: 'personal',
          project_id: projectId,
          unauth_reply: values.unauth_reply ?? '',
          credentials,
        })
        message.success('机器人已创建')
      }
      setAccountOpen(false)
      await loadAccounts()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setAccountSaving(false)
    }
  }

  async function removeAccount(account: ChannelAccount) {
    try {
      await api.deleteChannelAccount(account.id)
      message.success('机器人已删除')
      await loadAccounts()
    } catch (error) {
      message.error((error as Error).message || '删除失败')
    }
  }

  const loadGrants = useCallback(async (accountId: string) => {
    try {
      const result = await api.channelAccountGrants(accountId)
      setGrants(result.items)
    } catch (error) {
      message.error((error as Error).message || '授权加载失败')
    }
  }, [message])

  async function openGrants(account: ChannelAccount) {
    setGrantAccount(account)
    setGrantOpen(true)
    grantForm.resetFields()
    await loadGrants(account.id)
  }

  function principalLabel(grant: ChannelAccountGrant) {
    if (grant.principal_type === 'department') {
      const dept = departments.find((item) => item.dept_id === grant.principal_id)
      return dept ? `${dept.name}（${dept.dept_id}）` : grant.principal_id
    }
    const user = users.find(
      (item) => item.user_id === grant.principal_id || item.username === grant.principal_id,
    )
    return user
      ? `${user.display_name || user.username}（${user.username}）`
      : grant.principal_id
  }

  async function addGrant() {
    if (!grantAccount) return
    const values = await grantForm.validateFields()
    const principalId = String(values.principal_id || '').trim()
    if (!principalId) return
    const currentItems = grants
      .filter((item) => item.role === 'use' || item.role === 'manager')
      .map((item) => ({
        principal_type: item.principal_type as 'user' | 'department',
        principal_id: item.principal_id,
        role: item.role as 'use' | 'manager',
      }))
      .filter((item) =>
        !(item.principal_type === values.principal_type &&
          item.principal_id === principalId))
    setGrantSaving(true)
    try {
      const result = await api.setChannelAccountGrants(grantAccount.id, [
        ...currentItems,
        {
          principal_type: values.principal_type,
          principal_id: principalId,
          role: values.role,
        },
      ])
      setGrants(result.items)
      message.success('授权已保存')
      grantForm.resetFields()
    } catch (error) {
      message.error((error as Error).message || '授权保存失败')
    } finally {
      setGrantSaving(false)
    }
  }

  async function removeGrant(grant: ChannelAccountGrant) {
    if (!grantAccount) return
    try {
      const result = await api.removeChannelAccountGrant(grantAccount.id, {
        principal_type: grant.principal_type as 'user' | 'department',
        principal_id: grant.principal_id,
      })
      setGrants(result.items)
      message.success('授权已移除')
    } catch (error) {
      message.error((error as Error).message || '移除失败')
    }
  }

  function openConnect(account: ChannelAccount) {
    setConnectAccount(account)
    setConnect(null)
    setConnectError(null)
    setVerifyCode('')
    setDomain('feishu')
    void startConnect(account)
  }

  async function startConnect(account: ChannelAccount, force = false) {
    setConnectBusy(true)
    setConnectError(null)
    try {
      const payload = await api.startChannelAccountConnect(account.id, {
        force,
        domain: account.channel_name === 'feishu' ? domain : undefined,
      })
      setConnect(payload)
      if (payload.status === 'succeeded') {
        message.success(payload.message || '已连接')
        await loadAccounts()
      }
    } catch (error) {
      setConnectError((error as Error).message)
    } finally {
      setConnectBusy(false)
    }
  }

  async function pollConnect(sessionId: string, code?: string) {
    if (!connectAccount) return
    setConnectBusy(true)
    try {
      const payload = await api.pollChannelAccountConnect(connectAccount.id, sessionId, code)
      setConnect((prev) => ({
        ...(prev ?? payload),
        ...payload,
        qr_url: payload.qr_url ?? prev?.qr_url,
        challenge: payload.challenge,
      }))
      if (payload.status === 'succeeded') {
        message.success(payload.message || '已连接')
        setVerifyCode('')
        await loadAccounts()
      }
    } catch (error) {
      setConnectError((error as Error).message)
    } finally {
      setConnectBusy(false)
    }
  }

  useEffect(() => {
    if (!connectAccount || !connect?.session_id || connect.status !== 'pending' || connect.challenge) return
    const sessionId = connect.session_id
    const timer = window.setInterval(() => {
      void pollConnect(sessionId)
    }, Math.max(2000, connect.interval_ms ?? 2000))
    return () => window.clearInterval(timer)
  }, [connectAccount?.id, connect?.session_id, connect?.status, connect?.challenge])

  async function cancelConnect() {
    if (connectAccount && connect?.session_id) {
      try {
        await api.cancelChannelAccountConnect(connectAccount.id, connect.session_id)
      } catch {
        /* 忽略取消失败 */
      }
    }
    setConnectAccount(null)
    setConnect(null)
    setConnectError(null)
  }

  function openSession(session: ChannelSessionItem) {
    closeStream()
    setCurrent(session)
    setMessages([])
    void (async () => {
      setMessagesLoading(true)
      try {
        const result = await api.sessionMessages(session.id)
        setMessages(
          result.items.map((item) => ({
            role: item.role,
            content: item.content,
            created_at: item.created_at,
          })),
        )
      } catch (error) {
        message.error((error as Error).message || '消息加载失败')
      } finally {
        setMessagesLoading(false)
      }
      // 实时订阅：从连接时刻起只推新消息；断线由 EventSource 自动重连
      const source = new EventSource(api.sessionStreamUrl(session.id))
      source.onmessage = (event) => {
        try {
          const item = JSON.parse(event.data) as StreamMessage
          setMessages((prev) => {
            const index = item.id ? prev.findIndex((each) => each.id === item.id) : -1
            if (index >= 0) {
              const existing = prev[index]
              if (existing.content === item.content) return prev
              const next = [...prev]
              next[index] = { ...existing, ...item }
              return next
            }
            return [...prev, item]
          })
        } catch {
          // 非 JSON 心跳忽略
        }
      }
      streamRef.current = source
    })()
  }

  function back() {
    closeStream()
    if (current) {
      setCurrent(null)
      setMessages([])
      void loadSessions(active as ChannelAccount)
    } else {
      setActive(null)
      setSessions([])
    }
  }

  const runtimeChannels = channels.filter(
    (item) => item.runtime_ready && item.name !== 'web',
  )
  const connectChannel = connectAccount
    ? channels.find((item) => item.name === connectAccount.channel_name)
    : null
  const title = (
    <Space>
      {(active || current) && (
        <Button type="text" size="small" icon={<ArrowLeftOutlined />} onClick={back} />
      )}
      <RobotOutlined />
      <span>
        {current ? current.chat_id || '会话' : active ? active.label : '我的机器人'}
      </span>
    </Space>
  )

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title={title}
      footer={null}
      width={920}
      centered
      destroyOnHidden
      styles={{ body: { maxHeight: '72vh', overflowY: 'auto' } }}
    >
      {!active && (
        <>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              自助创建个人机器人、扫码或填写凭据连接，并授权成员一起使用。
            </Typography.Text>
            <Button
              type="primary"
              size="small"
              icon={<PlusOutlined />}
              onClick={() => openAccount()}
            >
              新建机器人
            </Button>
          </div>
          <Table<ChannelAccount>
            rowKey="id"
            size="middle"
            loading={loading}
            dataSource={accounts}
            pagination={false}
            scroll={{ x: 860 }}
            locale={{
              emptyText: <Empty description="暂无可用机器人，点击「新建机器人」创建个人机器人" />,
            }}
            columns={[
              {
                title: '机器人',
                key: 'bot',
                width: 220,
                render: (_, item) => {
                  const scope = item.scope || (item.mode === 'app' ? 'company' : 'personal')
                  return (
                    <Space direction="vertical" size={4}>
                      <Space size={6}>
                        <RobotOutlined />
                        <Typography.Text strong>{item.label}</Typography.Text>
                      </Space>
                      <Space size={4} wrap>
                        <Tag color={scopeColor[scope] ?? 'default'}>
                          {scopeLabel[scope] ?? scope}
                        </Tag>
                        <Tag color={item.mode === 'app' ? 'geekblue' : 'green'}>
                          {item.mode === 'app' ? '企业应用' : '机器人'}
                        </Tag>
                        {item.my_role && (
                          <Tag>{roleLabel[item.my_role] ?? item.my_role}</Tag>
                        )}
                      </Space>
                    </Space>
                  )
                },
              },
              {
                title: '平台',
                key: 'channel',
                width: 110,
                render: (_, item) => (
                  <Typography.Text>
                    {channels.find((ch) => ch.name === item.channel_name)?.display_name
                      || item.channel_name}
                  </Typography.Text>
                ),
              },
              {
                title: '绑定智能体',
                key: 'employee',
                width: 140,
                render: (_, item) => {
                  const emp = employees.find(
                    (each) => each.employee_id === item.employee_id,
                  )
                  return emp?.display_name || item.employee_id || '—'
                },
              },
              {
                title: '绑定项目',
                key: 'project',
                width: 140,
                render: (_, item) => {
                  const projectId = String((item.extra ?? {}).project_id || '')
                  if (!projectId) return '—'
                  const proj = projects.find((each) => each.id === projectId)
                  return proj?.name || projectId
                },
              },
              {
                title: '状态',
                key: 'enabled',
                width: 120,
                render: (_, item) => {
                  const canOperate = Boolean(
                    item.permissions?.can_operate ?? item.permissions?.can_manage,
                  )
                  return (
                    <Space size={8}>
                      <Switch
                        size="small"
                        checked={item.enabled}
                        disabled={!canOperate}
                        onChange={(checked) => toggleAccount(item, checked)}
                      />
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        {item.enabled ? '已启用' : '已停用'}
                      </Typography.Text>
                    </Space>
                  )
                },
              },
              {
                title: '凭据',
                key: 'credentials',
                width: 130,
                render: (_, item) => (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {item.credential_keys.length ? item.credential_keys.join(' / ') : '—'}
                  </Typography.Text>
                ),
              },
              {
                title: '操作',
                key: 'actions',
                width: 300,
                render: (_, item) => {
                  const canManage = Boolean(item.permissions?.can_manage)
                  const canManageMembers = Boolean(
                    item.permissions?.can_manage_members ?? canManage,
                  )
                  const canConnect = Boolean(
                    item.permissions?.can_connect ?? canManage,
                  )
                  const channelMeta = channels.find((ch) => ch.name === item.channel_name)
                  return (
                    <Space size={0} wrap>
                      <Button
                        type="link"
                        size="small"
                        onClick={() => openSessions(item)}
                      >
                        会话
                      </Button>
                      {channelMeta?.connectable && canConnect && (
                        <Button
                          type="link"
                          size="small"
                          icon={<ApiOutlined />}
                          onClick={() => openConnect(item)}
                        >
                          扫码连接
                        </Button>
                      )}
                      {canManage && (
                        <Button
                          type="link"
                          size="small"
                          icon={<EditOutlined />}
                          onClick={() => openAccount(item)}
                        >
                          编辑
                        </Button>
                      )}
                      {canManageMembers && (
                        <Button
                          type="link"
                          size="small"
                          icon={<TeamOutlined />}
                          onClick={() => void openGrants(item)}
                        >
                          授权
                        </Button>
                      )}
                      {canManage && (
                        <Popconfirm
                          title="删除该机器人？"
                          description="会停止实例并删除加密凭据。"
                          onConfirm={() => void removeAccount(item)}
                        >
                          <Button type="link" size="small" danger>删除</Button>
                        </Popconfirm>
                      )}
                    </Space>
                  )
                },
              },
            ]}
          />
        </>
      )}

      {active && !current && (
        <List
          loading={sessionsLoading}
          dataSource={sessions}
          locale={{ emptyText: <Empty description="暂无会话；在企微里给机器人发消息后会显示在这里" /> }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Button key="open" type="link" size="small" onClick={() => openSession(item)}>
                  打开
                </Button>,
              ]}
            >
              <List.Item.Meta
                avatar={<MessageOutlined style={{ fontSize: 20 }} />}
                title={
                  <Space size={6} wrap>
                    <Typography.Text strong>
                      {item.title || item.chat_id || '未命名会话'}
                    </Typography.Text>
                    {item.chat_type === 'group' && <Tag>群聊</Tag>}
                    {item.account_mode === 'app' && <Tag color="geekblue">企业应用</Tag>}
                  </Space>
                }
                description={
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {item.updated_at ? `最近活跃 ${dayjs(item.updated_at).format('MM-DD HH:mm')}` : ''}
                  </Typography.Text>
                }
              />
            </List.Item>
          )}
        />
      )}

      {active && current && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Space>
            <Button
              size="small"
              icon={<ReloadOutlined />}
              onClick={() => openSession(current)}
            >
              刷新
            </Button>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              新消息实时推送
            </Typography.Text>
          </Space>
          <List
            loading={messagesLoading}
            dataSource={messages}
            locale={{ emptyText: <Empty description="暂无消息" /> }}
            renderItem={(item) => (
              <List.Item style={{ alignItems: 'flex-start' }}>
                <div style={{ width: '100%' }}>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {item.role === 'user' ? '用户' : '机器人'}
                    {item.created_at ? ` · ${dayjs(item.created_at).format('MM-DD HH:mm')}` : ''}
                  </Typography.Text>
                  <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
                    {item.content}
                  </Typography.Paragraph>
                </div>
              </List.Item>
            )}
          />
        </div>
      )}

      <Modal
        title={accountEditing ? '编辑机器人' : '新建个人机器人'}
        open={accountOpen}
        onCancel={() => setAccountOpen(false)}
        onOk={() => void saveAccount()}
        confirmLoading={accountSaving}
        okText="保存"
        cancelText="取消"
        width={560}
        destroyOnClose
      >
        <Form form={accountForm} layout="vertical">
          <Form.Item name="channel_name" label="平台" rules={[{ required: true }]}>
            <Select
              disabled={Boolean(accountEditing)}
              options={runtimeChannels.map((item) => ({
                value: item.name,
                label: `${item.display_name}${item.connectable ? '（支持扫码）' : '（填写凭据）'}`,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="label"
            label="机器人名称"
            rules={[{ required: true, message: '请填写机器人名称' }]}
          >
            <Input placeholder="例如：我的飞书助手" maxLength={100} />
          </Form.Item>
          <Form.Item
            name="employee_id"
            label="绑定智能体"
            rules={[{ required: true, message: '请选择智能体' }]}
          >
            <Select
              showSearch
              optionFilterProp="label"
              options={employees.map((item) => ({
                value: item.employee_id,
                label: `${item.display_name}（${item.employee_id}）`,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="project_id"
            label="绑定工作区"
            rules={[{ required: true, message: '请选择工作区' }]}
            extra="会话会归属到该工作区，共享文件、技能与工具"
          >
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="选择工作区"
              options={projects.map((item) => ({
                value: item.id,
                label: `${item.name}（${item.id.slice(0, 8)}）`,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="unauth_reply"
            label="未授权提示语"
            extra="未绑定或无使用权限的外部用户收到该文案；留空默认“暂无使用权限”"
          >
            <Input placeholder="暂无使用权限" maxLength={200} />
          </Form.Item>
          <Form.Item name="enabled" label="保存后启用" valuePropName="checked">
            <Switch />
          </Form.Item>
          {accountChannel?.setup.fields
            .filter((field) => field.name !== 'project_id' && !field.advanced)
            .map((field) => (
              <Form.Item
                key={field.name}
                name={field.name}
                label={field.label}
                extra={field.help || (accountEditing && field.type === 'secret'
                  ? '留空保留已保存凭据'
                  : undefined)}
                valuePropName={field.type === 'boolean' ? 'checked' : 'value'}
                rules={!accountEditing && field.required
                  ? [{ required: true, message: `请填写 ${field.label}` }]
                  : undefined}
              >
                {fieldControl(field, projects)}
              </Form.Item>
            ))}
          {accountChannel?.connectable && (
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 8 }}
              message={accountChannel?.name === 'weixin'
                ? '微信个人号仅归属人本人所有：保存后点击列表里的「扫码连接」完成绑定，管理员后台不能代配。'
                : '该平台支持扫码连接：保存后点击列表里的「扫码连接」完成授权，凭据只写入本机器人。'}
            />
          )}
        </Form>
      </Modal>

      <Modal
        title={grantAccount ? `授权 · ${grantAccount.label}` : '授权'}
        open={grantOpen}
        onCancel={() => setGrantOpen(false)}
        footer={null}
        width={640}
        destroyOnHidden
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message="use 可使用并查看会话；manager 可启停与管理授权；部门授权对部门及子部门生效。"
        />
        <Form form={grantForm} layout="inline" initialValues={{ principal_type: 'user', role: 'use' }}>
          <Form.Item name="principal_type">
            <Select
              style={{ width: 100 }}
              options={[
                { value: 'user', label: '用户' },
                { value: 'department', label: '部门' },
              ]}
              onChange={() => grantForm.setFieldValue('principal_id', undefined)}
            />
          </Form.Item>
          <Form.Item
            name="principal_id"
            rules={[{ required: true, message: '请选择授权主体' }]}
            style={{ flex: 1, minWidth: 200 }}
          >
            {grantPrincipalType === 'department' ? (
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择部门"
                options={departments
                  .filter((item) => item.status === 'active')
                  .map((item) => ({
                    value: item.dept_id,
                    label: `${item.name}（${item.dept_id}）`,
                  }))}
              />
            ) : (
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择用户"
                options={users.map((user) => ({
                  value: user.user_id || user.username,
                  label: `${user.display_name || user.username}（${user.username}）`,
                }))}
              />
            )}
          </Form.Item>
          <Form.Item name="role">
            <Select
              style={{ width: 120 }}
              options={[
                { value: 'use', label: 'use 使用' },
                { value: 'manager', label: 'manager 管理' },
              ]}
            />
          </Form.Item>
          <Button type="primary" loading={grantSaving} onClick={() => void addGrant()}>
            添加
          </Button>
        </Form>
        <Table
          rowKey={(record) => `${record.principal_type}:${record.principal_id}`}
          size="small"
          style={{ marginTop: 12 }}
          dataSource={grants}
          pagination={false}
          columns={[
            {
              title: '类型',
              dataIndex: 'principal_type',
              width: 80,
              render: (value: string) => (
                <Tag>{value === 'department' ? '部门' : '用户'}</Tag>
              ),
            },
            {
              title: '授权主体',
              key: 'principal',
              render: (_, record: ChannelAccountGrant) => principalLabel(record),
            },
            {
              title: '角色',
              dataIndex: 'role',
              width: 90,
              render: (role: string) => (
                <Tag color={role === 'manager' ? 'gold' : 'default'}>{role}</Tag>
              ),
            },
            {
              title: '操作',
              key: 'actions',
              width: 70,
              render: (_, record: ChannelAccountGrant) => (
                record.role === 'owner' ? null : (
                  <Popconfirm
                    title="移除该授权？"
                    onConfirm={() => void removeGrant(record)}
                  >
                    <Button type="link" size="small" danger>移除</Button>
                  </Popconfirm>
                )
              ),
            },
          ]}
          locale={{ emptyText: '暂无授权主体' }}
        />
      </Modal>

      <Modal
        title={connectAccount ? `连接${connectChannel?.display_name || ''}` : '连接'}
        open={Boolean(connectAccount)}
        onCancel={() => void cancelConnect()}
        footer={null}
        width={480}
        destroyOnClose
      >
        {connectAccount && (
          <div style={{ textAlign: 'center' }}>
            {connect?.status === 'succeeded' ? (
              <>
                <Typography.Title level={4} style={{ marginTop: 12 }}>
                  已连接
                </Typography.Title>
                <Typography.Paragraph type="secondary">
                  {connect.message || '授权成功，凭据已加密保存。'}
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
                  <div
                    className="cq-qr-code"
                    style={{
                      display: 'flex',
                      padding: 12,
                      margin: '8px auto 16px',
                      background: '#fff',
                      border: '1px solid #e5e7eb',
                      borderRadius: 10,
                      width: 220,
                      justifyContent: 'center',
                    }}
                  >
                    <QRCodeSVG value={connect.qr_url} size={196} />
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
                      onChange={(e) => setVerifyCode(e.target.value)}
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
                    onClick={() => void startConnect(connectAccount, true)}
                  >
                    重新生成二维码
                  </Button>
                </Space>
              </>
            )}
          </div>
        )}
      </Modal>
    </Modal>
  )
}
