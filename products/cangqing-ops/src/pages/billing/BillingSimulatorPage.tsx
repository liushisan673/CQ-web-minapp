import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Descriptions, Form, InputNumber, Select, Space, Table, Tag, message,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, CalculatorOutlined, ReloadOutlined } from '@ant-design/icons'
import { ApiError, errorMessage } from '../../api/client'
import { billingOpsApi, type PricingVersion, type SimulateInput, type SimulateResponse } from '../../api/billingOps'
import DetailPanel from '../../components/common/DetailPanel'
import PageHeader from '../../components/common/PageHeader'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatNumber } from '../../utils/format'
import { opsLink } from '../../utils/links'

type BucketKey = 'input_tokens' | 'output_tokens' | 'cache_read_tokens' | 'cache_write_tokens' | 'reasoning_tokens'

const BUCKETS: Array<{ key: BucketKey; label: string; multiplierLabel: string }> = [
  { key: 'input_tokens', label: '输入 Token', multiplierLabel: '输入倍率' },
  { key: 'output_tokens', label: '输出 Token', multiplierLabel: '输出倍率' },
  { key: 'cache_read_tokens', label: '缓存读取 Token', multiplierLabel: '缓存读倍率' },
  { key: 'cache_write_tokens', label: '缓存写入 Token', multiplierLabel: '缓存写倍率' },
  { key: 'reasoning_tokens', label: '推理 Token', multiplierLabel: '推理倍率' },
]

const ROUNDING_LABEL: Record<string, string> = {
  ceil: '向上取整（ceil）',
  round: '四舍五入（round）',
  floor: '向下取整（floor）',
}

type BucketRow = {
  key: BucketKey
  label: string
  tokens: number
  multiplier: number | undefined
  weighted: number | undefined
}

