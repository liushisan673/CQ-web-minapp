import { useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  CloudDownloadOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
  StarOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import {
  Bailian,
  DeepSeek,
  Grok,
  Groq,
  LmStudio,
  Mistral,
  Moonshot,
  Ollama,
  OpenAI,
  OpenRouter,
  Qwen,
  SiliconCloud,
  Vllm,
  Zhipu,
} from '@lobehub/icons'
import {
  App,
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { api } from '../api'
import type { ModelProvider, ModelProviderInput, ModelTemplate } from '../types'

interface ModelForm {
  template_id: string
  name: string
  base_url: string
  api_key?: string
  models: string[]
  default_model?: string | null
  enabled: boolean
}

const PROVIDER_MARKS: Record<string, ReactNode> = {
  deepseek: <DeepSeek.Color size={26} />,
  openai: <OpenAI size={26} />,
  moonshot: <Moonshot size={26} />,
  zhipu: <Zhipu.Color size={26} />,
  dashscope: <Bailian.Color size={26} />,
  siliconflow: <SiliconCloud.Color size={26} />,
  openrouter: <OpenRouter.Color size={26} />,
  xai: <Grok size={26} />,
  groq: <Groq size={26} />,
  mistral: <Mistral.Color size={26} />,
  ollama: <Ollama size={26} />,
  vllm: <Vllm.Color size={26} />,
  lmstudio: <LmStudio size={26} />,
  custom: <PlusOutlined style={{ fontSize: 22 }} />,
}

function ProviderMark({ templateId }: { templateId: string }) {
  return <span className="cq-provider-mark">{PROVIDER_MARKS[templateId] ?? <PlusOutlined />}</span>
}

const PRIVATE_TEMPLATES = new Set(['ollama', 'vllm', 'lmstudio'])

export default function ModelsPage({
  canManage = true,
  onChanged,
}: {
  canManage?: boolean
  onChanged?: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<ModelForm>()
  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [templates, setTemplates] = useState<ModelTemplate[]>([])
  const [loading, setLoading] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSearch, setPickerSearch] = useState('')
  const [configOpen, setConfigOpen] = useState(false)
  const [selectedTemplate, setSelectedTemplate] = useState<ModelTemplate | null>(null)
  const [editing, setEditing] = useState<ModelProvider | null>(null)
  const [saving, setSaving] = useState(false)
  const [discovering, setDiscovering] = useState(false)
  const [discovered, setDiscovered] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const modelsWatch = Form.useWatch('models', form) ?? []
  const baseUrlWatch = Form.useWatch('base_url', form) ?? ''
  const apiKeyWatch = Form.useWatch('api_key', form) ?? ''

  async function load() {
    setLoading(true)
    try {
      const [templateResult, providerResult] = await Promise.all([
        api.modelTemplates(),
        api.modelProviders(),
      ])
      setTemplates(templateResult.items)
      setProviders(providerResult.items)
    } catch (error) {
      message.error((error as Error).message || '模型配置读取失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const filteredTemplates = useMemo(() => {
    const keyword = pickerSearch.trim().toLowerCase()
    return templates.filter((t) => {
      if (t.id === 'custom') return false
      if (!keyword) return true
      return `${t.name} ${t.id} ${t.description}`.toLowerCase().includes(keyword)
    })
  }, [templates, pickerSearch])

  const cloudTemplates = filteredTemplates.filter((t) => !PRIVATE_TEMPLATES.has(t.id))
  const privateTemplates = filteredTemplates.filter((t) => PRIVATE_TEMPLATES.has(t.id))

  function resetForm() {
    form.resetFields()
    setDiscovered(false)
  }

  function openPicker() {
    setPickerSearch('')
    setPickerOpen(true)
  }

  function chooseTemplate(template: ModelTemplate) {
    resetForm()
    setEditing(null)
    setSelectedTemplate(template)
    setPickerOpen(false)
    form.setFieldsValue({
      template_id: template.id,
      name: template.name,
      base_url: template.base_url,
      api_key: '',
      // 不预填模板里的旧模型名；填写 Key/Base URL 后从厂商实时拉取。
      models: [],
      default_model: null,
      enabled: true,
    })
    setConfigOpen(true)
  }

  function openCustom() {
    const custom =
      templates.find((t) => t.id === 'custom') ??
      ({ id: 'custom', name: '自定义 / 私有模型', protocol: 'openai_compatible', base_url: '', models: [], description: '' } as ModelTemplate)
    chooseTemplate(custom)
  }

  function openEdit(provider: ModelProvider) {
    resetForm()
    setEditing(provider)
    setSelectedTemplate(
      templates.find((t) => t.id === provider.template_id) ?? {
        id: provider.template_id,
        name: provider.name,
        protocol: provider.protocol,
        base_url: provider.base_url,
        models: provider.models,
        description: '',
      },
    )
    form.setFieldsValue({
      template_id: provider.template_id,
      name: provider.name,
      base_url: provider.base_url,
      api_key: '',
      models: provider.models,
      default_model: provider.default_model,
      enabled: provider.enabled,
    })
    setConfigOpen(true)
    // 编辑时后端用已保存 Key 自动刷新一次，避免展示旧模型。
    if (provider.models.length > 0) {
      void discover(provider.base_url, undefined, provider.id, true)
    }
  }

  async function discover(
    baseUrl: string,
    apiKey: string | undefined,
    providerId?: string,
    silent = false,
  ) {
    if (!baseUrl) return
    setDiscovering(true)
    try {
      const result = await api.discoverModels({
        base_url: baseUrl,
        api_key: apiKey || undefined,
        provider_id: providerId,
      })
      if (result.models.length > 0) {
        const currentDefault = form.getFieldValue('default_model') as string | undefined
        form.setFieldsValue({
          models: result.models,
          default_model:
            currentDefault && result.models.includes(currentDefault)
              ? currentDefault
              : result.models[0],
        })
        setDiscovered(true)
        if (!silent) message.success(`已从厂商获取 ${result.models.length} 个模型`)
      }
    } catch (error) {
      if (!silent) message.error((error as Error).message || '模型列表获取失败，可手工填写')
    } finally {
      setDiscovering(false)
    }
  }

  // 输入 Base URL / API Key 后自动拉取一次；失败静默，仍可手工填写。
  useEffect(() => {
    if (!configOpen) return
    if (!baseUrlWatch.startsWith('http')) return
    const isPrivate = PRIVATE_TEMPLATES.has(selectedTemplate?.id ?? '')
    if (!apiKeyWatch && !editing && !isPrivate) return
    const timer = window.setTimeout(() => {
      void discover(baseUrlWatch, apiKeyWatch, editing?.id, true)
    }, 800)
    return () => window.clearTimeout(timer)
  }, [baseUrlWatch, apiKeyWatch, configOpen, selectedTemplate?.id, editing?.id])

  async function save(values: ModelForm) {
    setSaving(true)
    try {
      if (editing) {
        const body: Partial<ModelProviderInput> = {
          name: values.name,
          base_url: values.base_url,
          models: values.models,
          default_model: values.default_model ?? null,
          enabled: values.enabled,
        }
        if (values.api_key) body.api_key = values.api_key
        await api.updateModelProvider(editing.id, body)
        message.success('模型供应商已更新')
      } else {
        const created = await api.createModelProvider({
          name: values.name,
          template_id: values.template_id,
          base_url: values.base_url,
          api_key: values.api_key || undefined,
          models: values.models,
          default_model: values.default_model ?? null,
          enabled: values.enabled,
        })
        // 保存后再拉一次实时模型，防止模板里的旧模型名落库。
        try {
          const latest = await api.refreshModelModels(created.provider.id)
          if (latest.models.length > 0) {
            await api.updateModelProvider(created.provider.id, {
              models: latest.models,
              default_model: latest.models.includes(values.default_model ?? '')
                ? values.default_model
                : latest.models[0],
            })
          }
        } catch {
          /* 私有端点可能不支持 /models，保留手工模型 */
        }
        message.success('模型供应商已添加')
      }
      setConfigOpen(false)
      await load()
      onChanged?.()
    } catch (error) {
      message.error((error as Error).message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function runAction(
    provider: ModelProvider,
    action: 'test' | 'refresh' | 'default' | 'toggle',
    nextEnabled?: boolean,
  ) {
    setBusyId(provider.id)
    try {
      if (action === 'test') {
        const result = await api.testModelProvider(provider.id)
        message.success(result.message || '连接成功')
      } else if (action === 'refresh') {
        const result = await api.refreshModelModels(provider.id)
        message.success(`已拉取 ${result.models.length} 个模型`)
      } else if (action === 'default') {
        await api.setDefaultModel(provider.id, provider.default_model)
        message.success(`已将 ${provider.name} 设为默认模型`)
      } else {
        await api.updateModelProvider(provider.id, { enabled: nextEnabled })
        message.success(nextEnabled ? '已启用' : '已停用')
      }
      await load()
      onChanged?.()
    } catch (error) {
      message.error((error as Error).message || '操作失败')
    } finally {
      setBusyId(null)
    }
  }

  async function remove(provider: ModelProvider) {
    setBusyId(provider.id)
    try {
      await api.deleteModelProvider(provider.id)
      message.success('已删除')
      await load()
      onChanged?.()
    } catch (error) {
      message.error((error as Error).message || '删除失败')
    } finally {
      setBusyId(null)
    }
  }

  const columns: ColumnsType<ModelProvider> = [
    {
      title: '供应商',
      dataIndex: 'name',
      width: 230,
      render: (_, record) => (
        <Space size={8}>
          <ProviderMark templateId={record.template_id} />
          <Space direction="vertical" size={0}>
            <Space size={4}>
              <Typography.Text strong>{record.name}</Typography.Text>
              {record.is_default && <Tag color="blue">默认</Tag>}
            </Space>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {record.template_id} · {record.protocol}
            </Typography.Text>
          </Space>
        </Space>
      ),
    },
    {
      title: 'Base URL',
      dataIndex: 'base_url',
      ellipsis: true,
      render: (value: string) => (
        <Tooltip title={value}>
          <Typography.Text code style={{ fontSize: 12 }}>
            {value}
          </Typography.Text>
        </Tooltip>
      ),
    },
    {
      title: '模型',
      dataIndex: 'models',
      width: 230,
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Typography.Text code>{record.default_model || '未设置默认模型'}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            共 {record.models.length} 个 · {record.models.slice(0, 2).join(' / ') || '尚未拉取'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: 'API Key',
      dataIndex: 'api_key_set',
      width: 110,
      render: (value: boolean) =>
        value ? <Tag color="green">已加密保存</Tag> : <Tag>未设置</Tag>,
    },
    {
      title: '状态',
      dataIndex: 'enabled',
      width: 90,
      render: (_, record) => (
        <Switch
          size="small"
          checked={record.enabled}
          disabled={!canManage || busyId === record.id}
          onChange={(checked) => void runAction(record, 'toggle', checked)}
        />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 330,
      render: (_, record) =>
        canManage ? (
          <Space size={0} wrap>
            <Button
              type="link"
              size="small"
              icon={<ThunderboltOutlined />}
              loading={busyId === record.id}
              onClick={() => void runAction(record, 'test')}
            >
              测试
            </Button>
            <Button
              type="link"
              size="small"
              icon={<CloudDownloadOutlined />}
              loading={busyId === record.id}
              onClick={() => void runAction(record, 'refresh')}
            >
              拉模型
            </Button>
            <Button
              type="link"
              size="small"
              icon={<StarOutlined />}
              disabled={record.is_default}
              onClick={() => void runAction(record, 'default')}
            >
              设默认
            </Button>
            <Button
              type="link"
              size="small"
              icon={<EditOutlined />}
              onClick={() => openEdit(record)}
            >
              编辑
            </Button>
            <Popconfirm
              title="删除这个模型供应商？"
              description="当前默认模型会切换到剩余供应商；已保存的 Key 一并删除。"
              onConfirm={() => void remove(record)}
            >
              <Button type="link" size="small" danger icon={<DeleteOutlined />}>
                删除
              </Button>
            </Popconfirm>
          </Space>
        ) : (
          <Typography.Text type="secondary">只读</Typography.Text>
        ),
    },
  ]

  function renderProviderGroup(title: string, items: ModelTemplate[]) {
    if (items.length === 0) return null
    return (
      <div className="cq-provider-section">
        <Typography.Text type="secondary" className="cq-provider-section-title">
          {title}
        </Typography.Text>
        <div className="cq-provider-grid">
          {items.map((template) => (
            <button
              key={template.id}
              type="button"
              className="cq-provider-card"
              onClick={() => chooseTemplate(template)}
            >
              <ProviderMark templateId={template.id} />
              <span className="cq-provider-card-body">
                <span className="cq-provider-card-name">{template.name}</span>
                <span className="cq-provider-card-desc">{template.description}</span>
              </span>
            </button>
          ))}
        </div>
      </div>
    )
  }

  return (
    <div className="cq-page">
      <div className="cq-toolbar">
        <div className="cq-toolbar-left">
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={openPicker}>
              添加模型供应商
            </Button>
          ) : (
            <Tag>只读角色：不能修改模型配置</Tag>
          )}
        </div>
        <div className="cq-toolbar-right">
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </div>
      </div>

      <Table<ModelProvider>
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={providers}
        pagination={false}
        locale={{
          emptyText: canManage
            ? '还没有模型供应商，点击「添加模型供应商」开始'
            : '还没有模型供应商，请联系管理员配置',
        }}
      />

      <Modal
        title="添加提供商"
        open={pickerOpen}
        onCancel={() => setPickerOpen(false)}
        footer={null}
        width={560}
        destroyOnClose
      >
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索提供商"
          value={pickerSearch}
          onChange={(e) => setPickerSearch(e.target.value)}
          style={{ marginBottom: 18 }}
        />
        {cloudTemplates.length === 0 && privateTemplates.length === 0 ? (
          <Empty description="没有匹配的提供商" image={Empty.PRESENTED_IMAGE_SIMPLE} />
        ) : (
          <>
            {renderProviderGroup('云厂商 / API Key', cloudTemplates)}
            {renderProviderGroup('私有部署', privateTemplates)}
          </>
        )}
        <button type="button" className="cq-provider-custom" onClick={openCustom}>
          <span className="cq-provider-mark">
            <PlusOutlined style={{ fontSize: 20 }} />
          </span>
          <span>
            <span className="cq-provider-card-name">自定义</span>
            <span className="cq-provider-card-desc">任意 OpenAI 兼容 / 私有网关</span>
          </span>
        </button>
      </Modal>

      <Modal
        title={editing ? `编辑模型供应商 · ${editing.name}` : `添加提供商 · ${selectedTemplate?.name ?? ''}`}
        open={configOpen}
        onCancel={() => setConfigOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={saving}
        width={680}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={(values) => void save(values)}>
          <Form.Item name="template_id" hidden>
            <Input />
          </Form.Item>
          <div className="cq-provider-config-head">
            <ProviderMark templateId={selectedTemplate?.id ?? 'custom'} />
            <div>
              <Typography.Text strong>{selectedTemplate?.name}</Typography.Text>
              <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12 }}>
                {selectedTemplate?.description}
              </Typography.Text>
            </div>
          </div>
          <Form.Item
            name="name"
            label="供应商名称"
            rules={[{ required: true, message: '请填写供应商名称' }]}
          >
            <Input placeholder="如：DeepSeek / 内网 vLLM" />
          </Form.Item>
          <Form.Item
            name="base_url"
            label="Base URL"
            rules={[{ required: true, message: '请填写 Base URL' }]}
            extra="OpenAI 兼容接口根地址，例如 https://api.deepseek.com 或 http://vllm:8000/v1"
          >
            <Input placeholder="https://api.deepseek.com" />
          </Form.Item>
          <Form.Item
            name="api_key"
            label="API Key"
            extra={
              editing
                ? '留空表示不修改；填写新值会覆盖旧 Key。'
                : '私有端点无 Key 可留空；填写后会自动拉取厂商模型。'
            }
          >
            <Input.Password
              placeholder={editing ? '留空不修改' : 'sk-...'}
              autoComplete="new-password"
            />
          </Form.Item>
          <Form.Item
            name="models"
            label={
              <Space>
                模型列表
                {discovering && <Spin size="small" />}
                {discovered && <Tag color="green">已实时拉取</Tag>}
              </Space>
            }
            extra="填写 Base URL / Key 后自动拉取；也可以手动输入。"
          >
            <Select
              mode="tags"
              placeholder="输入模型名后回车，如 deepseek-flash"
              tokenSeparators={[',', ' ']}
            />
          </Form.Item>
          <Form.Item
            label="默认模型"
            extra="从厂商实时拉取后，旧模板模型会被替换；保存时也会再拉一次。"
          >
            <Space.Compact style={{ width: '100%' }}>
              <Form.Item name="default_model" noStyle>
                <Select
                  showSearch
                  allowClear
                  placeholder="选择默认模型"
                  options={modelsWatch.map((m) => ({ value: m, label: m }))}
                  style={{ width: '100%' }}
                />
              </Form.Item>
              <Button
                icon={<CloudDownloadOutlined />}
                loading={discovering}
                onClick={() =>
                  void discover(
                    form.getFieldValue('base_url') ?? '',
                    form.getFieldValue('api_key') ?? '',
                    editing?.id,
                  )
                }
              >
                获取模型
              </Button>
            </Space.Compact>
          </Form.Item>
          <Form.Item name="enabled" label="启用" valuePropName="checked">
            <Switch />
          </Form.Item>
          {selectedTemplate?.id === 'ollama' && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              Ollama Base URL 通常填 http://127.0.0.1:11434/v1；拉模型会先试 /models，再回退 /api/tags。
            </Typography.Text>
          )}
        </Form>
      </Modal>
    </div>
  )
}
