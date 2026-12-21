import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import {
  App,
  Button,
  Checkbox,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { api } from '../api'
import type { DataScopeOption, PermissionInfo, RoleInfo } from '../types'

interface RoleValues {
  role_id: string
  name: string
  description?: string
  data_scope: string
  permissions?: string[]
}

export default function RolesPage() {
  const { message, modal } = App.useApp()
  const [roles, setRoles] = useState<RoleInfo[]>([])
  const [permissions, setPermissions] = useState<PermissionInfo[]>([])
  const [dataScopes, setDataScopes] = useState<DataScopeOption[]>([])
  const [loading, setLoading] = useState(false)
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<RoleInfo | null>(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm<RoleValues>()

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [roleResult, permissionResult] = await Promise.all([
        api.authzRoles(),
        api.authzPermissions(),
      ])
      setRoles(roleResult.items)
      setPermissions(permissionResult.items)
      setDataScopes(permissionResult.data_scopes)
    } catch (error) {
      message.error((error as Error).message || '角色列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => {
    void load()
  }, [load])

  const scopeLabel = useMemo(
    () => Object.fromEntries(dataScopes.map((item) => [item.value, item.label])),
    [dataScopes],
  )
  const permLabel = useMemo(
    () => Object.fromEntries(permissions.map((item) => [item.code, item.name])),
    [permissions],
  )
  const permissionOptions = useMemo(
    () => permissions.map((item) => ({
      value: item.code,
      label: `${item.module} · ${item.name}（${item.code}）`,
    })),
    [permissions],
  )

  function openCreate() {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      role_id: '',
      name: '',
      description: '',
      data_scope: 'company',
      permissions: [],
    })
    setFormOpen(true)
  }

  function openEdit(role: RoleInfo) {
    setEditing(role)
    form.setFieldsValue({
      role_id: role.role_id,
      name: role.name,
      description: role.description,
      data_scope: role.data_scope,
      permissions: role.permissions,
    })
    setFormOpen(true)
  }

  async function submit() {
    const values = await form.validateFields()
    setSaving(true)
    try {
      if (editing) {
        await api.updateRole(editing.role_id, {
          name: values.name.trim(),
          description: values.description?.trim() || '',
          data_scope: values.data_scope,
          permissions: values.permissions || [],
        })
        message.success('角色已更新')
      } else {
        await api.createRole({
          role_id: values.role_id.trim(),
          name: values.name.trim(),
          description: values.description?.trim() || '',
          data_scope: values.data_scope,
          permissions: values.permissions || [],
        })
        message.success('角色已创建')
      }
      setFormOpen(false)
      await load()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  function removeRole(role: RoleInfo) {
    modal.confirm({
      title: `删除角色 ${role.name}？`,
      content: '删除后该角色的用户授权也会一并移除，不可恢复；内置角色不可删除。',
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteRole(role.role_id)
          message.success('角色已删除')
          await load()
        } catch (error) {
          message.error((error as Error).message || '删除失败')
        }
      },
    })
  }

  const columns: ColumnsType<RoleInfo> = [
    {
      title: '角色',
      key: 'role',
      render: (_, row) => (
        <Space direction="vertical" size={0}>
          <Space size={6} wrap>
            <Typography.Text strong>{row.name}</Typography.Text>
            {row.builtin && <Tag color="blue">内置</Tag>}
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {row.role_id}
          </Typography.Text>
          {row.description && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {row.description}
            </Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: '数据范围',
      dataIndex: 'data_scope',
      key: 'data_scope',
      width: 150,
      render: (value: string) => <Tag>{scopeLabel[value] || value}</Tag>,
    },
    {
      title: '权限码',
      dataIndex: 'permissions',
      key: 'permissions',
      render: (codes: string[]) => {
        if (!codes.length) {
          return <Typography.Text type="secondary">无管理权限</Typography.Text>
        }
        const shown = codes.slice(0, 4)
        return (
          <Space size={4} wrap>
            {shown.map((code) => (
              <Tooltip key={code} title={code}>
                <Tag>{permLabel[code] || code}</Tag>
              </Tooltip>
            ))}
            {codes.length > shown.length && (
              <Tooltip title={codes.slice(shown.length).join('、')}>
                <Tag>+{codes.length - shown.length}</Tag>
              </Tooltip>
            )}
          </Space>
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_, row) => (
        row.builtin ? (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            内置角色不可修改
          </Typography.Text>
        ) : (
          <Space size={4}>
            <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(row)}>
              编辑
            </Button>
            <Button
              type="text"
              size="small"
              danger
              icon={<DeleteOutlined />}
              onClick={() => removeRole(row)}
            >
              删除
            </Button>
          </Space>
        )
      ),
    },
  ]

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <div>
          <Typography.Title level={4} style={{ margin: 0 }}>角色与权限</Typography.Title>
          <Typography.Text type="secondary">
            角色=权限码集合 + 数据范围；在「用户与权限」中可按公司级或部门级作用域授予用户。
            内置角色由系统维护，可新增自定义角色。当前用户/角色/组织成员/审计已按权限码校验，
            其余模块权限码已预留，后续逐步接入。
          </Typography.Text>
        </div>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            新建角色
          </Button>
        </Space>
      </Space>

      <Table
        rowKey="role_id"
        columns={columns}
        dataSource={roles}
        loading={loading}
        pagination={false}
        size="middle"
      />

      <Modal
        title={editing ? `编辑角色 · ${editing.name}` : '新建角色'}
        open={formOpen}
        onCancel={() => setFormOpen(false)}
        onOk={() => void submit()}
        confirmLoading={saving}
        okText="保存"
        cancelText="取消"
        width={640}
        destroyOnHidden
      >
        <Form form={form} layout="vertical">
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item
              name="role_id"
              label="角色标识"
              style={{ flex: 1 }}
              rules={[
                { required: true, message: '请输入角色标识' },
                { pattern: /^[A-Za-z][A-Za-z0-9_-]{1,39}$/, message: '以字母开头，2–40 位字母/数字/_/-' },
              ]}
            >
              <Input placeholder="例如 department_auditor" disabled={Boolean(editing)} />
            </Form.Item>
            <Form.Item
              name="name"
              label="角色名称"
              style={{ flex: 1 }}
              rules={[{ required: true, message: '请输入角色名称' }]}
            >
              <Input placeholder="例如 部门审计员" maxLength={80} />
            </Form.Item>
          </Space>
          <Form.Item name="description" label="说明">
            <Input placeholder="这个角色负责什么" maxLength={300} />
          </Form.Item>
          <Form.Item name="data_scope" label="数据范围" rules={[{ required: true }]}>
            <Select
              options={dataScopes.map((item) => ({
                value: item.value,
                label: `${item.label}（${item.value}）`,
              }))}
            />
          </Form.Item>
          <Form.Item name="permissions" label="权限码">
            <Checkbox.Group
              options={permissionOptions}
              style={{ display: 'flex', flexDirection: 'column', gap: 6, width: '100%' }}
            />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  )
}
