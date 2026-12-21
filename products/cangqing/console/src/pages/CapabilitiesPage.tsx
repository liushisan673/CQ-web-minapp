import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Divider,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { api } from '../api'
import type { WebSettings } from '../types'

interface WebForm {
  enabled: boolean
  provider: string
  base_url?: string
  api_key?: string
  use_jina_reader?: boolean
  jina_api_key?: string
  max_results?: number
  timeout?: number
}

interface CapabilityRow {
  key: string
  name: string
  description: string
  summary: ReactNode
  action: ReactNode
}

export default function CapabilitiesPage({ canManage = true }: { canManage?: boolean }) {
  const { message } = App.useApp()
  const [form] = Form.useForm<WebForm>()
  const [settings, setSettings] = useState<WebSettings | null>(null)
  const [loading, setLoading] = useState(false)
  const [testing, setTesting] = useState(false)
  const [query, setQuery] = useState('DeepSeek')
  const [results, setResults] = useState<{ title: string; url: string; snippet: string }[]>([])
  const [webOpen, setWebOpen] = useState(false)

  async function load() {
    try {
      const data = await api.webSettings()
      setSettings(data)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  useEffect(() => {
    if (!canManage) return
    void load()
  }, [canManage])

  function openWebModal() {
    if (settings) {
      form.setFieldsValue({
        enabled: settings.enabled,
        provider: settings.provider,
        base_url: settings.base_url,
        api_key: '',
        use_jina_reader: settings.use_jina_reader,
        jina_api_key: '',
        max_results: settings.max_results,
        timeout: settings.timeout,
      })
    }
    setWebOpen(true)
  }

  async function save(values: WebForm) {
    setLoading(true)
    try {
      const data = await api.saveWebSettings(values)
      setSettings(data)
      form.setFieldValue('api_key', '')
      form.setFieldValue('jina_api_key', '')
      setWebOpen(false)
      message.success('联网配置已保存')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setLoading(false)
    }
  }

  async function test() {
    if (!query.trim()) return
    setTesting(true)
    try {
      const data = await api.testWebSearch(query.trim())
      setResults(data.results)
      message.success(`搜索完成：${data.results.length} 条`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTesting(false)
    }
  }

  if (!canManage) {
    return (
      <div className="cq-page">
        <h2 className="cq-page-title">能力配置</h2>
        <Alert type="info" showIcon message="需要管理员权限才能查看和修改能力配置。" />
      </div>
    )
  }

  const providerOptions = (() => {
    const list = (settings?.providers || []).map((item) => ({
      value: item.id,
      label: `${item.name}${
        item.credential === 'api_key'
          ? '（需要 API Key）'
          : item.credential === 'base_url'
            ? '（需要 Base URL）'
            : item.credential === 'optional_api_key'
              ? '（API Key 可选）'
              : ''
      }`,
    }))
    if (settings?.provider && !list.some((item) => item.value === settings.provider)) {
      list.push({ value: settings.provider, label: settings.provider })
    }
    return list
  })()

  const providerLabel =
    (settings?.providers || []).find((item) => item.id === settings?.provider)?.name ||
    settings?.provider ||
    '-'

  const capabilityRows: CapabilityRow[] = [
    {
      key: 'web',
      name: '联网搜索',
      description: '在工作区提供联网搜索与网页访问能力；密钥加密保存、不回显。',
      summary: settings ? (
        <Space size={[6, 6]} wrap>
          <Tag color={settings.enabled ? 'green' : 'default'}>
            {settings.enabled ? '已开启' : '未开启'}
          </Tag>
          <Tag>{providerLabel}</Tag>
          <Tag>{settings.use_jina_reader ? 'Jina Reader 已开启' : 'Jina Reader 未开启'}</Tag>
          <Tag>结果数 {settings.max_results}</Tag>
          <Tag>超时 {settings.timeout}s</Tag>
        </Space>
      ) : (
        <Typography.Text type="secondary">加载中…</Typography.Text>
      ),
      action: (
        <Button type="link" onClick={openWebModal}>
          配置
        </Button>
      ),
    },
  ]

  const columns: TableColumnsType<CapabilityRow> = [
    {
      title: '能力',
      dataIndex: 'name',
      width: 240,
      render: (_value, row) => (
        <div>
          <div className="cq-cap-name">{row.name}</div>
          <div className="cq-cap-desc">{row.description}</div>
        </div>
      ),
    },
    {
      title: '当前配置',
      dataIndex: 'summary',
    },
    {
      title: '操作',
      dataIndex: 'action',
      width: 96,
      align: 'right',
    },
  ]

  return (
    <div className="cq-page">
      <h2 className="cq-page-title">能力配置</h2>
      <p className="cq-page-desc">
        统一维护员工在工作区可用的外部能力：联网搜索。点击右侧「配置」在弹窗中修改，密钥加密保存、不回显。
      </p>

      <Card>
        <Table
          rowKey="key"
          columns={columns}
          dataSource={capabilityRows}
          pagination={false}
        />
      </Card>

      <Modal
        title="联网搜索配置"
        open={webOpen}
        onCancel={() => setWebOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={loading}
        okText="保存配置"
        cancelText="取消"
        width={560}
        className="cq-config-modal"
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={(values) => void save(values)}
          initialValues={{
            enabled: false,
            provider: 'duckduckgo',
            use_jina_reader: false,
            max_results: 5,
            timeout: 20,
          }}
        >
          <div className="cq-form-grid">
            <Form.Item name="enabled" label="启用联网搜索" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="provider" label="搜索服务商" rules={[{ required: true }]}>
              <Select options={providerOptions} />
            </Form.Item>
          </div>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.provider !== next.provider}>
            {({ getFieldValue }) =>
              getFieldValue('provider') === 'searxng' ? (
                <Form.Item name="base_url" label="SearXNG Base URL">
                  <Input placeholder="https://searx.example.com" />
                </Form.Item>
              ) : null
            }
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.provider !== next.provider}>
            {({ getFieldValue }) => {
              const credential = (settings?.providers || []).find(
                (item) => item.id === getFieldValue('provider'),
              )?.credential
              if (credential === 'none') return null
              return (
                <Form.Item
                  name="api_key"
                  label={`API Key${
                    credential === 'optional_api_key' ? '（可选）' : ''
                  }${settings?.api_key_set ? '（已配置，留空不修改）' : ''}`}
                >
                  <Input.Password placeholder="粘贴 API Key" autoComplete="new-password" />
                </Form.Item>
              )
            }}
          </Form.Item>
          <div className="cq-form-grid">
            <Form.Item name="max_results" label="默认结果数">
              <InputNumber min={1} max={10} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="timeout" label="超时（秒）">
              <InputNumber min={5} max={60} style={{ width: '100%' }} />
            </Form.Item>
          </div>
          <Form.Item
            name="use_jina_reader"
            label="网页正文用 Jina Reader 解析"
            valuePropName="checked"
            extra="开启后抓取网页优先走 r.jina.ai，失败自动回退直连抓取"
          >
            <Switch />
          </Form.Item>
          <Form.Item
            name="jina_api_key"
            label={`Jina API Key（可选）${
              settings?.jina_api_key_set ? '（已配置，留空不修改）' : ''
            }`}
          >
            <Input.Password placeholder="可选；留空使用免费额度" autoComplete="new-password" />
          </Form.Item>

          <Divider titlePlacement="start" plain>测试搜索</Divider>
          <Space.Compact style={{ width: '100%' }}>
            <Input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="输入搜索词"
            />
            <Button loading={testing} onClick={() => void test()}>
              测试
            </Button>
          </Space.Compact>
          {!settings?.enabled && (
            <Alert
              style={{ marginTop: 12 }}
              type="warning"
              showIcon
              message="请先启用并保存联网搜索"
            />
          )}
          <div style={{ marginTop: 10 }}>
            {results.map((item) => (
              <div
                key={item.url}
                style={{ padding: '9px 0', borderTop: '1px solid var(--admin-line-soft)' }}
              >
                <a href={item.url} target="_blank" rel="noreferrer">
                  {item.title || item.url}
                </a>
                <div style={{ color: 'var(--admin-muted)', fontSize: 12, marginTop: 3 }}>
                  {item.snippet || item.url}
                </div>
              </div>
            ))}
          </div>
        </Form>
      </Modal>
    </div>
  )
}