export default function BillingSimulatorPage() {
  const url = useUrlQuery()
  const [form] = Form.useForm<SimulateInput>()
  const versionContextId = url.get('version', '')

  const [versions, setVersions] = useState<PricingVersion[]>([])
  const [activeVersionId, setActiveVersionId] = useState('')
  const [versionsLoading, setVersionsLoading] = useState(false)
  const [versionsError, setVersionsError] = useState<string | null>(null)

  const [modelOptions, setModelOptions] = useState<string[]>([])
  const [optionsLoading, setOptionsLoading] = useState(false)
  const [optionsError, setOptionsError] = useState<string | null>(null)

  const [result, setResult] = useState<SimulateResponse | null>(null)
  const [lastPayload, setLastPayload] = useState<SimulateInput | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const loadMeta = useCallback(async () => {
    setVersionsLoading(true)
    setVersionsError(null)
    try {
      const res = await billingOpsApi.listPricingVersions()
      setVersions(res.items ?? [])
      setActiveVersionId(res.active_version_id || '')
    } catch (err) {
      setVersions([])
      setActiveVersionId('')
      setVersionsError(errorMessage(err, '价格版本加载失败'))
    } finally {
      setVersionsLoading(false)
    }
  }, [])

  const loadModelOptions = useCallback(async () => {
    setOptionsLoading(true)
    setOptionsError(null)
    try {
      const res = await billingOpsApi.listModelOptions()
      setModelOptions((res.items ?? []).map((item) => item.model_name))
    } catch (err) {
      setModelOptions([])
      setOptionsError(errorMessage(err, '模型候选加载失败'))
    } finally {
      setOptionsLoading(false)
    }
  }, [])

  useEffect(() => { void loadMeta() }, [loadMeta])
  useEffect(() => { void loadModelOptions() }, [loadModelOptions])

  const activeVersion = useMemo(
    () => versions.find((item) => item.pricing_version_id === activeVersionId) || null,
    [versions, activeVersionId],
  )
  const contextVersion = useMemo(
    () => versions.find((item) => item.pricing_version_id === versionContextId) || null,
    [versions, versionContextId],
  )
  const resultVersion = useMemo(
    () => versions.find((item) => item.pricing_version_id === result?.pricing_version_id) || null,
    [versions, result],
  )

  async function handleSimulate() {
    let values: SimulateInput
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const payload: SimulateInput = {
      model: String(values.model ?? '').trim(),
      input_tokens: Number(values.input_tokens ?? 0),
      output_tokens: Number(values.output_tokens ?? 0),
      cache_read_tokens: Number(values.cache_read_tokens ?? 0),
      cache_write_tokens: Number(values.cache_write_tokens ?? 0),
      reasoning_tokens: Number(values.reasoning_tokens ?? 0),
    }
    setLoading(true)
    setError(null)
    setResult(null)
    setLastPayload(payload)
    try {
      const res = await billingOpsApi.simulate(payload)
      setResult(res)
      if (res.available === false) {
        setError(res.detail || '暂不可用（尚未发布生效价格版本）')
      }
    } catch (err) {
      if (err instanceof ApiError) {
        const raw = err.raw as Partial<SimulateResponse> | undefined
        setError(raw?.detail || err.message || '试算失败')
        if (raw && raw.available === false) setResult({ ...raw, available: false } as SimulateResponse)
      } else {
        setError(errorMessage(err, '试算失败'))
      }
      message.error('试算未完成')
    } finally {
      setLoading(false)
    }
  }

  function handleReset() {
    form.resetFields()
    setResult(null)
    setLastPayload(null)
    setError(null)
  }

  const bucketRows: BucketRow[] = useMemo(() => {
    if (!result || result.available === false || !lastPayload) return []
    return BUCKETS.map((bucket) => ({
      key: bucket.key,
      label: bucket.label,
      tokens: Number(lastPayload[bucket.key] ?? 0),
      multiplier: result.multipliers?.[bucket.key],
      weighted: result.token_breakdown?.[bucket.key],
    }))
  }, [result, lastPayload])

  const bucketColumns: ColumnsType<BucketRow> = [
    { title: '分桶', dataIndex: 'label', key: 'label', width: 150 },
    {
      title: '输入 Token（本次试算参数）',
      dataIndex: 'tokens',
      key: 'tokens',
      width: 210,
      render: (value: number) => formatNumber(value),
    },
    {
      title: '模型倍率（后端返回）',
      dataIndex: 'multiplier',
      key: 'multiplier',
      width: 170,
      render: (value?: number) => (value === undefined ? '—' : String(value)),
    },
    {
      title: '分桶加权 Token（后端返回）',
      dataIndex: 'weighted',
      key: 'weighted',
      render: (value?: number) => (value === undefined ? '—' : formatNumber(value)),
    },
  ]

  const available = Boolean(result && result.available !== false)
  const resultMatchesActive = Boolean(
    result?.pricing_version_id && activeVersion
    && result.pricing_version_id === activeVersion.pricing_version_id,
  )
  const baseForFormula = resultMatchesActive ? activeVersion?.base_tokens_per_credit : undefined

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="计费模拟器"
        description="按当前生效价格版本做 dry-run 试算：只返回计算结果、命中的倍率与价格版本信息，不写账务、不产生流水、不预扣、不改余额。模型候选来自后端 /api/billing/ops/model-options。"
        actions={(
          <>
            <Button
              icon={<ArrowLeftOutlined />}
              onClick={() => navigate(opsLink('/billing/pricing', {
                version: contextVersion?.pricing_version_id || activeVersion?.pricing_version_id || undefined,
              }))}
            >
              返回定价管理
            </Button>
            <Button
              icon={<ReloadOutlined />}
              loading={versionsLoading || optionsLoading}
              onClick={() => { void loadMeta(); void loadModelOptions() }}
            >
              刷新基础数据
            </Button>
          </>
        )}
      />

      <Alert
        type="success"
        showIcon
        title="dry-run 试算模式：不写账务 / 不产生流水 / 不冻结 / 不改余额"
        description="结果仅用于运营核对定价与倍率口径，不代表任何用户的真实扣费；全部数值由试算接口返回，前端不自行计算最终扣费结果。"
      />

      {versionsError && <Alert type="error" showIcon title={versionsError} />}

      {contextVersion && activeVersion && contextVersion.pricing_version_id !== activeVersion.pricing_version_id && (
        <Alert
          type="warning"
          showIcon
          title={`你从价格版本 v${contextVersion.version_no} 进入，但试算接口始终按当前生效版本计算`}
          description={`当前生效版本为 v${activeVersion.version_no}；试算结果对应 v${activeVersion.version_no}，不基于 v${contextVersion.version_no}。如需验证草稿版本口径，请先发布（或复制为草稿后按当前生效版本核对）。`}
        />
      )}

      {!versionsLoading && !versionsError && !activeVersion && (
        <Alert
          type="warning"
          showIcon
          title="当前没有生效价格版本，试算接口将返回不可用"
          description="请先到定价管理发布一个生效价格版本后再进行试算。"
          action={(
            <Button size="small" onClick={() => navigate(opsLink('/billing/pricing'))}>
              前往定价管理
            </Button>
          )}
        />
      )}

      <div className="cq-ops-split">
        <DetailPanel
          title="试算参数"
          description={(
            <span>
              当前生效价格版本：
              {versionsLoading
                ? '加载中…'
                : activeVersion
                  ? `v${activeVersion.version_no}（${activeVersion.pricing_version_id}）`
                  : '无'}
              {activeVersion && (
                <span className="cq-ops-inline-muted">
                  {' '}· 基础兑换比例 {activeVersion.base_tokens_per_credit} Token / 积分 ·{' '}
                  {ROUNDING_LABEL[activeVersion.rounding_mode] ?? activeVersion.rounding_mode}
                </span>
              )}
            </span>
          )}
        >
          <Form
            form={form}
            layout="vertical"
            initialValues={{
              model: undefined,
              input_tokens: 0,
              output_tokens: 0,
              cache_read_tokens: 0,
              cache_write_tokens: 0,
              reasoning_tokens: 0,
            }}
          >
            <Form.Item
              label="模型（候选来自后端 model-options，真实模型名）"
              name="model"
              rules={[{ required: true, message: '请选择模型' }]}
            >
              <Select
                showSearch
                allowClear
                loading={optionsLoading}
                placeholder={optionsLoading ? '模型候选加载中…' : '选择模型'}
                optionFilterProp="label"
                options={modelOptions.map((name) => ({ value: name, label: name }))}
                notFoundContent={optionsLoading ? '加载中…' : '暂无模型候选'}
              />
            </Form.Item>
            {optionsError && (
              <Alert
                type="warning"
                showIcon
                title="模型候选加载失败"
                description={optionsError}
                action={<Button size="small" onClick={() => void loadModelOptions()}>重试</Button>}
              />
            )}
            {!optionsLoading && !optionsError && modelOptions.length === 0 && (
              <Alert
                type="info"
                showIcon
                title="当前模型候选为空（来自 /api/billing/ops/model-options）"
                description="请先在模型管理配置模型或在定价管理中配置模型倍率；本页不提供硬编码模型列表，也不允许自由输入不存在的模型名。"
              />
            )}

            <div className="cq-ops-form-grid">
              {BUCKETS.map((bucket) => (
                <Form.Item key={bucket.key} label={bucket.label} name={bucket.key}>
                  <InputNumber min={0} precision={0} style={{ width: '100%' }} />
                </Form.Item>
              ))}
            </div>
            <div className="cq-ops-row">
              <Button
                type="primary"
                icon={<CalculatorOutlined />}
                loading={loading}
                disabled={modelOptions.length === 0}
                onClick={() => void handleSimulate()}
              >
                试算（dry-run）
              </Button>
              <Button onClick={handleReset} disabled={loading}>重置</Button>
              {modelOptions.length === 0 && !optionsLoading && (
                <span className="cq-ops-muted">无模型候选时不可试算</span>
              )}
            </div>
          </Form>
          <div className="cq-ops-form-hint">
            试算接口（POST /api/billing/ops/simulate）当前仅接受模型与 5 个 Token 分桶参数；资源项计费试算、成本与毛利计算待后端能力与口径确认后接入。
          </div>
        </DetailPanel>

        <div className="cq-ops-stack">
          {error && (
            <Alert type="warning" showIcon title="暂无法试算" description={error} />
          )}

          {!result && !error && !loading && (
            <DetailPanel title="试算结果">
              <div className="cq-ops-state-block">
                <strong>尚未试算</strong>
                <span>在左侧选择模型并填写 Token 参数后点击「试算（dry-run）」。未发布生效价格版本时会明确提示暂不可用，不显示假结果。</span>
              </div>
            </DetailPanel>
          )}

          {loading && (
            <DetailPanel title="试算结果">
              <div className="cq-ops-muted">正在计算 dry-run 试算结果…</div>
            </DetailPanel>
          )}

          {available && result && (
            <>
              <DetailPanel
                title="试算结果"
                extra={<Tag color="green">dry-run · 未写账务</Tag>}
              >
                <Descriptions
                  bordered
                  size="small"
                  column={1}
                  items={[
                    {
                      key: 'pricing',
                      label: '命中价格版本',
                      children: (
                        <Space size={6} wrap>
                          <span>v{result.version_no ?? resultVersion?.version_no ?? '—'}</span>
                          <span className="cq-ops-code">{result.pricing_version_id || '—'}</span>
                          {resultMatchesActive && <Tag color="blue">当前生效</Tag>}
                        </Space>
                      ),
                    },
                    { key: 'model', label: '模型', children: result.model || '—' },
                    {
                      key: 'normalized',
                      label: '加权 Token 合计（normalized_tokens）',
                      children: result.normalized_tokens !== undefined
                        ? formatNumber(result.normalized_tokens)
                        : '—',
                    },
                    {
                      key: 'rounding',
                      label: '舍入方式',
                      children: ROUNDING_LABEL[result.rounding_mode ?? '']
                        ?? result.rounding_mode
                        ?? '—',
                    },
                    {
                      key: 'credits',
                      label: '预计积分消耗（后端试算值）',
                      children: (
                        <div className="cq-ops-stack-tight">
                          <span className="cq-ops-num">
                            {result.estimated_credits_micro !== undefined
                              ? `${result.estimated_credits_micro}`
                              : '—'}
                            <span className="cq-ops-unit-hint">
                              （字段 estimated_credits_micro）
                            </span>
                          </span>
                        </div>
                      ),
                    },
                    {
                      key: 'writes',
                      label: '账务影响',
                      children: result.writes_ledger === false || result.dry_run === true
                        ? '无（不写账务、不产生流水、不预扣、不改余额）'
                        : '—',
                    },
                  ]}
                />
                <div className="cq-ops-inline-notice" style={{ marginTop: 12 }}>
                  <strong>单位口径说明：</strong>后端试算返回字段名为{' '}
                  <span className="cq-ops-code">estimated_credits_micro</span>，且按整数返回；
                  与前端「1 积分 = 1,000,000 micro」展示口径的换算关系尚未经业务确认，
                  本页保留后端原始返回值，不做二次积分换算。
                </div>
                <div className="cq-ops-form-hint">
                  成本 / 毛利：当前试算接口未返回成本、毛利字段，且成本口径未确认，本页不展示成本与毛利。
                </div>
              </DetailPanel>

              <DetailPanel
                title="计算过程（口径说明）"
                description="以下步骤依据后端试算实现整理，并仅使用接口返回字段与本次提交参数；不是后端返回的逐步执行轨迹。"
              >
                <div className="cq-ops-stack">
                  <div className="cq-ops-section-title">第 1 步 · 输入 Token 与模型倍率</div>
                  <Table<BucketRow>
                    rowKey="key"
                    size="small"
                    pagination={false}
                    columns={bucketColumns}
                    dataSource={bucketRows}
                    scroll={{ x: 700 }}
                  />
                  <div className="cq-ops-section-title">第 2 步 · 加权 Token 合计</div>
                  <div className="cq-ops-inline-notice">
                    后端返回 normalized_tokens ={' '}
                    <strong>
                      {result.normalized_tokens !== undefined
                        ? formatNumber(result.normalized_tokens)
                        : '—'}
                    </strong>
                    （各分桶加权 Token 之和，字段 token_breakdown 为各分桶结果）。
                  </div>
                  <div className="cq-ops-section-title">第 3 步 · 兑换与舍入</div>
                  <div className="cq-ops-inline-notice">
                    按命中价格版本 v{result.version_no ?? resultVersion?.version_no ?? '—'}
                    {baseForFormula ? `（基础兑换比例 ${baseForFormula} Token / 积分）` : '（基础兑换比例未在本次返回中提供）'}
                    ，舍入方式 {ROUNDING_LABEL[result.rounding_mode ?? ''] ?? result.rounding_mode ?? '—'}：
                    <div style={{ marginTop: 4 }}>
                      加权 Token 合计 ÷ 基础兑换比例 → 按舍入方式取整 →{' '}
                      <strong>
                        {result.estimated_credits_micro !== undefined
                          ? result.estimated_credits_micro
                          : '—'}
                      </strong>
                      （字段 estimated_credits_micro，口径待确认）。
                    </div>
                  </div>
                  <div className="cq-ops-form-hint">
                    由于试算接口未返回基础兑换比例字段，第 3 步的比例数值取自当前生效版本列表（与结果 pricing_version_id 一致时才展示）；若数据不一致则不展示比例。
                  </div>
                </div>
              </DetailPanel>

              {result.multipliers && Object.keys(result.multipliers).length > 0 && (
                <DetailPanel title="模型倍率（后端返回）">
                  <Descriptions
                    bordered
                    size="small"
                    column={2}
                    items={BUCKETS.map((bucket) => ({
                      key: bucket.key,
                      label: bucket.multiplierLabel,
                      children: result.multipliers?.[bucket.key] !== undefined
                        ? String(result.multipliers?.[bucket.key])
                        : '—',
                    }))}
                  />
                </DetailPanel>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
