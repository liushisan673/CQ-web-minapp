import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ApartmentOutlined,
  CloudUploadOutlined,
  DeleteOutlined,
  DisconnectOutlined,
  EditOutlined,
  KeyOutlined,
  LockOutlined,
  ProfileOutlined,
  UnlockOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Drawer,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import { api } from '../api'
import type {
  AppUser,
  ChannelIdentity,
  DirectoryUser,
  Department,
  RoleInfo,
  UserDepartment,
  UserOverview,
} from '../types'

const IMPORT_TEMPLATE = JSON.stringify({
  departments: [
    { dept_id: 'D100', name: '新部门' },
  ],
  users: [
    {
      username: 'zhangsan',
      password: 'Passw0rd!',
      role: 'member',
      display_name: '张三',
      email: 'zhangsan@example.com',
      mobile: '',
      title: '工程师',
      department_ids: ['D100'],
      primary_department_id: 'D100',
      position: '',
    },
  ],
}, null, 2)

interface CreateValues {
  username: string
  password: string
  role: 'admin' | 'member'
  display_name?: string
  email?: string
  mobile?: string
  title?: string
  department_ids?: string[]
  primary_department_id?: string
}

interface EditValues {
  role: 'admin' | 'member'
  status: 'active' | 'disabled'
  password?: string
  display_name?: string
  email?: string
  mobile?: string
  title?: string
}

interface DeptValues {
  department_ids?: string[]
  primary_department_id?: string
}

function deptDepth(flat: Department[]): Record<string, number> {
  const byId = new Map(flat.map((item) => [item.dept_id, item]))
  const depth: Record<string, number> = {}
  flat.forEach((item) => {
    let level = 0
    let current = item.parent_id
    const guard = new Set<string>()
    while (current && byId.has(current) && !guard.has(current)) {
      guard.add(current)
      level += 1
      current = byId.get(current)!.parent_id
    }
    depth[item.dept_id] = level
  })
  return depth
}

function deptLabel(item: Department, depth: Record<string, number>): string {
  return `${'　'.repeat(depth[item.dept_id] || 0)}${item.name}（${item.dept_id}）`
}

