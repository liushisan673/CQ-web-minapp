import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, AutoComplete, Button, Checkbox, Descriptions, Form, Input, InputNumber,
  Modal, Select, Space, Table, Tabs, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { CalculatorOutlined, ReloadOutlined } from '@ant-design/icons'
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
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import PageHeader from '../../components/common/PageHeader'
import SummaryStrip from '../../components/common/SummaryStrip'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatCreditsUnit, formatCreditsWithMicro, formatDateTime } from '../../utils/format'
import { opsLink } from '../../utils/links'

const STATUS_MAP: Record<string, string> = {
  draft: '草稿',
  active: '生效中',
  archived: '已归档',
}

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  active: 'green',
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

type TabKey = 'versions' | 'models' | 'resources' | 'compare'

type DiffStatus = 'added' | 'removed' | 'changed' | 'same'

type FieldDiff = { field: string; before: string; after: string }

type ModelDiffRow = {
  model_name: string
  status: DiffStatus
  changes: FieldDiff[]
}

type ResourceDiffRow = {
  resource_key: string
  status: DiffStatus
  before: string
  after: string
}

type PublishCheck = {
  key: string
  label: string
  status: 'pass' | 'warn' | 'fail'
  detail: string
}

const MULTIPLIER_FIELDS: Array<{ key: keyof ModelPricing; label: string }> = [
  { key: 'input_multiplier', label: '输入倍率' },
  { key: 'output_multiplier', label: '输出倍率' },
  { key: 'cache_read_multiplier', label: '缓存读倍率' },
  { key: 'cache_write_multiplier', label: '缓存写倍率' },
  { key: 'reasoning_multiplier', label: '推理倍率' },
]

const DIFF_STATUS_LABEL: Record<DiffStatus, string> = {
  added: '新增',
  removed: '删除',
  changed: '修改',
  same: '未变化',
}

const DIFF_STATUS_COLOR: Record<DiffStatus, string> = {
  added: 'green',
  removed: 'red',
  changed: 'orange',
  same: 'default',
}

function versionLabel(v?: PricingVersion | null): string {
  if (!v) return '—'
  return `v${v.version_no}（${STATUS_MAP[v.status] ?? v.status}）`
}

function multiplierEqual(a: string | undefined, b: string | undefined): boolean {
  const left = String(a ?? '').trim()
  const right = String(b ?? '').trim()
  const leftNum = Number(left)
  const rightNum = Number(right)
  if (left !== '' && right !== '' && Number.isFinite(leftNum) && Number.isFinite(rightNum)) {
    return leftNum === rightNum
  }
  return left === right
}

/** 前端对比两个价格版本的实际配置字段（不含版本号/时间等技术元数据）。 */
function compareVersionDetails(base: PricingVersionDetail, target: PricingVersionDetail) {
  const baseChanges: Array<FieldDiff & { status: DiffStatus }> = []
  const baseRatioBefore = `${base.pricing_version.base_tokens_per_credit} Token / 积分`
  const baseRatioAfter = `${target.pricing_version.base_tokens_per_credit} Token / 积分`
  baseChanges.push({
    field: '基础兑换比例',
    before: baseRatioBefore,
    after: baseRatioAfter,
    status: base.pricing_version.base_tokens_per_credit === target.pricing_version.base_tokens_per_credit
      ? 'same' : 'changed',
  })
  const roundBefore = ROUNDING_MAP[base.pricing_version.rounding_mode] ?? base.pricing_version.rounding_mode
  const roundAfter = ROUNDING_MAP[target.pricing_version.rounding_mode] ?? target.pricing_version.rounding_mode
  baseChanges.push({
    field: '舍入方式',
    before: roundBefore,
    after: roundAfter,
    status: base.pricing_version.rounding_mode === target.pricing_version.rounding_mode
      ? 'same' : 'changed',
  })

  const baseModels = new Map(base.models.map((item) => [item.model_name, item]))
  const targetModels = new Map(target.models.map((item) => [item.model_name, item]))
  const modelNames = [...new Set([...baseModels.keys(), ...targetModels.keys()])].sort()
  const models: ModelDiffRow[] = modelNames.map((name) => {
    const before = baseModels.get(name)
    const after = targetModels.get(name)
    if (!before && after) {
      return {
        model_name: name,
        status: 'added',
        changes: [
          ...MULTIPLIER_FIELDS.map((field) => ({
            field: field.label,
            before: '—',
            after: String(after[field.key] ?? '1'),
          })),
          { field: '输入成本', before: '—', after: formatCreditsWithMicro(after.cost_input_micro) },
          { field: '输出成本', before: '—', after: formatCreditsWithMicro(after.cost_output_micro) },
        ],
      }
    }
    if (before && !after) {
      return {
        model_name: name,
        status: 'removed',
        changes: [
          ...MULTIPLIER_FIELDS.map((field) => ({
            field: field.label,
            before: String(before[field.key] ?? '1'),
            after: '—',
          })),
          { field: '输入成本', before: formatCreditsWithMicro(before.cost_input_micro), after: '—' },
          { field: '输出成本', before: formatCreditsWithMicro(before.cost_output_micro), after: '—' },
        ],
      }
    }
    const changes: FieldDiff[] = []
    if (before && after) {
      for (const field of MULTIPLIER_FIELDS) {
        if (!multiplierEqual(String(before[field.key]), String(after[field.key]))) {
          changes.push({
            field: field.label,
            before: String(before[field.key] ?? '1'),
            after: String(after[field.key] ?? '1'),
          })
        }
      }
      if (before.cost_input_micro !== after.cost_input_micro) {
        changes.push({
          field: '输入成本',
          before: formatCreditsWithMicro(before.cost_input_micro),
          after: formatCreditsWithMicro(after.cost_input_micro),
        })
      }
      if (before.cost_output_micro !== after.cost_output_micro) {
        changes.push({
          field: '输出成本',
          before: formatCreditsWithMicro(before.cost_output_micro),
          after: formatCreditsWithMicro(after.cost_output_micro),
        })
      }
    }
    return { model_name: name, status: changes.length ? 'changed' : 'same', changes }
  })

  const baseResources = new Map(base.resources.map((item) => [item.resource_key, item]))
  const targetResources = new Map(target.resources.map((item) => [item.resource_key, item]))
  const resourceKeys = [...new Set([...baseResources.keys(), ...targetResources.keys()])].sort()
  const resources: ResourceDiffRow[] = resourceKeys.map((key) => {
    const before = baseResources.get(key)
    const after = targetResources.get(key)
    if (!before && after) {
      return {
        resource_key: key,
        status: 'added',
        before: '—',
        after: formatCreditsWithMicro(after.unit_price_micro),
      }
    }
    if (before && !after) {
      return {
        resource_key: key,
        status: 'removed',
        before: formatCreditsWithMicro(before.unit_price_micro),
        after: '—',
      }
    }
    const changed = before!.unit_price_micro !== after!.unit_price_micro
    return {
      resource_key: key,
      status: changed ? 'changed' : 'same',
      before: formatCreditsWithMicro(before!.unit_price_micro),
      after: formatCreditsWithMicro(after!.unit_price_micro),
    }
  })

  const modelCounts = { added: 0, removed: 0, changed: 0, same: 0 }
  for (const row of models) modelCounts[row.status] += 1
  const resourceCounts = { added: 0, removed: 0, changed: 0, same: 0 }
  for (const row of resources) resourceCounts[row.status] += 1

  return {
    baseChanges,
    models,
    resources,
    modelCounts,
    resourceCounts,
    baseChanged: baseChanges.filter((item) => item.status === 'changed').length,
  }
}

