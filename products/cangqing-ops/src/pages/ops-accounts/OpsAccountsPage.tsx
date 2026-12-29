import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Checkbox,
  Form,
  Input,
  Modal,
  Select,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  opsAccountsApi,
  type AccountListFilters,
  type OpsAccount,
  type OpsRole,
} from '../../api/opsAccounts'
import type { PermissionCatalogGroup, PermissionCatalogResponse } from '../../api/types'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import ErrorState from '../../components/common/ErrorState'
import ConfirmDangerModal from '../../components/sensitive/ConfirmDangerModal'
import { formatDateTime } from '../../utils/format'

const ACCOUNT_STATUS_OPTIONS = [
  { value: 'active', label: '正常' },
  { value: 'disabled', label: '已停用' },
  { value: 'locked', label: '已锁定' },
]

const ROLES_BASE_OPTIONS = [
  { value: 'super_admin', label: '超级管理员' },
]

type TempPasswordState = {
  username: string
  password: string
  actionLabel: string
}

function accountStatusTag(row: OpsAccount) {
  if (row.status === 'disabled') return <Tag color="red">已停用</Tag>
  if (row.locked || row.status === 'locked') return <Tag color="orange">已锁定</Tag>
  return <Tag color="green">正常</Tag>
}

export default function OpsAccountsPage() {
  const { hasPerm } = useAuth()
  const canManageAccounts = hasPerm('ops.account.manage')
  const canManageRoles = hasPerm('ops.role.manage')

  const tabItems = useMemo(() => {
    const items: Array<{ key: string; label: string; children: React.ReactNode }> = []
    if (canManageAccounts) {
      items.push({
        key: 'accounts',
        label: '运营账号',
        children: <AccountsTab canManageRoles={canManageRoles} />,
      })
    }
    if (canManageRoles) {
      items.push({
        key: 'roles',
        label: '角色与权限',
        children: <RolesTab />,
      })
    }
    return items
  }, [canManageAccounts, canManageRoles])

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>运营账号与角色</h2>
          <p className="cq-ops-page-desc">
            管理独立运营账号与角色权限矩阵：一次性临时密码仅展示一次、首登强制改密；内置角色只读；权限变更即时生效；不可停用/降级最后一个超管。
          </p>
        </div>
      </div>
      <Tabs
        defaultActiveKey={canManageAccounts ? 'accounts' : 'roles'}
        items={tabItems}
        destroyOnHidden
      />
    </div>
  )
}

