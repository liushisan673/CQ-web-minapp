import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Checkbox, Descriptions, Input, InputNumber, Modal, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ExportOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type CreditAdjustResult,
  type ReconciliationBatch,
  type ReconciliationDiff,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import OperationHistory, { type OperationHistoryItem } from '../../components/common/OperationHistory'
import PageHeader from '../../components/common/PageHeader'
import RelatedLinks from '../../components/common/RelatedLinks'
import SummaryStrip from '../../components/common/SummaryStrip'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatCentsToYuan, formatCredits, formatCreditsUnit, formatDateTime } from '../../utils/format'
import { opsLink, rememberListQuery, listBackLink } from '../../utils/links'
import {
  BILLING_ORDER_STATUS_MAP,
  BILLING_PAYMENT_STATUS_MAP,
  BILLING_TX_TYPE_MAP,
  RECONCILIATION_STATUS_MAP,
  RECON_DIFF_STATUS_MAP,
  RECON_DIFF_TYPE_MAP,
  RECON_RESOLUTION_TYPE_MAP,
  statusLabel,
} from '../../utils/statusMaps'

const DIFF_TYPE_COLOR: Record<string, string> = {
  amount_mismatch: 'orange',
  missing_transaction: 'red',
  missing_order: 'red',
  status_mismatch: 'gold',
  missing_in_external: 'purple',
}

const RECON_LIST_SCOPE = 'billing-reconciliation'

type CreateState = { batch_no: string; reason: string; error: string | null }

type ImportState = {
  mode: 'new' | 'existing'
  reconciliation_id: string
  batch_no: string
  source: string
  format: 'json' | 'csv'
  text: string
  note: string
  include_missing_local: boolean
  reason: string
  error: string | null
}

const IMPORT_SOURCE_OPTIONS = [
  { value: 'wechat_mock', label: '微信支付（测试替身/微信）' },
  { value: 'alipay_mock', label: '支付宝（测试替身/支付宝）' },
  { value: 'wechat_web', label: '微信支付（Web）' },
  { value: 'wechat_miniapp', label: '微信支付（小程序）' },
  { value: 'alipay_web', label: '支付宝（Web）' },
  { value: 'bank', label: '对公/银行流水' },
  { value: 'external', label: '其他外部账单' },
]

const IMPORT_SAMPLE_JSON = JSON.stringify([
  {
    out_trade_no: 'CQ20260101000000XXXXXXXX',
    trade_no: '4200000000000000000000000000',
    amount_cents: 1000,
    status: 'success',
  },
], null, 2)

const IMPORT_SAMPLE_CSV = [
  'out_trade_no,trade_no,amount_cents,status',
  'CQ20260101000000XXXXXXXX,4200000000000000000000000000,1000,success',
].join('\n')

type ResolveState = {
  diff: ReconciliationDiff
  resolution: 'mark_resolved' | 'manual_adjust'
  adjust_type: 'grant' | 'deduct'
  credits: number
  note: string
  reason: string
  error: string | null
}

const KNOWN_DIFF_KEY_LABELS: Record<string, string> = {
  amount_cents: '金额',
  status: '状态',
  external_status: '外部账单状态',
  order_status: '本地订单状态',
  transaction_status: '本地交易状态',
  order_amount_cents: '订单金额',
  out_trade_no: '商户单号',
  trade_no: '渠道交易号',
  source: '数据来源',
  transaction_id: '交易 ID',
  channel: '渠道',
}

function structuredValue(key: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (key === 'amount_cents' || key === 'order_amount_cents') {
    const num = Number(value)
    if (Number.isFinite(num)) return `${formatCentsToYuan(num)}（${num} 分）`
  }
  if (key === 'order_status') return statusLabel(BILLING_ORDER_STATUS_MAP, String(value))
  if (key === 'transaction_status') return statusLabel(BILLING_PAYMENT_STATUS_MAP, String(value))
  if (key === 'source') return value === 'external' ? '外部账单' : value === 'local' ? '本地记录' : String(value)
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function structuredEntries(obj: Record<string, unknown> | null | undefined): Array<{ label: string; value: string }> {
  if (!obj) return []
  const entries: Array<{ label: string; value: string }> = []
  for (const [key, value] of Object.entries(obj)) {
    if (value === null || value === undefined || value === '') continue
    const label = KNOWN_DIFF_KEY_LABELS[key]
    if (label) entries.push({ label, value: structuredValue(key, value) })
    else entries.push({ label: `未识别字段 ${key}`, value: structuredValue(key, value) })
  }
  return entries
}

function parseResolution(raw?: string): {
  typeLabel: string
  note: string
  adjustText: string
  raw: string
} | null {
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as {
      type?: string
      note?: string
      adjust?: CreditAdjustResult | null
    }
    const typeLabel = parsed.type
      ? statusLabel(RECON_RESOLUTION_TYPE_MAP, parsed.type)
      : '未知处置方式'
    const adjust = parsed.adjust
    let adjustText = ''
    if (adjust) {
      const parts: string[] = []
      parts.push(`调整状态：${adjust.status || '—'}`)
      if (adjust.detail) parts.push(`说明：${adjust.detail}`)
      if (adjust.amount_micro !== undefined) parts.push(`调整积分：${formatCreditsUnit(adjust.amount_micro)}`)
      if (adjust.lot_id) parts.push(`批次 ID：${adjust.lot_id}`)
      if (adjust.available_micro !== undefined) parts.push(`调整后可用：${formatCreditsUnit(adjust.available_micro)}`)
      adjustText = parts.join('；')
    }
    return { typeLabel, note: parsed.note || '', adjustText, raw }
  } catch {
    return { typeLabel: '未知处置方式（原始值不可解析）', note: raw.slice(0, 120), adjustText: '', raw }
  }
}