/** 发布前检查：仅做前端可可靠判断的配置完整性检查，不等同于后端业务校验。 */
function buildPublishChecks(detail: PricingVersionDetail): PublishCheck[] {
  const version = detail.pricing_version
  const checks: PublishCheck[] = []
  if (version.status !== 'draft') {
    checks.push({
      key: 'status',
      label: '版本状态',
      status: 'fail',
      detail: `当前版本状态为「${STATUS_MAP[version.status] ?? version.status}」，仅草稿版本可以发布`,
    })
  } else {
    checks.push({ key: 'status', label: '版本状态', status: 'pass', detail: '草稿版本，可发布' })
  }

  if (Number(version.base_tokens_per_credit) > 0) {
    checks.push({
      key: 'base',
      label: '基础兑换比例',
      status: 'pass',
      detail: `${version.base_tokens_per_credit} Token / 积分（需大于 0）`,
    })
  } else {
    checks.push({
      key: 'base',
      label: '基础兑换比例',
      status: 'fail',
      detail: '基础兑换比例必须大于 0',
    })
  }

  if (['ceil', 'round', 'floor'].includes(String(version.rounding_mode))) {
    checks.push({
      key: 'rounding',
      label: '舍入方式',
      status: 'pass',
      detail: ROUNDING_MAP[version.rounding_mode] ?? version.rounding_mode,
    })
  } else {
    checks.push({
      key: 'rounding',
      label: '舍入方式',
      status: 'fail',
      detail: `不支持的舍入方式：${version.rounding_mode}`,
    })
  }

  const invalidModels = detail.models.filter((item) => {
    for (const field of MULTIPLIER_FIELDS) {
      const raw = String(item[field.key] ?? '').trim()
      const num = Number(raw)
      if (raw === '' || !Number.isFinite(num) || num < 0) return true
    }
    return item.cost_input_micro < 0 || item.cost_output_micro < 0
  })
  if (invalidModels.length > 0) {
    checks.push({
      key: 'models',
      label: '模型倍率有效性',
      status: 'fail',
      detail: `${invalidModels.map((item) => item.model_name).join('、')} 存在非法倍率或负数成本`,
    })
  } else if (detail.models.length === 0) {
    checks.push({
      key: 'models',
      label: '模型倍率',
      status: 'warn',
      detail: '尚未配置模型倍率；未配置模型在试算与计量时按 1 倍处理',
    })
  } else {
    checks.push({
      key: 'models',
      label: '模型倍率',
      status: 'pass',
      detail: `${detail.models.length} 个模型倍率均已通过非负数值检查`,
    })
  }

  const invalidResources = detail.resources.filter((item) => !Number.isFinite(item.unit_price_micro) || item.unit_price_micro < 0)
  if (invalidResources.length > 0) {
    checks.push({
      key: 'resources',
      label: '资源定价有效性',
      status: 'fail',
      detail: `${invalidResources.map((item) => item.resource_key).join('、')} 单价为负数或非法`,
    })
  } else if (detail.resources.length === 0) {
    checks.push({
      key: 'resources',
      label: '资源定价',
      status: 'warn',
      detail: '尚未配置资源定价；未配置资源按 0 价仅计量处理',
    })
  } else {
    checks.push({
      key: 'resources',
      label: '资源定价',
      status: 'pass',
      detail: `${detail.resources.length} 项资源单价均为非负数值`,
    })
  }

  return checks
}