export default function UsersPage({
  initialTab = 'users',
}: {
  initialTab?: 'users' | 'identities'
} = {}) {
  const { message, modal } = App.useApp()
  const [activeTab, setActiveTab] = useState<'users' | 'identities'>(initialTab)
  const [identities, setIdentities] = useState<ChannelIdentity[]>([])
  const [identityUsers, setIdentityUsers] = useState<AppUser[]>([])
  const [identityDrafts, setIdentityDrafts] = useState<Record<string, string>>({})
  const [identitySaving, setIdentitySaving] = useState('')
  const [identityLoading, setIdentityLoading] = useState(false)
  const [identityChannelFilter, setIdentityChannelFilter] = useState<string | undefined>(undefined)
  const [identityStatusFilter, setIdentityStatusFilter] = useState<'all' | 'pending' | 'bound'>('all')
  const [users, setUsers] = useState<DirectoryUser[]>([])
  const [departments, setDepartments] = useState<Department[]>([])
  const [loading, setLoading] = useState(false)
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<DirectoryUser | null>(null)
  const [saving, setSaving] = useState(false)
  const [createForm] = Form.useForm<CreateValues>()
  const [editForm] = Form.useForm<EditValues>()
  const [deptEditing, setDeptEditing] = useState<DirectoryUser | null>(null)
  const [deptSaving, setDeptSaving] = useState(false)
  const [deptForm] = Form.useForm<DeptValues>()
  const [roleUser, setRoleUser] = useState<DirectoryUser | null>(null)
  const [roleList, setRoleList] = useState<RoleInfo[]>([])
  const [roleGrants, setRoleGrants] = useState<Array<{
    role_id: string
    scope_type: 'company' | 'department'
    scope_id: string
  }>>([])
  const [roleLoading, setRoleLoading] = useState(false)
  const [roleSaving, setRoleSaving] = useState(false)
  const [overviewUser, setOverviewUser] = useState<DirectoryUser | null>(null)
  const [overview, setOverview] = useState<UserOverview | null>(null)
  const [overviewLoading, setOverviewLoading] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [importText, setImportText] = useState(IMPORT_TEMPLATE)
  const [importResult, setImportResult] = useState<{
    dry_run: boolean
    departments: { created: number; updated: number }
    users: { created: number; skipped: number }
    members: number
    total_departments?: number
  } | null>(null)
  const [importing, setImporting] = useState(false)
  const [deptFilter, setDeptFilter] = useState<string | undefined>(undefined)
  const [includeChildren, setIncludeChildren] = useState(true)
  const [keywordDraft, setKeywordDraft] = useState('')
  const [keyword, setKeyword] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [result, org] = await Promise.all([
        api.authUsers({
          department_id: deptFilter,
          include_children: includeChildren,
          keyword: keyword || undefined,
        }),
        api.departments().catch(() => ({ items: [], flat: [], total: 0 })),
      ])
      setUsers(result.items)
      setDepartments(org.flat)
    } catch (error) {
      message.error((error as Error).message || '用户列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [deptFilter, includeChildren, keyword, message])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    setActiveTab(initialTab)
  }, [initialTab])

  const identityKey = (item: ChannelIdentity) => `${item.channel}:${item.external_user_id}`

  const loadIdentities = useCallback(async () => {
    setIdentityLoading(true)
    try {
      const result = await api.channelIdentities(identityChannelFilter)
      setIdentities(result.items)
      setIdentityUsers(result.users)
      setIdentityDrafts(Object.fromEntries(result.items.map((item) => [
        identityKey(item), item.username || item.user_id || '',
      ])))
    } catch (error) {
      message.error(`加载外部身份失败：${(error as Error).message}`)
    } finally {
      setIdentityLoading(false)
    }
  }, [identityChannelFilter, message])

  useEffect(() => {
    if (activeTab === 'identities') void loadIdentities()
  }, [activeTab, loadIdentities])

  async function bindIdentity(item: ChannelIdentity) {
    const key = identityKey(item)
    const userId = (identityDrafts[key] ?? '').trim()
    if (!userId) {
      message.warning('请选择或输入统一用户 ID')
      return
    }
    setIdentitySaving(key)
    try {
      await api.bindChannelIdentity({
        channel: item.channel,
        external_user_id: item.external_user_id,
        user_id: userId,
        display_name: item.display_name,
      })
      message.success('绑定已保存')
      await loadIdentities()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setIdentitySaving('')
    }
  }

  const depth = useMemo(() => deptDepth(departments), [departments])
  const deptOptions = useMemo(
    () => departments.map((item) => ({
      value: item.dept_id,
      label: deptLabel(item, depth),
      disabled: item.status !== 'active',
    })),
    [departments, depth],
  )
  const deptNameMap = useMemo(
    () => Object.fromEntries(departments.map((item) => [item.dept_id, item.name])),
    [departments],
  )
  const createDeptIds = Form.useWatch('department_ids', createForm) as string[] | undefined
  const createPrimary = Form.useWatch('primary_department_id', createForm) as string | undefined
  const deptModalIds = Form.useWatch('department_ids', deptForm) as string[] | undefined
  const deptModalPrimary = Form.useWatch('primary_department_id', deptForm) as string | undefined

  async function createUser() {
    const values = await createForm.validateFields()
    const selected = values.department_ids || []
    const primary = values.primary_department_id && selected.includes(values.primary_department_id)
      ? values.primary_department_id
      : (selected[0] || '')
    setSaving(true)
    try {
      await api.createAuthUser({
        username: values.username.trim(),
        password: values.password,
        role: values.role,
        display_name: values.display_name?.trim() || '',
        email: values.email?.trim() || '',
        mobile: values.mobile?.trim() || '',
        title: values.title?.trim() || '',
        department_id: primary,
        department_ids: selected,
      })
      message.success('用户已创建')
      setCreating(false)
      createForm.resetFields()
      await load()
    } catch (error) {
      message.error((error as Error).message || '创建失败')
    } finally {
      setSaving(false)
    }
  }

  function openEdit(user: DirectoryUser) {
    setEditing(user)
    editForm.setFieldsValue({
      role: user.role,
      status: user.status,
      password: undefined,
      display_name: user.display_name || user.username,
      email: user.email || '',
      mobile: user.mobile || '',
      title: user.title || '',
    })
  }

  async function updateUser() {
    if (!editing) return
    const values = await editForm.validateFields()
    setSaving(true)
    try {
      await api.updateAuthUser(editing.username, {
        role: values.role,
        status: values.status,
        display_name: values.display_name?.trim() || '',
        email: values.email?.trim() || '',
        mobile: values.mobile?.trim() || '',
        title: values.title?.trim() || '',
        ...(values.password ? { password: values.password } : {}),
      })
      message.success('用户已更新；现有会话将在下次请求时生效')
      setEditing(null)
      await load()
    } catch (error) {
      message.error((error as Error).message || '更新失败')
    } finally {
      setSaving(false)
    }
  }

  function openDeptAssign(user: DirectoryUser) {
    setDeptEditing(user)
    const current = user.departments || []
    const ids = current.map((item) => item.dept_id)
    const primary = current.find((item) => item.is_primary)?.dept_id || ids[0]
    deptForm.setFieldsValue({
      department_ids: ids,
      primary_department_id: primary,
    })
  }

  async function saveDeptAssign() {
    if (!deptEditing) return
    const values = await deptForm.validateFields()
    const selected = values.department_ids || []
    const primary = values.primary_department_id && selected.includes(values.primary_department_id)
      ? values.primary_department_id
      : (selected[0] || '')
    const existing = new Map(
      (deptEditing.departments || []).map((item) => [item.dept_id, item]),
    )
    const items = selected.map((deptId) => ({
      dept_id: deptId,
      is_primary: deptId === primary,
      position: existing.get(deptId)?.position || '',
    }))
    setDeptSaving(true)
    try {
      await api.setUserDepartments(deptEditing.username, items)
      message.success('部门归属已保存')
      setDeptEditing(null)
      await load()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setDeptSaving(false)
    }
  }

  async function openRoleAssign(user: DirectoryUser) {
    setRoleUser(user)
    setRoleLoading(true)
    try {
      const [rolesResult, payload] = await Promise.all([
        api.authzRoles(),
        api.userRoles(user.username),
      ])
      setRoleList(rolesResult.items)
      setRoleGrants(payload.grants.map((grant) => ({
        role_id: grant.role_id,
        scope_type: grant.scope_type === 'department' ? 'department' : 'company',
        scope_id: grant.scope_id || '',
      })))
    } catch (error) {
      message.error((error as Error).message || '角色授权加载失败')
      setRoleUser(null)
    } finally {
      setRoleLoading(false)
    }
  }

  function updateRoleGrant(
    index: number,
    patch: Partial<{ role_id: string; scope_type: 'company' | 'department'; scope_id: string }>,
  ) {
    setRoleGrants((prev) => prev.map((item, idx) => (
      idx === index ? { ...item, ...patch } : item
    )))
  }

  async function saveRoleAssign() {
    if (!roleUser) return
    const items = roleGrants.filter((item) => item.role_id.trim())
    if (items.some((item) => item.scope_type === 'department' && !item.scope_id)) {
      message.warning('部门级授权需要选择部门')
      return
    }
    setRoleSaving(true)
    try {
      await api.setUserRoles(
        roleUser.username,
        items.map((item) => ({
          role_id: item.role_id,
          scope_type: item.scope_type,
          scope_id: item.scope_type === 'department' ? item.scope_id : '',
        })),
      )
      message.success('角色授权已保存，权限按下次请求生效')
      setRoleUser(null)
      await load()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setRoleSaving(false)
    }
  }

  async function openOverview(user: DirectoryUser) {
    setOverviewUser(user)
    setOverview(null)
    setOverviewLoading(true)
    try {
      setOverview(await api.userOverview(user.username))
    } catch (error) {
      message.error((error as Error).message || '用户详情加载失败')
      setOverviewUser(null)
    } finally {
      setOverviewLoading(false)
    }
  }

  async function runUserImport(dry: boolean) {
    setImporting(true)
    setImportResult(null)
    try {
      const parsed = JSON.parse(importText || '{}')
      const result = await api.importAuthUsers({
        departments: parsed.departments || [],
        users: parsed.users || [],
        dry_run: dry,
      })
      setImportResult(result)
      if (!dry && result.errors.length === 0) {
        message.success('用户与部门导入完成')
        await load()
      }
    } catch (error) {
      message.error((error as Error).message || '导入失败（请检查格式）')
    } finally {
      setImporting(false)
    }
  }

  function unlockLogin(user: DirectoryUser) {
    modal.confirm({
      title: `解除 ${user.username} 的登录限制？`,
      content: '将清除该账号在所有来源的失败计数与持久锁定；同一来源跨账号的密码喷洒防护仍然保留。操作会写入管理审计。',
      okText: '解除限制',
      cancelText: '取消',
      onOk: async () => {
        try {
          const result = await api.unlockAuthUserLogin(user.username)
          message.success(`已清除 ${result.deleted_attempts} 条失败记录`)
          await load()
        } catch (error) {
          message.error((error as Error).message || '解除限制失败')
        }
      },
    })
  }

  function forceLogout(user: DirectoryUser) {
    modal.confirm({
      title: `让 ${user.username} 的所有设备下线？`,
      content: '该账号当前的登录会话会立即失效，需要重新登录；账号本身与失败计数不变。操作会写入管理审计。',
      okText: '强制下线',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          const result = await api.forceLogoutAuthUser(user.username)
          message.success(`已下线 ${result.revoked} 个会话`)
        } catch (error) {
          message.error((error as Error).message || '强制下线失败')
        }
      },
    })
  }

  function removeUser(user: DirectoryUser) {
    modal.confirm({
      title: `删除用户 ${user.username}？`,
      content: '删除后该用户的现有会话立即失效，并移出所属部门；历史审计和项目成员记录保留。',
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteAuthUser(user.username)
          message.success('用户已删除')
          await load()
        } catch (error) {
          message.error((error as Error).message || '删除失败')
        }
      },
    })
  }

  function renderDepartments(user: DirectoryUser) {
    const list: UserDepartment[] = user.departments || []
    if (list.length === 0) {
      return user.department_name || user.department_id || '—'
    }
    return (
      <Space size={4} wrap>
        {list.map((dep) => (
          <Tag
            key={dep.dept_id}
            color={dep.is_primary ? 'blue' : 'default'}
            icon={dep.is_primary ? <ApartmentOutlined /> : undefined}
          >
            {dep.dept_name || deptNameMap[dep.dept_id] || dep.dept_id}
            {dep.is_primary ? '·主' : ''}
          </Tag>
        ))}
      </Space>
    )
  }

  const columns: ColumnsType<DirectoryUser> = [
    {
      title: '用户',
      dataIndex: 'username',
      key: 'username',
      render: (value: string, row) => (
        <Space direction="vertical" size={0}>
          <Space size={6} wrap>
            <Typography.Text strong>{row.display_name || value}</Typography.Text>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {value}
            </Typography.Text>
            {row.source === 'environment' && <Tag>环境变量</Tag>}
            {row.locked_until && (
              <Tag color="red" icon={<LockOutlined />}>
                锁定至 {dayjs(row.locked_until).format('HH:mm')}
              </Tag>
            )}
          </Space>
          <Tooltip title={row.user_id}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              ID: {(row.user_id || value).slice(0, 12)}
            </Typography.Text>
          </Tooltip>
        </Space>
      ),
    },
    {
      title: '角色',
      dataIndex: 'role',
      key: 'role',
      width: 110,
      render: (role: string) => (
        <Tag color={role === 'admin' ? 'gold' : 'blue'}>
          {role === 'admin' ? '管理员' : '成员'}
        </Tag>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (status: string) => (
        <Tag color={status === 'active' ? 'green' : 'default'}>
          {status === 'active' ? '有效' : '已停用'}
        </Tag>
      ),
    },
    {
      title: '所属部门（苍擎）',
      key: 'departments',
      render: (_, row) => renderDepartments(row),
    },
    {
      title: '来源',
      dataIndex: 'source',
      key: 'source',
      width: 120,
      render: (source: string) => (source === 'database' ? '数据库目录' : '部署配置'),
    },
    {
      title: '操作',
      key: 'actions',
      width: 540,
      render: (_, row) => (
        <Space size={4} wrap>
          <Button
            type="text"
            size="small"
            icon={<ProfileOutlined />}
            onClick={() => void openOverview(row)}
          >
            详情
          </Button>
          <Button
            type="text"
            size="small"
            icon={<SafetyOutlined />}
            onClick={() => void openRoleAssign(row)}
          >
            角色
          </Button>
          <Button
            type="text"
            size="small"
            icon={<ApartmentOutlined />}
            onClick={() => openDeptAssign(row)}
          >
            部门
          </Button>
          <Button
            type="text"
            size="small"
            icon={<UnlockOutlined />}
            onClick={() => unlockLogin(row)}
          >
            解除限制
          </Button>
          <Button
            type="text"
            size="small"
            icon={<DisconnectOutlined />}
            onClick={() => forceLogout(row)}
          >
            强制下线
          </Button>
          {row.editable ? (
            <>
              <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(row)}>
                编辑
              </Button>
              <Button type="text" size="small" danger icon={<DeleteOutlined />} onClick={() => removeUser(row)}>
                删除
              </Button>
            </>
          ) : (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              环境账号请改 CQ_AUTH_USERS
            </Typography.Text>
          )}
        </Space>
      ),
    },
  ]

  const pendingIdentityCount = identities.filter((item) => !item.user_id).length
  const visibleIdentities = identities.filter((item) => {
    if (identityStatusFilter === 'pending') return !item.user_id
    if (identityStatusFilter === 'bound') return Boolean(item.user_id)
    return true
  })

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <div>
        <Typography.Title level={4} style={{ margin: 0 }}>用户与权限</Typography.Title>
        <Typography.Text type="secondary">
          管理苍擎控制台账号、角色、所属苍擎部门、基础资料与外部平台身份映射。
        </Typography.Text>
      </div>
      <Tabs
        activeKey={activeTab}
        onChange={(key) => setActiveTab(key as 'users' | 'identities')}
        items={[
          {
            key: 'users',
            label: '用户账号',
            children: (
              <Space direction="vertical" size={16} style={{ width: '100%' }}>
                <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                  <Space>
                    <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
                      刷新
                    </Button>
                    <Button icon={<CloudUploadOutlined />} onClick={() => {
                      setImportOpen(true)
                      setImportResult(null)
                      if (!importText) setImportText(IMPORT_TEMPLATE)
                    }}>
                      批量导入
                    </Button>
                    <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreating(true)}>
                      新建用户
                    </Button>
                  </Space>
                </Space>

                <Space wrap size={8}>
                  <Select
                    allowClear
                    showSearch
                    optionFilterProp="label"
                    style={{ width: 240 }}
                    placeholder="按苍擎部门筛选（含子部门）"
                    value={deptFilter}
                    onChange={(value) => setDeptFilter(value)}
                    options={deptOptions}
                  />
                  <Space size={6}>
                    <Switch size="small" checked={includeChildren} onChange={setIncludeChildren} />
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>包含子部门</Typography.Text>
                  </Space>
                  <Input
                    allowClear
                    style={{ width: 260 }}
                    value={keywordDraft}
                    onChange={(event) => setKeywordDraft(event.target.value)}
                    onPressEnter={() => setKeyword(keywordDraft.trim())}
                    placeholder="搜索显示名 / 账号 / 邮箱 / 手机"
                    prefix={<SearchOutlined />}
                  />
                  <Button onClick={() => setKeyword(keywordDraft.trim())}>查询</Button>
                </Space>

                <Table
                  rowKey={(row) => row.user_id || `${row.source}:${row.username}`}
                  columns={columns}
                  dataSource={users}
                  loading={loading}
                  pagination={false}
                  size="middle"
                />
                <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 0 }}>
                  所属部门为苍擎本地部门（可来自手工创建、组织导入或外部组织同步）。
                  至少保留一个有效管理员；部门负责人可在「组织与部门」中设置。
                </Typography.Paragraph>
              </Space>
            ),
          },
          {
            key: 'identities',
            label: pendingIdentityCount ? `外部身份（待绑定 ${pendingIdentityCount}）` : '外部身份',
            children: (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                <Space wrap size={8} style={{ justifyContent: 'space-between', width: '100%' }}>
                  <Space wrap size={8}>
                    <Select
                      allowClear
                      style={{ width: 140 }}
                      placeholder="全部渠道"
                      value={identityChannelFilter}
                      onChange={(value) => setIdentityChannelFilter(value)}
                      options={[
                        { value: 'wecom', label: '企业微信' },
                        { value: 'feishu', label: '飞书' },
                        { value: 'dingtalk', label: '钉钉' },
                        { value: 'weixin', label: '微信' },
                      ]}
                    />
                    <Select
                      style={{ width: 130 }}
                      value={identityStatusFilter}
                      onChange={(value) => setIdentityStatusFilter(value)}
                      options={[
                        { value: 'all', label: '全部状态' },
                        { value: 'pending', label: '待绑定' },
                        { value: 'bound', label: '已绑定' },
                      ]}
                    />
                    <Button
                      icon={<ReloadOutlined />}
                      loading={identityLoading}
                      onClick={() => void loadIdentities()}
                    >
                      刷新
                    </Button>
                  </Space>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    把企业微信/飞书/钉钉外部用户映射到苍擎账号（不是绑定机器人）
                  </Typography.Text>
                </Space>
                <Table
                  rowKey={(row) => `${row.channel}:${row.external_user_id}`}
                  size="small"
                  loading={identityLoading}
                  dataSource={visibleIdentities}
                  pagination={{ pageSize: 10, showSizeChanger: false }}
                  locale={{ emptyText: '暂无外部身份；渠道收到消息或组织同步后会出现在这里' }}
                  columns={[
                    {
                      title: '渠道',
                      dataIndex: 'channel',
                      key: 'channel',
                      width: 100,
                      render: (value: string) => <Tag>{value}</Tag>,
                    },
                    {
                      title: '外部用户',
                      key: 'external',
                      render: (_, record) => (
                        <Space direction="vertical" size={0}>
                          <Space size={6}>
                            <Typography.Text>{record.display_name || record.external_user_id}</Typography.Text>
                            {!record.user_id && <Tag color="orange">待绑定</Tag>}
                          </Space>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {record.external_user_id}
                            {record.external_union_id ? ` · union ${record.external_union_id}` : ''}
                          </Typography.Text>
                        </Space>
                      ),
                    },
                    {
                      title: '绑定苍擎账号',
                      key: 'user',
                      width: 260,
                      render: (_, record) => {
                        const key = identityKey(record)
                        return (
                          <Select
                            showSearch
                            allowClear
                            style={{ width: '100%' }}
                            optionFilterProp="label"
                            value={identityDrafts[key] || undefined}
                            placeholder="选择苍擎用户"
                            options={identityUsers.map((user) => {
                              const value = user.username || user.id
                              return {
                                value,
                                label: user.display_name && user.display_name !== value
                                  ? `${user.display_name}（${value}）` : value,
                              }
                            })}
                            onChange={(value) => setIdentityDrafts((prev) => ({
                              ...prev,
                              [key]: value || '',
                            }))}
                          />
                        )
                      },
                    },
                    {
                      title: '操作',
                      key: 'bind',
                      width: 100,
                      render: (_, record) => (
                        <Button
                          type="link"
                          size="small"
                          loading={identitySaving === identityKey(record)}
                          onClick={() => void bindIdentity(record)}
                        >
                          保存绑定
                        </Button>
                      ),
                    },
                  ]}
                />
              </Space>
            ),
          },
        ]}
      />

      <Modal
        title="新建控制台用户"
        open={creating}
        onCancel={() => setCreating(false)}
        onOk={() => void createUser()}
        confirmLoading={saving}
        okText="创建"
        cancelText="取消"
        destroyOnHidden
        width={560}
      >
        <Form form={createForm} layout="vertical" initialValues={{ role: 'member' }}>
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item
              name="username"
              label="账号"
              style={{ flex: 1 }}
              rules={[
                { required: true, message: '请输入账号' },
                { min: 2, max: 64, message: '长度需为 2–64 个字符' },
                { pattern: /^[A-Za-z0-9_.@-]+$/, message: '仅支持字母、数字及 _ . @ -' },
              ]}
            >
              <Input autoComplete="off" placeholder="例如 zhangsan" />
            </Form.Item>
            <Form.Item name="display_name" label="显示名" style={{ flex: 1 }}>
              <Input placeholder="例如 张三" maxLength={120} />
            </Form.Item>
          </Space>
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item
              name="password"
              label="初始密码"
              style={{ flex: 1 }}
              rules={[{ required: true, message: '请输入初始密码' }, { min: 8, message: '至少 8 位' }]}
            >
              <Input.Password autoComplete="new-password" placeholder="至少 8 位" />
            </Form.Item>
            <Form.Item name="role" label="角色" style={{ flex: 1 }} rules={[{ required: true }]}>
              <Select options={[
                { value: 'member', label: '成员：可使用授权项目，不能进入管理写操作' },
                { value: 'admin', label: '管理员：可管理本租户员工、模型、用户等' },
              ]} />
            </Form.Item>
          </Space>
          <Form.Item
            name="department_ids"
            label="所属部门（苍擎，可多选）"
            extra="创建后也可以在用户列表里点「部门」单独调整"
          >
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="选择部门（可留空）"
              options={deptOptions}
            />
          </Form.Item>
          {(createDeptIds?.length || 0) > 1 && (
            <Form.Item name="primary_department_id" label="主部门">
              <Select
                placeholder="默认第一个所选部门为主部门"
                options={deptOptions.filter((item) => (createDeptIds || []).includes(item.value))}
              />
            </Form.Item>
          )}
          {createPrimary && !(createDeptIds || []).includes(createPrimary) && (
            <Typography.Text type="warning" style={{ fontSize: 12 }}>
              主部门不在已选部门中，提交时将自动使用第一个部门。
            </Typography.Text>
          )}
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item name="email" label="邮箱（可选）" style={{ flex: 1 }}>
              <Input placeholder="name@company.com" maxLength={200} />
            </Form.Item>
            <Form.Item name="mobile" label="手机（可选）" style={{ flex: 1 }}>
              <Input placeholder="13800000000" maxLength={40} />
            </Form.Item>
          </Space>
          <Form.Item name="title" label="岗位（可选）">
            <Input placeholder="例如 产品经理" maxLength={120} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={`编辑用户 ${editing?.username ?? ''}`}
        open={editing !== null}
        onCancel={() => setEditing(null)}
        onOk={() => void updateUser()}
        confirmLoading={saving}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="display_name" label="显示名">
            <Input placeholder="留空则展示账号" maxLength={120} />
          </Form.Item>
          <Form.Item name="role" label="角色" rules={[{ required: true }]}>
            <Select options={[
              { value: 'member', label: '成员' },
              { value: 'admin', label: '管理员' },
            ]} />
          </Form.Item>
          <Form.Item name="status" label="状态" rules={[{ required: true }]}>
            <Select options={[
              { value: 'active', label: '有效' },
              { value: 'disabled', label: '停用并撤销现有会话' },
            ]} />
          </Form.Item>
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item name="email" label="邮箱" style={{ flex: 1 }}>
              <Input placeholder="name@company.com" maxLength={200} />
            </Form.Item>
            <Form.Item name="mobile" label="手机" style={{ flex: 1 }}>
              <Input placeholder="13800000000" maxLength={40} />
            </Form.Item>
          </Space>
          <Form.Item name="title" label="岗位">
            <Input placeholder="例如 产品经理" maxLength={120} />
          </Form.Item>
          <Form.Item
            name="password"
            label="重置密码（留空则不修改）"
            rules={[{ min: 8, message: '至少 8 位' }]}
          >
            <Input.Password prefix={<KeyOutlined />} autoComplete="new-password" placeholder="输入新密码" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={deptEditing ? `分配部门 · ${deptEditing.display_name || deptEditing.username}` : '分配部门'}
        open={deptEditing !== null}
        onCancel={() => setDeptEditing(null)}
        onOk={() => void saveDeptAssign()}
        confirmLoading={deptSaving}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
        width={520}
      >
        <Form form={deptForm} layout="vertical">
          <Form.Item
            name="department_ids"
            label="所属部门（苍擎，可多选）"
            extra="不选表示移出全部部门；环境变量账号同样可以挂部门"
          >
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="选择部门"
              options={deptOptions}
            />
          </Form.Item>
          {(deptModalIds?.length || 0) > 1 && (
            <Form.Item name="primary_department_id" label="主部门">
              <Select
                placeholder="默认第一个所选部门为主部门"
                options={deptOptions.filter((item) => (deptModalIds || []).includes(item.value))}
              />
            </Form.Item>
          )}
          {deptModalPrimary && !(deptModalIds || []).includes(deptModalPrimary) && (
            <Typography.Text type="warning" style={{ fontSize: 12 }}>
              主部门不在已选部门中，保存时将自动使用第一个部门。
            </Typography.Text>
          )}
        </Form>
      </Modal>

      <Modal
        title={roleUser ? `角色授权 · ${roleUser.display_name || roleUser.username}` : '角色授权'}
        open={roleUser !== null}
        onCancel={() => setRoleUser(null)}
        onOk={() => void saveRoleAssign()}
        confirmLoading={roleSaving}
        okText="保存"
        cancelText="取消"
        width={640}
        destroyOnHidden
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="公司级授权对该角色在租户内生效；部门级授权只对指定部门及其子部门（取决于角色数据范围）生效。"
            description="例如：给某用户授予 department_admin + 部门级（研发部），该用户即可管理研发部及子部门的成员。旧管理员账号默认拥有租户管理员全部权限。"
          />
          {roleLoading ? (
            <div style={{ padding: 24, textAlign: 'center' }}><Spin /></div>
          ) : (
            <>
              {roleGrants.length === 0 && (
                <Typography.Text type="secondary">
                  暂无管理角色授权；普通成员默认只有工作区对话与个人资源权限。
                </Typography.Text>
              )}
              {roleGrants.map((grant, index) => (
                <Space key={index} wrap align="start">
                  <Select
                    style={{ width: 200 }}
                    placeholder="选择角色"
                    value={grant.role_id || undefined}
                    options={roleList.map((role) => ({
                      value: role.role_id,
                      label: `${role.name}（${role.role_id}）`,
                    }))}
                    onChange={(value) => updateRoleGrant(index, { role_id: value })}
                  />
                  <Select
                    style={{ width: 120 }}
                    value={grant.scope_type}
                    options={[
                      { value: 'company', label: '公司级' },
                      { value: 'department', label: '部门级' },
                    ]}
                    onChange={(value) => updateRoleGrant(index, {
                      scope_type: value,
                      scope_id: value === 'company' ? '' : grant.scope_id,
                    })}
                  />
                  {grant.scope_type === 'department' && (
                    <Select
                      style={{ width: 200 }}
                      placeholder="选择部门"
                      value={grant.scope_id || undefined}
                      options={deptOptions.filter((item) => !item.disabled)}
                      onChange={(value) => updateRoleGrant(index, { scope_id: value })}
                    />
                  )}
                  <Button
                    type="text"
                    danger
                    onClick={() => setRoleGrants((prev) =>
                      prev.filter((_, idx) => idx !== index),
                    )}
                  >
                    移除
                  </Button>
                </Space>
              ))}
              <Button
                type="dashed"
                icon={<PlusOutlined />}
                onClick={() => setRoleGrants((prev) => [
                  ...prev,
                  { role_id: '', scope_type: 'company', scope_id: '' },
                ])}
              >
                添加角色授权
              </Button>
            </>
          )}
        </Space>
      </Modal>

      <Drawer
        title={overviewUser ? `用户详情 · ${overviewUser.display_name || overviewUser.username}` : '用户详情'}
        open={overviewUser !== null}
        onClose={() => {
          setOverviewUser(null)
          setOverview(null)
        }}
        width={560}
        destroyOnHidden
      >
        {overviewLoading ? (
          <div style={{ padding: 24, textAlign: 'center' }}><Spin /></div>
        ) : overview ? (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <div>
              <Typography.Title level={5} style={{ marginTop: 0 }}>基础信息</Typography.Title>
              <Space direction="vertical" size={4}>
                <div>
                  <Typography.Text type="secondary">显示名：</Typography.Text>
                  {overview.user.display_name || overview.user.username}（{overview.user.username}）
                </div>
                <div>
                  <Typography.Text type="secondary">用户 ID：</Typography.Text>
                  {overview.user.user_id}
                </div>
                <div>
                  <Typography.Text type="secondary">角色/状态：</Typography.Text>
                  {overview.user.role === 'admin' ? '管理员' : '成员'} · {overview.user.status === 'active' ? '有效' : '已停用'} · {overview.user.source === 'environment' ? '环境账号' : '数据库目录'}
                </div>
                <div>
                  <Typography.Text type="secondary">资料：</Typography.Text>
                  {[overview.user.email, overview.user.mobile, overview.user.title].filter(Boolean).join(' / ') || '—'}
                </div>
                <div>
                  <Typography.Text type="secondary">所属部门：</Typography.Text>
                  {(overview.user.departments || []).length ? (
                    <Space size={4} wrap>
                      {(overview.user.departments || []).map((dep) => (
                        <Tag key={dep.dept_id} color={dep.is_primary ? 'blue' : 'default'}>
                          {dep.dept_name || dep.dept_id}{dep.is_primary ? '·主' : ''}
                        </Tag>
                      ))}
                    </Space>
                  ) : '—'}
                </div>
              </Space>
            </div>

            <div>
              <Typography.Title level={5}>角色与权限</Typography.Title>
              <Space direction="vertical" size={6}>
                <Space size={4} wrap>
                  {(overview.roles || []).length ? overview.roles.map((role) => (
                    <Tag key={`${role.role_id}:${role.scope_type}:${role.scope_id}`} color="gold">
                      {role.name}
                      {role.scope_type === 'department' && role.scope_id
                        ? `（部门 ${role.scope_id}）` : '（公司级）'}
                    </Tag>
                  )) : <Typography.Text type="secondary">普通成员（无管理角色）</Typography.Text>}
                </Space>
                <Space size={4} wrap>
                  {(overview.permissions || []).length
                    ? overview.permissions.map((code) => <Tag key={code}>{code}</Tag>)
                    : <Typography.Text type="secondary">无管理权限码</Typography.Text>}
                </Space>
                {(overview.managed_departments || []).length > 0 && (
                  <div>
                    <Typography.Text type="secondary">管理部门：</Typography.Text>
                    {overview.managed_departments.map((dep) => (
                      <Tag key={dep.dept_id}>{dep.name}</Tag>
                    ))}
                  </div>
                )}
              </Space>
            </div>

            <div>
              <Typography.Title level={5}>资源授权</Typography.Title>
              {overview.resource_grants.total === 0 ? (
                <Typography.Text type="secondary">暂无项目/渠道账号资源授权</Typography.Text>
              ) : (
                <Space direction="vertical" size={4}>
                  {overview.resource_grants.projects.map((item) => (
                    <div key={item.resource_id}>
                      <Tag color="blue">项目</Tag>
                      {item.resource_name || item.resource_id}
                      {' '}
                      <Tag>{item.role}</Tag>
                    </div>
                  ))}
                  {overview.resource_grants.channels.map((item) => (
                    <div key={item.resource_id}>
                      <Tag color="green">渠道账号</Tag>
                      {item.resource_name || item.resource_id}
                      （{item.channel_name} / {item.mode}）
                      {' '}
                      <Tag>{item.role}</Tag>
                    </div>
                  ))}
                </Space>
              )}
            </div>

            <div>
              <Typography.Title level={5}>外部身份</Typography.Title>
              {overview.external_identities.channel.length === 0
                && overview.external_identities.sso.length === 0 ? (
                  <Typography.Text type="secondary">暂无外部身份绑定</Typography.Text>
                ) : (
                  <Space direction="vertical" size={4}>
                    {overview.external_identities.channel.map((item) => (
                      <div key={`${item.channel}:${item.external_user_id}`}>
                        <Tag>{item.channel}</Tag>
                        {item.display_name || item.external_user_id}（{item.external_user_id}）
                        {item.external_union_id ? ` · union ${item.external_union_id}` : ''}
                      </div>
                    ))}
                    {overview.external_identities.sso.map((item) => (
                      <div key={`${item.provider}:${item.subject}`}>
                        <Tag color="purple">SSO</Tag>
                        {item.provider} / {item.username}（{item.subject}）
                      </div>
                    ))}
                  </Space>
                )}
            </div>

            <div>
              <Typography.Title level={5}>权限与管理变更记录</Typography.Title>
              {overview.audit_history.length === 0 ? (
                <Typography.Text type="secondary">暂无相关记录</Typography.Text>
              ) : (
                <Space direction="vertical" size={4}>
                  {overview.audit_history.slice(0, 20).map((item, idx) => (
                    <div key={idx}>
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        {item.ts ? dayjs(item.ts).format('MM-DD HH:mm') : ''} · {item.actor || '—'} · {item.action || '—'}
                      </Typography.Text>
                      {item.target && (
                        <Typography.Text style={{ fontSize: 12, marginLeft: 6 }}>
                          目标：{item.target}
                        </Typography.Text>
                      )}
                    </div>
                  ))}
                </Space>
              )}
            </div>
          </Space>
        ) : null}
      </Drawer>

      <Modal
        title="批量导入部门与用户"
        open={importOpen}
        width={760}
        onCancel={() => setImportOpen(false)}
        destroyOnHidden
        footer={(
          <Space>
            <Button onClick={() => void runUserImport(true)} loading={importing}>
              预览（不写入）
            </Button>
            <Button type="primary" onClick={() => void runUserImport(false)} loading={importing}>
              导入
            </Button>
            <Button onClick={() => setImportOpen(false)}>关闭</Button>
          </Space>
        )}
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="一次提交可同时创建部门与用户；先预览校验，确认后导入。"
            description="已存在的数据库用户会跳过；部门可引用已有部门或同批新建部门；密码至少 8 位。导入结果会写入管理审计。"
          />
          <Input.TextArea
            rows={14}
            value={importText}
            onChange={(event) => setImportText(event.target.value)}
            placeholder={IMPORT_TEMPLATE}
            style={{ fontFamily: 'monospace', fontSize: 12 }}
          />
          {importResult && (
            <Alert
              type="success"
              showIcon
              message={importResult.dry_run ? '预览结果' : '导入结果'}
              description={(
                <span>
                  部门：新建 {importResult.departments.created}，更新 {importResult.departments.updated}；
                  用户：新建 {importResult.users.created}，跳过 {importResult.users.skipped}；
                  带部门归属用户 {importResult.members}
                </span>
              )}
            />
          )}
        </Space>
      </Modal>
    </Space>
  )
}
