import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, AutoComplete, Button, Form, Input, InputNumber, Modal, Select, Space, Table, Tabs, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type ModelPricing,
  type ModelPricingInput,
  type PricingVersion,
  type PricingVersionDetail,
  type ResourcePricing,
  type RoundingMode,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatCredits, formatDateTime } from '../../utils/format'

const STATUS_MAP: Record<string, string> = {
  draft: '草稿',
  active: '生效中',
  archived: '已归档',
}

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  active: 'success',
  archived: 'default',
}

const ROUNDING_MAP: Record<string, string> = {
  ceil: '向上取整（ceil）',
  round: '四舍五入（round）',
  floor: '向下取整（floor）',
}

const ROUNDING_OPTIONS = [
  { value: 'ceil', label: '向上取整（ceil）' },
  { value: 'round', label: '四舍五入（round）' },
  { value: 'floor', label: '向下取整（floor）' },
]

type VersionFormValues = {
  base_tokens_per_credit: number
  rounding_mode: RoundingMode
  reason: string
}

type ModelFormValues = {
  model_name: string
  input_multiplier: string
  output_multiplier: string
  cache_read_multiplier: string
  cache_write_multiplier: string
  reasoning_multiplier: string
  cost_input_micro: number
  cost_output_micro: number
  reason: string
}

type ResourceFormValues = {
  resource_key: string
  unit_price_credits: number
  reason: string
}

function versionLabel(v?: PricingVersion | null): string {
  if (!v) return '—'
  return `v${v.version_no}（${STATUS_MAP[v.status] ?? v.status}）`
}

