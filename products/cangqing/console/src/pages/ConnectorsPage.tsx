import { useEffect, useState } from 'react'
import { ApiOutlined, DeleteOutlined, EditOutlined, PlusOutlined, ThunderboltOutlined } from '@ant-design/icons'
import {
  App,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { api } from '../api'
import type { ConnectorInfo, ConnectorTool } from '../types'

const TRANSPORT_LABELS: Record<string, string> = {
  stdio: '本地 stdio',
  sse: '远程 SSE',
  http: '远程 streamable HTTP',
}

export default function ConnectorsPage({ canManage = false }: { canManage?: boolean }) {
  const { message } = App.useApp()
  const [items, setItems] = useState<ConnectorInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [editing, setEditing] = useState<ConnectorInfo | null>(null)
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState<string | null>(null)
  const [tools, setTools] = useState<{
    name: string
    items: ConnectorTool[]
    transport?: string
    quota?: number
  } | null>(null)
  const [form] = Form.useForm()
  const transport = Form.useWatch('transport', form) || 'stdio'
  const isStdio = transport === 'stdio'

  async function load() {
    setLoading(true)
    try {
      const result = await api.connectors()
      setItems(result.items)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  function openCreate() {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      transport: 'stdio',
      enabled: true,
      timeout_seconds: 30,
      calls_per_minute: 60,
      args: '',
      env: '',
      url: '',
      headers: '',
    })
    setOpen(true)
  }

  function openEdit(item: ConnectorInfo) {
    setEditing(item)
    form.setFieldsValue({
      name: item.name,
      transport: item.transport || 'stdio',
      command: item.command,
      args: item.args.join('\n'),
      cwd: item.cwd,
      env: '',
      headers: '',
      url: item.url || '',
      enabled: item.enabled,
      timeout_seconds: item.timeout_seconds,
      calls_per_minute: item.calls_per_minute || 60,
    })
    setOpen(true)
  }

  function fillErpnextTemplate() {
    form.setFieldsValue({
      name: 'erpnext',
      transport: 'stdio',
      command: 'python',
      args: '-m\ncangqing_product.runtime.connectors.adapters.erpnext_stdio',
      cwd: '/opt/cangqing',
      url: '',
      headers: '',
      env: '{\n  "ERPNEXT_URL": "http://erpnext:8080",\n  "ERPNEXT_API_KEY": "",\n  "ERPNEXT_API_SECRET": ""\n}',
      enabled: true,
      timeout_seconds: 30,
      calls_per_minute: 60,
    })
  }

  function parseEnv(raw: unknown): Record<string, string> | null {
    const text = String(raw || '').trim()
    if (!text) return null
    const parsed = JSON.parse(text)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('必须是 JSON 对象')
    }
    return Object.fromEntries(Object.entries(parsed).map(([k, v]) => [k, String(v)]))
  }

  async function save() {
    const values = await form.validateFields()
    setSaving(true)
    try {
      const stdio = (values.transport || 'stdio') === 'stdio'
      const body = {
        transport: values.transport || 'stdio',
        command: stdio ? values.command : '',
        args: stdio
          ? String(values.args || '').split('\n').map((x) => x.trim()).filter(Boolean)
          : [],
        cwd: stdio ? values.cwd || '' : '',
        env: stdio ? parseEnv(values.env) : null,
        url: stdio ? '' : String(values.url || '').trim(),
        headers: stdio ? null : parseEnv(values.headers),
        enabled: Boolean(values.enabled),
        timeout_seconds: Number(values.timeout_seconds || 30),
        calls_per_minute: Number(values.calls_per_minute || 60),
      }
      if (editing) {
        await api.updateConnector(editing.name, body)
        message.success('连接器已更新')
      } else {
        await api.createConnector({ name: values.name, ...body })
        message.success('连接器已创建')
      }
      setOpen(false)
      await load()
    } catch (error) {
      if ((error as { errorFields?: unknown }).errorFields) return
      message.error((error as Error).message)
    } finally {
      setSaving(false)
    }
  }

  async function remove(item: ConnectorInfo) {
    try {
      await api.deleteConnector(item.name)
      message.success('连接器已删除')
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function test(item: ConnectorInfo) {
    setTesting(item.name)
    try {
      const result = await api.testConnector(item.name)
      setTools({
        name: item.name,
        items: result.tools,
        transport: result.transport,
        quota: result.calls_per_minute,
      })
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTesting(null)
    }
  }

  const columns: TableColumnsType<ConnectorInfo> = [
    {
      title: '连接器',
      key: 'name',
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{record.name}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {record.enabled ? '已启用' : '已停用'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '传输',
      key: 'transport',
      width: 220,
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          <Typography.Text>{TRANSPORT_LABELS[record.transport] || record.transport}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12, wordBreak: 'break-all' }}>
            {record.url || record.command}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '配置',
      key: 'env_keys',
      width: 160,
      render: (_, record) => {
        const count = record.transport === 'stdio' ? record.env_keys.length : record.header_keys.length
        return count ? (
          <Typography.Text type="secondary">已配置 {count} 项</Typography.Text>
        ) : (
          <Typography.Text type="secondary">未设置</Typography.Text>
        )
      },
    },
    {
      title: '超时 / 配额',
      key: 'limits',
      width: 130,
      render: (_, record) => (
        <Typography.Text type="secondary">
          {record.timeout_seconds} 秒 · {record.calls_per_minute} 次/分
        </Typography.Text>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 230,
      render: (_, record) => (
        <Space size={0}>
          <Button
            type="link"
            size="small"
            icon={<ThunderboltOutlined />}
            loading={testing === record.name}
            disabled={!canManage || !record.enabled}
            onClick={() => void test(record)}
          >
            测试
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            disabled={!canManage}
            onClick={() => openEdit(record)}
          >
            编辑
          </Button>
          <Popconfirm title="删除这个连接器？" onConfirm={() => void remove(record)}>
            <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={!canManage}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <div>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 8 }}>
        <div>
          <h2 className="cq-page-title" style={{ marginBottom: 4 }}>
            连接器
          </h2>
          <p className="cq-page-desc" style={{ marginBottom: 0 }}>
            把企业现有系统接入数字员工，让员工可以查询业务数据、完成业务操作。
          </p>
        </div>
        <Space>
          <Button icon={<ApiOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button type="primary" icon={<PlusOutlined />} disabled={!canManage} onClick={openCreate}>
            新建连接器
          </Button>
        </Space>
      </Space>

      <Card>
        <Table
          rowKey="name"
          columns={columns}
          dataSource={items}
          loading={loading}
          pagination={false}
          locale={{ emptyText: '还没有连接器；点“新建连接器”或使用 ERPNext 模板' }}
        />
      </Card>

      <Modal
        title={editing ? `编辑连接器：${editing.name}` : '新建 MCP 连接器'}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => void save()}
        confirmLoading={saving}
        width={680}
        destroyOnClose
      >
        <Space style={{ marginBottom: 12 }}>
          <Button size="small" onClick={fillErpnextTemplate}>
            填入 ERPNext 模板
          </Button>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            模板只填启动信息，密钥请按实际填写
          </Typography.Text>
        </Space>
        <Form form={form} layout="vertical">
          <Form.Item
            name="name"
            label="连接器名（server 名）"
            rules={[
              { required: true, whitespace: true },
              { max: 64, message: '最多 64 个字符' },
              {
                pattern: /^[^\s./\\#?%]+$/,
                message: '不能包含空格、点、斜杠、#、?、%',
              },
            ]}
          >
            <Input placeholder="erpnext" disabled={Boolean(editing)} />
          </Form.Item>
          <Form.Item name="transport" label="传输方式" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'stdio', label: '本地 stdio（启动子进程）' },
                { value: 'sse', label: '远程 SSE（HTTP+SSE）' },
                { value: 'http', label: '远程 streamable HTTP' },
              ]}
            />
          </Form.Item>
          {isStdio ? (
            <>
              <Form.Item name="command" label="启动命令" rules={[{ required: true }]}>
                <Input placeholder="python" />
              </Form.Item>
              <Form.Item name="args" label="参数（每行一个）">
                <Input.TextArea
                  rows={3}
                  placeholder={'-m\ncangqing_product.runtime.connectors.adapters.erpnext_stdio'}
                />
              </Form.Item>
              <Form.Item name="cwd" label="工作目录（可空）">
                <Input placeholder="/opt/cangqing" />
              </Form.Item>
              <Form.Item
                name="env"
                label="环境变量 JSON（编辑时留空 = 不修改旧密钥）"
                extra="例：{&quot;ERPNEXT_URL&quot;:&quot;http://...&quot;,&quot;ERPNEXT_API_KEY&quot;:&quot;...&quot;}"
              >
                <Input.TextArea rows={5} placeholder='{"KEY":"value"}' />
              </Form.Item>
            </>
          ) : (
            <>
              <Form.Item
                name="url"
                label={transport === 'sse' ? 'SSE 入口地址' : 'streamable HTTP 端点'}
                rules={[{ required: true }]}
              >
                <Input placeholder="https://crm.example.com/mcp" />
              </Form.Item>
              <Form.Item
                name="headers"
                label="请求头 JSON（编辑时留空 = 不修改旧值）"
                extra="用于远程认证，例：{&quot;Authorization&quot;:&quot;Bearer ...&quot;}"
              >
                <Input.TextArea rows={4} placeholder='{"Authorization":"Bearer ..."}' />
              </Form.Item>
            </>
          )}
          <Space size={24} wrap>
            <Form.Item name="enabled" label="启用" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="timeout_seconds" label="超时（秒）">
              <InputNumber min={1} max={300} />
            </Form.Item>
            <Form.Item name="calls_per_minute" label="调用配额（次/分钟）">
              <InputNumber min={1} max={10000} />
            </Form.Item>
          </Space>
        </Form>
      </Modal>

      <Modal
        title={`连接器工具：${tools?.name || ''}`}
        open={Boolean(tools)}
        onCancel={() => setTools(null)}
        footer={null}
        width={720}
      >
        <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 8 }}>
          {TRANSPORT_LABELS[tools?.transport || ''] || tools?.transport || ''}
          {tools?.quota ? ` · 调用配额 ${tools.quota} 次/分钟` : ''}
        </Typography.Text>
        <Table
          rowKey="name"
          size="small"
          pagination={false}
          dataSource={tools?.items || []}
          columns={[
            { title: '工具', dataIndex: 'name', width: 220 },
            { title: '说明', dataIndex: 'description' },
          ]}
        />
      </Modal>
    </div>
  )
}