function AccountsTab({ canManageRoles }: { canManageRoles: boolean }) {
  const { message } = App.useApp()
  const { hasPerm, user } = useAuth()
  const canManage = hasPerm('ops.account.manage')
  const currentAccountId = user?.account_id ?? ''

  const [draftUsername, setDraftUsername] = useState('')
  const [draftDisplayName, setDraftDisplayName] = useState('')
  const [draftRoleId, setDraftRoleId] = useState<string | undefined>(undefined)
  const [draftStatus, setDraftStatus] = useState<string | undefined>(undefined)
  const [filters, setFilters] = useState<AccountListFilters>({})
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)

  const [items, setItems] = useState<OpsAccount[]>([])
  const [total, setTotal] = useState(0)
  const [roles, setRoles] = useState<OpsRole[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)

  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createForm] = Form.useForm<{
    username: string
    display_name: string
    role_id: string
    reason?: string
  }>()

  const [editTarget, setEditTarget] = useState<OpsAccount | null>(null)
  const [editing, setEditing] = useState(false)
  const [editForm] = Form.useForm<{
    display_name: string
    role_id: string
    reason?: string
  }>()

  const [pendingAction, setPendingAction] = useState<{
    type: 'reset' | 'disable' | 'enable' | 'forceLogout' | 'unlock'
    account: OpsAccount
  } | null>(null)

  const [tempPassword, setTempPassword] = useState<TempPasswordState | null>(null)

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true)
      setError(null)
      try {
        const response = await opsAccountsApi.listAccounts(
          { ...filters, page, page_size: pageSize },
          signal,
        )
        setItems(response.items ?? [])
        setTotal(response.total ?? 0)
      } catch (err) {
        if (signal?.aborted) return
        setError(err)
        setItems([])
        setTotal(0)
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [filters, page, pageSize],
  )

  const loadRoles = useCallback(async () => {
    try {
      const response = await opsAccountsApi.listRoles()
      setRoles(response.items ?? [])
    } catch {
      setRoles([])
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  useEffect(() => {
    void loadRoles()
  }, [loadRoles])

  function applyFilters() {
    setFilters({
      username: draftUsername.trim() || undefined,
      display_name: draftDisplayName.trim() || undefined,
      role_id: draftRoleId || undefined,
      status: draftStatus || undefined,
    })
    setPage(1)
  }

  function resetFilters() {
    setDraftUsername('')
    setDraftDisplayName('')
    setDraftRoleId(undefined)
    setDraftStatus(undefined)
    setFilters({})
    setPage(1)
  }

  const roleOptions = useMemo(() => {
    const map = new Map(ROLES_BASE_OPTIONS.map((item) => [item.value, item.label]))
    for (const role of roles) {
      map.set(role.role_id, `${role.name}${role.is_builtin ? '（内置）' : ''}`)
    }
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }))
  }, [roles])

  async function handleCreate() {
    let values: { username: string; display_name: string; role_id: string; reason?: string }
    try {
      values = await createForm.validateFields()
    } catch {
      return
    }
    setCreating(true)
    try {
      const response = await opsAccountsApi.createAccount(
        {
          username: values.username.trim(),
          display_name: values.display_name?.trim() ?? '',
          role_id: values.role_id,
        },
        values.reason?.trim() || undefined,
      )
      setCreateOpen(false)
      createForm.resetFields()
      message.success('运营账号已创建')
      if (response.temporary_password) {
        setTempPassword({
          username: response.account.username,
          password: response.temporary_password,
          actionLabel: '初始临时密码',
        })
      }
      await load()
      await loadRoles()
    } catch (err) {
      message.error(errorMessage(err, '创建运营账号失败'))
    } finally {
      setCreating(false)
    }
  }

  function openEdit(account: OpsAccount) {
    setEditTarget(account)
    editForm.setFieldsValue({
      display_name: account.display_name,
      role_id: account.role_id,
      reason: '',
    })
  }

  async function handleEdit() {
    if (!editTarget) return
    let values: { display_name: string; role_id: string; reason?: string }
    try {
      values = await editForm.validateFields()
    } catch {
      return
    }
    const isSelf = editTarget.account_id === currentAccountId
    const payload: { display_name?: string; role_id?: string } = {
      display_name: values.display_name.trim(),
    }
    if (!isSelf && canManageRoles && values.role_id !== editTarget.role_id) {
      payload.role_id = values.role_id
    }
    setEditing(true)
    try {
      await opsAccountsApi.updateAccount(
        editTarget.account_id,
        payload,
        values.reason?.trim() || undefined,
      )
      message.success('账号信息已更新')
      setEditTarget(null)
      await load()
    } catch (err) {
      message.error(errorMessage(err, '更新账号失败'))
    } finally {
      setEditing(false)
    }
  }

  async function runPendingAction(reason: string) {
    if (!pendingAction) return
    const { type, account } = pendingAction
    if (type === 'reset') {
      const response = await opsAccountsApi.resetPassword(account.account_id, reason)
      setTempPassword({
        username: account.username,
        password: response.temporary_password,
        actionLabel: '重置后的临时密码',
      })
      message.success('密码已重置，其他会话已失效')
      await load()
      return
    }
    if (type === 'disable') {
      const response = await opsAccountsApi.disableAccount(account.account_id, reason)
      message.success(
        `账号已停用${typeof response.revoked === 'number' ? `，撤销 ${response.revoked} 个会话` : ''}`,
      )
    } else if (type === 'enable') {
      await opsAccountsApi.enableAccount(account.account_id, reason)
      message.success('账号已启用')
    } else if (type === 'forceLogout') {
      const response = await opsAccountsApi.forceLogout(account.account_id, reason)
      message.success(`已强制下线${typeof response.revoked === 'number' ? `（撤销 ${response.revoked} 个会话）` : ''}`)
    } else if (type === 'unlock') {
      await opsAccountsApi.unlockAccount(account.account_id, reason)
      message.success('账号已解锁')
    }
    await load()
  }

  const actionModal = useMemo(() => {
    if (!pendingAction) return null
    const { type, account } = pendingAction
    if (type === 'reset') {
      return {
        title: `重置「${account.username}」密码`,
        description: '系统将生成一次性临时密码（仅本次显示一次），该账号全部现有会话将立即失效，首次登录必须修改密码。',
        impact: `目标账号：${account.display_name || account.username}（${account.username}）；不会向当前账号或其他账号发放密码。`,
        confirmText: '生成并重置密码',
        danger: true,
      }
    }
    if (type === 'disable') {
      return {
        title: `停用账号「${account.username}」`,
        description: '停用后该账号立即无法登录，现有会话全部失效；历史审计保留。',
        impact: `目标账号：${account.display_name || account.username}（${account.username}）。`,
        confirmText: '确认停用',
        danger: true,
      }
    }
    if (type === 'enable') {
      return {
        title: `启用账号「${account.username}」`,
        description: '启用后该账号可重新登录，同时清理登录失败次数与锁定状态。',
        impact: `目标账号：${account.display_name || account.username}（${account.username}）。`,
        confirmText: '确认启用',
        danger: false,
      }
    }
    if (type === 'forceLogout') {
      return {
        title: `强制下线账号「${account.username}」`,
        description: '将撤销该账号全部未过期会话，账号本身状态不变，可重新登录。',
        impact: `目标账号：${account.display_name || account.username}（${account.username}）。`,
        confirmText: '确认强制下线',
        danger: true,
      }
    }
    return {
      title: `解锁账号「${account.username}」`,
      description: '清理登录失败次数与临时锁定时间，使账号恢复正常登录。',
      impact: `目标账号：${account.display_name || account.username}（${account.username}）。`,
      confirmText: '确认解锁',
      danger: false,
    }
  }, [pendingAction])

  const columns: ColumnsType<OpsAccount> = [
    {
      title: '用户名',
      key: 'username',
      width: 170,
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <div className="cq-ops-row">
            <strong>{row.username}</strong>
            {row.account_id === currentAccountId && <Tag color="blue">当前账号</Tag>}
          </div>
          {row.must_change_password && <Tag color="orange">待首次改密</Tag>}
        </div>
      ),
    },
    {
      title: '显示名',
      dataIndex: 'display_name',
      key: 'display_name',
      render: (value: string) => value || '—',
    },
    {
      title: '角色',
      key: 'role',
      render: (_, row) => row.role_name || row.role_id || '—',
    },
    {
      title: '状态',
      key: 'status',
      width: 150,
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <div className="cq-ops-row">{accountStatusTag(row)}</div>
          {row.locked && row.locked_until && (
            <span className="cq-ops-inline-muted">至 {formatDateTime(row.locked_until)}</span>
          )}
          {row.failed_attempts > 0 && (
            <span className="cq-ops-inline-muted">失败 {row.failed_attempts} 次</span>
          )}
        </div>
      ),
    },
    {
      title: '最近登录',
      key: 'last_login',
      width: 180,
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>{formatDateTime(row.last_login_at)}</span>
          {row.last_login_ip && <span className="cq-ops-inline-muted">{row.last_login_ip}</span>}
        </div>
      ),
    },
    {
      title: '创建人',
      key: 'created',
      width: 150,
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>{row.created_by || '—'}</span>
          <span className="cq-ops-inline-muted">{formatDateTime(row.created_at)}</span>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 260,
      render: (_, row) => {
        const isSelf = row.account_id === currentAccountId
        const isDisabled = row.status === 'disabled'
        return (
          <div className="cq-ops-table-actions">
            {canManage && (
              <Button type="link" size="small" onClick={() => openEdit(row)}>
                编辑
              </Button>
            )}
            {canManage && !isSelf && (
              <Button
                type="link"
                size="small"
                onClick={() => setPendingAction({ type: 'reset', account: row })}
              >
                重置密码
              </Button>
            )}
            {canManage &&
              (isDisabled ? (
                <Button
                  type="link"
                  size="small"
                  onClick={() => setPendingAction({ type: 'enable', account: row })}
                >
                  启用
                </Button>
              ) : (
                !isSelf && (
                  <Button
                    type="link"
                    size="small"
                    danger
                    onClick={() => setPendingAction({ type: 'disable', account: row })}
                  >
                    停用
                  </Button>
                )
              ))}
            {canManage && !isSelf && (
              <Button
                type="link"
                size="small"
                onClick={() => setPendingAction({ type: 'forceLogout', account: row })}
              >
                强制下线
              </Button>
            )}
            {canManage && (row.locked || row.status === 'locked' || row.failed_attempts > 0) && (
              <Button
                type="link"
                size="small"
                onClick={() => setPendingAction({ type: 'unlock', account: row })}
              >
                解锁
              </Button>
            )}
          </div>
        )
      },
    },
  ]

  return (
    <div className="cq-ops-stack">
      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">用户名</span>
          <Input
            allowClear
            placeholder="运营账号"
            value={draftUsername}
            onChange={(event) => setDraftUsername(event.target.value)}
            onPressEnter={applyFilters}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">显示名</span>
          <Input
            allowClear
            placeholder="显示名"
            value={draftDisplayName}
            onChange={(event) => setDraftDisplayName(event.target.value)}
            onPressEnter={applyFilters}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">角色</span>
          <Select
            allowClear
            placeholder="全部角色"
            style={{ width: 170 }}
            options={roleOptions}
            value={draftRoleId}
            onChange={(value) => setDraftRoleId(value)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">状态</span>
          <Select
            allowClear
            placeholder="全部状态"
            style={{ width: 130 }}
            options={ACCOUNT_STATUS_OPTIONS}
            value={draftStatus}
            onChange={(value) => setDraftStatus(value)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">&nbsp;</span>
          <div className="cq-ops-row">
            <Button type="primary" onClick={applyFilters}>
              查询
            </Button>
            <Button onClick={resetFilters}>重置</Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void load()}
              title="刷新"
              aria-label="刷新账号列表"
            />
            {canManage && (
              <Button type="primary" onClick={() => setCreateOpen(true)}>
                新建账号
              </Button>
            )}
          </div>
        </div>
      </div>

      {error ? (
        <ErrorState
          title="运营账号加载失败"
          message={errorMessage(error, '请稍后重试')}
          onRetry={() => void load()}
        />
      ) : (
        <Table<OpsAccount>
          size="small"
          rowKey="account_id"
          loading={loading}
          columns={columns}
          dataSource={items}
          scroll={{ x: 1080 }}
          locale={{ emptyText: <EmptyState title="暂无运营账号" description="点击「新建账号」开通运营账号" /> }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (count) => `共 ${count} 条`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage)
              setPageSize(nextSize)
            },
          }}
        />
      )}

      <Modal
        open={createOpen}
        title="新建运营账号"
        okText="创建"
        cancelText="取消"
        confirmLoading={creating}
        onCancel={() => {
          if (!creating) {
            setCreateOpen(false)
            createForm.resetFields()
          }
        }}
        onOk={() => void handleCreate()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <Alert
            type="info"
            showIcon
            title="将自动生成一次性临时密码"
            description="临时密码仅在创建成功后的弹窗中显示一次，请通过安全渠道交给本人；首次登录必须先修改密码。"
          />
          <Form
            form={createForm}
            layout="vertical"
            requiredMark={false}
            initialValues={{ display_name: '' }}
          >
            <Form.Item
              label="用户名"
              name="username"
              rules={[
                { required: true, message: '请输入用户名' },
                {
                  pattern: /^[A-Za-z0-9_.-]{2,64}$/,
                  message: '仅支持 2-64 位字母、数字及 ._-',
                },
              ]}
            >
              <Input autoComplete="off" placeholder="如 ops_editor" />
            </Form.Item>
            <Form.Item label="显示名" name="display_name">
              <Input placeholder="留空则使用用户名" />
            </Form.Item>
            <Form.Item
              label="角色"
              name="role_id"
              rules={[{ required: true, message: '请选择角色' }]}
            >
              <Select
                placeholder="选择运营角色"
                options={roleOptions}
                showSearch
                optionFilterProp="label"
              />
            </Form.Item>
            <Form.Item label="操作原因（可选，记入审计）" name="reason">
              <Input maxLength={200} placeholder="如：新成员入职开通账号" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Modal
        open={editTarget !== null}
        title={editTarget ? `编辑账号「${editTarget.username}」` : '编辑账号'}
        okText="保存"
        cancelText="取消"
        confirmLoading={editing}
        onCancel={() => {
          if (!editing) setEditTarget(null)
        }}
        onOk={() => void handleEdit()}
        destroyOnHidden
      >
        {editTarget && (
          <div className="cq-ops-stack">
            {editTarget.account_id === currentAccountId && (
              <Alert
                type="info"
                showIcon
                title="当前登录账号不可在此修改自身角色或停用自身"
                description="请仅修改显示名；角色与密码请通过其他超管账号或个人设置处理。"
              />
            )}
            {!canManageRoles && editTarget.account_id !== currentAccountId && (
              <Alert
                type="info"
                showIcon
                title="修改账号角色需要权限码 ops.role.manage"
                description="当前仅可修改显示名。"
              />
            )}
            <Form form={editForm} layout="vertical" requiredMark={false}>
              <Form.Item
                label="显示名"
                name="display_name"
                rules={[{ required: true, message: '请输入显示名' }]}
              >
                <Input maxLength={100} />
              </Form.Item>
              <Form.Item label="角色" name="role_id">
                <Select
                  options={roleOptions}
                  disabled={editTarget.account_id === currentAccountId || !canManageRoles}
                  showSearch
                  optionFilterProp="label"
                />
              </Form.Item>
              <Form.Item label="操作原因（可选，记入审计）" name="reason">
                <Input maxLength={200} placeholder="如：调整岗位角色" />
              </Form.Item>
            </Form>
          </div>
        )}
      </Modal>

      <ConfirmDangerModal
        open={pendingAction !== null && actionModal !== null}
        title={actionModal?.title ?? ''}
        description={actionModal?.description}
        impact={actionModal?.impact}
        confirmText={actionModal?.confirmText}
        danger={actionModal?.danger}
        onCancel={() => setPendingAction(null)}
        onConfirm={runPendingAction}
      />

      <TempPasswordModal state={tempPassword} onClose={() => setTempPassword(null)} />
    </div>
  )
}