function DiffValueBlock({ data, emptyText }: { data: Record<string, unknown> | null | undefined; emptyText: string }) {
  const entries = structuredEntries(data)
  return (
    <div className="cq-ops-stack-tight">
      {entries.length === 0 ? (
        <span className="cq-ops-muted">{emptyText}</span>
      ) : (
        <div className="cq-ops-diff-summary">
          {entries.map((entry) => (
            <div className="cq-ops-diff-summary-item" key={entry.label}>
              <span className="cq-ops-diff-summary-label">{entry.label}</span>
              <span className="cq-ops-diff-summary-value">{entry.value}</span>
            </div>
          ))}
        </div>
      )}
      {entries.some((entry) => entry.label.startsWith('未识别字段')) && (
        <details>
          <summary className="cq-ops-muted">查看原始字段数据</summary>
          <pre className="cq-ops-code">{JSON.stringify(data ?? {}, null, 2)}</pre>
        </details>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ 列表
export default function BillingReconciliationPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.reconciliation.manage')
  const url = useUrlQuery()

  const statusFilter = url.get('status', '')
  const sourceFilter = url.get('source', '')
  const diffFilter = url.get('diff', '')
  const keyword = url.get('q', '')
  const page = Math.max(1, url.getNumber('page', 1))

  const [allItems, setAllItems] = useState<ReconciliationBatch[]>([])
  const [total, setTotal] = useState(0)
  const [loadedAll, setLoadedAll] = useState(false)
  const [loadedCount, setLoadedCount] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [createState, setCreateState] = useState<CreateState | null>(null)
  const [creating, setCreating] = useState(false)
  const [importState, setImportState] = useState<ImportState | null>(null)
  const [importing, setImporting] = useState(false)
  const pageSize = 20

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const collected: ReconciliationBatch[] = []
      let serverTotal = 0
      let complete = false
      for (let nextPage = 1; nextPage <= 50; nextPage += 1) {
        const res = await billingOpsApi.listReconciliations({ page: nextPage, page_size: 100 })
        collected.push(...(res.items ?? []))
        serverTotal = res.total ?? collected.length
        if ((res.items ?? []).length < 100 || collected.length >= serverTotal) {
          complete = true
          break
        }
      }
      setAllItems(collected)
      setTotal(serverTotal)
      setLoadedAll(complete)
      setLoadedCount(collected.length)
    } catch (err) {
      setError(errorMessage(err, '对账批次加载失败'))
      setAllItems([])
      setTotal(0)
      setLoadedAll(false)
      setLoadedCount(0)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])
  useEffect(() => { rememberListQuery(RECON_LIST_SCOPE, url.query) }, [url.query])

  const sourceOptions = useMemo(() => {
    const set = new Set<string>()
    for (const item of allItems) if (item.source) set.add(item.source)
    return [...set].sort().map((value) => ({ value, label: value }))
  }, [allItems])

  const filtered = useMemo(() => {
    const q = keyword.trim().toLowerCase()
    return allItems.filter((item) => {
      if (statusFilter && item.status !== statusFilter) return false
      if (sourceFilter && item.source !== sourceFilter) return false
      if (diffFilter === 'has' && item.diff_count <= 0) return false
      if (diffFilter === 'none' && item.diff_count > 0) return false
      if (q && !item.batch_no.toLowerCase().includes(q) && !item.reconciliation_id.toLowerCase().includes(q)) {
        return false
      }
      return true
    })
  }, [allItems, statusFilter, sourceFilter, diffFilter, keyword])

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize))
  useEffect(() => {
    if (page > totalPages) url.setParams({ page: totalPages > 1 ? totalPages : undefined })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, totalPages])

  const paged = useMemo(() => {
    const start = (page - 1) * pageSize
    return filtered.slice(start, start + pageSize)
  }, [filtered, page])

  const summary = useMemo(() => {
    const open = allItems.filter((item) => item.status === 'open').length
    const closed = allItems.filter((item) => item.status === 'closed').length
    const hasDiff = allItems.filter((item) => item.diff_count > 0).length
    const pending = allItems.filter((item) => item.status === 'open' && item.diff_count > 0).length
    return { open, closed, hasDiff, pending }
  }, [allItems])

  function resetFilters() {
    url.setParams({ status: undefined, source: undefined, diff: undefined, q: undefined, page: undefined })
  }

  async function submitCreate() {
    if (!createState) return
    const reason = createState.reason.trim()
    if (!reason) {
      setCreateState({ ...createState, error: '请填写操作原因（将记入计费审计）' })
      return
    }
    setCreating(true)
    setCreateState({ ...createState, error: null })
    try {
      const res = await billingOpsApi.createReconciliation(
        { batch_no: createState.batch_no.trim() || undefined },
        reason,
      )
      message.success(`对账批次已创建：${res.batch_no}，正在进入批次详情`)
      setCreateState(null)
      navigate(`/billing/reconciliation/${encodeURIComponent(res.reconciliation_id)}`)
    } catch (err) {
      setCreateState((prev) => (prev ? { ...prev, error: errorMessage(err, '创建对账批次失败') } : prev))
    } finally {
      setCreating(false)
    }
  }

  function openImport() {
    setImportState({
      mode: 'new',
      reconciliation_id: '',
      batch_no: '',
      source: 'wechat_mock',
      format: 'json',
      text: '',
      note: '',
      include_missing_local: false,
      reason: '',
      error: null,
    })
  }

  function fillImportSample() {
    if (!importState) return
    setImportState({
      ...importState,
      text: importState.format === 'csv' ? IMPORT_SAMPLE_CSV : IMPORT_SAMPLE_JSON,
    })
  }

  async function submitImport() {
    if (!importState) return
    const reason = importState.reason.trim()
    if (!reason) {
      setImportState({ ...importState, error: '请填写操作原因（将记入计费审计）' })
      return
    }
    if (importState.mode === 'existing' && !importState.reconciliation_id) {
      setImportState({ ...importState, error: '请选择要导入的目标批次' })
      return
    }
    const text = importState.text.trim()
    if (!text) {
      setImportState({ ...importState, error: '请粘贴外部账单内容（JSON 或 CSV）' })
      return
    }
    let rows: Array<Record<string, unknown>> | undefined
    if (importState.format === 'json') {
      try {
        const parsed = JSON.parse(text)
        if (!Array.isArray(parsed)) {
          setImportState({ ...importState, error: 'JSON 内容需为数组（[{...}]）' })
          return
        }
        if (parsed.some((item) => !item || typeof item !== 'object' || Array.isArray(item))) {
          setImportState({ ...importState, error: 'JSON 数组每一项都必须为对象' })
          return
        }
        rows = parsed as Array<Record<string, unknown>>
      } catch {
        setImportState({ ...importState, error: 'JSON 内容解析失败（本地格式检查未通过，非后端校验）' })
        return
      }
    }
    setImporting(true)
    setImportState({ ...importState, error: null })
    try {
      const res = await billingOpsApi.reconciliationImport({
        ...(importState.mode === 'existing'
          ? { reconciliation_id: importState.reconciliation_id }
          : { batch_no: importState.batch_no.trim() || undefined }),
        source: importState.source,
        format: importState.format,
        ...(importState.format === 'json' ? { rows } : { text }),
        note: importState.note.trim(),
        include_missing_local: importState.include_missing_local,
      }, reason)
      message.success(
        `导入 ${res.imported_count} 行：后端核对匹配 ${res.matched_count} 行，新增差异 ${res.new_diffs} 条（差异只登记不改账）`,
      )
      setImportState(null)
      navigate(`/billing/reconciliation/${encodeURIComponent(res.reconciliation_id)}`)
    } catch (err) {
      setImportState((prev) => (prev ? { ...prev, error: errorMessage(err, '导入外部账单失败') } : prev))
    } finally {
      setImporting(false)
    }
  }

  const columns: ColumnsType<ReconciliationBatch> = [
    {
      title: '批次',
      key: 'batch',
      width: 280,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.batch_no}</span>
          <span className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.reconciliation_id}</span>
          </span>
        </div>
      ),
    },
    {
      title: '对账来源',
      dataIndex: 'source',
      key: 'source',
      width: 130,
      render: (value: string) => value || '—',
    },
    {
      title: '状态',
      key: 'status',
      width: 100,
      render: (_, record) => (
        <Tag color={record.status === 'closed' ? 'default' : 'processing'}>
          {statusLabel(RECONCILIATION_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '导入 / 匹配 / 差异',
      key: 'counts',
      width: 180,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-num">
            导入 {record.imported_count} · 匹配 {record.matched_count} · 差异 {record.diff_count}
          </span>
          {record.status === 'open' && record.diff_count > 0 && (
            <span className="cq-ops-inline-muted">存在差异，需处置后关闭（差异数含已处置项）</span>
          )}
        </div>
      ),
    },
    {
      title: '创建人 / 创建时间',
      key: 'created',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{record.created_by || '—'}</span>
          <span className="cq-ops-inline-muted">{formatDateTime(record.created_at)}</span>
        </div>
      ),
    },
    {
      title: '关闭时间',
      key: 'closed_at',
      width: 170,
      render: (_, record) => formatDateTime(record.closed_at),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, record) => (
        <Button
          size="small"
          onClick={() => navigate(`/billing/reconciliation/${encodeURIComponent(record.reconciliation_id)}`)}
        >
          查看详情
        </Button>
      ),
    },
  ]

  const openBatches = useMemo(
    () => allItems.filter((item) => item.status === 'open'),
    [allItems],
  )

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="对账管理"
        description="内部对账与外部账单导入：建批次 → 导入/核对 → 差异登记 → 差异处置 → 关闭批次。差异只登记不改账，人工补发/扣除走受控账务调整并写入计费审计。"
        actions={(
          <>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
            <Tooltip title="后端未提供对账结果导出接口，暂未开通导出（接口缺口）">
              <span>
                <Button icon={<ExportOutlined />} disabled>导出对账结果（暂未开通）</Button>
              </span>
            </Tooltip>
            <Tooltip title={canManage ? '测试版外部账单导入（JSON/CSV），差异只登记不改账' : '缺少 billing.reconciliation.manage 权限'}>
              <span>
                <Button disabled={!canManage} onClick={openImport}>导入外部账单</Button>
              </span>
            </Tooltip>
            {canManage && (
              <Button
                type="primary"
                onClick={() => setCreateState({ batch_no: '', reason: '', error: null })}
              >
                新建对账批次
              </Button>
            )}
          </>
        )}
      />

      <Alert
        type="info"
        showIcon
        title="外部账单导入（测试版，格式待财务确认后调整）"
        description="支持粘贴 JSON 数组或 CSV 文本导入外部对账单，由后端与本地订单/成功支付交易逐笔核对并登记差异：missing_order（外部有本地无）、missing_transaction（订单已支付但缺成功交易）、amount_mismatch（金额不一致）、status_mismatch（状态不一致）、missing_in_external（勾选完整账单时登记本地成功交易外部缺失）。当前无导入预览接口，导入即提交；差异只登记不改账，需按实际状态处置后关闭批次。"
      />

      <SummaryStrip
        loading={loading && allItems.length === 0}
        items={[
          {
            key: 'total',
            label: '批次数量',
            value: loading && allItems.length === 0 ? undefined : total,
            hint: loadedAll ? `已加载全部 ${loadedCount} 个批次` : `已加载 ${loadedCount} / ${total} 个批次`,
            tone: 'primary',
            definition: '后端对账批次总数；当前列表接口不支持筛选统计，摘要基于已加载的批次（分页拉全）',
          },
          {
            key: 'open',
            label: '进行中',
            value: loading && allItems.length === 0 ? undefined : summary.open,
            hint: 'status = open',
            tone: summary.open > 0 ? 'warning' : 'default',
            active: statusFilter === 'open',
            definition: '已加载批次中 status=open 的数量，点击筛选',
            onClick: () => url.setParams({ status: statusFilter === 'open' ? undefined : 'open', page: undefined }),
          },
          {
            key: 'closed',
            label: '已关闭',
            value: loading && allItems.length === 0 ? undefined : summary.closed,
            hint: 'status = closed',
            tone: 'success',
            active: statusFilter === 'closed',
            definition: '已加载批次中 status=closed 的数量，点击筛选',
            onClick: () => url.setParams({ status: statusFilter === 'closed' ? undefined : 'closed', page: undefined }),
          },
          {
            key: 'has_diff',
            label: '存在差异批次',
            value: loading && allItems.length === 0 ? undefined : summary.hasDiff,
            hint: 'diff_count > 0',
            tone: summary.hasDiff > 0 ? 'warning' : 'default',
            active: diffFilter === 'has',
            definition: '已加载批次中 diff_count > 0 的批次数，点击筛选',
            onClick: () => url.setParams({ diff: diffFilter === 'has' ? undefined : 'has', page: undefined }),
          },
          {
            key: 'pending',
            label: '待处理（进行中且有差异）',
            value: loading && allItems.length === 0 ? undefined : summary.pending,
            hint: 'status=open 且 diff_count>0',
            tone: summary.pending > 0 ? 'danger' : 'default',
            definition: '已加载批次中 status=open 且 diff_count>0 的数量；后端无单独“待处置差异数”字段，此值为真实字段组合',
          },
        ]}
      />

      <div className="cq-ops-inline-notice">
        后端对账批次列表接口（<span className="cq-ops-code">GET /api/billing/ops/reconciliation</span>）当前仅支持分页，不支持状态/来源/批次号/时间/差异状态筛选。
        为便于运营查找，本页分页拉取全部批次后在前端按以下条件过滤（<strong>数据范围 = 已加载的全部批次</strong>），筛选条件同步到 URL；
        后端无“成功/失败”批次状态，仅有 open / closed，本页不虚构成功/失败摘要。
      </div>

      <FilterBar actions={<Button onClick={resetFilters}>重置筛选</Button>}>
        <FilterField label="批次号 / 批次 ID" grow>
          <Input
            allowClear
            placeholder="按批次号或批次 ID 搜索"
            value={keyword}
            onChange={(event) => url.setParams({ q: event.target.value || undefined, page: undefined })}
          />
        </FilterField>
        <FilterField label="批次状态">
          <Select
            allowClear
            style={{ width: 140 }}
            placeholder="全部状态"
            value={statusFilter || undefined}
            options={[
              { value: 'open', label: '进行中' },
              { value: 'closed', label: '已关闭' },
            ]}
            onChange={(value) => url.setParams({ status: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="对账来源">
          <Select
            allowClear
            style={{ width: 170 }}
            placeholder="全部来源"
            value={sourceFilter || undefined}
            options={sourceOptions}
            onChange={(value) => url.setParams({ source: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="差异">
          <Select
            allowClear
            style={{ width: 150 }}
            placeholder="全部"
            value={diffFilter || undefined}
            options={[
              { value: 'has', label: '存在差异' },
              { value: 'none', label: '无差异' },
            ]}
            onChange={(value) => url.setParams({ diff: value, page: undefined })}
          />
        </FilterField>
      </FilterBar>

      {!loadedAll && !loading && allItems.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`数据未全部加载：已加载 ${loadedCount} / ${total} 个批次`}
          description="摘要与前端筛选仅覆盖已加载批次，结果可能不完整；请刷新重试。"
        />
      )}

      {error && (
        <Alert
          type="error"
          showIcon
          title={error}
          action={<Button size="small" onClick={() => void load()}>重试</Button>}
        />
      )}

      <Table<ReconciliationBatch>
        rowKey="reconciliation_id"
        loading={loading}
        columns={columns}
        dataSource={paged}
        scroll={{ x: 1180 }}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>{allItems.length === 0 ? '暂无对账批次' : '没有符合条件的对账批次'}</strong>
              <span>
                {allItems.length === 0
                  ? '点击右上角「新建对账批次」或「导入外部账单」开始对账。'
                  : '调整筛选条件或重置筛选后重试。'}
              </span>
            </div>
          ),
        }}
        pagination={{
          current: Math.min(page, totalPages),
          pageSize,
          total: filtered.length,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 个对账批次（已加载范围内）`,
          onChange: (next) => url.setParams({ page: next > 1 ? next : undefined }),
        }}
      />

      <Modal
        open={Boolean(createState)}
        title="新建对账批次"
        okText="创建批次并进入详情"
        cancelText="取消"
        confirmLoading={creating}
        onCancel={() => { if (!creating) setCreateState(null) }}
        onOk={() => void submitCreate()}
        destroyOnHidden
      >
        {createState && (
          <div className="cq-ops-stack">
            {createState.error && <Alert type="error" showIcon title={createState.error} />}
            <Alert
              type="info"
              showIcon
              title="新建后进入批次详情页，可在详情页执行核对、导入或关闭批次。"
            />
            <div>
              <div className="cq-ops-muted">批次号（可选，留空由后端生成，需唯一）</div>
              <Input
                value={createState.batch_no}
                maxLength={64}
                placeholder="如 REC20261229-01"
                onChange={(event) => setCreateState({ ...createState, batch_no: event.target.value })}
              />
            </div>
            <div>
              <div className="cq-ops-muted">操作原因（必填，将记入计费审计）</div>
              <Input.TextArea
                rows={2}
                maxLength={500}
                value={createState.reason}
                placeholder="例如：2026-12 月度内部对账"
                onChange={(event) => setCreateState({ ...createState, reason: event.target.value })}
              />
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(importState)}
        title="导入外部账单（测试版）"
        okText="提交导入"
        cancelText="取消"
        confirmLoading={importing}
        onCancel={() => { if (!importing) setImportState(null) }}
        onOk={() => void submitImport()}
        width={700}
        destroyOnHidden
      >
        {importState && (
          <div className="cq-ops-stack">
            {importState.error && <Alert type="error" showIcon title={importState.error} />}
            <Alert
              type="warning"
              showIcon
              title="导入只登记差异、不自动改账；无后端预览接口"
              description="当前后端不提供导入预览接口：提交即由后端导入并核对。本地仅对 JSON 做基础数组/对象格式检查，不等于后端校验，也不代表对账成功。真实财务口径与导入格式待确认后可能调整。"
              action={(
                <Button size="small" onClick={fillImportSample}>填入格式示例</Button>
              )}
            />
            <Space size={8} wrap>
              <div className="cq-ops-filter-item">
                <div className="cq-ops-muted">目标</div>
                <Select
                  style={{ width: 220 }}
                  value={importState.mode}
                  options={[
                    { value: 'new', label: '新建对账批次' },
                    { value: 'existing', label: '导入到已有进行中批次' },
                  ]}
                  onChange={(value) => setImportState({
                    ...importState,
                    mode: value,
                    reconciliation_id: '',
                  })}
                />
              </div>
              {importState.mode === 'new' ? (
                <div className="cq-ops-filter-item">
                  <div className="cq-ops-muted">批次号（可选，留空自动生成）</div>
                  <Input
                    style={{ width: 220 }}
                    value={importState.batch_no}
                    maxLength={64}
                    placeholder="如 REC20261229-IMP"
                    onChange={(event) => setImportState({ ...importState, batch_no: event.target.value })}
                  />
                </div>
              ) : (
                <div className="cq-ops-filter-item">
                  <div className="cq-ops-muted">目标批次（仅进行中）</div>
                  <Select
                    style={{ width: 300 }}
                    value={importState.reconciliation_id || undefined}
                    placeholder={openBatches.length === 0 ? '暂无进行中批次' : '选择批次'}
                    options={openBatches.map((item) => ({
                      value: item.reconciliation_id,
                      label: `${item.batch_no}（匹配 ${item.matched_count} / 差异 ${item.diff_count}）`,
                    }))}
                    onChange={(value) => setImportState({ ...importState, reconciliation_id: value })}
                  />
                </div>
              )}
            </Space>
            <Space size={8} wrap>
              <div className="cq-ops-filter-item">
                <div className="cq-ops-muted">账单来源</div>
                <Select
                  style={{ width: 220 }}
                  value={importState.source}
                  options={IMPORT_SOURCE_OPTIONS}
                  onChange={(value) => setImportState({ ...importState, source: value })}
                />
              </div>
              <div className="cq-ops-filter-item">
                <div className="cq-ops-muted">内容格式</div>
                <Select
                  style={{ width: 160 }}
                  value={importState.format}
                  options={[
                    { value: 'json', label: 'JSON 数组' },
                    { value: 'csv', label: 'CSV（首行表头）' },
                  ]}
                  onChange={(value) => setImportState({ ...importState, format: value, text: '' })}
                />
              </div>
            </Space>
            <div>
              <div className="cq-ops-muted">
                {importState.format === 'csv'
                  ? 'CSV 内容（表头：out_trade_no,trade_no,amount_cents,status，可选 transaction_id/order_id/channel/paid_at）'
                  : 'JSON 数组（字段：out_trade_no / order_id / trade_no / transaction_id / amount_cents / status 等）'}
              </div>
              <Input.TextArea
                rows={8}
                value={importState.text}
                onChange={(event) => setImportState({ ...importState, text: event.target.value })}
                placeholder={importState.format === 'csv'
                  ? IMPORT_SAMPLE_CSV
                  : IMPORT_SAMPLE_JSON}
              />
            </div>
            <Checkbox
              checked={importState.include_missing_local}
              onChange={(event) => setImportState({
                ...importState,
                include_missing_local: Boolean(event.target.checked),
              })}
            >
              同时登记「本地成功交易但外部账单未提供」差异（missing_in_external，仅导入完整账单时勾选，分批导入会产生误报）
            </Checkbox>
            <div>
              <div className="cq-ops-muted">备注（可选，写入批次摘要）</div>
              <Input
                maxLength={200}
                value={importState.note}
                placeholder="例如：2026-12 微信账单导出文件"
                onChange={(event) => setImportState({ ...importState, note: event.target.value })}
              />
            </div>
            <div>
              <div className="cq-ops-muted">操作原因（必填，将记入计费审计）</div>
              <Input.TextArea
                rows={2}
                maxLength={500}
                value={importState.reason}
                placeholder="例如：导入外部对账单核对差异"
                onChange={(event) => setImportState({ ...importState, reason: event.target.value })}
              />
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}

// ------------------------------------------------------------------ 批次详情
export function BillingReconciliationDetailPage({ reconciliationId }: { reconciliationId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.reconciliation.manage')
  const url = useUrlQuery()
  const diffStatusFilter = url.get('diff_status', '')

  const [batch, setBatch] = useState<ReconciliationBatch | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [diffs, setDiffs] = useState<ReconciliationDiff[]>([])
  const [diffsTotal, setDiffsTotal] = useState(0)
  const [diffsComplete, setDiffsComplete] = useState(false)
  const [diffsLoading, setDiffsLoading] = useState(false)
  const [diffsError, setDiffsError] = useState<string | null>(null)

  const [resolveState, setResolveState] = useState<ResolveState | null>(null)
  const [resolving, setResolving] = useState(false)
  const [resolveFeedback, setResolveFeedback] = useState<{
    diffId: string
    status: string
    resolution: string
    adjust: CreditAdjustResult | null
    at: string
  } | null>(null)

  const loadBatch = useCallback(async () => {
    if (!reconciliationId) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.getReconciliation(reconciliationId)
      setBatch(res.batch)
    } catch (err) {
      setError(errorMessage(err, '对账批次详情加载失败'))
      setBatch(null)
    } finally {
      setLoading(false)
    }
  }, [reconciliationId])

  const loadDiffs = useCallback(async () => {
    if (!reconciliationId) return
    setDiffsLoading(true)
    setDiffsError(null)
    try {
      const collected: ReconciliationDiff[] = []
      let serverTotal = 0
      let complete = false
      for (let nextPage = 1; nextPage <= 50; nextPage += 1) {
        const res = await billingOpsApi.listDiffs(reconciliationId, { page: nextPage, page_size: 100 })
        collected.push(...(res.items ?? []))
        serverTotal = res.total ?? collected.length
        if ((res.items ?? []).length < 100 || collected.length >= serverTotal) {
          complete = true
          break
        }
      }
      setDiffs(collected)
      setDiffsTotal(serverTotal)
      setDiffsComplete(complete)
    } catch (err) {
      setDiffsError(errorMessage(err, '差异列表加载失败'))
      setDiffs([])
      setDiffsTotal(0)
      setDiffsComplete(false)
    } finally {
      setDiffsLoading(false)
    }
  }, [reconciliationId])

  const refreshAll = useCallback(async () => {
    await Promise.all([loadBatch(), loadDiffs()])
  }, [loadBatch, loadDiffs])

  useEffect(() => {
    void refreshAll()
  }, [refreshAll])

  const openDiffs = useMemo(() => diffs.filter((item) => item.status === 'open').length, [diffs])
  const filteredDiffs = useMemo(() => {
    if (!diffStatusFilter) return diffs
    return diffs.filter((item) => item.status === diffStatusFilter)
  }, [diffs, diffStatusFilter])

  async function handleRun(reason: string) {
    try {
      const res = await billingOpsApi.runReconciliation(reconciliationId, reason)
      message.success(`核对完成：匹配 ${res.matched_count} 笔，差异 ${res.diff_count} 笔`)
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '执行核对失败'))
      throw err
    }
  }

  async function handleClose(reason: string) {
    try {
      await billingOpsApi.closeReconciliation(reconciliationId, reason)
      message.success('对账批次已关闭')
      await refreshAll()
    } catch (err) {
      message.error(errorMessage(err, '关闭批次失败'))
      throw err
    }
  }

  function openResolve(diff: ReconciliationDiff) {
    setResolveState({
      diff,
      resolution: 'mark_resolved',
      adjust_type: 'grant',
      credits: 0,
      note: '',
      reason: '',
      error: null,
    })
  }

  async function submitResolve() {
    if (!resolveState) return
    const reason = resolveState.reason.trim()
    if (!reason) {
      setResolveState({ ...resolveState, error: '请填写操作原因（将记入计费审计）' })
      return
    }
    const amountMicro = Math.round(Number(resolveState.credits ?? 0) * 1_000_000)
    if (resolveState.resolution === 'manual_adjust' && amountMicro <= 0) {
      setResolveState({ ...resolveState, error: '人工调整需填写大于 0 的积分数量（支持小数积分）' })
      return
    }
    setResolving(true)
    setResolveState({ ...resolveState, error: null })
    try {
      const res = await billingOpsApi.resolveDiff(
        resolveState.diff.diff_id,
        {
          resolution: resolveState.resolution,
          ...(resolveState.resolution === 'manual_adjust'
            ? { adjust_type: resolveState.adjust_type, amount_micro: amountMicro }
            : {}),
          note: resolveState.note.trim(),
        },
        reason,
      )
      setResolveFeedback({
        diffId: res.diff_id,
        status: res.status,
        resolution: res.resolution,
        adjust: res.adjust,
        at: new Date().toISOString(),
      })
      if (res.adjust) {
        const adjustLabel = res.adjust.status === 'created'
          ? '人工调整已记账'
          : res.adjust.status === 'duplicate'
            ? '人工调整幂等重复，未重复记账'
            : `人工调整结果：${res.adjust.status}${res.adjust.detail ? `（${res.adjust.detail}）` : ''}`
        message.info(`${res.status === 'resolved' ? '差异已处置' : `差异处置结果：${res.status}`}；${adjustLabel}`)
      } else {
        message.success('差异已标记处置（未改账）')
      }
      setResolveState(null)
      await refreshAll()
    } catch (err) {
      setResolveState((prev) => (prev ? { ...prev, error: errorMessage(err, '差异处置失败') } : prev))
    } finally {
      setResolving(false)
    }
  }

  const summaryInfo = useMemo(() => {
    if (!batch) return null
    const summary = (batch.summary ?? {}) as Record<string, unknown>
    const imp = summary.import
    if (imp && typeof imp === 'object' && !Array.isArray(imp)) {
      const record = imp as Record<string, unknown>
      const known: Array<{ label: string; value: string }> = [
        { label: '导入行数（rows）', value: String(record.rows ?? '—') },
        { label: '导入匹配（matched）', value: String(record.matched ?? '—') },
        { label: '本次新增差异（new_diffs）', value: String(record.new_diffs ?? '—') },
        { label: '导入来源（source）', value: String(record.source ?? '—') },
        { label: '导入备注（note）', value: String(record.note || '—') },
      ]
      const otherKeys = Object.keys(record).filter((key) => !['rows', 'matched', 'new_diffs', 'source', 'note'].includes(key))
      const unknownKeys = Object.keys(summary).filter((key) => key !== 'import')
      return { known, raw: JSON.stringify(summary, null, 2), hasUnknown: otherKeys.length > 0 || unknownKeys.length > 0 }
    }
    return { known: [], raw: JSON.stringify(summary, null, 2), hasUnknown: Object.keys(summary).length > 0 }
  }, [batch])

  const resolutionHistory: OperationHistoryItem[] = useMemo(() => {
    return diffs
      .filter((item) => item.status === 'resolved')
      .map((item) => {
        const parsed = parseResolution(item.resolution)
        return {
          key: item.diff_id,
          time: item.updated_at,
          title: (
            <span>
              {statusLabel(RECON_DIFF_TYPE_MAP, item.diff_type, item.diff_type)} ·{' '}
              <span className="cq-ops-code">{item.order_id || '—'}</span>
            </span>
          ),
          description: (
            <div className="cq-ops-stack-tight">
              <span>处置方式：{parsed?.typeLabel ?? '—'}</span>
              {parsed?.note && <span>处置说明：{parsed.note}</span>}
              {parsed?.adjustText && <span>调整结果：{parsed.adjustText}</span>}
              <span className="cq-ops-inline-muted">
                处置人：{item.resolved_by || '—'} · 差异 ID：{item.diff_id}
              </span>
              <span className="cq-ops-inline-muted">
                操作原因记录在计费审计，差异记录未返回原因字段；调整接口未返回账户 ID / 流水号，暂无法关联到账户流水（接口缺口）。
              </span>
              {parsed?.raw && (
                <details>
                  <summary className="cq-ops-muted">查看原始处置数据</summary>
                  <pre className="cq-ops-code">{parsed.raw}</pre>
                </details>
              )}
            </div>
          ),
          tone: 'success' as const,
        }
      })
  }, [diffs])

  const diffColumns: ColumnsType<ReconciliationDiff> = [
    {
      title: '差异类型',
      key: 'type',
      width: 180,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={DIFF_TYPE_COLOR[record.diff_type] ?? 'default'}>
            {statusLabel(RECON_DIFF_TYPE_MAP, record.diff_type, record.diff_type)}
          </Tag>
          <span className="cq-ops-inline-muted cq-ops-code">{record.diff_id}</span>
        </div>
      ),
    },
    {
      title: '订单关联',
      key: 'order',
      width: 230,
      render: (_, record) => {
        // missing_order 表示本地无对应订单：order_id 字段存的是外部单号，不可作为本地订单跳转。
        const isMissingOrder = record.diff_type === 'missing_order'
        const hasLocalOrder = !isMissingOrder && Boolean(record.order_id && record.order_id !== 'unknown')
        return (
          <div className="cq-ops-stack-tight">
            {isMissingOrder ? (
              <>
                <span className="cq-ops-code">{record.order_id || '—'}</span>
                <span className="cq-ops-inline-muted">
                  外部账单订单标识：本地无对应订单，不提供本地订单跳转
                </span>
              </>
            ) : (
              <>
                <span className="cq-ops-code">{record.order_id || '—'}</span>
                {hasLocalOrder ? (
                  <Button
                    size="small"
                    type="link"
                    style={{ paddingInline: 0, height: 'auto', textAlign: 'left' }}
                    onClick={() => navigate(`/billing/orders/${encodeURIComponent(record.order_id)}`)}
                  >
                    查看订单详情
                  </Button>
                ) : (
                  <span className="cq-ops-inline-muted">
                    未记录可用本地订单标识（order_id={record.order_id || '空'}），不提供订单跳转
                  </span>
                )}
              </>
            )}
            {record.payment_transaction_id && (
              <span className="cq-ops-inline-muted">
                交易 <span className="cq-ops-code">{record.payment_transaction_id}</span>
              </span>
            )}
          </div>
        )
      },
    },
    {
      title: '外部账单信息（expected）',
      key: 'expected',
      width: 280,
      render: (_, record) => (
        <DiffValueBlock data={record.expected} emptyText="外部账单无对应字段/记录" />
      ),
    },
    {
      title: '本地记录信息（actual）',
      key: 'actual',
      width: 280,
      render: (_, record) => (
        <DiffValueBlock data={record.actual} emptyText="本地无对应记录字段" />
      ),
    },
    {
      title: '处理状态',
      key: 'status',
      width: 100,
      render: (_, record) => (
        <Tag color={record.status === 'open' ? 'orange' : 'default'}>
          {statusLabel(RECON_DIFF_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '处置记录',
      key: 'resolution',
      width: 240,
      render: (_, record) => {
        const parsed = parseResolution(record.resolution)
        if (!parsed) return <span className="cq-ops-inline-muted">—</span>
        return (
          <div className="cq-ops-stack-tight">
            <span>{parsed.typeLabel}</span>
            {parsed.note && <span className="cq-ops-inline-muted">说明：{parsed.note}</span>}
            {parsed.adjustText && <span className="cq-ops-inline-muted">{parsed.adjustText}</span>}
            <span className="cq-ops-inline-muted">
              处置人：{record.resolved_by || '—'} · {formatDateTime(record.updated_at)}
            </span>
          </div>
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      fixed: 'right',
      render: (_, record) => {
        if (record.status !== 'open') return <span className="cq-ops-inline-muted">已处置</span>
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        return <Button size="small" onClick={() => openResolve(record)}>处置</Button>
      },
    },
  ]

  if (error && !batch) {
    return (
      <div className="cq-ops-page">
        <PageHeader
          title="对账批次详情"
          actions={(
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(listBackLink('/billing/reconciliation', RECON_LIST_SCOPE))}>
              返回列表
            </Button>
          )}
        />
        <Alert
          type="error"
          showIcon
          title="对账批次详情加载失败"
          description={(
            <div className="cq-ops-stack">
              <span>{error}</span>
              <div className="cq-ops-row">
                <Button icon={<ReloadOutlined />} onClick={() => void refreshAll()}>重试</Button>
                <Button onClick={() => navigate('/billing/reconciliation')}>返回对账列表</Button>
              </div>
            </div>
          )}
        />
      </div>
    )
  }

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="对账批次详情"
        description={batch ? (
          <>
            批次号 <span className="cq-ops-code">{batch.batch_no}</span>
            {' '}· 批次 ID <span className="cq-ops-code">{batch.reconciliation_id}</span>
            {' '}· 状态 {statusLabel(RECONCILIATION_STATUS_MAP, batch.status)}
          </>
        ) : '正在加载对账批次…'}
        actions={(
          <>
            <Button
              icon={<ArrowLeftOutlined />}
              onClick={() => navigate(listBackLink('/billing/reconciliation', RECON_LIST_SCOPE))}
            >
              返回列表
            </Button>
            <Button
              icon={<ReloadOutlined />}
              loading={loading || diffsLoading}
              onClick={() => void refreshAll()}
            >
              刷新
            </Button>
            <Tooltip title="后端未提供对账结果导出接口，暂未开通导出（接口缺口）">
              <span>
                <Button icon={<ExportOutlined />} disabled>导出（暂未开通）</Button>
              </span>
            </Tooltip>
            {batch && canManage && batch.status !== 'closed' && (
              <SensitiveAction
                buttonText="执行核对"
                type="primary"
                title={`执行内部对账：${batch.batch_no}`}
                description="以本地已支付订单与成功支付交易逐笔核对；差异只登记，不自动修改订单、余额或账务。"
                confirmText="确认执行"
                onConfirm={handleRun}
              />
            )}
            {batch && canManage && batch.status !== 'closed' && (
              <Tooltip title={openDiffs > 0 ? `存在 ${openDiffs} 笔待处置差异，需全部处置后才能关闭批次` : undefined}>
                <span>
                  <SensitiveAction
                    buttonText="关闭批次"
                    danger
                    disabled={openDiffs > 0 || !diffsComplete}
                    title={`关闭对账批次：${batch.batch_no}`}
                    description="关闭后该批次不可再执行核对；关闭前须已处置全部差异。"
                    confirmText="确认关闭"
                    onConfirm={handleClose}
                  />
                </span>
              </Tooltip>
            )}
          </>
        )}
      />

      {error && <Alert type="error" showIcon title={error} />}
      {loading && !batch && <Alert type="info" showIcon title="正在加载对账批次详情…" />}

      {batch && (
        <>
          {!canManage && (
            <div className="cq-ops-inline-notice">
              当前账号缺少 billing.reconciliation.manage 权限，仅可只读查看批次与差异；不展示核对、处置与关闭操作。
            </div>
          )}
          {batch.status === 'closed' && (
            <Alert
              type="info"
              showIcon
              title="该对账批次已关闭"
              description="关闭后不可再执行核对；以下为批次真实留档结果与差异处置记录。"
            />
          )}
          {batch.status !== 'closed' && openDiffs > 0 && (
            <Alert
              type="warning"
              showIcon
              title={`当前有 ${openDiffs} 笔待处置差异，需全部处置后才可关闭批次`}
              description="差异只登记不改账；请逐条核实后选择「标记已处置」或「人工调整」，处置结果将写入计费审计。"
            />
          )}
          {!diffsComplete && diffs.length > 0 && (
            <Alert
              type="warning"
              showIcon
              title={`差异数据未全部加载：已加载 ${diffs.length} / ${diffsTotal} 条`}
              description="待处置差异数量可能不准确，关闭批次已暂不可用；请刷新重试。"
            />
          )}

          <SummaryStrip
            loading={loading && !batch}
            items={[
              { key: 'imported', label: '导入行数', value: batch.imported_count, hint: 'imported_count（导入/导入累加）', definition: '批次已导入并参与核对的外部账单行数，来自批次真实字段' },
              { key: 'matched', label: '匹配记录', value: batch.matched_count, hint: 'matched_count', tone: 'success', definition: '后端核对匹配的记录数，来自批次真实字段' },
              { key: 'diff', label: '差异记录', value: batch.diff_count, hint: 'diff_count（含已处置）', tone: batch.diff_count > 0 ? 'warning' : 'default', definition: '批次登记的差异记录总数，来自批次真实字段' },
              {
                key: 'open',
                label: '待处置差异',
                value: diffsComplete ? openDiffs : undefined,
                hint: diffsComplete ? 'status = open（已加载全部差异）' : '差异未全部加载',
                tone: openDiffs > 0 ? 'danger' : 'default',
                definition: '当前批次差异中 status=open 的数量，基于已加载的全部差异记录计算',
              },
            ]}
          />

          <DetailPanel title="批次概览">
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                { key: 'batch_no', label: '批次号', children: <span className="cq-ops-code">{batch.batch_no}</span> },
                { key: 'id', label: '批次 ID', children: <span className="cq-ops-code">{batch.reconciliation_id}</span> },
                {
                  key: 'status',
                  label: '处理状态',
                  children: (
                    <Tag color={batch.status === 'closed' ? 'default' : 'processing'}>
                      {statusLabel(RECONCILIATION_STATUS_MAP, batch.status)}
                    </Tag>
                  ),
                },
                { key: 'source', label: '对账渠道 / 来源', children: batch.source || '—' },
                { key: 'created_by', label: '创建人', children: batch.created_by || '—' },
                { key: 'created_at', label: '创建时间', children: formatDateTime(batch.created_at) },
                { key: 'closed_at', label: '关闭时间', children: formatDateTime(batch.closed_at) },
                {
                  key: 'range',
                  label: '数据范围',
                  children: '后端未提供独立的数据时间范围字段；导入行数与来源见摘要（接口缺口）',
                },
              ]}
            />
          </DetailPanel>

          <DetailPanel
            title="对账结果摘要（summary）"
            description="由后端 summary_json 结构化展示；未识别字段保留原始数据入口，不直接以原始 JSON 作为主界面。"
          >
            {summaryInfo && summaryInfo.known.length > 0 ? (
              <div className="cq-ops-stack">
                <div className="cq-ops-diff-summary">
                  {summaryInfo.known.map((entry) => (
                    <div className="cq-ops-diff-summary-item" key={entry.label}>
                      <span className="cq-ops-diff-summary-label">{entry.label}</span>
                      <span className="cq-ops-diff-summary-value">{entry.value}</span>
                    </div>
                  ))}
                </div>
                {summaryInfo.hasUnknown && (
                  <details>
                    <summary className="cq-ops-muted">包含未识别字段，查看原始摘要数据</summary>
                    <pre className="cq-ops-code">{summaryInfo.raw}</pre>
                  </details>
                )}
              </div>
            ) : (
              <div className="cq-ops-stack-tight">
                <span className="cq-ops-muted">
                  {summaryInfo?.hasUnknown
                    ? '摘要包含未识别结构，请查看原始摘要数据。'
                    : '该批次暂无导入摘要（尚未导入外部账单）。'}
                </span>
                {summaryInfo?.hasUnknown && (
                  <details>
                    <summary className="cq-ops-muted">查看原始摘要数据</summary>
                    <pre className="cq-ops-code">{summaryInfo.raw}</pre>
                  </details>
                )}
              </div>
            )}
          </DetailPanel>

          {resolveFeedback && (
            <Alert
              type={resolveFeedback.adjust?.status === 'created' || resolveFeedback.status === 'resolved'
                ? 'success' : 'info'}
              showIcon
              closable
              onClose={() => setResolveFeedback(null)}
              title="本次差异处置结果"
              description={(
                <div className="cq-ops-stack-tight">
                  <span>
                    差异 <span className="cq-ops-code">{resolveFeedback.diffId}</span>：
                    {statusLabel(RECON_DIFF_STATUS_MAP, resolveFeedback.status)}，
                    处置方式：{statusLabel(RECON_RESOLUTION_TYPE_MAP, resolveFeedback.resolution)}
                  </span>
                  {resolveFeedback.adjust && (
                    <span>
                      人工调整结果：{resolveFeedback.adjust.status}
                      {resolveFeedback.adjust.detail ? `（${resolveFeedback.adjust.detail}）` : ''}
                      {resolveFeedback.adjust.lot_id ? ` · 批次 ID ${resolveFeedback.adjust.lot_id}` : ''}
                      {resolveFeedback.adjust.amount_micro !== undefined
                        ? ` · ${formatCreditsUnit(resolveFeedback.adjust.amount_micro)}`
                        : ''}
                    </span>
                  )}
                  <span className="cq-ops-inline-muted">
                    时间：{formatDateTime(resolveFeedback.at)} · 已刷新批次与差异真实结果。
                    后端未返回账户 ID / 流水号，暂无法直接跳转对应账户流水（接口缺口）。
                  </span>
                </div>
              )}
            />
          )}

          <DetailPanel
            title={`差异明细（共 ${diffs.length} 条${diffsComplete ? '' : ` / 总数 ${diffsTotal}`}，待处置 ${openDiffs} 笔）`}
            description="差异全量加载；状态筛选为当前批次全量差异上的前端筛选（差异接口本身支持 status 参数，但为准确计算待处置数本页拉全后过滤）。"
          >
            <div className="cq-ops-stack">
              <FilterBar
                actions={(
                  <Button
                    onClick={() => url.setParams({ diff_status: undefined })}
                    disabled={!diffStatusFilter}
                  >
                    重置筛选
                  </Button>
                )}
              >
                <FilterField label="差异状态">
                  <Select
                    allowClear
                    style={{ width: 160 }}
                    placeholder="全部状态"
                    value={diffStatusFilter || undefined}
                    options={[
                      { value: 'open', label: '待处置' },
                      { value: 'resolved', label: '已处置' },
                    ]}
                    onChange={(value) => url.setParams({ diff_status: value })}
                  />
                </FilterField>
              </FilterBar>

              {diffsError && (
                <Alert
                  type="error"
                  showIcon
                  title={diffsError}
                  action={<Button size="small" onClick={() => void loadDiffs()}>重试</Button>}
                />
              )}

              <Table<ReconciliationDiff>
                rowKey="diff_id"
                size="small"
                loading={diffsLoading}
                columns={diffColumns}
                dataSource={filteredDiffs}
                pagination={false}
                scroll={{ x: 1560 }}
                locale={{
                  emptyText: (
                    <div className="cq-ops-state-block">
                      <strong>
                        {diffs.length === 0
                          ? '暂无差异记录'
                          : '当前筛选条件下没有差异记录'}
                      </strong>
                      <span>
                        {diffs.length === 0
                          ? '尚未执行核对或外部账单与本地记录完全匹配时无差异。'
                          : '调整差异状态筛选或重置筛选后重试。'}
                      </span>
                    </div>
                  ),
                }}
              />
            </div>
          </DetailPanel>

          <div className="cq-ops-split">
            <DetailPanel
              title={`处置记录（已处置 ${resolutionHistory.length} 条）`}
              description="由差异记录的真实处置字段整理；操作原因记录在计费审计，差异接口未返回原因字段（接口缺口）。"
            >
              <OperationHistory items={resolutionHistory} emptyText="暂无已处置差异记录" />
            </DetailPanel>

            <DetailPanel title="关联业务">
              <RelatedLinks
                items={[
                  {
                    key: 'orders',
                    title: '订单管理',
                    description: '差异行内「查看订单详情」可直达对应真实 order_id；订单列表接口不支持按对账批次筛选',
                    onClick: () => navigate('/billing/orders'),
                  },
                  {
                    key: 'accounts',
                    title: '账户流水',
                    description: '对账处置结果与差异记录未返回 account_id / 流水号，暂无法按差异定位账户流水（接口缺口）',
                    disabled: true,
                    disabledReason: '缺少 account_id / 流水标识',
                  },
                  {
                    key: 'audit',
                    title: '计费审计',
                    description: '处置操作的完整原因与摘要记录在计费审计日志（需 billing.audit.read 权限，可在计费规则页审计入口查看全部计费审计）',
                    disabled: !hasPerm('billing.audit.read'),
                    disabledReason: '缺少 billing.audit.read 权限',
                    onClick: hasPerm('billing.audit.read')
                      ? () => navigate(opsLink('/billing/rules'))
                      : undefined,
                  },
                ]}
              />
            </DetailPanel>
          </div>
        </>
      )}

      <Modal
        open={Boolean(resolveState)}
        title={resolveState
          ? `处置差异：${statusLabel(RECON_DIFF_TYPE_MAP, resolveState.diff.diff_type, resolveState.diff.diff_type)}`
          : '处置差异'}
        okText="提交处置"
        cancelText="取消"
        confirmLoading={resolving}
        onCancel={() => { if (!resolving) setResolveState(null) }}
        onOk={() => void submitResolve()}
        width={660}
        destroyOnHidden
      >
        {resolveState && (
          <div className="cq-ops-stack">
            {resolveState.error && <Alert type="error" showIcon title={resolveState.error} />}
            <Alert
              type="warning"
              showIcon
              title="差异只登记，不自动改账；人工调整将写入真实账务与审计"
              description="「标记已处置」仅登记处置结论不改变账务；「人工调整」会调用受控账务调整（只生成积分批次与 append-only 流水，不产生负余额），并写入计费审计。操作成功后页面按真实结果刷新。"
            />
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                {
                  key: 'order',
                  label: '差异 / 订单标识（missing_order 为外部单号）',
                  children: (
                    <span>
                      <span className="cq-ops-code">{resolveState.diff.order_id || '—'}</span>
                      {' · '}
                      <span className="cq-ops-code">{resolveState.diff.diff_id}</span>
                    </span>
                  ),
                },
                {
                  key: 'expected',
                  label: '外部账单信息（expected）',
                  children: <DiffValueBlock data={resolveState.diff.expected} emptyText="外部账单无对应字段/记录" />,
                },
                {
                  key: 'actual',
                  label: '本地记录信息（actual）',
                  children: <DiffValueBlock data={resolveState.diff.actual} emptyText="本地无对应记录字段" />,
                },
              ]}
            />
            <div>
              <div className="cq-ops-muted">处置方式</div>
              <Select
                style={{ width: '100%' }}
                value={resolveState.resolution}
                options={[
                  { value: 'mark_resolved', label: '标记已处置（不改账，仅登记结论）' },
                  { value: 'manual_adjust', label: '人工调整（受控补发/扣除，生成流水与审计）' },
                ]}
                onChange={(value) => setResolveState({ ...resolveState, resolution: value })}
              />
            </div>
            {resolveState.resolution === 'manual_adjust' && (
              <>
                <Alert
                  type="info"
                  showIcon
                  title="人工调整按差异关联订单的买家账户执行（需订单存在）；后端未返回账户 ID / 流水号，成功后无法直接跳转对应账户流水（接口缺口）。"
                />
                <div>
                  <div className="cq-ops-muted">调整类型</div>
                  <Select
                    style={{ width: '100%' }}
                    value={resolveState.adjust_type}
                    options={[
                      { value: 'grant', label: `${BILLING_TX_TYPE_MAP.GRANT}（补偿发放）` },
                      { value: 'deduct', label: `${BILLING_TX_TYPE_MAP.DEDUCT}（扣减，不超过可用余额）` },
                    ]}
                    onChange={(value) => setResolveState({ ...resolveState, adjust_type: value })}
                  />
                </div>
                <div>
                  <div className="cq-ops-muted">调整积分数量（1 积分起，可小数）</div>
                  <InputNumber
                    min={0}
                    step={1}
                    style={{ width: '100%' }}
                    value={resolveState.credits}
                    onChange={(value) => setResolveState({ ...resolveState, credits: Number(value ?? 0) })}
                  />
                  <div className="cq-ops-form-hint">
                    换算：{formatCredits(Math.round(resolveState.credits * 1_000_000))} 积分
                    （= {Math.round(resolveState.credits * 1_000_000)} 积分 micro）
                  </div>
                </div>
              </>
            )}
            <div>
              <div className="cq-ops-muted">处置说明（可选，写入差异处置记录）</div>
              <Input.TextArea
                rows={2}
                maxLength={300}
                value={resolveState.note}
                placeholder="记录处置依据或工单号"
                onChange={(event) => setResolveState({ ...resolveState, note: event.target.value })}
              />
            </div>
            <div>
              <div className="cq-ops-muted">操作原因（必填，将记入计费审计）</div>
              <Input.TextArea
                rows={2}
                maxLength={500}
                value={resolveState.reason}
                placeholder="例如：人工核验后补发"
                onChange={(event) => setResolveState({ ...resolveState, reason: event.target.value })}
              />
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}
