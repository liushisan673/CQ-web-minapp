import { useCallback, useEffect, useState } from 'react'
import {
  ApartmentOutlined,
  DeleteOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SwapOutlined,
  PlusOutlined,
} from '@ant-design/icons'
import {
  App,
  Button,
  Form,
  Input,
  Modal,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import { api } from '../api'
import type { Tenant } from '../types'

interface CreateValues {
  tenant_id: string
  name?: string
  plan?: string
  data_plane: 'shared' | 'dedicated'
  admin_username: string
  admin_password: string
}

interface HandoverValues {
  username: string
  password: string
}

const STATUS_META: Record<Tenant['status'], { label: string; color: string }> = {
  active: { label: '正常', color: 'green' },
  suspended: { label: '已停用', color: 'orange' },
  deleted: { label: '已注销', color: 'red' },
}

export default function TenantsPage() {
  const { message, modal } = App.useApp()
  const [items, setItems] = useState<Tenant[]>([])
  const [loading, setLoading] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [handover, setHandover] = useState<Tenant | null>(null)
  const [createForm] = Form.useForm<CreateValues>()
  const [handoverForm] = Form.useForm<HandoverValues>()

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const result = await api.tenants()
      setItems(result.items)
    } catch (error) {
      message.error((error as Error).message || '租户列表加载失败')
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => {
    void load()
  }, [load])

  async function createTenant() {
    const values = await createForm.validateFields()
    setCreating(true)
    try {
      await api.createTenant({
        tenant_id: values.tenant_id.trim(),
        name: values.name?.trim() || undefined,
        plan: values.plan?.trim() || undefined,
        data_plane: values.data_plane,
        admin_username: values.admin_username.trim(),
        admin_password: values.admin_password,
      })
      message.success('租户已开通')
      setCreateOpen(false)
      createForm.resetFields()
      await load()
    } catch (error) {
      message.error((error as Error).message || '开通失败')
    } finally {
      setCreating(false)
    }
  }

  function confirmAction(
    _tenant: Tenant,
    title: string,
    content: string,
    okText: string,
    run: () => Promise<unknown>,
    danger = false,
  ) {
    modal.confirm({
      title,
      content,
      okText,
      cancelText: '取消',
      okButtonProps: { danger },
      onOk: async () => {
        try {
          await run()
          message.success(`${title.replace(/？$/, '')}完成`)
          await load()
        } catch (error) {
          message.error((error as Error).message || '操作失败')
        }
      },
    })
  }

  async function submitHandover() {
    if (!handover) return
    const values = await handoverForm.validateFields()
    try {
      const result = await api.handoverTenantAdmin(handover.tenant_id, {
        username: values.username.trim(),
        password: values.password,
      })
      message.success(`已移交给 ${result.admin}，并下线 ${result.revoked} 个会话`)
      setHandover(null)
      handoverForm.resetFields()
      await load()
    } catch (error) {
      message.error((error as Error).message || '移交失败')
    }
  }

  const columns: ColumnsType<Tenant> = [
    {
      title: '租户',
      dataIndex: 'tenant_id',
      key: 'tenant_id',
      render: (value: string, row) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{row.name || value}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {value}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 110,
      render: (status: Tenant['status']) => (
        <Tag color={STATUS_META[status]?.color}>{STATUS_META[status]?.label || status}</Tag>
      ),
    },
    {
      title: '套餐 / 数据面',
      key: 'plan',
      width: 170,
      render: (_, row) => (
        <Space size={4} wrap>
          <Tag>{row.plan}</Tag>
          <Tag>{row.data_plane === 'dedicated' ? '独立库' : '共享库'}</Tag>
        </Space>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string | null) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'),
    },
    {
      title: '停用 / 保留期',
      key: 'life',
      width: 180,
      render: (_, row) => {
        if (row.status === 'suspended' && row.suspended_at) {
          return `停用于 ${dayjs(row.suspended_at).format('MM-DD HH:mm')}`
        }
        if (row.status === 'deleted' && row.retention_until) {
          return `保留至 ${dayjs(row.retention_until).format('YYYY-MM-DD')}`
        }
        return '—'
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 330,
      render: (_, row) => (
        <Space size={4} wrap>
          {row.status === 'active' && row.tenant_id !== 'default' && (
            <Button
              type="text"
              size="small"
              icon={<PauseCircleOutlined />}
              onClick={() => confirmAction(
                row,
                `停用租户 ${row.tenant_id}？`,
                '停用后该租户无法登录、现有会话立即失效，数据保留，可随时恢复。',
                '停用',
                () => api.suspendTenant(row.tenant_id),
              )}
            >
              停用
            </Button>
          )}
          {row.status === 'suspended' && (
            <Button
              type="text"
              size="small"
              icon={<PlayCircleOutlined />}
              onClick={() => confirmAction(
                row,
                `恢复租户 ${row.tenant_id}？`,
                '恢复后该租户可重新登录，账号与数据保持不变。',
                '恢复',
                () => api.resumeTenant(row.tenant_id),
              )}
            >
              恢复
            </Button>
          )}
          {row.status !== 'deleted' && (
            <Button
              type="text"
              size="small"
              icon={<SwapOutlined />}
              onClick={() => {
                setHandover(row)
                handoverForm.setFieldsValue({ username: 'admin', password: '' })
              }}
            >
              移交管理员
            </Button>
          )}
          {row.status !== 'deleted' && row.tenant_id !== 'default' && (
            <Button
              type="text"
              size="small"
              danger
              icon={<DeleteOutlined />}
              onClick={() => confirmAction(
                row,
                `注销租户 ${row.tenant_id}？`,
                '注销为软删除：立即阻断登录与接口访问，数据保留 30 天供审计/恢复，之后由运维清理。',
                '注销',
                () => api.deleteTenant(row.tenant_id),
                true,
              )}
            >
              注销
            </Button>
          )}
          {row.status === 'deleted' && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              已注销，需重新开通同名租户
            </Typography.Text>
          )}
        </Space>
      ),
    },
  ]

  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12, gap: 12 }}>
        <Typography.Paragraph type="secondary" style={{ margin: 0, fontSize: 12 }}>
          租户是计费与数据隔离单元；停用/注销会立即让该租户全部登录会话失效。
          未登记的租户键仍按可用处理（兼容历史数据）。
        </Typography.Paragraph>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            开通租户
          </Button>
        </Space>
      </div>

      <Table
        size="small"
        rowKey="tenant_id"
        loading={loading}
        dataSource={items}
        columns={columns}
        pagination={false}
        locale={{ emptyText: <Space><ApartmentOutlined />暂无租户</Space> }}
      />

      <Modal
        title="开通租户"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void createTenant()}
        okText="开通"
        confirmLoading={creating}
        destroyOnHidden
      >
        <Form form={createForm} layout="vertical" initialValues={{
          data_plane: 'shared', plan: 'standard', admin_username: 'admin', name: '',
        }}>
          <Form.Item
            name="tenant_id"
            label="租户标识"
            rules={[
              { required: true, message: '请输入租户标识' },
              { pattern: /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/, message: '仅字母数字与 . _ -，1-64 位' },
            ]}
          >
            <Input placeholder="如 tenant-acme" />
          </Form.Item>
          <Form.Item name="name" label="租户名称">
            <Input placeholder="如 某某科技有限公司" />
          </Form.Item>
          <Form.Item name="plan" label="套餐标识">
            <Input placeholder="standard" />
          </Form.Item>
          <Form.Item name="data_plane" label="数据面">
            <Input disabled />
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
            将同时创建该租户的首个管理员账号，随后可用它登录控制台。
          </Typography.Paragraph>
          <Form.Item
            name="admin_username"
            label="管理员账号"
            rules={[{ required: true, message: '请输入管理员账号' }]}
          >
            <Input placeholder="admin" />
          </Form.Item>
          <Form.Item
            name="admin_password"
            label="管理员初始密码"
            rules={[
              { required: true, message: '请输入初始密码' },
              { min: 8, message: '至少 8 位' },
            ]}
          >
            <Input.Password placeholder="至少 8 位" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={handover ? `移交 ${handover.tenant_id} 的管理员` : '移交管理员'}
        open={handover !== null}
        onCancel={() => setHandover(null)}
        onOk={() => void submitHandover()}
        okText="移交"
        destroyOnHidden
      >
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          将创建或重置目标管理员账号，并把该租户其他管理员降为成员；该租户全部会话立即失效。
        </Typography.Paragraph>
        <Form form={handoverForm} layout="vertical">
          <Form.Item
            name="username"
            label="新管理员账号"
            rules={[{ required: true, message: '请输入账号' }]}
          >
            <Input placeholder="admin" />
          </Form.Item>
          <Form.Item
            name="password"
            label="新管理员密码"
            rules={[
              { required: true, message: '请输入密码' },
              { min: 8, message: '至少 8 位' },
            ]}
          >
            <Input.Password placeholder="至少 8 位" />
          </Form.Item>
        </Form>
      </Modal>
    </>
  )
}
