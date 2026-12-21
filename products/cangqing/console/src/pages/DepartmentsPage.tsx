import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ApartmentOutlined,
  CloudUploadOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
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
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { api } from '../api'
import type {
  ChannelDepartmentBinding,
  ChannelExternalDepartment,
  ChannelInfo,
  ChannelOrgSyncDepartmentPlan,
  ChannelOrgSyncResult,
  Department,
  DepartmentMember,
  DirectoryUser,
} from '../types'

interface DeptValues {
  dept_id: string
  name: string
  parent_id?: string
  sort_order?: number
  external_id?: string
  status?: 'active' | 'disabled'
  manager_user_id?: string
}

interface MemberValues {
  user_id: string
  position?: string
  is_primary?: boolean
}

interface ImportResult {
  dry_run: boolean
  errors: string[]
  departments: { created: number; updated: number }
  members: number
}

const JSON_TEMPLATE = `{
  "departments": [
    {"dept_id": "D001", "name": "总部"},
    {"dept_id": "D002", "name": "研发部", "parent_id": "D001"}
  ],
  "members": [
    {"username": "alice", "dept_id": "D002"}
  ]
}`

const CSV_TEMPLATE = 'dept_id,name,parent_id,sort_order\nD001,总部,,0\nD002,研发部,D001,1'

type DeptTreeRow = {
  key: string
  external_dept_id: string
  external_parent_id?: string
  name: string
  action?: string
  mapping_source?: string
  department_id?: string
  department_name?: string
  reason?: string
  status?: string
  mapped?: boolean
  last_synced_at?: string
  children?: DeptTreeRow[]
}

const UNMATCHED_REASON_LABELS: Record<string, string> = {
  identity_missing: '未绑定外部身份',
  user_not_found: '绑定用户不在用户目录',
  no_mapped_department: '外部部门未映射',
}

function toDeptTree(
  items: Array<Omit<DeptTreeRow, 'key' | 'children'>>,
): DeptTreeRow[] {
  const nodes = new Map<string, DeptTreeRow>()
  items.forEach((item) => {
    nodes.set(item.external_dept_id, {
      ...item,
      key: item.external_dept_id,
      children: [],
    })
  })
  const roots: DeptTreeRow[] = []
  nodes.forEach((node) => {
    const parent = node.external_parent_id
      ? nodes.get(node.external_parent_id)
      : undefined
    if (parent && parent !== node) {
      parent.children = [...(parent.children ?? []), node]
    } else {
      roots.push(node)
    }
  })
  const cleanup = (list: DeptTreeRow[]) => {
    list.forEach((node) => {
      if (node.children?.length) cleanup(node.children)
      else delete node.children
    })
  }
  cleanup(roots)
  return roots
}

