import { useEffect, useMemo, useState } from 'react'
import {
  Button,
  Alert,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd'
import { ClockCircleOutlined, DeleteOutlined, EditOutlined, HistoryOutlined, PlayCircleOutlined, PlusOutlined } from '@ant-design/icons'
import { api } from '../api'
import type { ScheduleItem, ScheduleRun } from '../api'
import type { Employee, ProjectInfo } from '../types'

const CRON_PRESETS = [
  { label: '每天 09:00', value: '0 9 * * *' },
  { label: '每天 18:00', value: '0 18 * * *' },
  { label: '每周一 09:00', value: '0 9 * * 1' },
  { label: '每小时整点', value: '0 * * * *' },
  { label: '每 15 分钟', value: '*/15 * * * *' },
]

function fmt(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

function statusTag(item: ScheduleItem) {
  if (item.last_status === 'ok') return <Tag color="green">成功</Tag>
  if (item.last_status === 'error') {
    return (
      <Tooltip title={item.last_error || '执行失败'}>
        <Tag color="red">失败</Tag>
      </Tooltip>
    )
  }
  if (item.last_status === 'running') return <Tag color="blue">执行中</Tag>
  return <Tag>未执行</Tag>
}

interface Props {
  canManage: boolean
}

export default function SchedulesPage({ canManage }: Props) {
  const [items, setItems] = useState<ScheduleItem[]>([])
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState<ScheduleItem | null>(null)
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [runsFor, setRunsFor] = useState<ScheduleItem | null>(null)
  const [runs, setRuns] = useState<ScheduleRun[]>([])
  const [form] = Form.useForm()
  const watchedProjectId = Form.useWatch('project_id', form)

  const projectEmployee = useMemo(
    () => projects.find((item) => item.id === watchedProjectId)?.employee_id,
    [projects, watchedProjectId],
  )

  async function load() {
    setLoading(true)
    try {
      const result = await api.schedules()
      setItems(result.items)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
    void (async () => {
      try {
        const [projectResult, employeeResult] = await Promise.all([
          api.projects(true),
          api.employees(),
        ])
        setProjects(projectResult.items)
        setEmployees(employeeResult.items.filter((item) => item.status === 'active'))
      } catch {
        // 列表不可用时仍可查看已有任务
      }
    })()
  }, [])

  function openCreate() {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({ cron: '0 9 * * *', timezone: 'Asia/Shanghai', enabled: true })
    setOpen(true)
  }

  function openEdit(item: ScheduleItem) {
    setEditing(item)
    form.setFieldsValue({
      name: item.name,
      project_id: item.project_id,
      employee_id: item.employee_id || undefined,
      prompt: item.prompt,
      cron: item.cron,
      timezone: item.timezone,
      enabled: item.enabled,
    })
    setOpen(true)
  }

  async function save() {
    const values = await form.validateFields()
    setSaving(true)
    try {
      if (editing) {
        await api.updateSchedule(editing.id, {
          name: values.name,
          prompt: values.prompt,
          cron: values.cron,
          timezone: values.timezone,
          employee_id: values.employee_id || null,
          enabled: values.enabled,
        })
        message.success('已保存')
      } else {
        await api.createSchedule({
          name: values.name,
          project_id: values.project_id,
          prompt: values.prompt,
          cron: values.cron,
          timezone: values.timezone,
          employee_id: values.employee_id || null,
          enabled: values.enabled,
        })
        message.success('已创建')
      }
      setOpen(false)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSaving(false)
    }
  }

  async function toggle(item: ScheduleItem, enabled: boolean) {
    try {
      await api.updateSchedule(item.id, { enabled })
      setItems((prev) => prev.map((row) => (row.id === item.id ? { ...row, enabled } : row)))
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function runNow(item: ScheduleItem) {
    try {
      await api.runSchedule(item.id)
      message.success('已排队，调度器将在下一轮扫描执行')
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function remove(item: ScheduleItem) {
    try {
      await api.deleteSchedule(item.id)
      message.success('已删除')
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function showRuns(item: ScheduleItem) {
    setRunsFor(item)
    setRuns([])
    try {
      const result = await api.scheduleRuns(item.id)
      setRuns(result.items)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  return (
    <div style={{ padding: 4 }}>
      <Space style={{ marginBottom: 12, width: '100%', justifyContent: 'space-between' }}>
        <Typography.Text type="secondary">
          按 cron 自动发起一轮对话，产出留在任务专属会话中。
        </Typography.Text>
        <Button type="primary" icon={<PlusOutlined />} onClick={openCreate} disabled={!canManage}>
          新建定时任务
        </Button>
      </Space>

      {!canManage && <Alert type="info" showIcon message="当前账号为只读成员，可查看但不能修改定时任务。" style={{ marginBottom: 12 }} />}

      <Table<ScheduleItem>
        rowKey="id"
        size="middle"
        loading={loading}
        dataSource={items}
        pagination={false}
        locale={{ emptyText: '还没有定时任务。可以创建「每天 09:00 汇总项目新增文件」这类周期任务。' }}
        columns={[
          {
            title: '名称',
            dataIndex: 'name',
            render: (_, item) => (
              <Tooltip title={item.prompt}>
                <Space direction="vertical" size={0}>
                  <Typography.Text strong>{item.name}</Typography.Text>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {item.prompt.length > 28 ? `${item.prompt.slice(0, 28)}…` : item.prompt}
                  </Typography.Text>
                </Space>
              </Tooltip>
            ),
          },
          { title: '项目', dataIndex: 'project_name', width: 140 },
          {
            title: '执行者',
            dataIndex: 'employee_name',
            width: 130,
            render: (value: string, item) => (
              <Tooltip title={item.employee_id ? item.employee_id : projectEmployeeHint(item)}>
                <span>{value}</span>
              </Tooltip>
            ),
          },
          {
            title: '周期',
            dataIndex: 'cron_text',
            width: 180,
            render: (value: string, item) => (
              <Space direction="vertical" size={0}>
                <span>{value}</span>
                <Typography.Text type="secondary" style={{ fontSize: 11 }}>{item.cron}</Typography.Text>
              </Space>
            ),
          },
          {
            title: '下次执行',
            dataIndex: 'next_run_at',
            width: 170,
            render: (value: string | null, item) => (item.enabled ? fmt(value) : '已停用'),
          },
          { title: '最近结果', dataIndex: 'last_status', width: 100, render: (_, item) => statusTag(item) },
          {
            title: '启用',
            dataIndex: 'enabled',
            width: 70,
            render: (value: boolean, item) => (
              <Switch size="small" checked={value} disabled={!canManage} onChange={(next) => void toggle(item, next)} />
            ),
          },
          {
            title: '操作',
            width: 230,
            render: (_, item) => (
              <Space size={2}>
                <Button size="small" type="link" icon={<PlayCircleOutlined />} disabled={!canManage} onClick={() => void runNow(item)}>
                  执行一次
                </Button>
                <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => void showRuns(item)}>
                  记录
                </Button>
                <Button size="small" type="link" icon={<EditOutlined />} disabled={!canManage} onClick={() => openEdit(item)}>
                  编辑
                </Button>
                <Popconfirm title={`删除「${item.name}」？`} onConfirm={() => void remove(item)} disabled={!canManage}>
                  <Button size="small" type="link" danger icon={<DeleteOutlined />} disabled={!canManage} />
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />

      <Modal
        title={editing ? `编辑：${editing.name}` : '新建定时任务'}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => void save()}
        confirmLoading={saving}
        okText="保存"
        width={620}
        destroyOnClose
      >
        <Form form={form} layout="vertical" style={{ marginTop: 12 }}>
          <Form.Item name="name" label="任务名称" rules={[{ required: true, message: '请输入任务名称' }]}>
            <Input placeholder="例如：每日项目文件汇总" maxLength={60} />
          </Form.Item>
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item name="project_id" label="项目" rules={[{ required: true, message: '请选择项目' }]} style={{ flex: 1, minWidth: 240 }}>
              <Select
                placeholder="选择项目"
                disabled={Boolean(editing)}
                options={projects.map((item) => ({
                  value: item.id,
                  label: item.status === 'archived' ? `${item.name}（已归档）` : item.name,
                  disabled: item.status === 'archived' && !editing,
                }))}
              />
            </Form.Item>
            <Form.Item
              name="employee_id"
              label="执行者"
              style={{ flex: 1, minWidth: 200 }}
              extra={projectEmployee ? `留空 = 项目默认智能体（${employees.find((e) => e.employee_id === projectEmployee)?.display_name || projectEmployee}）` : '留空 = 项目默认智能体'}
            >
              <Select
                allowClear
                placeholder="项目默认智能体"
                options={employees.map((item) => ({ value: item.employee_id, label: item.display_name || item.name }))}
              />
            </Form.Item>
          </Space>
          <Form.Item name="prompt" label="提示词" rules={[{ required: true, message: '请输入每次执行发送的内容' }]}>
            <Input.TextArea
              autoSize={{ minRows: 3, maxRows: 8 }}
              placeholder="例如：汇总本项目今天新增或修改的文件，列出变化与待办。"
              maxLength={4000}
              showCount
            />
          </Form.Item>
          <Space size={12} style={{ display: 'flex' }}>
            <Form.Item label="快速选择" style={{ flex: 1 }}>
              <Select
                placeholder="常用周期"
                value={undefined}
                options={CRON_PRESETS}
                onChange={(value) => form.setFieldValue('cron', value)}
              />
            </Form.Item>
            <Form.Item
              name="cron"
              label="cron（分 时 日 月 周）"
              rules={[{ required: true, message: '请输入 cron 表达式' }]}
              style={{ flex: 1.2 }}
            >
              <Input placeholder="0 9 * * *" />
            </Form.Item>
            <Form.Item name="timezone" label="时区" style={{ flex: 1 }}>
              <Input placeholder="Asia/Shanghai" />
            </Form.Item>
          </Space>
          <Form.Item
            name="enabled"
            label={watchedProjectId && projects.find((item) => item.id === watchedProjectId)?.status === 'archived'
              ? '项目已归档，恢复后才能启用'
              : '创建后立即启用'}
            valuePropName="checked"
          >
            <Switch disabled={Boolean(
              watchedProjectId && projects.find((item) => item.id === watchedProjectId)?.status === 'archived',
            )} />
          </Form.Item>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            <ClockCircleOutlined /> 分钟粒度；停机错过只执行一次，不补跑历史时间点。定时任务默认全自动，遇到需人工确认的工具会停在待确认。
          </Typography.Text>
        </Form>
      </Modal>

      <Modal
        title={runsFor ? `运行记录：${runsFor.name}` : '运行记录'}
        open={Boolean(runsFor)}
        onCancel={() => setRunsFor(null)}
        footer={null}
        width={680}
      >
        <Table<ScheduleRun>
          rowKey="id"
          size="small"
          dataSource={runs}
          pagination={false}
          locale={{ emptyText: '还没有运行记录' }}
          columns={[
            { title: '开始', dataIndex: 'started_at', render: (value) => fmt(value), width: 170 },
            { title: '结束', dataIndex: 'finished_at', render: (value) => fmt(value), width: 170 },
            {
              title: '状态',
              dataIndex: 'status',
              width: 80,
              render: (value: string) => (
                <Tag color={value === 'ok' ? 'green' : value === 'error' ? 'red' : 'blue'}>
                  {value === 'ok' ? '成功' : value === 'error' ? '失败' : '执行中'}
                </Tag>
              ),
            },
            { title: '错误', dataIndex: 'error', ellipsis: true, render: (value) => value || '—' },
            {
              title: '会话',
              width: 90,
              render: (_, run) => run.session_id ? (
                <Button
                  type="link"
                  size="small"
                  onClick={() => {
                    if (!runsFor) return
                    window.location.hash = `/workspace?project=${encodeURIComponent(runsFor.project_id)}&session=${encodeURIComponent(run.session_id!)}`
                  }}
                >
                  查看会话
                </Button>
              ) : '—',
            },
          ]}
        />
      </Modal>
    </div>
  )
}

function projectEmployeeHint(item: ScheduleItem): string {
  return `项目默认智能体（${item.project_name || item.project_id}）`
}
