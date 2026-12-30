import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Checkbox, Descriptions, Drawer, Form, Input, InputNumber, Modal, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type ReconciliationBatch,
  type ReconciliationDiff,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatCredits, formatDateTime } from '../../utils/format'
import {
  BILLING_TX_TYPE_MAP,
  RECONCILIATION_STATUS_MAP,
  RECON_DIFF_STATUS_MAP,
  RECON_DIFF_TYPE_MAP,
  statusLabel,
} from '../../utils/statusMaps'

const DIFF_TYPE_COLOR: Record<string, string> = {
  amount_mismatch: 'orange',
  missing_transaction: 'red',
  missing_order: 'red',
  status_mismatch: 'gold',
}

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

export default function BillingReconciliationPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.reconciliation.manage')

  const [items, setItems] = useState<ReconciliationBatch[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [createState, setCreateState] = useState<CreateState | null>(null)
  const [creating, setCreating] = useState(false)
  const [importState, setImportState] = useState<ImportState | null>(null)
  const [importing, setImporting] = useState(false)

  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [batch, setBatch] = useState<ReconciliationBatch | null>(null)
  const [batchLoading, setBatchLoading] = useState(false)
  const [batchError, setBatchError] = useState<string | null>(null)
  const [diffs, setDiffs] = useState<ReconciliationDiff[]>([])
  const [diffsLoading, setDiffsLoading] = useState(false)
  const [diffsError, setDiffsError] = useState<string | null>(null)

  const [resolveState, setResolveState] = useState<ResolveState | null>(null)
  const [resolving, setResolving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listReconciliations({ page, page_size: pageSize })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '对账批次加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [page, pageSize])

  useEffect(() => { void load() }, [load])

  const loadBatch = useCallback(async (reconciliationId: string) => {
    setBatchLoading(true)
    setBatchError(null)
    try {
      const res = await billingOpsApi.getReconciliation(reconciliationId)
      setBatch(res.batch)
    } catch (err) {
      setBatchError(errorMessage(err, '对账批次详情加载失败'))
      setBatch(null)
    } finally {
      setBatchLoading(false)
    }
  }, [])

  const loadDiffs = useCallback(async (reconciliationId: string) => {
    setDiffsLoading(true)
    setDiffsError(null)
    try {
      const res = await billingOpsApi.listDiffs(reconciliationId, { page: 1, page_size: 100 })
      setDiffs(res.items ?? [])
    } catch (err) {
      setDiffsError(errorMessage(err, '差异列表加载失败'))
      setDiffs([])
    } finally {
      setDiffsLoading(false)
    }
  }, [])

  async function openBatch(reconciliationId: string) {
    setSelectedId(reconciliationId)
    setBatch(null)
    setDiffs([])
    setDiffsError(null)
    await Promise.all([loadBatch(reconciliationId), loadDiffs(reconciliationId)])
  }

  async function refreshBatch() {
    if (!selectedId) return
    await Promise.all([loadBatch(selectedId), loadDiffs(selectedId), load()])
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
      message.success(`对账批次已创建：${res.batch_no}`)
      setCreateState(null)
      await load()
      await openBatch(res.reconciliation_id)
    } catch (err) {
      setCreateState((prev) => (prev ? { ...prev, error: errorMessage(err, '创建对账批次失败') } : prev))
    } finally {
      setCreating(false)
    }
  }

  async function handleRun(reason: string) {
    if (!selectedId) return
    try {
      const res = await billingOpsApi.runReconciliation(selectedId, reason)
      message.success(`核对完成：匹配 ${res.matched_count} 笔，差异 ${res.diff_count} 笔`)
      await refreshBatch()
    } catch (err) {
      message.error(errorMessage(err, '执行核对失败'))
      throw err
    }
  }

  async function handleClose(reason: string) {
    if (!selectedId) return
    try {
      await billingOpsApi.closeReconciliation(selectedId, reason)
      message.success('对账批次已关闭')
      await refreshBatch()
    } catch (err) {
      message.error(errorMessage(err, '关闭批次失败'))
      throw err
    }
  }

  function openResolve(diff: ReconciliationDiff) {
    setResolveState({
      diff, resolution: 'mark_resolved', adjust_type: 'grant', credits: 0,
      note: '', reason: '', error: null,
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
      setResolveState({ ...resolveState, error: '人工调整需填写大于 0 的积分数量' })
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
      if (res.adjust) {
        const label = res.adjust.status === 'created'
          ? '人工调整已记账'
          : res.adjust.status === 'duplicate'
            ? '人工调整幂等重复，未重复记账'
            : `人工调整结果：${res.adjust.status}`
        message.info(`${res.status === 'resolved' ? '差异已处置' : res.status}；${label}`)
      } else {
        message.success('差异已标记处置（未改账）')
      }
      setResolveState(null)
      await refreshBatch()
    } catch (err) {
      setResolveState((prev) => (prev ? { ...prev, error: errorMessage(err, '差异处置失败') } : prev))
    } finally {
      setResolving(false)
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
          setImportState({ ...importState, error: 'JSON 内容需为数组（或 {"rows":[...]}）' })
          return
        }
        rows = parsed as Array<Record<string, unknown>>
      } catch {
        setImportState({ ...importState, error: 'JSON 内容解析失败，请检查格式' })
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
        `导入 ${res.imported_count} 行：匹配 ${res.matched_count} 行，新增差异 ${res.new_diffs} 条（差异只登记不改账）`,
      )
      setImportState(null)
      await load()
      await openBatch(res.reconciliation_id)
    } catch (err) {
      setImportState((prev) => (prev ? { ...prev, error: errorMessage(err, '导入外部账单失败') } : prev))
    } finally {
      setImporting(false)
    }
  }

  const openDiffs = diffs.filter((diff) => diff.status === 'open').length

  const columns: ColumnsType<ReconciliationBatch> = [
    {
      title: '批次',
      key: 'batch',
      width: 260,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.batch_no}</span>
          <span className="cq-ops-inline-muted">
            {record.reconciliation_id} · {record.source}
          </span>
        </div>
      ),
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
      title: '匹配 / 差异',
      key: 'counts',
      width: 140,
      render: (_, record) => `${record.matched_count} / ${record.diff_count}`,
    },
    {
      title: '创建人 / 时间',
      key: 'created',
      width: 200,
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
      width: 120,
      fixed: 'right',
      render: (_, record) => (
        <Button size="small" onClick={() => void openBatch(record.reconciliation_id)}>
          核对 / 差异
        </Button>
      ),
    },
  ]

  const diffColumns: ColumnsType<ReconciliationDiff> = [
    {
      title: '差异类型 / 订单',
      key: 'type',
      width: 260,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Space size={6}>
            <Tag color={DIFF_TYPE_COLOR[record.diff_type] ?? 'default'}>
              {statusLabel(RECON_DIFF_TYPE_MAP, record.diff_type, record.diff_type)}
            </Tag>
          </Space>
          <span className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.order_id || '—'}</span>
          </span>
        </div>
      ),
    },
    {
      title: '预期 / 实际',
      key: 'values',
      width: 260,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tooltip title={JSON.stringify(record.expected)}>
            <span className="cq-ops-inline-muted">
              预期：{JSON.stringify(record.expected).slice(0, 80)}
            </span>
          </Tooltip>
          <Tooltip title={JSON.stringify(record.actual)}>
            <span className="cq-ops-inline-muted">
              实际：{JSON.stringify(record.actual).slice(0, 80)}
            </span>
          </Tooltip>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 90,
      render: (_, record) => (
        <Tag color={record.status === 'open' ? 'orange' : 'default'}>
          {statusLabel(RECON_DIFF_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '处置说明',
      key: 'resolution',
      width: 220,
      render: (_, record) => {
        if (!record.resolution) return <span className="cq-ops-inline-muted">—</span>
        try {
          const parsed = JSON.parse(record.resolution) as { type?: string; note?: string; adjust?: { status?: string } | null }
          const typeLabel = parsed.type === 'manual_adjust' ? '人工调整' : '标记处置'
          return (
            <div className="cq-ops-stack-tight">
              <span>{typeLabel}{parsed.adjust ? `（${parsed.adjust.status ?? '—'}）` : ''}</span>
              <span className="cq-ops-inline-muted">{parsed.note || '—'}</span>
            </div>
          )
        } catch {
          return record.resolution.slice(0, 80)
        }
      },
    },
    {
      title: '处置人 / 时间',
      key: 'resolved',
      width: 170,
      render: (_, record) => (
        record.resolved_by ? (
          <div className="cq-ops-stack-tight">
            <span>{record.resolved_by}</span>
            <span className="cq-ops-inline-muted">{formatDateTime(record.updated_at)}</span>
          </div>
        ) : <span className="cq-ops-inline-muted">—</span>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      fixed: 'right',
      render: (_, record) => {
        if (record.status !== 'open') return <span className="cq-ops-inline-muted">已处置</span>
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        return (
          <Button size="small" onClick={() => openResolve(record)}>处置</Button>
        )
      },
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>对账管理</h2>
          <p className="cq-ops-page-desc">
            内部对账：已支付订单金额 vs 成功支付交易金额核对 → 差异登记 → 差异处置 → 关闭批次；
            <strong>差异只登记不改账</strong>，人工补发/扣除走受控账务调整并写入计费审计。
            {!canManage && ' 当前账号缺少 billing.reconciliation.manage 权限，仅可只读查看。'}
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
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
        </div>
      </div>

      <Alert
        type="info"
        showIcon
        title="外部账单导入（测试版，格式待财务确认后调整）"
        description="支持粘贴 JSON 数组或 CSV 文本导入外部对账单，与本地订单/成功支付交易逐笔核对，差异登记为：missing_order（外部有本地无）、missing_transaction（订单已支付但缺成功交易）、amount_mismatch（金额不一致）、status_mismatch（状态不一致）、missing_in_external（勾选完整账单时登记本地成功交易外部缺失）。差异只登记不改账，需按实际状态处置后关闭批次。"
      />

      {error && <Alert type="error" showIcon title={error} />}

      <Table<ReconciliationBatch>
        rowKey="reconciliation_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1100 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 个对账批次`,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage)
            if (nextSize !== pageSize) {
              setPageSize(nextSize)
              setPage(1)
            }
          },
        }}
      />

      <Drawer
        open={Boolean(selectedId)}
        title={batch ? `对账批次：${batch.batch_no}` : '对账批次详情'}
        width={980}
        onClose={() => { setSelectedId(null); setBatch(null); setDiffs([]); setBatchError(null); setDiffsError(null) }}
        destroyOnHidden
      >
        {selectedId && (
          <div className="cq-ops-stack">
            {batchError && <Alert type="error" showIcon title={batchError} />}
            {batch && (
              <>
                <Space wrap>
                  <Button icon={<ReloadOutlined />} loading={batchLoading} onClick={() => void refreshBatch()}>
                    刷新
                  </Button>
                  {canManage && batch.status !== 'closed' && (
                    <SensitiveAction
                      buttonText="执行核对"
                      type="primary"
                      title={`执行内部对账：${batch.batch_no}`}
                      description="以本地已支付订单与成功支付交易逐笔核对；差异只登记，不自动修改订单、余额或账务。"
                      confirmText="确认执行"
                      onConfirm={handleRun}
                    />
                  )}
                  {canManage && batch.status !== 'closed' && (
                    <Tooltip title={openDiffs > 0 ? '存在未处置差异，需处置完所有差异后才能关闭批次' : undefined}>
                      <span>
                        <SensitiveAction
                          buttonText="关闭批次"
                          danger
                          disabled={openDiffs > 0}
                          title={`关闭对账批次：${batch.batch_no}`}
                          description="关闭后该批次不可再执行核对；关闭前须已处置全部差异。"
                          confirmText="确认关闭"
                          onConfirm={handleClose}
                        />
                      </span>
                    </Tooltip>
                  )}
                </Space>
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    { key: 'batch_no', label: '批次号', children: <span className="cq-ops-code">{batch.batch_no}</span> },
                    {
                      key: 'status',
                      label: '状态',
                      children: statusLabel(RECONCILIATION_STATUS_MAP, batch.status),
                    },
                    { key: 'source', label: '来源', children: batch.source },
                    { key: 'counts', label: '匹配 / 差异', children: `${batch.matched_count} / ${batch.diff_count}` },
                    { key: 'created_by', label: '创建人', children: batch.created_by || '—' },
                    { key: 'created_at', label: '创建时间', children: formatDateTime(batch.created_at) },
                    { key: 'closed_at', label: '关闭时间', children: formatDateTime(batch.closed_at) },
                    {
                      key: 'summary',
                      label: '摘要',
                      children: (
                        <span className="cq-ops-code">{JSON.stringify(batch.summary ?? {})}</span>
                      ),
                    },
                  ]}
                />
              </>
            )}
            {diffsError && <Alert type="error" showIcon title={diffsError} />}
            <div className="cq-ops-section-title">
              差异列表（待处置 {openDiffs} 笔）
            </div>
            <Table<ReconciliationDiff>
              rowKey="diff_id"
              size="small"
              loading={diffsLoading || batchLoading}
              columns={diffColumns}
              dataSource={diffs}
              pagination={false}
              scroll={{ x: 1200 }}
              locale={{ emptyText: '暂无差异记录（或尚未执行核对）' }}
            />
          </div>
        )}
      </Drawer>

      <Modal
        open={Boolean(createState)}
        title="新建对账批次"
        okText="创建批次"
        cancelText="取消"
        confirmLoading={creating}
        onCancel={() => { if (!creating) setCreateState(null) }}
        onOk={() => void submitCreate()}
        destroyOnHidden
      >
        {createState && (
          <div className="cq-ops-stack">
            {createState.error && <Alert type="error" showIcon title={createState.error} />}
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
        width={680}
        destroyOnHidden
      >
        {importState && (
          <div className="cq-ops-stack">
            {importState.error && <Alert type="error" showIcon title={importState.error} />}
            <Alert
              type="warning"
              showIcon
              title="导入只登记差异、不自动改账"
              description="测试版导入格式（JSON/CSV），真实财务口径确认后再调整；导入不会修改订单、支付交易、钱包或流水。写操作需原因、二次验证并写入计费审计。"
              action={(
                <Button size="small" onClick={fillImportSample}>填入示例模板</Button>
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
                    placeholder={items.filter((item) => item.status === 'open').length === 0
                      ? '暂无进行中批次' : '选择批次'}
                    options={items.filter((item) => item.status === 'open').map((item) => ({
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

      <Modal
        open={Boolean(resolveState)}
        title={resolveState ? `处置差异：${statusLabel(RECON_DIFF_TYPE_MAP, resolveState.diff.diff_type, resolveState.diff.diff_type)}` : '处置差异'}
        okText="提交处置"
        cancelText="取消"
        confirmLoading={resolving}
        onCancel={() => { if (!resolving) setResolveState(null) }}
        onOk={() => void submitResolve()}
        destroyOnHidden
      >
        {resolveState && (
          <div className="cq-ops-stack">
            {resolveState.error && <Alert type="error" showIcon title={resolveState.error} />}
            <Alert
              type="warning"
              showIcon
              title="差异只登记，不自动改账"
              description="「标记已处置」仅登记处置结论不改变账务；「人工调整」会调用受控账务调整（只生成批次与 append-only 流水），并写入计费审计。"
            />
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                { key: 'order', label: '订单 ID', children: <span className="cq-ops-code">{resolveState.diff.order_id || '—'}</span> },
                { key: 'expected', label: '预期', children: JSON.stringify(resolveState.diff.expected) },
                { key: 'actual', label: '实际', children: JSON.stringify(resolveState.diff.actual) },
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
                  </div>
                </div>
              </>
            )}
            <div>
              <div className="cq-ops-muted">处置说明（可选）</div>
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
