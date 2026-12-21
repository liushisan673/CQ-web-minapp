import { useEffect, useState } from 'react'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { api } from '../api'
import type {
  ChannelAccount,
  ChannelAccountGrant,
  ChannelInfo,
  Department,
  DirectoryUser,
  Employee,
  ProjectInfo,
  SetupField,
} from '../types'

const BOT_PLATFORM_LABELS: Record<string, string> = {
  wecom: '企业微信',
  feishu: '飞书',
  dingtalk: '钉钉',
  weixin: '微信',
}

const SCOPE_LABELS: Record<string, string> = {
  company: '公司级',
  department: '部门级',
  personal: '个人级',
}

const SCOPE_COLORS: Record<string, string> = {
  company: 'geekblue',
  department: 'purple',
  personal: 'green',
}

function scopeTag(scope?: string) {
  const key = scope || 'personal'
  return <Tag color={SCOPE_COLORS[key] ?? 'default'}>{SCOPE_LABELS[key] ?? key}</Tag>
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

export default function RobotsAppsPage({
  canManage = true,
  canDepartmentManage = false,
}: {
  canManage?: boolean
  canDepartmentManage?: boolean
}) {
  const { message } = App.useApp()
  const canManageShared = canManage || canDepartmentManage
  const [activeChannel, setActiveChannel] = useState('wecom')
  const [channels, setChannels] = useState<ChannelInfo[]>([])
  const [accounts, setAccounts] = useState<ChannelAccount[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [directoryUsers, setDirectoryUsers] = useState<DirectoryUser[]>([])
  const [loading, setLoading] = useState(false)
  const [accountScopeFilter, setAccountScopeFilter] = useState('all')
  const [accountEditing, setAccountEditing] = useState<ChannelAccount | null>(null)
  const [accountOpen, setAccountOpen] = useState(false)
  const [accountSaving, setAccountSaving] = useState(false)
  const [accountForm] = Form.useForm()
  const [grantAccount, setGrantAccount] = useState<ChannelAccount | null>(null)
  const [grants, setGrants] = useState<ChannelAccountGrant[]>([])
  const [grantOpen, setGrantOpen] = useState(false)
  const [grantForm] = Form.useForm()
  const [grantSaving, setGrantSaving] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const [result, employeeResult, projectResult, deptResult, userResult] = await Promise.all([
        api.channels(),
        api.employees(),
        api.projects(),
        api.departments().catch(() => ({ items: [], flat: [], total: 0 })),
        api.authUsers().catch(() => ({ items: [], total: 0 })),
      ])
      setChannels(result.channels)
      setAccounts(result.accounts ?? [])
      setEmployees(employeeResult.items)
      setProjects(projectResult.items)
      setDepartments(deptResult.flat)
      setDirectoryUsers(userResult.items)
    } catch (error) {
      message.error(`加载机器人与应用失败：${(error as Error).message}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  // 微信个人号只属于用户个人，不在管理员「机器人与应用」页配置，统一由用户端「我的机器人」绑定。
  const runtimeChannels = channels.filter(
    (item) => item.runtime_ready && item.name !== 'weixin',
  )
  const accountChannelName = Form.useWatch('channel_name', accountForm) as string | undefined
  const accountChannel = channels.find((item) => item.name === accountChannelName)
  const accountScopeValue = Form.useWatch('scope', accountForm) as string | undefined
  const grantPrincipalType = Form.useWatch('principal_type', grantForm) as string | undefined

  function openAccount(account?: ChannelAccount, channelNameOverride?: string) {
    setAccountEditing(account ?? null)
    const channelName = account?.channel_name ?? channelNameOverride ?? activeChannel
    const defaultScope = account?.scope ?? (canManage ? 'company' : 'department')
    accountForm.resetFields()
    accountForm.setFieldsValue({
      channel_name: channelName,
      scope: defaultScope,
      department_id: account?.department_id || undefined,
      owner_user_id: account?.owner_user_id || undefined,
      unauth_reply: account?.unauth_reply || '',
      project_id: String((account?.extra ?? {}).project_id || '') || undefined,
      label: account?.label ?? '',
      employee_id: account?.employee_id ?? employees[0]?.employee_id,
      enabled: account?.enabled ?? true,
      visibility: account?.visibility ?? 'private',
    })
    setAccountOpen(true)
  }

  async function saveAccount() {
    const values = await accountForm.validateFields()
    const credentialNames = accountChannel?.setup.fields.map((field) => field.name) ?? []
    const credentials = Object.fromEntries(
      Object.entries(values).filter(
        ([key, value]) => credentialNames.includes(key)
          && value !== undefined && value !== null && value !== '',
      ),
    )
    const projectId = String(values.project_id || '').trim()
    setAccountSaving(true)
    try {
      if (accountEditing) {
        const body: Parameters<typeof api.updateChannelAccount>[1] = {
          label: values.label,
          employee_id: values.employee_id,
          enabled: values.enabled,
          visibility: values.visibility,
          unauth_reply: values.unauth_reply ?? '',
          ...(Object.keys(credentials).length ? { credentials } : {}),
        }
        if (canManage) {
          body.scope = values.scope
          body.department_id = values.scope === 'department' ? String(values.department_id || '') : ''
          if (values.scope === 'personal') {
            body.owner_user_id = String(values.owner_user_id || '')
          }
        } else if (accountEditing.scope === 'department' && values.department_id) {
          body.department_id = String(values.department_id)
        }
        if (projectId || String((accountEditing.extra ?? {}).project_id || '')) {
          body.project_id = projectId
        }
        await api.updateChannelAccount(accountEditing.id, body)
      } else {
        await api.createChannelAccount({
          channel_name: values.channel_name,
          label: values.label || values.channel_name,
          employee_id: values.employee_id,
          enabled: values.enabled,
          mode: 'bot',
          visibility: values.scope === 'personal' ? (values.visibility ?? 'private') : 'shared',
          scope: values.scope,
          department_id: values.scope === 'department' ? String(values.department_id || '') : '',
          owner_user_id: values.scope === 'personal'
            ? String(values.owner_user_id || '') || undefined
            : undefined,
          unauth_reply: String(values.unauth_reply || ''),
          project_id: projectId,
          credentials,
        })
      }
      message.success('机器人已保存并尝试重载')
      setAccountOpen(false)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setAccountSaving(false)
    }
  }

  async function toggleAccount(account: ChannelAccount, enabled: boolean) {
    try {
      await api.updateChannelAccount(account.id, { enabled })
      message.success(`账号已${enabled ? '启用并重载' : '停用'}`)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function removeAccount(account: ChannelAccount) {
    try {
      await api.deleteChannelAccount(account.id)
      message.success('机器人已删除')
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function loadGrants(accountId: string) {
    try {
      const result = await api.channelAccountGrants(accountId)
      setGrants(result.items)
    } catch (error) {
      message.error(`加载授权失败：${(error as Error).message}`)
    }
  }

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
    const user = directoryUsers.find(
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
    const current = grants
      .filter((item) => item.role === 'use' || item.role === 'manager')
      .map((item) => ({
        principal_type: item.principal_type as 'user' | 'department',
        principal_id: item.principal_id,
        role: item.role as 'use' | 'manager',
      }))
      .filter((item) => !(
        item.principal_type === values.principal_type
        && item.principal_id === principalId
      ))
    setGrantSaving(true)
    try {
      const result = await api.setChannelAccountGrants(grantAccount.id, [
        ...current,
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
      message.error((error as Error).message)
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
      message.error((error as Error).message)
    }
  }

  const departmentLabel = (deptId?: string) => {
    const dept = departments.find((item) => item.dept_id === deptId)
    return dept ? dept.name : (deptId || '—')
  }
  const userLabel = (ident?: string | null) => {
    if (!ident) return '—'
    const user = directoryUsers.find(
      (item) => item.user_id === ident || item.username === ident,
    )
    return user ? `${user.display_name || user.username}（${user.username}）` : ident
  }

  const accountColumns: TableColumnsType<ChannelAccount> = [
    {
      title: '机器人',
      key: 'label',
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{record.label || record.id.slice(0, 8)}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {record.channel_name} · {record.id.slice(0, 12)}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '作用域',
      key: 'scope',
      width: 190,
      render: (_, record) => {
        const scope = record.scope || (record.mode === 'app' ? 'company' : 'personal')
        return (
          <Space direction="vertical" size={0}>
            <Space size={4}>
              {scopeTag(scope)}
              {record.mode === 'app' && <Tag>应用</Tag>}
            </Space>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {scope === 'company'
                ? '租户内用户可用'
                : scope === 'department'
                  ? `归属部门：${departmentLabel(record.department_id)}`
                  : `归属：${userLabel(record.owner_user_id)}`}
            </Typography.Text>
            {record.my_role && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                我的角色：{record.my_role}
              </Typography.Text>
            )}
          </Space>
        )
      },
    },
    {
      title: '绑定员工',
      dataIndex: 'employee_id',
      key: 'employee_id',
      render: (employeeId: string) =>
        employees.find((item) => item.employee_id === employeeId)?.display_name
        || employeeId
        || <Typography.Text type="warning">未绑定</Typography.Text>,
    },
    {
      title: '凭据字段',
      dataIndex: 'credential_keys',
      key: 'credential_keys',
      render: (keys: string[]) => keys.length
        ? <Space size={4} wrap>{keys.map((key) => <Tag key={key}>{key}</Tag>)}</Space>
        : <Typography.Text type="secondary">未设置</Typography.Text>,
    },
    {
      title: '启用',
      dataIndex: 'enabled',
      key: 'enabled',
      width: 90,
      render: (enabled: boolean, record) => {
        const canOperate = record.permissions?.can_operate ?? record.permissions?.can_manage ?? canManage
        return (
          <Switch
            checked={enabled}
            disabled={!canOperate}
            onChange={(checked) => void toggleAccount(record, checked)}
          />
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 200,
      render: (_, record) => {
        const canManageRow = record.permissions?.can_manage ?? canManage
        const canManageMembers = record.permissions?.can_manage_members ?? canManageRow
        return (
          <Space size={0}>
            <Button type="link" size="small" disabled={!canManageRow} onClick={() => openAccount(record)}>
              编辑
            </Button>
            <Button type="link" size="small" disabled={!canManageMembers} onClick={() => void openGrants(record)}>
              授权
            </Button>
            <Popconfirm
              title="删除该机器人？"
              description="会停止实例并删除加密凭据。"
              onConfirm={() => void removeAccount(record)}
              disabled={!canManageRow}
            >
              <Button type="link" size="small" danger disabled={!canManageRow}>删除</Button>
            </Popconfirm>
          </Space>
        )
      },
    },
  ]

  const botAccounts = accounts.filter((item) => item.mode !== 'app')
  const visibleBotAccounts = botAccounts.filter((item) => (
    accountScopeFilter === 'all'
    || (item.scope || (item.mode === 'app' ? 'company' : 'personal')) === accountScopeFilter
  ))

  return (
    <>
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <div>
          <Typography.Title level={4} style={{ margin: 0 }}>机器人与应用</Typography.Title>
          <Typography.Text type="secondary">
            按平台管理机器人实例：创建接入、绑定员工与项目、配置作用域与授权。
          </Typography.Text>
        </div>
        <Alert
          type="info"
          showIcon
          message="微信个人号仅属于用户个人：请在用户端对话页「我的机器人」中自助创建并扫码绑定，管理员后台不配置微信机器人。"
        />
        <Tabs
          activeKey={activeChannel}
          onChange={(key) => setActiveChannel(key)}
          items={['wecom', 'feishu', 'dingtalk'].map((platform) => {
            const channelInfo = channels.find((item) => item.name === platform)
            const platformNames = channelInfo?.display_name || BOT_PLATFORM_LABELS[platform] || platform
            const platformBots = accounts.filter((item) => (
              item.mode !== 'app'
              && item.channel_name === platform
              && (accountScopeFilter === 'all'
                || (item.scope || 'personal') === accountScopeFilter)
            ))
            return {
              key: platform,
              label: platformNames,
              children: (
                <Space direction="vertical" size={12} style={{ width: '100%' }}>
                  <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                    <Space size={8}>
                      <Select
                        size="small"
                        style={{ width: 130 }}
                        value={accountScopeFilter}
                        onChange={(value) => setAccountScopeFilter(value)}
                        options={[
                          { value: 'all', label: '全部作用域' },
                          { value: 'company', label: '公司级' },
                          { value: 'department', label: '部门级' },
                          { value: 'personal', label: '个人级' },
                        ]}
                      />
                      <Button
                        size="small"
                        icon={<ReloadOutlined />}
                        loading={loading}
                        onClick={() => void load()}
                      >
                        刷新
                      </Button>
                    </Space>
                    <Button
                      type="primary"
                      size="small"
                      icon={<PlusOutlined />}
                      disabled={!canManageShared}
                      onClick={() => openAccount(undefined, platform)}
                    >
                      新增{platformNames}机器人
                    </Button>
                  </Space>
                  <Alert
                    type="info"
                    showIcon
                    message={channelInfo?.setup.notes
                      || '公司级由公司渠道管理员配置；部门级由部门管理员在授权部门内管理；个人级由成员在工作区「我的机器人」自助配置。'}
                  />
                  <Table
                    rowKey="id"
                    size="small"
                    loading={loading}
                    columns={accountColumns}
                    dataSource={platformBots}
                    pagination={false}
                    locale={{ emptyText: '暂无机器人；需要接入时新增' }}
                  />
                </Space>
              ),
            }
          })}
        />
      </Space>


      <Modal
        title={accountEditing ? '编辑机器人' : '新增机器人'}
        open={accountOpen}
        onCancel={() => setAccountOpen(false)}
        onOk={() => void saveAccount()}
        confirmLoading={accountSaving}
        okText="保存并重载"
        cancelText="取消"
        destroyOnClose
      >
        <Form form={accountForm} layout="vertical">
          <Form.Item name="channel_name" label="渠道" rules={[{ required: true }]}>
            <Select
              disabled={Boolean(accountEditing)}
              options={runtimeChannels.map((item) => ({
                value: item.name, label: item.display_name,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="scope"
            label="作用域"
            rules={[{ required: true }]}
            extra="公司级仅公司渠道管理员可管理；部门级在授权部门范围内管理；个人级归属到指定用户"
          >
            <Select
              disabled={Boolean(accountEditing) && !canManage}
              options={[
                ...(canManage ? [{ value: 'company', label: '公司级（租户内用户可用）' }] : []),
                ...(canManageShared ? [{ value: 'department', label: '部门级（部门及子部门可用）' }] : []),
                ...(canManage ? [{ value: 'personal', label: '个人级（归属人 + 授权）' }] : []),
              ]}
            />
          </Form.Item>
          {accountScopeValue === 'department' && (
            <Form.Item
              name="department_id"
              label="归属部门"
              rules={[{ required: true, message: '请选择归属部门' }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择归属部门"
                options={departments
                  .filter((item) => item.status === 'active')
                  .map((item) => ({
                    value: item.dept_id,
                    label: `${item.name}（${item.dept_id}）`,
                  }))}
              />
            </Form.Item>
          )}
          {accountScopeValue === 'personal' && (
            <Form.Item
              name="owner_user_id"
              label="归属用户"
              extra={canManage ? '管理员可代为指定归属人（支持 username 或 user_id）' : undefined}
            >
              <Select
                allowClear
                showSearch
                optionFilterProp="label"
                disabled={Boolean(accountEditing) && !canManage}
                placeholder="默认归属当前登录用户"
                options={directoryUsers.map((user) => ({
                  value: user.user_id || user.username,
                  label: `${user.display_name || user.username}（${user.username}）`,
                }))}
              />
            </Form.Item>
          )}
          <Form.Item name="label" label="机器人名称" rules={[{ required: true, message: '请填写机器人名称' }]}>
            <Input placeholder="例如：销售部企业微信" maxLength={100} />
          </Form.Item>
          <Form.Item name="employee_id" label="绑定员工" rules={[{ required: true, message: '请选择员工' }]}>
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
          {accountScopeValue === 'personal' && (
            <Form.Item name="visibility" label="可见性" extra="私有仅归属人与被授权用户/部门可用">
              <Select
                options={[
                  { value: 'private', label: '私有' },
                  { value: 'shared', label: '共享（按授权主体）' },
                ]}
              />
            </Form.Item>
          )}
          <Form.Item
            name="unauth_reply"
            label="未授权提示语"
            extra="外部用户未绑定或无使用权时回复的统一文案；留空默认“暂无使用权限”"
          >
            <Input placeholder="暂无使用权限" maxLength={200} />
          </Form.Item>
          <Form.Item name="enabled" label="保存后启用" valuePropName="checked">
            <Switch />
          </Form.Item>
          {accountChannel?.setup.fields
            .filter((field) => field.name !== 'project_id')
            .map((field) => (
              <Form.Item
                key={field.name}
                name={field.name}
                label={field.label}
                extra={field.help || (accountEditing && field.type === 'secret' ? '留空保留已保存凭据' : undefined)}
                valuePropName={field.type === 'boolean' ? 'checked' : 'value'}
                rules={!accountEditing && field.required
                  ? [{ required: true, message: `请填写 ${field.label}` }]
                  : undefined}
              >
                {fieldControl(field, projects)}
              </Form.Item>
            ))}
        </Form>
      </Modal>

      <Modal
        title={grantAccount ? `授权 · ${grantAccount.label}` : '授权'}
        open={grantOpen}
        onCancel={() => setGrantOpen(false)}
        footer={null}
        width={680}
        destroyOnHidden
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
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
            style={{ flex: 1, minWidth: 220 }}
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
                options={directoryUsers.map((user) => ({
                  value: user.user_id || user.username,
                  label: `${user.display_name || user.username}（${user.username}）`,
                }))}
              />
            )}
          </Form.Item>
          <Form.Item name="role">
            <Select
              style={{ width: 130 }}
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
          style={{ marginTop: 16 }}
          dataSource={grants}
          pagination={false}
          columns={[
            {
              title: '主体类型',
              dataIndex: 'principal_type',
              width: 90,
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
              width: 100,
              render: (role: string) => (
                <Tag color={role === 'owner' ? 'blue' : role === 'manager' ? 'gold' : 'default'}>
                  {role}
                </Tag>
              ),
            },
            {
              title: '授权人',
              dataIndex: 'granted_by',
              width: 110,
              render: (value: string | null) => value || '—',
            },
            {
              title: '操作',
              key: 'actions',
              width: 80,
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
    </>
  )
}