function checkTag(status: PublishCheck['status']) {
  if (status === 'pass') return <Tag color="green">通过</Tag>
  if (status === 'warn') return <Tag color="orange">提示</Tag>
  return <Tag color="red">不通过</Tag>
}

export default function BillingPricingPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.pricing.manage')
  const url = useUrlQuery()

  const tabParam = url.get('tab', 'versions')
  const tab: TabKey = tabParam === 'models' || tabParam === 'resources' || tabParam === 'compare'
    ? tabParam : 'versions'

  const [versions, setVersions] = useState<PricingVersion[]>([])
  const [activeVersionId, setActiveVersionId] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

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

  const [publishTarget, setPublishTarget] = useState<PricingVersion | null>(null)
  const [publishDetail, setPublishDetail] = useState<PricingVersionDetail | null>(null)
  const [publishDiff, setPublishDiff] = useState<ReturnType<typeof compareVersionDetails> | null>(null)
  const [publishLoading, setPublishLoading] = useState(false)
  const [publishError, setPublishError] = useState<string | null>(null)
  const [lastPublished, setLastPublished] = useState<{ id: string; no: number } | null>(null)

  const [compareBaseId, setCompareBaseId] = useState('')
  const [compareTargetId, setCompareTargetId] = useState('')
  const [compareBase, setCompareBase] = useState<PricingVersionDetail | null>(null)
  const [compareTarget, setCompareTarget] = useState<PricingVersionDetail | null>(null)
  const [compareLoading, setCompareLoading] = useState(false)
  const [compareError, setCompareError] = useState<string | null>(null)
  const [onlyDiff, setOnlyDiff] = useState(false)

  const urlVersion = url.get('version', '')
  const selectedVersionId = useMemo(() => {
    if (urlVersion && versions.some((item) => item.pricing_version_id === urlVersion)) return urlVersion
    return activeVersionId || versions[0]?.pricing_version_id || ''
  }, [urlVersion, versions, activeVersionId])

  const selectedVersion = useMemo(
    () => versions.find((item) => item.pricing_version_id === selectedVersionId)
      || detail?.pricing_version
      || null,
    [versions, selectedVersionId, detail],
  )
  const detailIsDraft = detail?.pricing_version.status === 'draft'
  const activeVersion = useMemo(
    () => versions.find((item) => item.pricing_version_id === activeVersionId) || null,
    [versions, activeVersionId],
  )

  const loadVersions = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listPricingVersions()
      setVersions(res.items ?? [])
      setActiveVersionId(res.active_version_id || '')
    } catch (err) {
      setError(errorMessage(err, '价格版本加载失败'))
      setVersions([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadVersions() }, [loadVersions])

  const loadDetail = useCallback(async (versionId: string) => {
    if (!versionId) {
      setDetail(null)
      return
    }
    setDetailLoading(true)
    setDetailError(null)
    try {
      const res = await billingOpsApi.getPricingVersion(versionId)
      setDetail(res)
    } catch (err) {
      setDetailError(errorMessage(err, '版本详情加载失败'))
      setDetail(null)
    } finally {
      setDetailLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    async function run() {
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
    void run()
    return () => { cancelled = true }
  }, [selectedVersionId])

  const loadModelOptions = useCallback(async () => {
    setOptionsLoading(true)
    try {
      const res = await billingOpsApi.listModelOptions()
      setModelOptions((res.items ?? []).map((item) => item.model_name))
    } catch {
      setModelOptions([])
    } finally {
      setOptionsLoading(false)
    }
  }, [])

  useEffect(() => { void loadModelOptions() }, [loadModelOptions])

  // 对比页默认：基准 = 当前生效版本，对比 = 当前上下文版本（可在 URL 中 through from/to 保留）。
  useEffect(() => {
    if (versions.length === 0) return
    const fromUrl = url.get('from', '')
    const toUrl = url.get('to', '')
    const valid = (id: string) => versions.some((item) => item.pricing_version_id === id)
    setCompareBaseId((prev) => {
      if (fromUrl && valid(fromUrl)) return fromUrl
      if (prev && valid(prev)) return prev
      return activeVersionId || versions[versions.length - 1].pricing_version_id
    })
    setCompareTargetId((prev) => {
      if (toUrl && valid(toUrl)) return toUrl
      if (prev && valid(prev)) return prev
      return selectedVersionId || versions[0].pricing_version_id
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [versions, activeVersionId, selectedVersionId])

  useEffect(() => {
    if (tab !== 'compare' || !compareBaseId || !compareTargetId) return
    let cancelled = false
    async function load() {
      setCompareLoading(true)
      setCompareError(null)
      try {
        const [base, target] = await Promise.all([
          billingOpsApi.getPricingVersion(compareBaseId),
          billingOpsApi.getPricingVersion(compareTargetId),
        ])
        if (cancelled) return
        setCompareBase(base)
        setCompareTarget(target)
      } catch (err) {
        if (cancelled) return
        setCompareError(errorMessage(err, '版本对比加载失败'))
        setCompareBase(null)
        setCompareTarget(null)
      } finally {
        if (!cancelled) setCompareLoading(false)
      }
    }
    void load()
    return () => { cancelled = true }
  }, [tab, compareBaseId, compareTargetId])

  const compareResult = useMemo(
    () => (compareBase && compareTarget ? compareVersionDetails(compareBase, compareTarget) : null),
    [compareBase, compareTarget],
  )

  function setTab(next: TabKey) {
    url.setParams({ tab: next === 'versions' ? undefined : next })
  }

  function setVersionContext(versionId: string, nextTab?: TabKey) {
    url.setParams({
      version: versionId || undefined,
      ...(nextTab ? { tab: nextTab === 'versions' ? undefined : nextTab } : {}),
    })
  }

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

  async function submitVersionEditor() {
    if (!versionEditor) return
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
      let preferredId: string | undefined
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
      await loadVersions()
      if (preferredId) {
        setVersionContext(preferredId, 'models')
        await loadDetail(preferredId)
      }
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
      await loadVersions()
      await loadDetail(selectedVersionId)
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
      await loadVersions()
      await loadDetail(selectedVersionId)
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
      await loadVersions()
      await loadDetail(selectedVersionId)
    } catch (err) {
      setResourceEditorError(errorMessage(err, '资源定价保存失败'))
    } finally {
      setResourceSaving(false)
    }
  }

  async function openPublishCheck(record: PricingVersion) {
    setPublishTarget(record)
    setPublishDetail(null)
    setPublishDiff(null)
    setPublishError(null)
    setPublishLoading(true)
    try {
      const targetDetail = await billingOpsApi.getPricingVersion(record.pricing_version_id)
      let activeDetail: PricingVersionDetail | null = null
      if (activeVersionId && activeVersionId !== record.pricing_version_id) {
        activeDetail = await billingOpsApi.getPricingVersion(activeVersionId).catch(() => null)
      }
      setPublishDetail(targetDetail)
      setPublishDiff(activeDetail ? compareVersionDetails(activeDetail, targetDetail) : null)
    } catch (err) {
      setPublishError(errorMessage(err, '发布前检查加载失败'))
    } finally {
      setPublishLoading(false)
    }
  }

  const publishChecks = useMemo(
    () => (publishDetail ? buildPublishChecks(publishDetail) : []),
    [publishDetail],
  )
  const publishHasFail = publishChecks.some((item) => item.status === 'fail')

  const versionColumns: ColumnsType<PricingVersion> = [
    {
      title: '版本',
      key: 'version',
      width: 190,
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
      title: '基础兑换比例 / 舍入',
      key: 'base',
      width: 200,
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
      title: '配置数量',
      key: 'counts',
      width: 130,
      render: (_, record) => `${record.model_count} 模型 / ${record.resource_count} 资源`,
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
      width: 430,
      fixed: 'right',
      render: (_, record) => {
        const isDraft = record.status === 'draft'
        const isArchived = record.status === 'archived'
        return (
          <Space size={6} wrap className="cq-ops-table-actions">
            <Button
              size="small"
              onClick={() => setVersionContext(record.pricing_version_id, 'models')}
            >
              查看配置
            </Button>
            {canManage && isDraft && (
              <Button size="small" onClick={() => openVersionEditor('edit', record)}>编辑草稿</Button>
            )}
            {canManage && isDraft && (
              <Button size="small" type="primary" onClick={() => void openPublishCheck(record)}>
                发布检查
              </Button>
            )}
            {canManage && (
              <SensitiveAction
                buttonText="复制为新草稿"
                size="small"
                title={`复制价格版本 v${record.version_no} 为新草稿`}
                description="复制当前版本的模型倍率与资源定价，生成新的草稿版本；原版本保持不变，草稿不影响生效版本。"
                confirmText="创建草稿版本"
                onConfirm={async (reason) => {
                  await runAction(
                    () => billingOpsApi.copyPricingVersion(record.pricing_version_id, reason),
                    '已创建新草稿版本',
                  )
                }}
              />
            )}
            {canManage && !isArchived && (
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
      title: '运营成本（输入 / 输出）',
      key: 'cost',
      width: 250,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>输入 {formatCreditsUnit(record.cost_input_micro)}</span>
          <span className="cq-ops-inline-muted">
            输出 {formatCreditsUnit(record.cost_output_micro)}
          </span>
        </div>
      ),
    },
    { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 170, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 170,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读（缺少 billing.pricing.manage）</span>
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
      title: '资源键 resource_key',
      dataIndex: 'resource_key',
      key: 'resource_key',
      width: 240,
      render: (value: string) => <span className="cq-ops-code">{value}</span>,
    },
    {
      title: '积分单价',
      key: 'price',
      width: 280,
      render: (_, record) => (
        record.unit_price_micro === 0
          ? <Space size={6}><Tag>0 价（仅计量）</Tag><span className="cq-ops-unit-hint">0 micro</span></Space>
          : <span>{formatCreditsWithMicro(record.unit_price_micro)}</span>
      ),
    },
    {
      title: '计价方式',
      key: 'unit',
      width: 160,
      render: () => <span className="cq-ops-muted">单次调用（按 resource_key 计量）</span>,
    },
    { title: '创建时间', dataIndex: 'created_at', key: 'created', width: 170, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 170,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读（缺少 billing.pricing.manage）</span>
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

  const versionContextBar = (
    <Space size={8} wrap>
      <span className="cq-ops-muted">版本上下文</span>
      <Select
        size="small"
        style={{ width: 240 }}
        value={selectedVersionId || undefined}
        placeholder="选择价格版本"
        options={versions.map((item) => ({
          value: item.pricing_version_id,
          label: `${versionLabel(item)}${item.pricing_version_id === activeVersionId ? ' · 当前生效' : ''}`,
        }))}
        onChange={(value) => setVersionContext(value)}
      />
      <Button
        size="small"
        icon={<ReloadOutlined />}
        onClick={() => { void loadVersions(); void loadDetail(selectedVersionId) }}
      >
        刷新
      </Button>
    </Space>
  )

  const compareColumns: ColumnsType<ModelDiffRow> = [
    {
      title: '模型名称',
      dataIndex: 'model_name',
      key: 'model_name',
      width: 220,
      render: (value: string) => <span className="cq-ops-code">{value}</span>,
    },
    {
      title: '对比结果',
      key: 'status',
      width: 100,
      render: (_, record) => (
        <Tag color={DIFF_STATUS_COLOR[record.status]}>{DIFF_STATUS_LABEL[record.status]}</Tag>
      ),
    },
    {
      title: '变化明细（基准 → 对比）',
      key: 'changes',
      render: (_, record) => (
        record.changes.length === 0
          ? <span className="cq-ops-muted">无变化</span>
          : (
            <div className="cq-ops-stack-tight">
              {record.changes.map((change) => (
                <div key={`${record.model_name}-${change.field}`} className="cq-ops-diff-row">
                  <span className="cq-ops-diff-field">{change.field}</span>
                  <span className="cq-ops-diff-before">{change.before}</span>
                  <span className="cq-ops-diff-arrow">→</span>
                  <span className="cq-ops-diff-after">{change.after}</span>
                </div>
              ))}
            </div>
          )
      ),
    },
  ]

  const resourceDiffColumns: ColumnsType<ResourceDiffRow> = [
    {
      title: '资源键',
      dataIndex: 'resource_key',
      key: 'resource_key',
      width: 240,
      render: (value: string) => <span className="cq-ops-code">{value}</span>,
    },
    {
      title: '对比结果',
      key: 'status',
      width: 100,
      render: (_, record) => (
        <Tag color={DIFF_STATUS_COLOR[record.status]}>{DIFF_STATUS_LABEL[record.status]}</Tag>
      ),
    },
    { title: '基准单价', dataIndex: 'before', key: 'before', width: 250 },
    { title: '对比单价', dataIndex: 'after', key: 'after', width: 250 },
  ]

  const baseCompareRows = compareResult?.baseChanges ?? []
  const modelDiffRows = (compareResult?.models ?? []).filter((row) => !onlyDiff || row.status !== 'same')
  const resourceDiffRows = (compareResult?.resources ?? []).filter((row) => !onlyDiff || row.status !== 'same')

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="定价管理"
        description="管理价格版本（基础兑换比例/舍入）、模型倍率与成本、资源定价的草稿/发布/归档；草稿不影响生效版本，发布后立即用于计费与模拟器。发布前仅做前端可判断的配置完整性检查，不等同于后端业务校验。"
        actions={(
          <>
            <Button
              icon={<CalculatorOutlined />}
              onClick={() => navigate(opsLink('/billing/simulator', {
                version: activeVersionId || undefined,
              }))}
            >
              去计费模拟器
            </Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadVersions()}>刷新</Button>
            {canManage && (
              <Button type="primary" onClick={() => openVersionEditor('create')}>新建价格版本</Button>
            )}
          </>
        )}
      />

      {error && <Alert type="error" showIcon title={error} />}

      {lastPublished && (
        <Alert
          type="success"
          showIcon
          title={`价格版本 v${lastPublished.no} 已发布生效`}
          description="发布后立即影响新计费与计费模拟器结果；建议进入计费模拟器核对口径。"
          closable
          onClose={() => setLastPublished(null)}
          action={(
            <Button
              size="small"
              type="primary"
              onClick={() => navigate(opsLink('/billing/simulator', { version: lastPublished.id }))}
            >
              去计费模拟器验证
            </Button>
          )}
        />
      )}

      <DetailPanel
        title="当前生效价格版本"
        description="同一时间仅一个生效版本；发布新版本会自动归档旧生效版本。"
        extra={activeVersion ? (
          <Space wrap>
            <Button size="small" onClick={() => setVersionContext(activeVersion.pricing_version_id, 'models')}>
              查看生效配置
            </Button>
            <Button
              size="small"
              icon={<CalculatorOutlined />}
              onClick={() => navigate(opsLink('/billing/simulator', { version: activeVersion.pricing_version_id }))}
            >
              用生效版本试算
            </Button>
          </Space>
        ) : undefined}
      >
        {loading && versions.length === 0 ? (
          <span className="cq-ops-muted">正在加载价格版本…</span>
        ) : activeVersion ? (
          <div className="cq-ops-key-value">
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">版本</span>
              <span className="cq-ops-key-value-value">
                <Space size={6} wrap>
                  <strong>v{activeVersion.version_no}</strong>
                  <Tag color="green">生效中</Tag>
                </Space>
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">生效时间</span>
              <span className="cq-ops-key-value-value">
                {activeVersion.effective_at ? formatDateTime(activeVersion.effective_at) : '未记录'}
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">基础兑换比例</span>
              <span className="cq-ops-key-value-value">
                {activeVersion.base_tokens_per_credit} Token / 积分 ·{' '}
                {ROUNDING_MAP[activeVersion.rounding_mode] ?? activeVersion.rounding_mode}
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">配置摘要</span>
              <span className="cq-ops-key-value-value">
                {activeVersion.model_count} 个模型倍率 · {activeVersion.resource_count} 项资源定价
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">最近发布 / 创建</span>
              <span className="cq-ops-key-value-value">
                {activeVersion.created_by || '—'} · {formatDateTime(activeVersion.created_at)}
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">版本 ID</span>
              <span className="cq-ops-key-value-value"><span className="cq-ops-code">{activeVersion.pricing_version_id}</span></span>
            </div>
          </div>
        ) : (
          <Alert
            type="warning"
            showIcon
            title="当前没有生效价格版本"
            description="没有生效版本时计费模拟器会明确提示暂不可用；请新建价格版本草稿并发布后生效。"
          />
        )}
      </DetailPanel>

      <Tabs
        activeKey={tab}
        onChange={(key) => setTab(key as TabKey)}
        tabBarExtraContent={tab === 'versions' ? undefined : versionContextBar}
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
                    scroll={{ x: 1420 }}
                  />
                )}
                <div className="cq-ops-form-hint">
                  价格版本按 version_no 递增；「复制为新草稿」会复制当前版本的模型倍率与资源定价；「发布检查」展示配置检查与相对当前生效版本的差异摘要后，再通过二次确认发布。
                </div>
              </div>
            ),
          },
          {
            key: 'models',
            label: '模型倍率',
            children: (
              <div className="cq-ops-stack">
                <div className="cq-ops-inline-notice">
                  当前查看：{selectedVersion ? versionLabel(selectedVersion) : '未选择版本'}
                  {selectedVersion?.pricing_version_id === activeVersionId ? '（当前生效）' : ''}
                  {' '}· 倍率以文本保存（可为小数，如 1.5）；未配置倍率的模型在试算与计量时按 1 倍处理。
                </div>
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
                      <Space wrap>
                        <Button type="primary" onClick={() => openModelEditor()}>新增/更新模型倍率</Button>
                        <Tooltip title={`候选模型名来自 /api/billing/ops/model-options（${modelOptions.length} 个），也可手动输入其他模型名`}>
                          <span className="cq-ops-muted">
                            模型候选来源：{optionsLoading ? '加载中…' : `${modelOptions.length} 个`}
                          </span>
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
                      scroll={{ x: 1320 }}
                      locale={{ emptyText: '该版本尚未配置模型倍率（未配置模型按 1 倍率计算）' }}
                    />
                    <div className="cq-ops-form-hint">
                      成本为运营成本记录字段（单位与积分类字段一致：1 积分 = 1,000,000 micro），用户端不展示；成本/毛利口径与展示尚未确认，本页仅如实展示已保存的配置值。
                    </div>
                  </>
                )}
              </div>
            ),
          },
          {
            key: 'resources',
            label: '资源定价',
            children: (
              <div className="cq-ops-stack">
                <div className="cq-ops-inline-notice">
                  当前查看：{selectedVersion ? versionLabel(selectedVersion) : '未选择版本'}
                  {selectedVersion?.pricing_version_id === activeVersionId ? '（当前生效）' : ''}
                  {' '}· 按 resource_key 配置单次调用单价；0 价表示仅计量不收费；未配置资源默认 0 价。
                </div>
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
                      <Space wrap>
                        <Button type="primary" onClick={() => openResourceEditor()}>新增/更新资源定价</Button>
                        <Tooltip title="当前接口未提供资源键候选清单，需按现有计量 resource_key 填写">
                          <span className="cq-ops-muted">资源键需手动填写（接口未提供候选清单）</span>
                        </Tooltip>
                      </Space>
                    )}
                    <Table<ResourcePricing>
                      rowKey="resource_pricing_id"
                      loading={detailLoading}
                      size="small"
                      columns={resourceColumns}
                      dataSource={detail?.resources ?? []}
                      pagination={false}
                      scroll={{ x: 1040 }}
                      locale={{ emptyText: '该版本尚未配置资源定价（未配置资源默认 0 价仅计量）' }}
                    />
                    <div className="cq-ops-form-hint">
                      单价以积分录入、保存为 micro（1 积分 = 1,000,000 micro）；同一版本同 resource_key 重复提交会更新原记录。
                    </div>
                  </>
                )}
              </div>
            ),
          },
          {
            key: 'compare',
            label: '版本对比',
            children: (
              <div className="cq-ops-stack">
                <FilterBar actions={(
                  <Button onClick={() => {
                    const defaultBase = activeVersionId || versions[versions.length - 1]?.pricing_version_id || ''
                    const defaultTarget = selectedVersionId || versions[0]?.pricing_version_id || ''
                    setCompareBaseId(defaultBase)
                    setCompareTargetId(defaultTarget)
                    url.setParams({ from: undefined, to: undefined })
                  }}
                  >
                    重置对比
                  </Button>
                )}
                >
                  <FilterField label="基准版本">
                    <Select
                      style={{ width: 240 }}
                      value={compareBaseId || undefined}
                      placeholder="选择基准版本"
                      options={versions.map((item) => ({
                        value: item.pricing_version_id,
                        label: `${versionLabel(item)}${item.pricing_version_id === activeVersionId ? ' · 当前生效' : ''}`,
                      }))}
                      onChange={(value) => {
                        setCompareBaseId(value)
                        url.setParams({ from: value })
                      }}
                    />
                  </FilterField>
                  <FilterField label="对比版本">
                    <Select
                      style={{ width: 240 }}
                      value={compareTargetId || undefined}
                      placeholder="选择对比版本"
                      options={versions.map((item) => ({
                        value: item.pricing_version_id,
                        label: `${versionLabel(item)}${item.pricing_version_id === activeVersionId ? ' · 当前生效' : ''}`,
                      }))}
                      onChange={(value) => {
                        setCompareTargetId(value)
                        url.setParams({ to: value })
                      }}
                    />
                  </FilterField>
                  <FilterField label="展示范围">
                    <Checkbox checked={onlyDiff} onChange={(event) => setOnlyDiff(event.target.checked)}>
                      仅显示有差异项
                    </Checkbox>
                  </FilterField>
                </FilterBar>

                <div className="cq-ops-form-hint">
                  对比范围：基础兑换比例、舍入方式、模型倍率与运营成本（输入/输出/缓存读写/推理倍率、输入/输出成本）、资源定价单价；不含版本号、创建时间、状态等技术元数据。
                </div>

                {versions.length < 2 && (
                  <Alert type="info" showIcon title="当前不足两个价格版本，无法对比" />
                )}
                {compareError && <Alert type="error" showIcon title={compareError} />}
                {compareBaseId && compareTargetId && compareBaseId === compareTargetId && (
                  <Alert type="info" showIcon title="基准版本与对比版本相同，无差异" />
                )}

                {compareResult && compareBaseId !== compareTargetId && (
                  <>
                    <SummaryStrip
                      loading={compareLoading}
                      items={[
                        {
                          key: 'base',
                          label: '基础配置变更',
                          value: compareResult.baseChanged,
                          hint: '基础兑换比例 / 舍入方式',
                          tone: compareResult.baseChanged > 0 ? 'warning' : 'default',
                        },
                        {
                          key: 'models',
                          label: '模型配置差异',
                          value: compareResult.modelCounts.added + compareResult.modelCounts.removed + compareResult.modelCounts.changed,
                          hint: `新增 ${compareResult.modelCounts.added} / 删除 ${compareResult.modelCounts.removed} / 修改 ${compareResult.modelCounts.changed}`,
                          tone: (compareResult.modelCounts.added + compareResult.modelCounts.removed + compareResult.modelCounts.changed) > 0 ? 'warning' : 'default',
                        },
                        {
                          key: 'resources',
                          label: '资源定价差异',
                          value: compareResult.resourceCounts.added + compareResult.resourceCounts.removed + compareResult.resourceCounts.changed,
                          hint: `新增 ${compareResult.resourceCounts.added} / 删除 ${compareResult.resourceCounts.removed} / 修改 ${compareResult.resourceCounts.changed}`,
                          tone: (compareResult.resourceCounts.added + compareResult.resourceCounts.removed + compareResult.resourceCounts.changed) > 0 ? 'warning' : 'default',
                        },
                        {
                          key: 'same',
                          label: '未变化项',
                          value: compareResult.modelCounts.same + compareResult.resourceCounts.same
                            + compareResult.baseChanges.filter((item) => item.status === 'same').length,
                          hint: '基础/模型/资源均无变化',
                        },
                      ]}
                    />

                    <DetailPanel title="基础配置对比" flush>
                      <Table
                        rowKey="field"
                        size="small"
                        loading={compareLoading}
                        pagination={false}
                        dataSource={baseCompareRows}
                        columns={[
                          { title: '配置项', dataIndex: 'field', key: 'field', width: 180 },
                          {
                            title: '对比结果',
                            key: 'status',
                            width: 100,
                            render: (_: unknown, record: typeof baseCompareRows[number]) => (
                              <Tag color={DIFF_STATUS_COLOR[record.status]}>{DIFF_STATUS_LABEL[record.status]}</Tag>
                            ),
                          },
                          { title: '基准版本', dataIndex: 'before', key: 'before' },
                          { title: '对比版本', dataIndex: 'after', key: 'after' },
                        ]}
                      />
                    </DetailPanel>

                    <DetailPanel title={`模型倍率与成本对比（${modelDiffRows.length} 项）`} flush>
                      <Table<ModelDiffRow>
                        rowKey="model_name"
                        size="small"
                        loading={compareLoading}
                        columns={compareColumns}
                        dataSource={modelDiffRows}
                        pagination={false}
                        locale={{ emptyText: onlyDiff ? '模型配置无差异' : '两个版本均未配置模型倍率' }}
                        scroll={{ x: 900 }}
                      />
                    </DetailPanel>

                    <DetailPanel title={`资源定价对比（${resourceDiffRows.length} 项）`} flush>
                      <Table<ResourceDiffRow>
                        rowKey="resource_key"
                        size="small"
                        loading={compareLoading}
                        columns={resourceDiffColumns}
                        dataSource={resourceDiffRows}
                        pagination={false}
                        locale={{ emptyText: onlyDiff ? '资源定价无差异' : '两个版本均未配置资源定价' }}
                        scroll={{ x: 840 }}
                      />
                    </DetailPanel>
                  </>
                )}
              </div>
            ),
          },
        ]}
      />

      {/* 发布前检查弹窗 */}
      <Modal
        open={Boolean(publishTarget)}
        title={publishTarget ? `发布前检查：价格版本 v${publishTarget.version_no}` : '发布前检查'}
        width={720}
        onCancel={() => {
          if (!publishLoading) setPublishTarget(null)
        }}
        footer={(
          <div className="cq-ops-row" style={{ justifyContent: 'flex-end' }}>
            <Button onClick={() => setPublishTarget(null)} disabled={publishLoading}>取消</Button>
            {publishTarget && publishDetail && canManage && !publishHasFail && (
              <SensitiveAction
                buttonText="确认发布"
                type="primary"
                disabled={publishLoading}
                title={`发布价格版本 v${publishTarget.version_no}`}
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
                  try {
                    const res = await billingOpsApi.publishPricingVersion(
                      publishTarget.pricing_version_id, {}, reason,
                    )
                    message.success(`价格版本 v${res.version_no} 已生效`)
                    setLastPublished({ id: publishTarget.pricing_version_id, no: res.version_no })
                    setPublishTarget(null)
                    await loadVersions()
                    await loadDetail(selectedVersionId)
                  } catch (err) {
                    message.error(errorMessage(err, '发布失败'))
                    throw err
                  }
                }}
              />
            )}
          </div>
        )}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          {publishError && <Alert type="error" showIcon title={publishError} />}
          {publishLoading ? (
            <div className="cq-ops-muted">正在加载发布检查数据…</div>
          ) : publishDetail && (
            <>
              <Alert
                type={publishHasFail ? 'error' : 'warning'}
                showIcon
                title={publishHasFail ? '存在未通过的检查项，无法发布' : '前端配置检查通过；发布仍会经过后端口径校验与审计'}
                description="以下检查由前端基于版本详情可靠判断，不等同于后端业务校验；后端发布接口仍会按现有规则校验状态、原因、reauth 与幂等。"
              />
              <div className="cq-ops-change-list">
                {publishChecks.map((check) => (
                  <div className="cq-ops-change-row" key={check.key}>
                    <span className="cq-ops-change-field">{check.label}</span>
                    <span>{checkTag(check.status)}</span>
                    <span className="cq-ops-change-after">{check.detail}</span>
                  </div>
                ))}
              </div>
              <div className="cq-ops-section-title">变更摘要（相对当前生效版本）</div>
              {!activeVersion ? (
                <div className="cq-ops-inline-notice">
                  当前没有生效版本，发布后将成为首个生效价格版本：基础兑换比例 {publishDetail.pricing_version.base_tokens_per_credit} Token / 积分，
                  {ROUNDING_MAP[publishDetail.pricing_version.rounding_mode] ?? publishDetail.pricing_version.rounding_mode}，
                  模型 {publishDetail.models.length} 个、资源 {publishDetail.resources.length} 项。
                </div>
              ) : publishDiff ? (
                <div className="cq-ops-inline-notice">
                  相对当前生效版本 v{activeVersion.version_no}：
                  基础配置变更 {publishDiff.baseChanged} 项；
                  模型配置 新增 {publishDiff.modelCounts.added} / 删除 {publishDiff.modelCounts.removed} / 修改 {publishDiff.modelCounts.changed}；
                  资源定价 新增 {publishDiff.resourceCounts.added} / 删除 {publishDiff.resourceCounts.removed} / 修改 {publishDiff.resourceCounts.changed}。
                  <div className="cq-ops-form-hint">完整差异可在「版本对比」页查看。</div>
                </div>
              ) : (
                <div className="cq-ops-muted">当前生效版本详情加载失败，暂无法展示差异摘要。</div>
              )}
            </>
          )}
        </div>
      </Modal>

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
              label="基础兑换比例（Token / 积分，必须大于 0）"
              name="base_tokens_per_credit"
              rules={[
                { required: true, message: '请输入基础兑换比例' },
                {
                  type: 'number',
                  min: 1,
                  message: '基础兑换比例必须为大于 0 的整数',
                },
              ]}
            >
              <InputNumber min={1} precision={0} style={{ width: '100%' }} />
            </Form.Item>
            <div className="cq-ops-form-hint">
              后端计费与模拟口径：加权 Token 合计 ÷ 基础兑换比例后按舍入方式取整（字段 estimated_credits_micro / amount_micro）。
            </div>
            <Form.Item label="舍入方式" name="rounding_mode" rules={[{ required: true }]}>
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
        width={640}
      >
        <div className="cq-ops-stack">
          {modelEditorError && <Alert type="error" showIcon title={modelEditorError} />}
          <Form form={modelForm} layout="vertical">
            <Form.Item
              label="模型名称（候选来自 /model-options，可手动输入其他模型名）"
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
              {[
                { name: 'input_multiplier', label: '输入倍率' },
                { name: 'output_multiplier', label: '输出倍率' },
                { name: 'cache_read_multiplier', label: '缓存读倍率' },
                { name: 'cache_write_multiplier', label: '缓存写倍率' },
                { name: 'reasoning_multiplier', label: '推理倍率' },
              ].map((field) => (
                <Form.Item
                  key={field.name}
                  label={field.label}
                  name={field.name}
                  rules={[
                    { required: true, message: `请输入${field.label}` },
                    { pattern: /^\d+(\.\d+)?$/, message: '请输入非负数字（可为小数，如 1 或 1.5）' },
                  ]}
                >
                  <Input placeholder="1" />
                </Form.Item>
              ))}
              <Form.Item label="输入成本（积分 micro）" name="cost_input_micro" extra="1 积分 = 1,000,000 micro">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="输出成本（积分 micro）" name="cost_output_micro" extra="1 积分 = 1,000,000 micro">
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
            模型名相同则更新已有倍率；倍率未配置或缺失时后端按 1 倍处理。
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
              <Input placeholder="示例：web.search / mcp.call / sandbox.run（按现有计量键填写）" maxLength={120} />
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
            单价以积分录入并保存为 micro（1 积分 = 1,000,000 micro）；同一版本同 resource_key 重复提交会更新原记录；当前后端未提供资源键候选清单。
          </div>
        </div>
      </Modal>
    </div>
  )
}