function TempPasswordModal({
  state,
  onClose,
}: {
  state: TempPasswordState | null
  onClose: () => void
}) {
  return (
    <Modal
      open={state !== null}
      title={state ? `${state.actionLabel}（仅显示一次）` : '一次性临时密码'}
      closable={false}
      maskClosable={false}
      keyboard={false}
      footer={[
        <Button key="close" type="primary" onClick={onClose}>
          我已保存，关闭
        </Button>,
      ]}
    >
      {state && (
        <div className="cq-ops-stack">
          <Alert
            type="warning"
            showIcon
            title="关闭后无法再次查看该临时密码"
            description={`请通过安全渠道交给账号「${state.username}」本人；首次登录必须修改密码。`}
          />
          <div className="cq-ops-temp-password">
            <Typography.Text copyable={{ text: state.password }}>
              {state.password}
            </Typography.Text>
          </div>
          <div className="cq-ops-muted">
            临时密码不会写入审计、日志或本地存储；页面刷新或关闭后即丢失。
          </div>
        </div>
      )}
    </Modal>
  )
}

function RolesTab() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManageRole = hasPerm('ops.role.manage')

  const [roles, setRoles] = useState<OpsRole[]>([])
  const [catalog, setCatalog] = useState<PermissionCatalogResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)

  const [editor, setEditor] = useState<{
    mode: 'view' | 'create' | 'edit'
    role: OpsRole | null
  } | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<OpsRole | null>(null)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [roleResponse, permissionResponse] = await Promise.all([
        opsAccountsApi.listRoles(signal),
        opsAccountsApi.permissions(signal),
      ])
      setRoles(roleResponse.items ?? [])
      setCatalog(permissionResponse)
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
      setRoles([])
      setCatalog(null)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  async function handleSaveRole(payload: {
    name: string
    description: string
    permissions: string[]
    reason: string
  }): Promise<boolean> {
    if (!editor) return false
    setSaving(true)
    setSaveError(null)
    try {
      if (editor.mode === 'create') {
        await opsAccountsApi.createRole(
          {
            name: payload.name,
            description: payload.description,
            permissions: payload.permissions,
          },
          payload.reason,
        )
        message.success('角色已创建')
      } else if (editor.mode === 'edit' && editor.role) {
        const response = await opsAccountsApi.updateRole(
          editor.role.role_id,
          {
            name: payload.name,
            description: payload.description,
            permissions: payload.permissions,
          },
          payload.reason,
        )
        message.success(
          typeof response.affected_accounts === 'number' && response.affected_accounts > 0
            ? `角色权限已更新，已即时对 ${response.affected_accounts} 个账号生效`
            : '角色权限已更新，即时生效',
        )
      }
      setEditor(null)
      await load()
      return true
    } catch (err) {
      setSaveError(errorMessage(err, '保存角色失败'))
      return false
    } finally {
      setSaving(false)
    }
  }

  async function handleDeleteRole(reason: string) {
    if (!deleteTarget) return
    await opsAccountsApi.deleteRole(deleteTarget.role_id, reason)
    message.success('角色已删除')
    await load()
  }

  const columns: ColumnsType<OpsRole> = [
    {
      title: '角色名称',
      key: 'name',
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <div className="cq-ops-row">
            <strong>{row.name}</strong>
            {row.is_builtin && <Tag color="blue">内置</Tag>}
          </div>
          <span className="cq-ops-inline-muted">{row.role_id}</span>
        </div>
      ),
    },
    {
      title: '说明',
      dataIndex: 'description',
      key: 'description',
      render: (value: string) => value || '—',
    },
    {
      title: '权限数',
      dataIndex: 'permission_count',
      key: 'permission_count',
      width: 100,
      render: (value: number, row) => (row.permissions.includes('*') ? '全部权限' : value),
    },
    {
      title: '账号数',
      dataIndex: 'account_count',
      key: 'account_count',
      width: 90,
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 176,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 220,
      render: (_, row) => (
        <div className="cq-ops-table-actions">
          <Button
            type="link"
            size="small"
            onClick={() => {
              setSaveError(null)
              setEditor({ mode: 'view', role: row })
            }}
          >
            查看权限
          </Button>
          {!row.is_builtin && canManageRole && (
            <Button
              type="link"
              size="small"
              onClick={() => {
                setSaveError(null)
                setEditor({ mode: 'edit', role: row })
              }}
            >
              编辑
            </Button>
          )}
          {!row.is_builtin && canManageRole && (
            <Button
              type="link"
              size="small"
              danger
              disabled={row.account_count > 0}
              title={row.account_count > 0 ? '有账号引用的角色不可删除' : undefined}
              onClick={() => setDeleteTarget(row)}
            >
              删除
            </Button>
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="cq-ops-stack">
      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">角色治理</span>
          <div className="cq-ops-row">
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void load()}
              title="刷新"
              aria-label="刷新角色列表"
            />
            {canManageRole && (
              <Button
                type="primary"
                onClick={() => {
                  setSaveError(null)
                  setEditor({ mode: 'create', role: null })
                }}
              >
                新建角色
              </Button>
            )}
          </div>
        </div>
        <div className="cq-ops-filter-item cq-ops-filter-item-grow">
          <span className="cq-ops-form-hint">说明</span>
          <span className="cq-ops-page-desc">
            内置角色只读；自定义角色被账号引用时不可删除；权限矩阵来自 GET /api/ops/permissions，权限变更即时生效。
          </span>
        </div>
      </div>

      {error ? (
        <ErrorState
          title="角色列表加载失败"
          message={errorMessage(error, '请稍后重试')}
          onRetry={() => void load()}
        />
      ) : (
        <Table<OpsRole>
          size="small"
          rowKey="role_id"
          loading={loading}
          columns={columns}
          dataSource={roles}
          pagination={false}
          locale={{ emptyText: <EmptyState title="暂无角色" description="点击「新建角色」创建自定义角色" /> }}
        />
      )}

      <RoleEditorModal
        open={editor !== null}
        mode={editor?.mode ?? 'view'}
        role={editor?.role ?? null}
        catalog={catalog}
        saving={saving}
        error={saveError}
        onCancel={() => {
          if (!saving) {
            setEditor(null)
            setSaveError(null)
          }
        }}
        onSubmit={handleSaveRole}
      />

      <ConfirmDangerModal
        open={deleteTarget !== null}
        title={deleteTarget ? `删除角色「${deleteTarget.name}」` : '删除角色'}
        description="删除后不可恢复；仅未被任何账号引用的自定义角色可删除，内置角色不可删除。"
        impact={
          deleteTarget
            ? `角色：${deleteTarget.name}（${deleteTarget.role_id}）；引用账号数：${deleteTarget.account_count}。`
            : undefined
        }
        confirmText="确认删除"
        danger
        onCancel={() => setDeleteTarget(null)}
        onConfirm={handleDeleteRole}
      />
    </div>
  )
}

function RoleEditorModal({
  open,
  mode,
  role,
  catalog,
  saving,
  error,
  onCancel,
  onSubmit,
}: {
  open: boolean
  mode: 'view' | 'create' | 'edit'
  role: OpsRole | null
  catalog: PermissionCatalogResponse | null
  saving: boolean
  error: string | null
  onCancel: () => void
  onSubmit: (payload: {
    name: string
    description: string
    permissions: string[]
    reason: string
  }) => Promise<boolean>
}) {
  const [form] = Form.useForm<{ name: string; description: string; reason: string }>()
  const [selected, setSelected] = useState<string[]>([])
  const [confirming, setConfirming] = useState(false)

  const groups: PermissionCatalogGroup[] = catalog?.groups ?? []
  const allCodes = useMemo(
    () =>
      (catalog?.items ?? [])
        .map((item) => item.code)
        .filter((code): code is string => Boolean(code)),
    [catalog],
  )
  const groupCodes = (group: PermissionCatalogGroup) =>
    (group.items ?? []).map((item) => item.code).filter((code): code is string => Boolean(code))

  useEffect(() => {
    if (!open) return
    setConfirming(false)
    const rolePermissions = role?.permissions ?? []
    if (rolePermissions.includes('*')) setSelected(allCodes)
    else setSelected(rolePermissions.filter((code) => code !== '*'))
    form.setFieldsValue({
      name: role?.name ?? '',
      description: role?.description ?? '',
      reason: '',
    })
  }, [open, role, allCodes, form])

  function toggle(code: string, checked: boolean) {
    setConfirming(false)
    setSelected((prev) => {
      if (checked) return prev.includes(code) ? prev : [...prev, code]
      return prev.filter((item) => item !== code)
    })
  }

  function setGroup(group: PermissionCatalogGroup, checked: boolean) {
    const codes = groupCodes(group)
    setConfirming(false)
    setSelected((prev) => {
      if (checked) return Array.from(new Set([...prev, ...codes]))
      return prev.filter((item) => !codes.includes(item))
    })
  }

  async function handlePreSave() {
    try {
      await form.validateFields()
    } catch {
      return
    }
    setConfirming(true)
  }

  async function handleConfirmSave() {
    let values: { name: string; description: string; reason: string }
    try {
      values = await form.validateFields()
    } catch {
      setConfirming(false)
      return
    }
    const ordered = allCodes.filter((code) => selected.includes(code))
    setConfirming(false)
    await onSubmit({
      name: values.name.trim(),
      description: values.description?.trim() ?? '',
      permissions: ordered,
      reason: values.reason.trim(),
    })
  }

  const readOnly = mode === 'view'
  const title =
    mode === 'create'
      ? '新建运营角色'
      : mode === 'edit'
        ? `编辑角色「${role?.name ?? ''}」`
        : `查看角色权限「${role?.name ?? ''}」`

  const footer =
    readOnly
      ? [
          <Button key="close" onClick={onCancel}>
            关闭
          </Button>,
        ]
      : confirming
        ? [
            <Button key="back" disabled={saving} onClick={() => setConfirming(false)}>
              返回修改
            </Button>,
            <Button
              key="confirm"
              type="primary"
              danger={Boolean(role && role.account_count > 0)}
              loading={saving}
              onClick={() => void handleConfirmSave()}
            >
              确认保存
            </Button>,
          ]
        : [
            <Button key="cancel" disabled={saving} onClick={onCancel}>
              取消
            </Button>,
            <Button key="pre" type="primary" onClick={() => void handlePreSave()}>
              保存角色
            </Button>,
          ]

  return (
    <Modal
      open={open}
      width={820}
      title={title}
      footer={footer}
      onCancel={() => {
        if (!saving) onCancel()
      }}
      destroyOnHidden
    >
      <div className="cq-ops-stack">
        {role?.is_builtin && (
          <Alert
            type="info"
            showIcon
            title="内置角色只读"
            description="内置角色不可修改/改名/删除；如需调整权限，请新建自定义角色后迁移账号。"
          />
        )}
        {error && <Alert type="error" showIcon title={error} />}
        {confirming && (
          <Alert
            type="warning"
            showIcon
            title={`将授予 ${selected.length} 项权限，确认保存角色「${form.getFieldValue('name') || '未命名'}」？`}
            description={
              role && role.account_count > 0
                ? `保存后将立即对该角色下 ${role.account_count} 个账号生效。`
                : '保存后立即生效并写入操作审计。'
            }
          />
        )}
        <Form
          form={form}
          layout="vertical"
          requiredMark={false}
          disabled={readOnly || confirming}
        >
          <div className="cq-ops-form-grid">
            <Form.Item
              label="角色名称"
              name="name"
              rules={[
                { required: true, message: '请输入角色名称' },
                { max: 64, message: '角色名称不超过 64 字' },
              ]}
            >
              <Input disabled={readOnly} placeholder="如 内容运营" />
            </Form.Item>
            <Form.Item label="说明" name="description">
              <Input disabled={readOnly} maxLength={500} placeholder="角色职责与适用范围" />
            </Form.Item>
          </div>
          {!readOnly && (
            <Form.Item
              label="变更原因（必填，记入审计）"
              name="reason"
              rules={[{ required: true, message: '请填写角色变更原因' }]}
            >
              <Input maxLength={200} placeholder="如：新增内容运营角色 / 调整权限范围" />
            </Form.Item>
          )}
        </Form>

        <div>
          <div className="cq-ops-section-title">
            权限矩阵（已选 {selected.length} 项）
          </div>
          {!catalog ? (
            <Alert type="warning" showIcon title="权限目录暂不可用，请稍后重试" />
          ) : (
            <div className="cq-ops-stack">
              {groups.map((group) => {
                const codes = groupCodes(group)
                const selectedCount = codes.filter((code) => selected.includes(code)).length
                return (
                  <div key={group.key} className="cq-ops-permission-group">
                    <div className="cq-ops-permission-group-head">
                      <div className="cq-ops-row">
                        <strong>{group.label}</strong>
                        <span className="cq-ops-inline-muted">
                          {selectedCount}/{codes.length}
                        </span>
                      </div>
                      {!readOnly && !confirming && (
                        <div className="cq-ops-row">
                          <Button size="small" type="link" onClick={() => setGroup(group, true)}>
                            全选
                          </Button>
                          <Button size="small" type="link" onClick={() => setGroup(group, false)}>
                            清空
                          </Button>
                        </div>
                      )}
                    </div>
                    <div className="cq-ops-permission-grid">
                      {(group.items ?? []).map((item) => (
                        <Checkbox
                          key={item.code}
                          checked={selected.includes(item.code)}
                          disabled={readOnly || confirming}
                          onChange={(event) => toggle(item.code, event.target.checked)}
                        >
                          <span className="cq-ops-permission-item">
                            <span className="cq-ops-permission-label">
                              <span>{item.name || item.code}</span>
                              {item.dangerous && <Tag color="red">危险</Tag>}
                            </span>
                            <span className="cq-ops-inline-muted">
                              {item.code}
                              {item.description ? ` · ${item.description}` : ''}
                            </span>
                          </span>
                        </Checkbox>
                      ))}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>
    </Modal>
  )
}