function depthOf(flat: Department[]): Record<string, number> {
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

export default function DepartmentsPage({
  canManageOrg = true,
  canManageMembers = true,
  canSyncChannelOrg = true,
  onGoChannelIdentities,
}: {
  canManageOrg?: boolean
  canManageMembers?: boolean
  canSyncChannelOrg?: boolean
  onGoChannelIdentities?: () => void
}) {
  const { message, modal } = App.useApp()
  const [tree, setTree] = useState<Department[]>([])
  const [flat, setFlat] = useState<Department[]>([])
  const [loading, setLoading] = useState(false)
  const [editing, setEditing] = useState<Department | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [importMode, setImportMode] = useState<'json' | 'csv'>('json')
  const [importText, setImportText] = useState('')
  const [dryRun, setDryRun] = useState(true)
  const [importResult, setImportResult] = useState<ImportResult | null>(null)
  const [importing, setImporting] = useState(false)
  const [form] = Form.useForm<DeptValues>()
  const [users, setUsers] = useState<DirectoryUser[]>([])
  const [memberDept, setMemberDept] = useState<Department | null>(null)
  const [members, setMembers] = useState<DepartmentMember[]>([])
  const [membersLoading, setMembersLoading] = useState(false)
  const [memberIncludeChildren, setMemberIncludeChildren] = useState(false)
  const [memberSaving, setMemberSaving] = useState(false)
  const [memberForm] = Form.useForm<MemberValues>()
  const [runtimeChannels, setRuntimeChannels] = useState<ChannelInfo[]>([])
  const [deptMappingOpen, setDeptMappingOpen] = useState(false)
  const [deptBindings, setDeptBindings] = useState<ChannelDepartmentBinding[]>([])
  const [deptBindingSaving, setDeptBindingSaving] = useState(false)
  const [deptBindForm] = Form.useForm()
  const [externalDepartments, setExternalDepartments] = useState<ChannelExternalDepartment[]>([])
  const [deptSyncChannel, setDeptSyncChannel] = useState('wecom')
  const [deptSyncAutoCreate, setDeptSyncAutoCreate] = useState(false)
  const [deptSyncRemoveStale, setDeptSyncRemoveStale] = useState(false)
  const [deptSyncTab, setDeptSyncTab] = useState<'sync' | 'manual'>('sync')
  const [deptSyncPreview, setDeptSyncPreview] = useState<ChannelOrgSyncResult | null>(null)
  const [deptSyncLoading, setDeptSyncLoading] = useState(false)
  const [deptSyncApplying, setDeptSyncApplying] = useState(false)
  const [deptSyncError, setDeptSyncError] = useState<string | null>(null)
  const [deptSyncStatus, setDeptSyncStatus] = useState<{ last_synced_at?: string; active?: number; stale?: number; mapped?: number; unmapped?: number } | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [result, directory] = await Promise.all([
        api.departments(),
        api.authUsers().catch(() => ({ items: [], total: 0 })),
      ])
      setTree(result.items)
      setFlat(result.flat)
      setUsers(directory.items)
    } catch (error) {
      message.error((error as Error).message || '组织树加载失败')
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => {
    void load()
  }, [load])

  const userOptions = useMemo(
    () => users.map((user) => ({
      value: user.user_id || user.username,
      label: `${user.display_name || user.username}（${user.username}）${user.source === 'environment' ? ' · 环境账号' : ''}`,
    })),
    [users],
  )

  const parentOptions = useMemo(() => {
    const depth = depthOf(flat)
    return flat
      .filter((item) => item.dept_id !== editing?.dept_id)
      .map((item) => ({
        value: item.dept_id,
        label: `${'　'.repeat(depth[item.dept_id] || 0)}${item.name}（${item.dept_id}）`,
      }))
  }, [flat, editing])

  function openCreate(parentId = '') {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({ parent_id: parentId || undefined, sort_order: 0, status: 'active' })
    setFormOpen(true)
  }

  function openEdit(dept: Department) {
    setEditing(dept)
    form.setFieldsValue({
      dept_id: dept.dept_id,
      name: dept.name,
      parent_id: dept.parent_id || undefined,
      sort_order: dept.sort_order,
      external_id: dept.external_id,
      status: dept.status,
      manager_user_id: dept.manager_user_id || undefined,
    })
    setFormOpen(true)
  }

  async function submit() {
    const values = await form.validateFields()
    setSaving(true)
    try {
      if (editing) {
        await api.updateDepartment(editing.dept_id, {
          name: values.name,
          parent_id: values.parent_id ?? '',
          sort_order: values.sort_order ?? 0,
          external_id: values.external_id ?? '',
          status: values.status ?? editing.status,
          manager_user_id: values.manager_user_id ?? '',
        })
        message.success('部门已更新')
      } else {
        await api.createDepartment({
          dept_id: values.dept_id.trim(),
          name: values.name.trim(),
          parent_id: values.parent_id ?? '',
          sort_order: values.sort_order ?? 0,
          external_id: values.external_id ?? '',
          manager_user_id: values.manager_user_id ?? '',
        })
        message.success('部门已创建')
      }
      setFormOpen(false)
      await load()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const loadMembers = useCallback(async (deptId: string, includeChildren: boolean) => {
    setMembersLoading(true)
    try {
      const result = await api.departmentMembers(deptId, includeChildren)
      setMembers(result.items)
    } catch (error) {
      message.error((error as Error).message || '部门成员加载失败')
    } finally {
      setMembersLoading(false)
    }
  }, [message])

  function openMembers(dept: Department) {
    setMemberDept(dept)
    setMembers([])
    setMemberIncludeChildren(false)
    memberForm.resetFields()
    void loadMembers(dept.dept_id, false)
  }

  async function addMember() {
    if (!memberDept) return
    const values = await memberForm.validateFields()
    setMemberSaving(true)
    try {
      await api.addDepartmentMember(memberDept.dept_id, {
        user_id: values.user_id,
        is_primary: Boolean(values.is_primary),
        position: values.position?.trim() || '',
      })
      message.success('成员已加入部门')
      memberForm.resetFields()
      await loadMembers(memberDept.dept_id, memberIncludeChildren)
      await load()
    } catch (error) {
      message.error((error as Error).message || '添加成员失败')
    } finally {
      setMemberSaving(false)
    }
  }

  function removeMember(member: DepartmentMember) {
    if (!memberDept) return
    modal.confirm({
      title: `将 ${member.display_name || member.username} 移出该部门？`,
      content: member.is_primary
        ? '该成员当前以本部门为主部门，移除后会自动把其他部门调整为主部门（如有）。'
        : '仅移除本部门归属，不影响其他部门。',
      okText: '移除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.removeDepartmentMember(memberDept.dept_id, member.user_id)
          message.success('成员已移除')
          await loadMembers(memberDept.dept_id, memberIncludeChildren)
          await load()
        } catch (error) {
          message.error((error as Error).message || '移除失败')
        }
      },
    })
  }

  function removeDept(dept: Department) {
    modal.confirm({
      title: `删除部门 ${dept.name}？`,
      content: '仅空部门（无子部门、无成员）可删除；如需保留历史请改为停用。',
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.deleteDepartment(dept.dept_id)
          message.success('部门已删除')
          await load()
        } catch (error) {
          message.error((error as Error).message || '删除失败')
        }
      },
    })
  }

  function toggleStatus(dept: Department) {
    const next = dept.status === 'active' ? 'disabled' : 'active'
    modal.confirm({
      title: `${next === 'disabled' ? '停用' : '启用'}部门 ${dept.name}？`,
      content: next === 'disabled'
        ? '停用后不能再把成员归入该部门，已有成员与子部门不受影响。'
        : '启用后可重新归入成员。',
      okText: next === 'disabled' ? '停用' : '启用',
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.updateDepartment(dept.dept_id, { status: next })
          message.success('状态已更新')
          await load()
        } catch (error) {
          message.error((error as Error).message || '操作失败')
        }
      },
    })
  }

  async function runImport(dry: boolean) {
    setImporting(true)
    setImportResult(null)
    try {
      let payload: Parameters<typeof api.importDepartments>[0]
      if (importMode === 'csv') {
        payload = { csv: importText, dry_run: dry }
      } else {
        const parsed = JSON.parse(importText || '{}')
        payload = {
          departments: parsed.departments || [],
          members: parsed.members || [],
          dry_run: dry,
        }
      }
      const result = await api.importDepartments(payload)
      setImportResult(result)
      if (!dry && result.errors.length === 0) {
        message.success('组织导入完成')
        await load()
      }
    } catch (error) {
      message.error((error as Error).message || '导入失败（请检查格式）')
    } finally {
      setImporting(false)
    }
  }

  async function loadDeptBindings() {
    try {
      const result = await api.channelDepartments()
      setDeptBindings(result.items)
      setExternalDepartments(result.external_departments ?? [])
      setDeptSyncStatus(result.sync ?? null)
    } catch (error) {
      message.error(`加载部门映射失败：${(error as Error).message}`)
    }
  }

  async function openDeptMappings() {
    setDeptMappingOpen(true)
    setDeptSyncTab('sync')
    deptBindForm.resetFields()
    setDeptSyncPreview(null)
    setDeptSyncError(null)
    const [channelResult] = await Promise.all([
      api.channels().catch(() => ({ channels: [] as ChannelInfo[], accounts: [] })),
      loadDeptBindings(),
    ])
    setRuntimeChannels(channelResult.channels ?? [])
  }

  function invalidateDeptSyncPreview() {
    setDeptSyncPreview(null)
    setDeptSyncError(null)
  }

  async function previewDeptSync() {
    setDeptSyncLoading(true)
    setDeptSyncError(null)
    try {
      const result = await api.syncChannelOrg(deptSyncChannel, {
        dry_run: true,
        auto_create: deptSyncAutoCreate,
        remove_stale: deptSyncRemoveStale,
      })
      setDeptSyncPreview(result)
    } catch (error) {
      setDeptSyncPreview(null)
      const text = (error as Error).message
      setDeptSyncError(text)
      message.error(`拉取预览失败：${text}`)
    } finally {
      setDeptSyncLoading(false)
    }
  }

  async function applyDeptSync() {
    if (!deptSyncPreview || !deptSyncPreview.dry_run) return
    setDeptSyncApplying(true)
    setDeptSyncError(null)
    try {
      const result = await api.syncChannelOrg(deptSyncChannel, {
        dry_run: false,
        auto_create: deptSyncAutoCreate,
        remove_stale: deptSyncRemoveStale,
      })
      setDeptSyncPreview(result)
      message.success(
        `同步完成：新建部门 ${result.counts.departments_created}，更新成员 ${result.counts.memberships_created + result.counts.memberships_updated}`,
      )
      await loadDeptBindings()
      await load()
    } catch (error) {
      const text = (error as Error).message
      setDeptSyncError(text)
      message.error(`执行同步失败：${text}`)
    } finally {
      setDeptSyncApplying(false)
    }
  }

  function fillDeptMappingForm(externalDeptId: string) {
    deptBindForm.setFieldsValue({
      channel: deptSyncChannel,
      external_dept_id: externalDeptId,
    })
    setDeptSyncTab('manual')
    message.info('请选择苍擎部门并保存映射')
  }

  async function bindDepartment() {
    const values = await deptBindForm.validateFields()
    setDeptBindingSaving(true)
    try {
      await api.bindChannelDepartment({
        channel: values.channel,
        external_dept_id: String(values.external_dept_id || '').trim(),
        department_id: values.department_id,
      })
      message.success('部门映射已保存')
      deptBindForm.resetFields()
      await loadDeptBindings()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setDeptBindingSaving(false)
    }
  }

  async function removeDeptBinding(binding: ChannelDepartmentBinding) {
    try {
      await api.removeChannelDepartment(binding.channel, binding.external_dept_id)
      message.success('部门映射已移除')
      await loadDeptBindings()
    } catch (error) {
      message.error((error as Error).message || '移除失败')
    }
  }

  function goBindChannelIdentities() {
    if (onGoChannelIdentities) {
      setDeptMappingOpen(false)
      onGoChannelIdentities()
    } else {
      message.info('请在渠道管理 → 用户绑定中完成外部身份绑定')
    }
  }

  const deptSyncTableRows: DeptTreeRow[] = (() => {
    if (deptSyncPreview) {
      return toDeptTree(
        deptSyncPreview.department_plan.map((item: ChannelOrgSyncDepartmentPlan) => ({
          external_dept_id: item.external_dept_id,
          external_parent_id: item.external_parent_id,
          name: item.name,
          action: item.action,
          mapping_source: item.mapping_source,
          department_id: item.department_id,
          department_name: item.department_name,
          reason: item.reason,
          mapped: item.action !== 'unmapped',
          status: 'active',
        })),
      )
    }
    return toDeptTree(
      externalDepartments
        .filter((item) => item.channel === deptSyncChannel)
        .map((item) => ({
          external_dept_id: item.external_dept_id,
          external_parent_id: item.external_parent_id,
          name: item.name,
          department_id: item.department_id,
          department_name: item.department_name,
          mapped: Boolean(item.mapped),
          status: item.status,
          last_synced_at: item.last_synced_at,
          action: item.mapped ? 'matched' : 'unmapped',
          reason: item.mapped ? '' : 'no_mapping',
        })),
    )
  })()

  const columns: ColumnsType<Department> = [
    {
      title: '部门',
      dataIndex: 'name',
      key: 'name',
      render: (value: string, row) => (
        <Space size={6}>
          <ApartmentOutlined />
          <Typography.Text strong>{value}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{row.dept_id}</Typography.Text>
          {row.external_id && (
            <Tag>外部编码 {row.external_id}</Tag>
          )}
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (status: string) => (
        <Tag color={status === 'active' ? 'green' : 'default'}>
          {status === 'active' ? '启用' : '停用'}
        </Tag>
      ),
    },
    {
      title: '负责人',
      key: 'manager',
      width: 150,
      render: (_, row) => (
        row.manager_display_name || row.manager_username || '—'
      ),
    },
    {
      title: '成员',
      dataIndex: 'member_count',
      key: 'member_count',
      width: 80,
      render: (value: number | undefined) => value ?? 0,
    },
    {
      title: '排序',
      dataIndex: 'sort_order',
      key: 'sort_order',
      width: 80,
    },
    {
      title: '操作',
      key: 'actions',
      width: 420,
      render: (_, row) => (
        <Space size={4} wrap>
          <Button type="text" size="small" onClick={() => openMembers(row)}>
            成员
          </Button>
          {canManageOrg && (
            <>
              <Button type="text" size="small" icon={<PlusOutlined />} onClick={() => openCreate(row.dept_id)}>
                子部门
              </Button>
              <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(row)}>
                编辑
              </Button>
              <Button type="text" size="small" onClick={() => toggleStatus(row)}>
                {row.status === 'active' ? '停用' : '启用'}
              </Button>
              <Button type="text" size="small" danger icon={<DeleteOutlined />} onClick={() => removeDept(row)}>
                删除
              </Button>
            </>
          )}
        </Space>
      ),
    },
  ]

  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12, gap: 12 }}>
        <Typography.Paragraph type="secondary" style={{ margin: 0, fontSize: 12 }}>
          组织变更即时生效：用户目录与成员归属直接读库，不需要重新登录。
          支持手工维护、JSON/CSV 导入，以及企业微信/飞书/钉钉外部部门树同步；微信个人号不支持企业组织同步。
        </Typography.Paragraph>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          {(canManageOrg || canSyncChannelOrg) && (
            <Tooltip
              title={!canSyncChannelOrg
                ? '需要公司级渠道管理权限 channel.company.manage'
                : undefined}
            >
              <span>
                <Button
                  icon={<ApartmentOutlined />}
                  disabled={!canSyncChannelOrg}
                  onClick={() => void openDeptMappings()}
                >
                  外部部门同步
                </Button>
              </span>
            </Tooltip>
          )}
          {canManageOrg && (
            <>
              <Button icon={<CloudUploadOutlined />} onClick={() => {
                setImportOpen(true)
                setImportResult(null)
                if (!importText) setImportText(importMode === 'json' ? JSON_TEMPLATE : CSV_TEMPLATE)
              }}>
                批量导入
              </Button>
              <Button type="primary" icon={<PlusOutlined />} onClick={() => openCreate()}>
                新增部门
              </Button>
            </>
          )}
        </Space>
      </div>

      <Table
        size="small"
        rowKey="dept_id"
        loading={loading}
        dataSource={tree}
        columns={columns}
        pagination={false}
        expandable={{ defaultExpandAllRows: true }}
        locale={{ emptyText: '暂无部门，点击「新增部门」或「批量导入」开始' }}
      />

      <Modal
        title={editing ? `编辑部门 ${editing.name}` : '新增部门'}
        open={formOpen}
        onCancel={() => setFormOpen(false)}
        onOk={() => void submit()}
        okText="保存"
        confirmLoading={saving}
        destroyOnHidden
      >
        <Form form={form} layout="vertical">
          <Form.Item
            name="dept_id"
            label="部门标识"
            rules={[
              { required: true, message: '请输入部门标识' },
              { max: 64, message: '不超过 64 位' },
            ]}
          >
            <Input placeholder="如 D001" disabled={Boolean(editing)} />
          </Form.Item>
          <Form.Item
            name="name"
            label="部门名称"
            rules={[{ required: true, message: '请输入部门名称' }]}
          >
            <Input placeholder="如 研发部" />
          </Form.Item>
          <Form.Item name="parent_id" label="上级部门">
            <Select
              allowClear
              placeholder="不选表示顶级部门"
              options={parentOptions}
              showSearch
              optionFilterProp="label"
            />
          </Form.Item>
          <Form.Item
            name="manager_user_id"
            label="部门负责人（可选）"
            extra="负责人来自当前租户用户目录（含环境变量账号）"
          >
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="选择负责人"
              options={userOptions}
            />
          </Form.Item>
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item name="sort_order" label="排序" style={{ flex: 1 }}>
              <InputNumber min={0} max={9999} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="external_id" label="外部编码（可选）" style={{ flex: 1 }}>
              <Input placeholder="HR 系统部门编码" />
            </Form.Item>
          </Space>
        </Form>
      </Modal>

      <Modal
        title="批量导入组织"
        open={importOpen}
        width={720}
        onCancel={() => setImportOpen(false)}
        footer={(
          <Space>
            <Button onClick={() => void runImport(true)} loading={importing}>预览（不写入）</Button>
            <Button type="primary" onClick={() => void runImport(false)} loading={importing}>导入</Button>
            <Button onClick={() => setImportOpen(false)}>关闭</Button>
          </Space>
        )}
        destroyOnHidden
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Space>
            <Select
              value={importMode}
              onChange={(value) => {
                setImportMode(value)
                setImportText(value === 'json' ? JSON_TEMPLATE : CSV_TEMPLATE)
                setImportResult(null)
              }}
              options={[
                { value: 'json', label: 'JSON（部门 + 成员）' },
                { value: 'csv', label: 'CSV（仅部门）' },
              ]}
              style={{ width: 220 }}
            />
            <Space size={6}>
              <Switch checked={dryRun} onChange={setDryRun} />
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                默认先预览，确认后手动导入
              </Typography.Text>
            </Space>
          </Space>
          <Input.TextArea
            rows={10}
            value={importText}
            onChange={(event) => setImportText(event.target.value)}
            placeholder={importMode === 'json' ? JSON_TEMPLATE : CSV_TEMPLATE}
            style={{ fontFamily: 'monospace', fontSize: 12 }}
          />
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            规则：上级部门可来自同批或已存在；成员须在当前租户用户目录中；整批校验通过才写入。
            实际导入由「导入」按钮触发。
          </Typography.Text>
          {importResult && (
            <Alert
              type={importResult.errors.length ? 'error' : 'success'}
              showIcon
              message={importResult.dry_run ? '预览结果' : '导入结果'}
              description={(
                <Space direction="vertical" size={2}>
                  <span>
                    部门：新建 {importResult.departments.created}，更新 {importResult.departments.updated}；
                    成员归属 {importResult.members} 条
                  </span>
                  {importResult.errors.length > 0 && (
                    <span>{importResult.errors.slice(0, 10).join('；')}</span>
                  )}
                </Space>
              )}
            />
          )}
        </Space>
      </Modal>

      <Modal
        title={memberDept ? `部门成员 · ${memberDept.name}` : '部门成员'}
        open={memberDept !== null}
        onCancel={() => setMemberDept(null)}
        footer={null}
        width={760}
        destroyOnHidden
      >
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="一个用户可属于多个部门，并设置一个主部门；环境变量账号也可以加入部门。"
            description="部门负责人请在部门「编辑」中设置；成员调整即时生效，不需要用户重新登录。"
          />
          {canManageMembers && (
            <Form form={memberForm} layout="inline" initialValues={{ is_primary: false }}>
              <Form.Item
                name="user_id"
                rules={[{ required: true, message: '请选择用户' }]}
                style={{ flex: 1, minWidth: 220 }}
              >
                <Select
                  showSearch
                  optionFilterProp="label"
                  placeholder="选择用户（含环境变量账号）"
                  options={userOptions}
                />
              </Form.Item>
              <Form.Item name="position">
                <Input placeholder="岗位（可选）" maxLength={120} style={{ width: 140 }} />
              </Form.Item>
              <Form.Item name="is_primary" valuePropName="checked">
                <Switch checkedChildren="主部门" unCheckedChildren="非主部门" />
              </Form.Item>
              <Button type="primary" loading={memberSaving} onClick={() => void addMember()}>
                添加成员
              </Button>
            </Form>
          )}
          <Space size={8} wrap>
            <Space size={6}>
              <Switch
                size="small"
                checked={memberIncludeChildren}
                onChange={(checked) => {
                  setMemberIncludeChildren(checked)
                  if (memberDept) void loadMembers(memberDept.dept_id, checked)
                }}
              />
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                包含子部门成员
              </Typography.Text>
            </Space>
            <Button
              size="small"
              icon={<ReloadOutlined />}
              onClick={() => memberDept && void loadMembers(memberDept.dept_id, memberIncludeChildren)}
            >
              刷新
            </Button>
          </Space>
          <Table
            rowKey={(row) => `${row.user_id}:${row.dept_id}`}
            size="small"
            loading={membersLoading}
            dataSource={members}
            pagination={false}
            locale={{ emptyText: '暂无成员，可在上方选择用户添加' }}
            columns={[
              {
                title: '成员',
                key: 'user',
                render: (_, row) => (
                  <Space direction="vertical" size={0}>
                    <Typography.Text strong>{row.display_name || row.username}</Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {row.username} · ID {(row.user_id || '').slice(0, 12)}
                    </Typography.Text>
                  </Space>
                ),
              },
              {
                title: '部门',
                dataIndex: 'dept_name',
                key: 'dept_name',
                width: 160,
                render: (value: string, row) => (
                  <Space size={4} wrap>
                    <span>{value}</span>
                    {row.is_primary && <Tag color="blue">主部门</Tag>}
                  </Space>
                ),
              },
              {
                title: '岗位',
                dataIndex: 'position',
                key: 'position',
                width: 110,
                render: (value: string) => value || '—',
              },
              {
                title: '来源',
                dataIndex: 'source',
                key: 'source',
                width: 90,
                render: (value: string) => (value === 'environment' ? '环境账号' : '数据库'),
              },
              {
                title: '操作',
                key: 'actions',
                width: 80,
                render: (_, row) => (
                  canManageMembers ? (
                    <Button type="link" size="small" danger onClick={() => removeMember(row)}>
                      移除
                    </Button>
                  ) : (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>—</Typography.Text>
                  )
                ),
              },
            ]}
          />
        </Space>
      </Modal>

      <Modal
        title="外部部门同步"
        open={deptMappingOpen}
        onCancel={() => setDeptMappingOpen(false)}
        footer={null}
        width={780}
        destroyOnHidden
      >
        <Tabs
          activeKey={deptSyncTab}
          onChange={(key) => setDeptSyncTab(key as 'sync' | 'manual')}
          items={[
            {
              key: 'sync',
              label: '外部同步',
              children: (
                <Space direction="vertical" size={12} style={{ width: '100%' }}>
                  <Typography.Text type="secondary">
                    拉取外部部门与成员，预览确认后同步到苍擎；手工维护的部门归属不会被覆盖。
                  </Typography.Text>
                  <Space wrap size={[16, 8]}>
                    <Space size={6}>
                      <Typography.Text>渠道</Typography.Text>
                      <Select
                        style={{ width: 150 }}
                        value={deptSyncChannel}
                        onChange={(value) => {
                          setDeptSyncChannel(value)
                          invalidateDeptSyncPreview()
                        }}
                        options={runtimeChannels
                          .filter((item) => item.name !== 'web')
                          .map((item) => ({
                            value: item.name,
                            label: item.name === 'weixin'
                              ? `${item.display_name}（不支持）`
                              : item.display_name,
                            disabled: item.name === 'weixin',
                          }))}
                      />
                    </Space>
                    <Space size={6}>
                      <Switch
                        size="small"
                        checked={deptSyncAutoCreate}
                        onChange={(checked) => {
                          setDeptSyncAutoCreate(checked)
                          invalidateDeptSyncPreview()
                        }}
                      />
                      <Typography.Text>自动创建缺失部门</Typography.Text>
                    </Space>
                    <Space size={6}>
                      <Switch
                        size="small"
                        checked={deptSyncRemoveStale}
                        onChange={(checked) => {
                          setDeptSyncRemoveStale(checked)
                          invalidateDeptSyncPreview()
                        }}
                      />
                      <Typography.Text>移除失效同步关系</Typography.Text>
                    </Space>
                  </Space>
                  <Space wrap>
                    <Button
                      type="primary"
                      loading={deptSyncLoading}
                      onClick={() => void previewDeptSync()}
                    >
                      拉取预览
                    </Button>
                    <Button
                      type="primary"
                      loading={deptSyncApplying}
                      disabled={!deptSyncPreview || !deptSyncPreview.dry_run}
                      onClick={() => void applyDeptSync()}
                    >
                      确认执行
                    </Button>
                    {deptSyncStatus?.last_synced_at && (
                      <Typography.Text type="secondary">
                        上次同步：{new Date(deptSyncStatus.last_synced_at).toLocaleString()}
                      </Typography.Text>
                    )}
                  </Space>
                  {deptSyncError && <Alert type="error" showIcon message={deptSyncError} />}
                  {deptSyncPreview && (
                    <>
                      <Space wrap size={[16, 4]}>
                        <Typography.Text>
                          外部部门 <strong>{deptSyncPreview.counts.departments_fetched}</strong>
                        </Typography.Text>
                        <Typography.Text>
                          已映射{' '}
                          <strong>
                            {deptSyncPreview.counts.departments_matched
                              + deptSyncPreview.counts.departments_bound}
                          </strong>
                        </Typography.Text>
                        <Typography.Text>
                          将新建 <strong>{deptSyncPreview.counts.departments_created}</strong>
                        </Typography.Text>
                        <Typography.Text
                          type={deptSyncPreview.counts.departments_unmapped ? 'warning' : 'secondary'}
                        >
                          未映射 <strong>{deptSyncPreview.counts.departments_unmapped}</strong>
                        </Typography.Text>
                        <Typography.Text>
                          成员匹配{' '}
                          <strong>
                            {deptSyncPreview.counts.members_matched}/{deptSyncPreview.counts.members_fetched}
                          </strong>
                        </Typography.Text>
                        <Typography.Text
                          type={deptSyncPreview.counts.members_unmatched ? 'warning' : 'secondary'}
                        >
                          待绑定 <strong>{deptSyncPreview.counts.members_unmatched}</strong>
                        </Typography.Text>
                      </Space>
                      {!deptSyncPreview.dry_run && (
                        <Alert
                          type="success"
                          showIcon
                          message="同步已执行，重复执行不会产生额外变更。"
                        />
                      )}
                      {deptSyncPreview.errors.length > 0 && (
                        <Alert
                          type="warning"
                          showIcon
                          message={`${deptSyncPreview.errors.length} 条异常（未阻断其他部门/成员）`}
                          description={deptSyncPreview.errors.slice(0, 3).map((item, index) => (
                            <div key={index}>{item.message}</div>
                          ))}
                        />
                      )}
                      {(deptSyncPreview.moved_departments.length > 0
                        || deptSyncPreview.stale_departments.length > 0) && (
                        <Alert
                          type="warning"
                          showIcon
                          message={
                            `外部组织差异：移动 ${deptSyncPreview.moved_departments.length} 个部门，`
                            + `删除 ${deptSyncPreview.stale_departments.length} 个部门`
                          }
                        />
                      )}
                    </>
                  )}
                  <Table
                    rowKey="external_dept_id"
                    size="small"
                    pagination={false}
                    dataSource={deptSyncTableRows}
                    defaultExpandAllRows
                    locale={{ emptyText: '暂无外部部门，点击「拉取预览」获取' }}
                    columns={[
                      {
                        title: '外部部门',
                        key: 'external',
                        render: (_, row: DeptTreeRow) => (
                          <Space size={6}>
                            <Typography.Text>{row.name || row.external_dept_id}</Typography.Text>
                            {!deptSyncPreview && row.status && row.status !== 'active' && (
                              <Tag>已失效</Tag>
                            )}
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              {row.external_dept_id}
                            </Typography.Text>
                          </Space>
                        ),
                      },
                      {
                        title: '映射',
                        key: 'mapping',
                        render: (_, row: DeptTreeRow) => {
                          if (row.action === 'unmapped' || !row.department_id) {
                            return (
                              <Space size={6}>
                                <Tag color="orange">未映射</Tag>
                                {deptSyncPreview && (
                                  <Button
                                    type="link"
                                    size="small"
                                    onClick={() => fillDeptMappingForm(row.external_dept_id)}
                                  >
                                    去映射
                                  </Button>
                                )}
                              </Space>
                            )
                          }
                          return (
                            <Space size={6}>
                              <Typography.Text>
                                {row.department_name || row.department_id}
                              </Typography.Text>
                              {deptSyncPreview && row.action === 'create' && (
                                <Tag color="cyan">将新建</Tag>
                              )}
                            </Space>
                          )
                        },
                      },
                    ]}
                  />
                  {deptSyncPreview && deptSyncPreview.unmatched_members.length > 0 && (
                    <>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <Typography.Text strong>
                          未匹配成员（{deptSyncPreview.unmatched_members.length}）
                        </Typography.Text>
                        <Button
                          type="link"
                          size="small"
                          onClick={() => {
                            setDeptMappingOpen(false)
                            goBindChannelIdentities()
                          }}
                        >
                          去绑定用户身份
                        </Button>
                      </div>
                      <Table
                        rowKey="external_user_id"
                        size="small"
                        pagination={false}
                        dataSource={deptSyncPreview.unmatched_members}
                        columns={[
                          {
                            title: '成员',
                            key: 'member',
                            render: (_, row) => (
                              <Space size={6}>
                                <Typography.Text>{row.name || row.external_user_id}</Typography.Text>
                                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                  {row.external_user_id}
                                </Typography.Text>
                              </Space>
                            ),
                          },
                          {
                            title: '原因',
                            dataIndex: 'reason',
                            key: 'reason',
                            width: 180,
                            render: (value: string) => (
                              <Tag color="orange">{UNMATCHED_REASON_LABELS[value] || value}</Tag>
                            ),
                          },
                        ]}
                      />
                    </>
                  )}
                </Space>
              ),
            },
            {
              key: 'manual',
              label: '手动映射',
              children: (
                <Space direction="vertical" size={12} style={{ width: '100%' }}>
                  <Form form={deptBindForm} layout="inline" initialValues={{ channel: 'wecom' }}>
                    <Form.Item name="channel" rules={[{ required: true, message: '请选择渠道' }]}>
                      <Select
                        style={{ width: 130 }}
                        options={runtimeChannels
                          .filter((item) => item.name !== 'web')
                          .map((item) => ({ value: item.name, label: item.display_name }))}
                      />
                    </Form.Item>
                    <Form.Item
                      name="external_dept_id"
                      rules={[{ required: true, message: '请填写外部部门 ID' }]}
                    >
                      <Input placeholder="外部部门 ID" maxLength={200} style={{ width: 160 }} />
                    </Form.Item>
                    <Form.Item
                      name="department_id"
                      rules={[{ required: true, message: '请选择苍擎部门' }]}
                    >
                      <Select
                        showSearch
                        optionFilterProp="label"
                        placeholder="选择苍擎部门"
                        style={{ width: 180 }}
                        options={flat
                          .filter((item) => item.status === 'active')
                          .map((item) => ({
                            value: item.dept_id,
                            label: `${item.name}（${item.dept_id}）`,
                          }))}
                      />
                    </Form.Item>
                    <Button type="primary" loading={deptBindingSaving} onClick={() => void bindDepartment()}>
                      保存映射
                    </Button>
                  </Form>
                  <Table
                    rowKey={(row) => `${row.channel}:${row.external_dept_id}`}
                    size="small"
                    dataSource={deptBindings}
                    pagination={false}
                    locale={{ emptyText: '暂无部门映射' }}
                    columns={[
                      {
                        title: '渠道',
                        dataIndex: 'channel',
                        key: 'channel',
                        width: 100,
                        render: (value: string) => (
                          <Tag>
                            {runtimeChannels.find((item) => item.name === value)?.display_name || value}
                          </Tag>
                        ),
                      },
                      {
                        title: '外部部门 ID',
                        dataIndex: 'external_dept_id',
                        key: 'external_dept_id',
                      },
                      {
                        title: '苍擎部门',
                        key: 'department',
                        render: (_, row) => `${row.department_name || row.department_id}（${row.department_id}）`,
                      },
                      {
                        title: '操作',
                        key: 'actions',
                        width: 90,
                        render: (_, row) => (
                          <Popconfirm
                            title="移除该部门映射？"
                            onConfirm={() => void removeDeptBinding(row)}
                          >
                            <Button type="link" size="small" danger>移除</Button>
                          </Popconfirm>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
          ]}
        />
      </Modal>
    </>
  )
}
