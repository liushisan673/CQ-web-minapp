import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Empty,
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
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  CloudDownloadOutlined,
  CloudServerOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  opsModelsApi,
  type ModelProvider,
  type ModelProviderInput,
  type ModelTemplate,
} from '../../api/opsModels'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

interface ModelForm {
  template_id: string
  name: string
  base_url: string
  api_key?: string
  models: string[]
  default_model?: string | null
  enabled: boolean
  reason: string
}

type ModelRow = {
  key: string
  provider_id: string
  provider_name: string
  model: string
  model_enabled: boolean
  is_default_model: boolean
  provider_enabled: boolean
  provider_is_default: boolean
}

const PRIVATE_TEMPLATES = new Set(['ollama', 'vllm', 'lmstudio'])

function ProviderMark() {
  return (
    <span className="cq-ops-provider-mark">
      <CloudServerOutlined />
    </span>
  )
}

export default function ModelsPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.model.manage')
  const [form] = Form.useForm<ModelForm>()
  const [providers, setProviders] = useState<ModelProvider[]>([])
  const [templates, setTemplates] = useState<ModelTemplate[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSearch, setPickerSearch] = useState('')
  const [configOpen, setConfigOpen] = useState(false)
  const [selectedTemplate, setSelectedTemplate] = useState<ModelTemplate | null>(null)
  const [editing, setEditing] = useState<ModelProvider | null>(null)
  const [saving, setSaving] = useState(false)
  const [discovering, setDiscovering] = useState(false)
  const [discovered, setDiscovered] = useState(false)
  const [modelSearch, setModelSearch] = useState('')
  const modelsWatch = Form.useWatch('models', form) ?? []
  const baseUrlWatch = Form.useWatch('base_url', form) ?? ''
  const apiKeyWatch = Form.useWatch('api_key', form) ?? ''

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [templateResult, providerResult] = await Promise.all([
        opsModelsApi.listTemplates(signal),
        opsModelsApi.listProviders(signal),
      ])
      setTemplates(templateResult.items ?? [])
      setProviders(providerResult.items ?? [])
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const filteredTemplates = useMemo(() => {
    const keyword = pickerSearch.trim().toLowerCase()
    return templates.filter((item) => {
      if (item.id === 'custom') return false
      if (!keyword) return true
      return `${item.name} ${item.id} ${item.description}`.toLowerCase().includes(keyword)
    })
  }, [templates, pickerSearch])

  const cloudTemplates = filteredTemplates.filter((item) => !PRIVATE_TEMPLATES.has(item.id))
  const privateTemplates = filteredTemplates.filter((item) => PRIVATE_TEMPLATES.has(item.id))

  const modelRows = useMemo<ModelRow[]>(() => {
    const keyword = modelSearch.trim().toLowerCase()
    const rows: ModelRow[] = []
    for (const provider of providers) {
      const disabled = new Set(provider.disabled_models ?? [])
      for (const model of provider.models) {
        if (
          keyword &&
          !`${model} ${provider.name} ${provider.template_id}`.toLowerCase().includes(keyword)
        ) {
          continue
        }
        rows.push({
          key: `${provider.id}::${model}`,
          provider_id: provider.id,
          provider_name: provider.name,
          model,
          model_enabled: !disabled.has(model),
          is_default_model: provider.default_model === model,
          provider_enabled: provider.enabled,
          provider_is_default: provider.is_default,
        })
      }
    }
    return rows
  }, [providers, modelSearch])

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
      models: [],
      default_model: null,
      enabled: true,
      reason: '',
    })
    setConfigOpen(true)
  }

  function openCustom() {
    const custom =
      templates.find((item) => item.id === 'custom') ??
      ({
        id: 'custom',
        name: '自定义 / 私有模型',
        protocol: 'openai_compatible',
        base_url: '',
        models: [],
        description: '',
      } as ModelTemplate)
    chooseTemplate(custom)
  }

  function openEdit(provider: ModelProvider) {
    resetForm()
    setEditing(provider)
    setSelectedTemplate(
      templates.find((item) => item.id === provider.template_id) ?? {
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
      reason: '',
    })
    setConfigOpen(true)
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
      const reason = String(form.getFieldValue('reason') ?? '').trim() || '模型发现'
      const result = await opsModelsApi.discover(
        {
          base_url: baseUrl,
          api_key: apiKey || undefined,
          provider_id: providerId,
        },
        reason,
      )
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
    } catch (err) {
      if (!silent) message.error(errorMessage(err, '模型列表获取失败，可手工填写'))
    } finally {
      setDiscovering(false)
    }
  }

  useEffect(() => {
    if (!configOpen) return
    if (!baseUrlWatch.startsWith('http')) return
    const isPrivate = PRIVATE_TEMPLATES.has(selectedTemplate?.id ?? '')
    if (!apiKeyWatch && !editing && !isPrivate) return
    const timer = window.setTimeout(() => {
      void discover(baseUrlWatch, apiKeyWatch, editing?.id, true)
    }, 800)
    return () => window.clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [baseUrlWatch, apiKeyWatch, configOpen, selectedTemplate?.id, editing?.id])

  async function save(values: ModelForm) {
    const reason = values.reason.trim()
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
        await opsModelsApi.updateProvider(editing.id, body, reason)
        message.success('模型供应商已更新')
      } else {
        const created = await opsModelsApi.createProvider(
          {
            name: values.name,
            template_id: values.template_id,
            base_url: values.base_url,
            api_key: values.api_key || undefined,
            models: values.models,
            default_model: values.default_model ?? null,
            enabled: values.enabled,
          },
          reason,
        )
        // 保存后再拉一次实时模型，防止模板里的旧模型名落库；失败保留已填模型。
        try {
          const latest = await opsModelsApi.refreshProvider(created.provider.id, reason)
          if (latest.models.length > 0) {
            await opsModelsApi.updateProvider(
              created.provider.id,
              {
                models: latest.models,
                default_model: latest.models.includes(values.default_model ?? '')
                  ? values.default_model
                  : latest.models[0],
              },
              reason,
            )
          }
        } catch {
          /* 私有端点可能不支持 /models，保留手工模型 */
        }
        message.success('模型供应商已添加')
      }
      setConfigOpen(false)
      setEditing(null)
      resetForm()
      await load()
    } catch (err) {
      message.error(errorMessage(err, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const providerColumns: ColumnsType<ModelProvider> = [
    {
      title: '供应商',
      dataIndex: 'name',
      width: 240,
      render: (_, record) => (
        <Space size={8}>
          <ProviderMark />
          <div className="cq-ops-stack cq-ops-stack-tight">
            <Space size={4}>
              <strong>{record.name}</strong>
              {record.is_default && <Tag color="blue">默认</Tag>}
              {!record.enabled && <Tag>已停用</Tag>}
            </Space>
            <span className="cq-ops-inline-muted">
              {record.template_id} · {record.protocol}
            </span>
          </div>
        </Space>
      ),
    },
    {
      title: 'Base URL',
      dataIndex: 'base_url',
      ellipsis: true,
      render: (value: string) => (
        <Tooltip title={value}>
          <span className="cq-ops-code">{value}</span>
        </Tooltip>
      ),
    },
    {
      title: '模型',
      dataIndex: 'models',
      width: 230,
      render: (_, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span className="cq-ops-code">{record.default_model || '未设置默认模型'}</span>
          <span className="cq-ops-inline-muted">
            共 {record.models.length} 个 · {record.models.slice(0, 2).join(' / ') || '尚未拉取'}
          </span>
        </div>
      ),
    },
    {
      title: '凭证',
      dataIndex: 'api_key_set',
      width: 110,
      render: (value: boolean, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          {value ? <Tag color="green">已配置</Tag> : <Tag>未配置</Tag>}
          <span className="cq-ops-inline-muted">{formatDateTime(record.updated_at)}</span>
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'enabled',
      width: 90,
      render: (value: boolean) =>
        value ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>,
    },
    {
      title: '操作',
      key: 'actions',
      width: 360,
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        return (
          <div className="cq-ops-table-actions">
            <SensitiveAction
              buttonText="测试"
              title={`测试连接 · ${record.name}`}
              description="服务端向供应商发起连接探测（拉取模型列表，必要时用默认模型做 1-token chat 探测）。"
              impact="仅记录测试结果与审计，不修改消费端会话数据。"
              size="small"
              onConfirm={async (reason) => {
                const result = await opsModelsApi.testProvider(record.id, reason)
                message.success(result.message || '连接测试通过')
                await load()
              }}
            />
            <SensitiveAction
              buttonText="拉取模型"
              title={`拉取模型 · ${record.name}`}
              description="从供应商实时拉取模型列表并更新该供应商的模型清单。"
              impact="失败时保留原有模型清单，不伪造新增模型。"
              size="small"
              onConfirm={async (reason) => {
                const result = await opsModelsApi.refreshProvider(record.id, reason)
                message.success(`已拉取 ${result.models.length} 个模型`)
                await load()
              }}
            />
            <SensitiveAction
              buttonText="设默认"
              title={`设为默认模型 · ${record.name}`}
              description={`将该供应商的默认模型（${record.default_model || '未设置'}）切换为平台默认模型。`}
              impact="影响新会话与自动路由的默认模型选择；不会修改历史运行快照。"
              size="small"
              disabled={record.is_default || !record.enabled || !record.default_model}
              onConfirm={async (reason) => {
                await opsModelsApi.setDefaultProvider(record.id, record.default_model, reason)
                message.success(`已将 ${record.name} 设为默认模型`)
                await load()
              }}
            />
            <Button size="small" icon={<EditOutlined />} onClick={() => openEdit(record)}>
              编辑
            </Button>
            <SensitiveAction
              buttonText={record.enabled ? '停用' : '启用'}
              title={record.enabled ? `停用供应商 · ${record.name}` : `启用供应商 · ${record.name}`}
              description={
                record.enabled
                  ? '停用后该供应商不再参与默认模型选择与模型调用。'
                  : '启用后该供应商恢复参与默认模型选择与模型调用。'
              }
              impact={record.enabled ? '若为默认供应商，停用会取消默认标记，需重新指定默认。' : undefined}
              size="small"
              onConfirm={async (reason) => {
                await opsModelsApi.updateProvider(
                  record.id,
                  { enabled: !record.enabled },
                  reason,
                )
                message.success(record.enabled ? '已停用' : '已启用')
                await load()
              }}
            />
            <SensitiveAction
              buttonText="删除"
              title={`删除供应商 · ${record.name}`}
              description="删除后该供应商配置与已保存的 Key 密文一并移除。"
              impact="当前默认模型会切换到剩余启用供应商；请先确认无运行/计费引用。"
              danger
              size="small"
              onConfirm={async (reason) => {
                await opsModelsApi.deleteProvider(record.id, reason)
                message.success('已删除')
                await load()
              }}
            />
          </div>
        )
      },
    },
  ]

  const modelColumns: ColumnsType<ModelRow> = [
    {
      title: '模型',
      dataIndex: 'model',
      render: (value: string, record) => (
        <Space size={6}>
          <span className="cq-ops-code">{value}</span>
          {record.provider_is_default && record.is_default_model && <Tag color="blue">默认模型</Tag>}
        </Space>
      ),
    },
    {
      title: '供应商',
      dataIndex: 'provider_name',
      width: 220,
    },
    {
      title: '供应商状态',
      dataIndex: 'provider_enabled',
      width: 110,
      render: (value: boolean) => (value ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    {
      title: '模型状态',
      dataIndex: 'model_enabled',
      width: 110,
      render: (value: boolean, record) => (
        <Space size={4}>
          {value ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
          {record.provider_is_default && record.is_default_model && <Tag color="blue">默认模型</Tag>}
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 260,
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        return (
          <div className="cq-ops-table-actions">
            <SensitiveAction
              buttonText={record.model_enabled ? '停用模型' : '启用模型'}
              title={`${record.model_enabled ? '停用' : '启用'}模型 · ${record.model}`}
              description={
                record.model_enabled
                  ? '停用后该模型不再参与默认模型选择/新会话调用（不删除模型清单，不改历史运行与价格版本快照）。'
                  : '启用后该模型恢复可用（不修改历史运行与价格版本快照）。'
              }
              impact="仅修改 llm_provider.extra_json.disabled_models，不新建模型表/不改模型网关。"
              size="small"
              disabled={record.provider_is_default && record.is_default_model && record.model_enabled}
              onConfirm={async (reason) => {
                await opsModelsApi.toggleModel(record.provider_id, record.model, !record.model_enabled, reason)
                message.success(record.model_enabled ? '模型已停用' : '模型已启用')
                await load()
              }}
            />
            {record.provider_is_default && record.is_default_model ? (
              <span className="cq-ops-inline-muted">当前默认</span>
            ) : (
              <SensitiveAction
                buttonText="设为默认"
                title={`设为默认模型 · ${record.model}`}
                description={`将 ${record.provider_name} 的模型 ${record.model} 设为平台默认模型。`}
                impact="影响新会话与自动路由默认模型选择；不修改历史运行与价格版本快照。"
                size="small"
                disabled={!record.provider_enabled || !record.model_enabled}
                onConfirm={async (reason) => {
                  await opsModelsApi.setModelDefault(record.provider_id, record.model, reason)
                  message.success(`已将 ${record.model} 设为默认模型`)
                  await load()
                }}
              />
            )}
          </div>
        )
      },
    },
  ]

  function renderProviderGroup(title: string, items: ModelTemplate[]) {
    if (items.length === 0) return null
    return (
      <div className="cq-ops-provider-section">
        <div className="cq-ops-muted">{title}</div>
        <div className="cq-ops-provider-grid">
          {items.map((template) => (
            <button
              key={template.id}
              type="button"
              className="cq-ops-provider-card"
              onClick={() => chooseTemplate(template)}
            >
              <ProviderMark />
              <span className="cq-ops-provider-card-body">
                <span className="cq-ops-provider-card-name">{template.name}</span>
                <span className="cq-ops-provider-card-desc">{template.description}</span>
              </span>
            </button>
          ))}
        </div>
      </div>
    )
  }

  return (
    <div className="cq-ops-page cq-ops-models-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>模型与供应商</h2>
          <p className="cq-ops-page-desc">
            维护平台模型供应商、模型清单与默认模型；凭证只写不回显。配置复用既有模型配置能力，不向消费端暴露供应商与密钥。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={openPicker}>
              添加模型供应商
            </Button>
          ) : (
            <Tag>只读角色：不能修改模型配置</Tag>
          )}
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </div>
      </div>

      {!error && (
        <section className="cq-ops-model-overview">
          <div className="cq-ops-model-overview-card"><span>供应商</span><strong>{providers.length}</strong><small>已接入的模型服务</small></div>
          <div className="cq-ops-model-overview-card"><span>已启用供应商</span><strong>{providers.filter((item) => item.enabled).length}</strong><small>当前可参与模型调用</small></div>
          <div className="cq-ops-model-overview-card"><span>模型总数</span><strong>{modelRows.length}</strong><small>供应商提供的模型条目</small></div>
          <div className="cq-ops-model-overview-note"><strong>模型治理</strong><span>统一管理模型来源、可用状态与默认模型。密钥仅写入，不在页面回显。</span></div>
        </section>
      )}

      {error ? (
        <ErrorState
          title="模型配置加载失败"
          message={errorMessage(error)}
          onRetry={() => void load()}
        />
      ) : (
        <div className="cq-ops-model-tabs-surface"><Tabs
          items={[
            {
              key: 'providers',
              label: `供应商（${providers.length}）`,
              children: (
                <Table<ModelProvider>
                  rowKey="id"
                  size="middle"
                  loading={loading}
                  columns={providerColumns}
                  dataSource={providers}
                  scroll={{ x: 1180 }}
                  pagination={{ pageSize: 10, hideOnSinglePage: true }}
                  locale={{
                    emptyText: (
                      <Empty
                        image={Empty.PRESENTED_IMAGE_SIMPLE}
                        description={canManage ? '还没有模型供应商，点击「添加模型供应商」开始' : '还没有模型供应商'}
                      />
                    ),
                  }}
                />
              ),
            },
            {
              key: 'models',
              label: `模型清单（${modelRows.length}）`,
              children: (
                <div className="cq-ops-stack">
                  <div className="cq-ops-filter-bar">
                    <div className="cq-ops-filter-item cq-ops-filter-item-grow">
                      <span className="cq-ops-muted">搜索模型 / 供应商</span>
                      <Input
                        allowClear
                        prefix={<SearchOutlined />}
                        placeholder="输入模型名或供应商名称"
                        value={modelSearch}
                        onChange={(event) => setModelSearch(event.target.value)}
                      />
                    </div>
                  </div>
                  <Table<ModelRow>
                    rowKey="key"
                    size="middle"
                    loading={loading}
                    columns={modelColumns}
                    dataSource={modelRows}
                    scroll={{ x: 760 }}
                    pagination={{ pageSize: 20, hideOnSinglePage: true }}
                    locale={{
                      emptyText: (
                        <Empty
                          image={Empty.PRESENTED_IMAGE_SIMPLE}
                          description="暂无模型，请先在供应商页签添加供应商并拉取模型"
                        />
                      ),
                    }}
                  />
                </div>
              ),
            },
          ]}
        /></div>
      )}

      <Modal
        open={pickerOpen}
        title="添加模型供应商"
        onCancel={() => setPickerOpen(false)}
        footer={null}
        width={640}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索供应商模板"
            value={pickerSearch}
            onChange={(event) => setPickerSearch(event.target.value)}
          />
          {cloudTemplates.length === 0 && privateTemplates.length === 0 ? (
            <Empty description="没有匹配的供应商模板" image={Empty.PRESENTED_IMAGE_SIMPLE} />
          ) : (
            <>
              {renderProviderGroup('云厂商 / API Key', cloudTemplates)}
              {renderProviderGroup('私有部署', privateTemplates)}
            </>
          )}
          <button type="button" className="cq-ops-provider-card" onClick={openCustom}>
            <ProviderMark />
            <span className="cq-ops-provider-card-body">
              <span className="cq-ops-provider-card-name">自定义</span>
              <span className="cq-ops-provider-card-desc">任意 OpenAI 兼容 / 私有网关</span>
            </span>
          </button>
        </div>
      </Modal>

      <Modal
        open={configOpen}
        title={
          editing
            ? `编辑模型供应商 · ${editing.name}`
            : `添加模型供应商 · ${selectedTemplate?.name ?? ''}`
        }
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => {
          if (!saving) setConfigOpen(false)
        }}
        onOk={() => form.submit()}
        width={680}
        destroyOnHidden
      >
        <Form<ModelForm>
          form={form}
          layout="vertical"
          requiredMark={false}
          onFinish={(values) => void save(values)}
        >
          <Form.Item name="template_id" hidden>
            <Input />
          </Form.Item>
          {selectedTemplate && (
            <div className="cq-ops-provider-config-head">
              <ProviderMark />
              <div>
                <strong>{selectedTemplate.name}</strong>
                <div className="cq-ops-inline-muted">{selectedTemplate.description}</div>
              </div>
            </div>
          )}
          <Form.Item
            name="name"
            label="供应商名称"
            rules={[{ required: true, message: '请填写供应商名称' }]}
          >
            <Input placeholder="如：DeepSeek / 内网 vLLM" maxLength={100} />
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
                ? '留空表示不修改；填写新值会覆盖旧 Key。响应只返回是否已配置，不回显明文。'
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
            extra="填写 Base URL / Key 后自动拉取；也可以手动输入模型名后回车。"
          >
            <Select
              mode="tags"
              placeholder="输入模型名后回车，如 deepseek-chat"
              tokenSeparators={[',', ' ']}
            />
          </Form.Item>
          <Form.Item
            label="默认模型"
            extra="从厂商实时拉取后可选；保存时若可拉取会再刷新一次模型清单。"
          >
            <Space.Compact style={{ width: '100%' }}>
              <Form.Item name="default_model" noStyle>
                <Select
                  showSearch
                  allowClear
                  placeholder="选择默认模型"
                  options={modelsWatch.map((item) => ({ value: item, label: item }))}
                  style={{ width: '100%' }}
                />
              </Form.Item>
              <Button
                icon={<CloudDownloadOutlined />}
                loading={discovering}
                onClick={() =>
                  void discover(
                    String(form.getFieldValue('base_url') ?? ''),
                    String(form.getFieldValue('api_key') ?? ''),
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
          <Form.Item
            name="reason"
            label="操作原因（必填，将记入审计）"
            rules={[{ required: true, whitespace: true, message: '请填写操作原因' }]}
          >
            <Input maxLength={500} placeholder="如：首次接入 / 轮换密钥 / 模型清单更新" />
          </Form.Item>
          {selectedTemplate?.id === 'ollama' && (
            <Alert
              type="info"
              showIcon
              title="Ollama Base URL 通常填 http://127.0.0.1:11434/v1；拉取模型会先试 /models，再回退 /api/tags。"
            />
          )}
        </Form>
      </Modal>
    </div>
  )
}