export default function BillingPricingPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.pricing.manage')

  const [versions, setVersions] = useState<PricingVersion[]>([])
  const [activeVersionId, setActiveVersionId] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<'versions' | 'models' | 'resources'>('versions')

  const [selectedVersionId, setSelectedVersionId] = useState('')
  const [detail, setDetail] = useState<PricingVersionDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [modelOptions, setModelOptions] = useState<string[]>([])
  const [optionsLoading, setOptionsLoading] = useState(false)

  const [versionEditor, setVersionEditor] = useState<{ mode: 'create' | 'edit'; record?: PricingVersion } | null>(null)
  const [versionEditorError, setVersionEditorError] = useState<string | null>(null)
  const [versionSaving, setVersionSaving] = useState(false)
  const [versionForm] = Form.useForm<VersionFormValues>()

  const [modelEditor, setModelEditor] = useState<{ record?: ModelPricing } | null>(null)
  const [modelEditorError, setModelEditorError] = useState<string | null>(null)
  const [modelSaving, setModelSaving] = useState(false)
  const [modelForm] = Form.useForm<ModelFormValues>()

  const [resourceEditor, setResourceEditor] = useState<{ record?: ResourcePricing } | null>(null)
  const [resourceEditorError, setResourceEditorError] = useState<string | null>(null)
  const [resourceSaving, setResourceSaving] = useState(false)
  const [resourceForm] = Form.useForm<ResourceFormValues>()

  const loadVersions = useCallback(async (preferId?: string) => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listPricingVersions()
      const items = res.items ?? []
      setVersions(items)
      setActiveVersionId(res.active_version_id || '')
      setSelectedVersionId((prev) => {
        const candidate = preferId || prev
        if (candidate && items.some((item) => item.pricing_version_id === candidate)) return candidate
        return res.active_version_id || items[0]?.pricing_version_id || ''
      })
    } catch (err) {
      setError(errorMessage(err, '价格版本加载失败'))
      setVersions([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadVersions() }, [loadVersions])

  useEffect(() => {
    let cancelled = false
    async function loadDetail() {
      if (!selectedVersionId) {
        setDetail(null)
        return
      }
      setDetailLoading(true)
      setDetailError(null)
      try {
        const res = await billingOpsApi.getPricingVersion(selectedVersionId)
        if (!cancelled) setDetail(res)
      } catch (err) {
        if (!cancelled) {
          setDetailError(errorMessage(err, '版本详情加载失败'))
          setDetail(null)
        }
      } finally {
        if (!cancelled) setDetailLoading(false)
      }
    }
    void loadDetail()
    return () => { cancelled = true }
  }, [selectedVersionId])

  async function refreshDetail() {
    if (!selectedVersionId) return
    setDetailLoading(true)
    try {
      const res = await billingOpsApi.getPricingVersion(selectedVersionId)
      setDetail(res)
    } catch (err) {
      setDetailError(errorMessage(err, '版本详情加载失败'))
    } finally {
      setDetailLoading(false)
    }
  }

  async function loadModelOptions() {
    setOptionsLoading(true)
    try {
      const res = await billingOpsApi.listModelOptions()
      setModelOptions((res.items ?? []).map((item) => item.model_name))
    } catch {
      setModelOptions([])
    } finally {
      setOptionsLoading(false)
    }
  }

  useEffect(() => { void loadModelOptions() }, [])

  useEffect(() => {
    if (tab === 'models' && modelOptions.length === 0) {
      void loadModelOptions()
    }
  }, [tab, modelOptions.length])

  const selectedVersion = useMemo(
    () => versions.find((item) => item.pricing_version_id === selectedVersionId) || detail?.pricing_version || null,
    [versions, selectedVersionId, detail],
  )
  const detailIsDraft = detail?.pricing_version.status === 'draft'

  function openVersionEditor(mode: 'create' | 'edit', record?: PricingVersion) {
    setVersionEditor({ mode, record })
    setVersionEditorError(null)
    versionForm.setFieldsValue(
      record
        ? {
            base_tokens_per_credit: record.base_tokens_per_credit,
            rounding_mode: (record.rounding_mode as RoundingMode) || 'ceil',
            reason: '',
          }
        : { base_tokens_per_credit: 100, rounding_mode: 'ceil', reason: '' },
    )
  }

  let preferredId: string | undefined

  async function submitVersionEditor() {
    if (!versionEditor) return
    preferredId = undefined
    let values: VersionFormValues
    try {
      values = await versionForm.validateFields()
    } catch {
      return
    }
    const reason = String(values.reason ?? '').trim()
    if (!reason) {
      setVersionEditorError('请填写操作原因（将记入计费审计）')
      return
    }
    setVersionSaving(true)
    setVersionEditorError(null)
    try {
      if (versionEditor.mode === 'create') {
        const res = await billingOpsApi.createPricingVersion({
          base_tokens_per_credit: Math.round(Number(values.base_tokens_per_credit)),
          rounding_mode: values.rounding_mode,
        }, reason)
        message.success(`价格版本 v${res.pricing_version.version_no} 草稿已创建`)
        preferredId = res.pricing_version.pricing_version_id
      } else if (versionEditor.record) {
        await billingOpsApi.updatePricingVersion(versionEditor.record.pricing_version_id, {
          base_tokens_per_credit: Math.round(Number(values.base_tokens_per_credit)),
          rounding_mode: values.rounding_mode,
        }, reason)
        message.success('价格版本草稿已保存')
        preferredId = versionEditor.record.pricing_version_id
      }
      setVersionEditor(null)
      await loadVersions(preferredId)
    } catch (err) {
      setVersionEditorError(errorMessage(err, '保存价格版本失败'))
    } finally {
      setVersionSaving(false)
    }
  }

  async function runAction(action: () => Promise<unknown>, okText: string) {
    try {
      await action()
      message.success(okText)
      await loadVersions(selectedVersionId)
      await refreshDetail()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
      throw err
    }
  }

  function openModelEditor(record?: ModelPricing) {
    setModelEditor({ record })
    setModelEditorError(null)
    modelForm.setFieldsValue(record
      ? {
          model_name: record.model_name,
          input_multiplier: record.input_multiplier,
          output_multiplier: record.output_multiplier,
          cache_read_multiplier: record.cache_read_multiplier,
          cache_write_multiplier: record.cache_write_multiplier,
          reasoning_multiplier: record.reasoning_multiplier,
          cost_input_micro: record.cost_input_micro,
          cost_output_micro: record.cost_output_micro,
          reason: '',
        }
      : {
          model_name: '',
          input_multiplier: '1',
          output_multiplier: '1',
          cache_read_multiplier: '1',
          cache_write_multiplier: '1',
          reasoning_multiplier: '1',
          cost_input_micro: 0,
          cost_output_micro: 0,
          reason: '',
        })
  }

  async function submitModelEditor() {
    if (!modelEditor || !selectedVersionId) return
    let values: ModelFormValues
    try {
      values = await modelForm.validateFields()
    } catch {
      return
    }
    const reason = String(values.reason ?? '').trim()
    if (!reason) {
      setModelEditorError('请填写操作原因（将记入计费审计）')
      return
    }
    const payload: ModelPricingInput = {
      model_name: String(values.model_name ?? '').trim(),
      input_multiplier: String(values.input_multiplier ?? '').trim() || '1',
      output_multiplier: String(values.output_multiplier ?? '').trim() || '1',
      cache_read_multiplier: String(values.cache_read_multiplier ?? '').trim() || '1',
      cache_write_multiplier: String(values.cache_write_multiplier ?? '').trim() || '1',
      reasoning_multiplier: String(values.reasoning_multiplier ?? '').trim() || '1',
      cost_input_micro: Math.round(Number(values.cost_input_micro ?? 0)),
      cost_output_micro: Math.round(Number(values.cost_output_micro ?? 0)),
    }
    setModelSaving(true)
    setModelEditorError(null)
    try {
      await billingOpsApi.upsertModelPricing(selectedVersionId, payload, reason)
      message.success('模型倍率已保存')
      setModelEditor(null)
      await loadVersions(selectedVersionId)
      await refreshDetail()
    } catch (err) {
      setModelEditorError(errorMessage(err, '模型倍率保存失败'))
    } finally {
      setModelSaving(false)
    }
  }

  function openResourceEditor(record?: ResourcePricing) {
    setResourceEditor({ record })
    setResourceEditorError(null)
    resourceForm.setFieldsValue(record
      ? {
          resource_key: record.resource_key,
          unit_price_credits: Number(record.unit_price_micro) / 1_000_000,
          reason: '',
        }
      : { resource_key: '', unit_price_credits: 0, reason: '' })
  }

  async function submitResourceEditor() {
    if (!resourceEditor || !selectedVersionId) return
    let values: ResourceFormValues
    try {
      values = await resourceForm.validateFields()
    } catch {
      return
    }
    const reason = String(values.reason ?? '').trim()
    if (!reason) {
      setResourceEditorError('请填写操作原因（将记入计费审计）')
      return
    }
    const unitPriceMicro = Math.round(Number(values.unit_price_credits ?? 0) * 1_000_000)
    if (unitPriceMicro < 0) {
      setResourceEditorError('单价不能为负')
      return
    }
    setResourceSaving(true)
    setResourceEditorError(null)
    try {
      await billingOpsApi.upsertResourcePricing(selectedVersionId, {
        resource_key: String(values.resource_key ?? '').trim(),
        unit_price_micro: unitPriceMicro,
      }, reason)
      message.success('资源定价已保存')
      setResourceEditor(null)
      await loadVersions(selectedVersionId)
      await refreshDetail()
    } catch (err) {
      setResourceEditorError(errorMessage(err, '资源定价保存失败'))
    } finally {
      setResourceSaving(false)
    }
  }

  const versionColumns: ColumnsType<PricingVersion> = [
    {
      title: '版本',
      key: 'version',
      width: 180,
      render: (_, record) => (
        <Space size={6} wrap>
          <strong>v{record.version_no}</strong>
          <Tag color={STATUS_COLOR[record.status] ?? 'default'}>
            {STATUS_MAP[record.status] ?? record.status}
          </Tag>
          {record.pricing_version_id === activeVersionId && <Tag color="blue">当前生效</Tag>}
        </Space>
      ),
    },
    {
      title: '基础兑换比例',
      key: 'base',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{record.base_tokens_per_credit} Token / 积分</span>
          <span className="cq-ops-inline-muted">
            {ROUNDING_MAP[record.rounding_mode] ?? record.rounding_mode}
          </span>
        </div>
      ),
    },
    {
      title: '模型倍率 / 资源定价',
      key: 'counts',
      width: 150,
      render: (_, record) => `${record.model_count} 个模型 / ${record.resource_count} 项资源`,
    },
    {
      title: '生效时间 / 创建',
      key: 'time',
      width: 210,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{record.effective_at ? formatDateTime(record.effective_at) : '未设置'}</span>
          <span className="cq-ops-inline-muted">
            {record.created_by || '—'} · {formatDateTime(record.created_at)}
          </span>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 360,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读（缺少 billing.pricing.manage）</span>
        const isDraft = record.status === 'draft'
        const isArchived = record.status === 'archived'
        return (
          <Space size={6} wrap className="cq-ops-table-actions">
            {isDraft && (
              <Button size="small" onClick={() => openVersionEditor('edit', record)}>编辑草稿</Button>
            )}
            <SensitiveAction
              buttonText="复制为新草稿"
              size="small"
              title={`复制价格版本 v${record.version_no} 为新草稿`}
              description="复制当前版本的模型倍率与资源定价，生成新的草稿版本；原版本保持不变，草稿不影响生效版本。"
              confirmText="创建草稿版本"
              onConfirm={async (reason) => {
                await runAction(() => billingOpsApi.copyPricingVersion(record.pricing_version_id, reason), '已创建新草稿版本')
              }}
            />
            {isDraft && (
              <SensitiveAction
                buttonText="发布"
                size="small"
                type="primary"
                title={`发布价格版本 v${record.version_no}`}
                description="发布后该版本立即生效（基础兑换比例/舍入/模型倍率/资源定价用于计费与模拟器）；当前生效版本会自动归档为只读。"
                impact={(
                  <Alert
                    type="warning"
                    showIcon
                    title="发布后立即影响新计费与计费模拟器结果；已生成的账单/流水/预扣不受影响。"
                  />
                )}
                confirmText="确认发布"
                onConfirm={async (reason) => {
                  await runAction(
                    () => billingOpsApi.publishPricingVersion(record.pricing_version_id, {}, reason),
                    `价格版本 v${record.version_no} 已生效`,
                  )
                }}
              />
            )}
            {!isArchived && (
              <SensitiveAction
                buttonText="归档"
                size="small"
                danger
                title={`归档价格版本 v${record.version_no}`}
                description="归档后该版本只读；若归档的是当前生效版本，将出现无生效价格版本（计费模拟器提示不可用，直到发布新版本）。"
                confirmText="确认归档"
                onConfirm={async (reason) => {
                  await runAction(
                    () => billingOpsApi.archivePricingVersion(record.pricing_version_id, reason),
                    `价格版本 v${record.version_no} 已归档`,
                  )
                }}
              />
            )}
          </Space>
        )
      },
    },
  ]

  const modelColumns: ColumnsType<ModelPricing> = [
    {
      title: '模型名称',
      dataIndex: 'model_name',
      key: 'model_name',
      width: 220,
      render: (value: string) => <span className="cq-ops-code">{value}</span>,
    },
    { title: '输入倍率', dataIndex: 'input_multiplier', key: 'in', width: 90 },
    { title: '输出倍率', dataIndex: 'output_multiplier', key: 'out', width: 90 },
    { title: '缓存读倍率', dataIndex: 'cache_read_multiplier', key: 'cr', width: 100 },
    { title: '缓存写倍率', dataIndex: 'cache_write_multiplier', key: 'cw', width: 100 },
    { title: '推理倍率', dataIndex: 'reasoning_multiplier', key: 'reason', width: 90 },
    {
      title: '成本（输入 / 输出，micro）',
      key: 'cost',
      width: 190,
      render: (_, record) => `${record.cost_input_micro} / ${record.cost_output_micro}`,
    },
    { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 170, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 180,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        if (!detailIsDraft) return <span className="cq-ops-inline-muted">草稿版本可编辑</span>
        return (
          <Space size={6} wrap>
            <Button size="small" onClick={() => openModelEditor(record)}>编辑</Button>
            <SensitiveAction
              buttonText="删除"
              size="small"
              danger
              title={`删除模型倍率：${record.model_name}`}
              description="从当前草稿版本删除该模型倍率；发布前不影响线上计费。"
              confirmText="确认删除"
              onConfirm={async (reason) => {
                await runAction(
                  () => billingOpsApi.deleteModelPricing(selectedVersionId, record.model_name, reason),
                  '模型倍率已删除',
                )
              }}
            />
          </Space>
        )
      },
    },
  ]

  const resourceColumns: ColumnsType<ResourcePricing> = [
    {
      title: '资源键',
      dataIndex: 'resource_key',
      key: 'resource_key',
      width: 260,
      render: (value: string) => <span className="cq-ops-code">{value}</span>,
    },
    {
      title: '单价',
      key: 'price',
      width: 260,
      render: (_, record) => (
        record.unit_price_micro === 0
          ? <Tag>0 价（仅计量）</Tag>
          : `${formatCredits(record.unit_price_micro)} 积分（${record.unit_price_micro} micro）`
      ),
    },
    { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 170, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 180,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        if (!detailIsDraft) return <span className="cq-ops-inline-muted">草稿版本可编辑</span>
        return (
          <Space size={6} wrap>
            <Button size="small" onClick={() => openResourceEditor(record)}>编辑</Button>
            <SensitiveAction
              buttonText="删除"
              size="small"
              danger
              title={`删除资源定价：${record.resource_key}`}
              description="从当前草稿版本删除该资源定价；发布前不影响线上计费。"
              confirmText="确认删除"
              onConfirm={async (reason) => {
                await runAction(
                  () => billingOpsApi.deleteResourcePricing(selectedVersionId, record.resource_key, reason),
                  '资源定价已删除',
                )
              }}
            />
          </Space>
        )
      },
    },
  ]

  const tabBarExtra = (
    <Space size={8} wrap>
      <span className="cq-ops-muted">当前版本</span>
      <Select
        size="small"
        style={{ width: 240 }}
        value={selectedVersionId || undefined}
        placeholder="选择价格版本"
        options={versions.map((item) => ({
          value: item.pricing_version_id,
          label: versionLabel(item),
        }))}
        onChange={(value) => setSelectedVersionId(value)}
      />
      <Button size="small" icon={<ReloadOutlined />} onClick={() => { void loadVersions(); void refreshDetail() }}>
        刷新
      </Button>
    </Space>
  )

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>定价管理</h2>
          <p className="cq-ops-page-desc">
            价格版本（基础兑换比例/舍入）、模型倍率与成本、资源定价（工具/MCP/联网/沙箱等）的草稿/发布/归档；
            草稿不影响生效版本，发布后立即用于计费与计费模拟器。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadVersions()}>刷新</Button>
          {canManage && (
            <Button type="primary" onClick={() => openVersionEditor('create')}>新建价格版本</Button>
          )}
        </div>
      </div>

      <Alert
        type="info"
        showIcon
        title="测试版定价运营接口（结构先行，真实财务口径确认后再调整）"
        description="同一时间仅一个生效版本；发布新版本自动归档旧生效版本；已发布/已归档版本只读，修改请复制为新草稿。模型供应商/API Key 在「模型管理」页面配置，本页仅配置计费倍率与资源单价，不展示密钥。"
      />

      {error && <Alert type="error" showIcon title={error} />}

      <Tabs
        activeKey={tab}
        onChange={(key) => setTab(key as 'versions' | 'models' | 'resources')}
        tabBarExtraContent={tabBarExtra}
        destroyOnHidden
        items={[
          {
            key: 'versions',
            label: '价格版本',
            children: (
              <div className="cq-ops-stack">
                {loading && versions.length === 0 ? (
                  <Alert type="info" showIcon title="正在加载价格版本…" />
                ) : versions.length === 0 ? (
                  <Alert
                    type="warning"
                    showIcon
                    title="尚未配置价格版本"
                    description="当前没有价格版本，计费模拟器会明确提示暂不可用；点击右上角「新建价格版本」创建草稿并发布后生效。"
                  />
                ) : (
                  <Table<PricingVersion>
                    rowKey="pricing_version_id"
                    loading={loading}
                    size="small"
                    columns={versionColumns}
                    dataSource={versions}
                    pagination={false}
                    scroll={{ x: 1280 }}
                  />
                )}
                <div className="cq-ops-form-hint">
                  价格版本按 version_no 递增；「复制为新草稿」会把当前版本的模型倍率与资源定价一并复制，便于改价发布。
                </div>
              </div>
            ),
          },
          {
            key: 'models',
            label: `模型倍率${selectedVersion ? `（${versionLabel(selectedVersion)}）` : ''}`,
            children: (
              <div className="cq-ops-stack">
                {!selectedVersionId ? (
                  <Alert type="info" showIcon title="请先选择价格版本" />
                ) : detailError ? (
                  <Alert type="error" showIcon title={detailError} />
                ) : (
                  <>
                    {detail && !detailIsDraft && (
                      <Alert
                        type="warning"
                        showIcon
                        title="当前版本不是草稿，模型倍率只读"
                        description="请先「复制为新草稿」，在新草稿上编辑模型倍率后发布。"
                      />
                    )}
                    {canManage && detailIsDraft && (
                      <Space>
                        <Button type="primary" onClick={() => openModelEditor()}>新增/更新模型倍率</Button>
                        <Tooltip title={`候选模型名来自模型配置与既有倍率记录（${modelOptions.length} 个），可直接输入任意模型名`}>
                          <span className="cq-ops-muted">模型名可自由输入</span>
                        </Tooltip>
                      </Space>
                    )}
                    <Table<ModelPricing>
                      rowKey="model_pricing_id"
                      loading={detailLoading}
                      size="small"
                      columns={modelColumns}
                      dataSource={detail?.models ?? []}
                      pagination={false}
                      scroll={{ x: 1180 }}
                      locale={{ emptyText: '该版本尚未配置模型倍率（未配置模型按 1 倍率计算）' }}
                    />
                    <div className="cq-ops-form-hint">
                      倍率以文本保存（可为小数，如 1.5）；未配置倍率的模型在试算与计量时按 1 倍处理。成本为运营成本记录字段，用户端不展示。
                    </div>
                  </>
                )}
              </div>
            ),
          },
          {
            key: 'resources',
            label: `资源定价${selectedVersion ? `（${versionLabel(selectedVersion)}）` : ''}`,
            children: (
              <div className="cq-ops-stack">
                {!selectedVersionId ? (
                  <Alert type="info" showIcon title="请先选择价格版本" />
                ) : detailError ? (
                  <Alert type="error" showIcon title={detailError} />
                ) : (
                  <>
                    {detail && !detailIsDraft && (
                      <Alert
                        type="warning"
                        showIcon
                        title="当前版本不是草稿，资源定价只读"
                        description="请先「复制为新草稿」，在新草稿上编辑资源定价后发布。"
                      />
                    )}
                    {canManage && detailIsDraft && (
                      <Space>
                        <Button type="primary" onClick={() => openResourceEditor()}>新增/更新资源定价</Button>
                      </Space>
                    )}
                    <Table<ResourcePricing>
                      rowKey="resource_pricing_id"
                      loading={detailLoading}
                      size="small"
                      columns={resourceColumns}
                      dataSource={detail?.resources ?? []}
                      pagination={false}
                      scroll={{ x: 880 }}
                      locale={{ emptyText: '该版本尚未配置资源定价（未配置资源默认 0 价仅计量）' }}
                    />
                    <div className="cq-ops-form-hint">
                      资源定价按 resource_key 配置单次单价（积分 micro）；0 价表示第一版仅计量不收费。历史未配置资源的调用按 0 价处理。
                    </div>
                  </>
                )}
              </div>
            ),
          },
        ]}
      />

      {/* 价格版本弹窗 */}
      <Modal
        open={Boolean(versionEditor)}
        title={versionEditor?.mode === 'create' ? '新建价格版本（草稿）' : `编辑价格版本草稿 v${versionEditor?.record?.version_no ?? ''}`}
        okText="保存草稿"
        cancelText="取消"
        confirmLoading={versionSaving}
        onCancel={() => { if (!versionSaving) setVersionEditor(null) }}
        onOk={() => void submitVersionEditor()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          {versionEditorError && <Alert type="error" showIcon title={versionEditorError} />}
          <Form form={versionForm} layout="vertical">
            <Form.Item
              label="基础兑换比例（每 1 积分对应 Token 数，必须大于 0）"
              name="base_tokens_per_credit"
              rules={[{ required: true, message: '请输入基础兑换比例' }]}
            >
              <InputNumber min={1} precision={0} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item label="舍入模式" name="rounding_mode" rules={[{ required: true }]}>
              <Select options={ROUNDING_OPTIONS} />
            </Form.Item>
            <Form.Item
              label="操作原因（必填，将记入计费审计）"
              name="reason"
              rules={[{ required: true, message: '请填写操作原因' }]}
            >
              <Input.TextArea rows={2} maxLength={500} placeholder="例如：按首批定价配置基础兑换比例" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      {/* 模型倍率弹窗 */}
      <Modal
        open={Boolean(modelEditor)}
        title={modelEditor?.record ? `编辑模型倍率：${modelEditor.record.model_name}` : '新增/更新模型倍率'}
        okText="保存"
        cancelText="取消"
        confirmLoading={modelSaving}
        onCancel={() => { if (!modelSaving) setModelEditor(null) }}
        onOk={() => void submitModelEditor()}
        destroyOnHidden
        width={620}
      >
        <div className="cq-ops-stack">
          {modelEditorError && <Alert type="error" showIcon title={modelEditorError} />}
          <Form form={modelForm} layout="vertical">
            <Form.Item
              label="模型名称（可自由输入；下方为候选）"
              name="model_name"
              rules={[{ required: true, message: '请输入模型名称' }]}
            >
              <AutoComplete
                options={modelOptions.map((name) => ({ value: name }))}
                placeholder={optionsLoading ? '候选模型加载中…' : '如 deepseek-chat'}
                filterOption={(input, option) => String(option?.value ?? '').toLowerCase().includes(input.toLowerCase())}
                onChange={(value) => modelForm.setFieldValue('model_name', value)}
              />
            </Form.Item>
            <div className="cq-ops-form-grid">
              <Form.Item label="输入倍率" name="input_multiplier" rules={[{ required: true }]}>
                <Input placeholder="1" />
              </Form.Item>
              <Form.Item label="输出倍率" name="output_multiplier" rules={[{ required: true }]}>
                <Input placeholder="1" />
              </Form.Item>
              <Form.Item label="缓存读倍率" name="cache_read_multiplier" rules={[{ required: true }]}>
                <Input placeholder="1" />
              </Form.Item>
              <Form.Item label="缓存写倍率" name="cache_write_multiplier" rules={[{ required: true }]}>
                <Input placeholder="1" />
              </Form.Item>
              <Form.Item label="推理倍率" name="reasoning_multiplier" rules={[{ required: true }]}>
                <Input placeholder="1" />
              </Form.Item>
              <Form.Item label="输入成本（micro）" name="cost_input_micro">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="输出成本（micro）" name="cost_output_micro">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
            </div>
            <Form.Item
              label="操作原因（必填，将记入计费审计）"
              name="reason"
              rules={[{ required: true, message: '请填写操作原因' }]}
            >
              <Input.TextArea rows={2} maxLength={500} placeholder="例如：配置模型输入输出倍率" />
            </Form.Item>
          </Form>
          <div className="cq-ops-form-hint">
            模型名相同则更新已有倍率；倍率需为非负数字（可为小数）；成本字段仅作运营成本记录。
          </div>
        </div>
      </Modal>

      {/* 资源定价弹窗 */}
      <Modal
        open={Boolean(resourceEditor)}
        title={resourceEditor?.record ? `编辑资源定价：${resourceEditor.record.resource_key}` : '新增/更新资源定价'}
        okText="保存"
        cancelText="取消"
        confirmLoading={resourceSaving}
        onCancel={() => { if (!resourceSaving) setResourceEditor(null) }}
        onOk={() => void submitResourceEditor()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          {resourceEditorError && <Alert type="error" showIcon title={resourceEditorError} />}
          <Form form={resourceForm} layout="vertical">
            <Form.Item
              label="资源键 resource_key"
              name="resource_key"
              rules={[{ required: true, message: '请输入资源键' }]}
            >
              <Input placeholder="示例：web.search / mcp.call / sandbox.run（可自由填写）" maxLength={120} />
            </Form.Item>
            <Form.Item
              label="单次单价（积分；0 = 仅计量不收费）"
              name="unit_price_credits"
              rules={[{ required: true, message: '请输入单价' }]}
            >
              <InputNumber min={0} step={0.1} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item
              label="操作原因（必填，将记入计费审计）"
              name="reason"
              rules={[{ required: true, message: '请填写操作原因' }]}
            >
              <Input.TextArea rows={2} maxLength={500} placeholder="例如：配置联网搜索单次单价" />
            </Form.Item>
          </Form>
          <div className="cq-ops-form-hint">
            单价保存为积分 micro（1 积分 = 1,000,000 micro）；同一版本同 resource_key 重复提交会更新原记录。
          </div>
        </div>
      </Modal>
    </div>
  )
}
