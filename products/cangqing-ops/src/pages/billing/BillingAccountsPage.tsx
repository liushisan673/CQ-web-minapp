import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Form, Input, InputNumber, Modal, Select, Table, Tabs, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type BillingAccountDetail,
  type BillingAccountListItem,
  type CreditAdjustResult,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import { navigate } from '../../router/hash'
import { formatCredits, formatDateTime } from '../../utils/format'
import {
  BILLING_ACCOUNT_STATUS_MAP,
  BILLING_LOT_SOURCE_MAP,
  BILLING_RESERVATION_STATUS_MAP,
  BILLING_TX_TYPE_MAP,
  BILLING_WALLET_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'

const ACCOUNT_STATUS_COLOR: Record<string, string> = {
  active: 'green',
  frozen: 'orange',
  closed: 'default',
  disabled: 'default',
}

// ------------------------------------------------------------------ 列表
export default function BillingAccountsPage() {
  const { hasPerm } = useAuth()
  const canAdjust = hasPerm('billing.account.adjust')
  const [items, setItems] = useState<BillingAccountListItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [status, setStatus] = useState<string | undefined>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listAccounts({
        keyword: keyword.trim() || undefined, status, page, page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '账户列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [keyword, status, page, pageSize])

  useEffect(() => { void load() }, [load])

  const columns: ColumnsType<BillingAccountListItem> = [
    {
      title: '用户 / 账户',
      key: 'user',
      width: 260,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <strong>{record.masked_user_id || '—'}</strong>
          <span className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.account_id}</span>
          </span>
        </div>
      ),
    },
    {
      title: '账户状态',
      key: 'status',
      width: 110,
      render: (_, record) => (
        <Tag color={ACCOUNT_STATUS_COLOR[record.status] ?? 'default'}>
          {statusLabel(BILLING_ACCOUNT_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '钱包状态',
      dataIndex: 'wallet_status',
      key: 'wallet_status',
      width: 100,
      render: (value: string) => (
        <Tag color={value === 'active' ? 'green' : 'orange'}>
          {statusLabel(BILLING_WALLET_STATUS_MAP, value)}
        </Tag>
      ),
    },
    {
      title: '可用积分',
      key: 'available',
      width: 120,
      render: (_, record) => formatCredits(record.available_micro),
    },
    {
      title: '冻结积分',
      key: 'frozen',
      width: 110,
      render: (_, record) => formatCredits(record.frozen_micro),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, record) => (
        <Button
          size="small"
          onClick={() => navigate(`/billing/accounts/${encodeURIComponent(record.account_id)}`)}
        >
          查看详情
        </Button>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>账户管理</h2>
          <p className="cq-ops-page-desc">
            个人计费账户/积分账户查询与后台发放/扣除/补偿入口；资金操作只生成批次与 append-only 流水、不直改余额，
            user_id 脱敏展示，冻结/关闭账户只读展示不提供调整入口。
            {!canAdjust && ' 当前账号缺少 billing.account.adjust 权限，仅可只读查看。'}
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="账户状态"
            value={status}
            style={{ width: 140 }}
            options={[
              { value: 'active', label: '正常' },
              { value: 'frozen', label: '已冻结' },
              { value: 'closed', label: '已关闭' },
            ]}
            onChange={(value) => { setStatus(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item cq-ops-filter-item-grow">
          <Input.Search
            allowClear
            placeholder="按 account_id 或 user_id 搜索"
            enterButton="搜索"
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
            onSearch={() => { setPage(1); void load() }}
          />
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<BillingAccountListItem>
        rowKey="account_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1060 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 个账户`,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage)
            if (nextSize !== pageSize) {
              setPageSize(nextSize)
              setPage(1)
            }
          },
        }}
      />
    </div>
  )
}

// ------------------------------------------------------------------ 详情
type AdjustFormValues = {
  type: 'grant' | 'deduct' | 'compensate'
  credits: number
  validity_days: number
  reason: string
}

export function BillingAccountDetailPage({ accountId }: { accountId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canAdjust = hasPerm('billing.account.adjust')

  const [detail, setDetail] = useState<BillingAccountDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [adjustOpen, setAdjustOpen] = useState(false)
  const [adjustError, setAdjustError] = useState<string | null>(null)
  const [adjustResult, setAdjustResult] = useState<CreditAdjustResult | null>(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm<AdjustFormValues>()
  const adjustType = Form.useWatch('type', form)

  const load = useCallback(async () => {
    if (!accountId) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.getAccount(accountId)
      setDetail(res)
    } catch (err) {
      setError(errorMessage(err, '账户详情加载失败'))
      setDetail(null)
    } finally {
      setLoading(false)
    }
  }, [accountId])

  useEffect(() => { void load() }, [load])

  function openAdjust() {
    setAdjustError(null)
    setAdjustResult(null)
    form.resetFields()
    form.setFieldsValue({ type: 'grant', credits: 0, validity_days: 0, reason: '' })
    setAdjustOpen(true)
  }

  async function submitAdjust() {
    if (!detail) return
    let values: AdjustFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const reason = String(values.reason ?? '').trim()
    if (!reason) {
      setAdjustError('请填写操作原因（将记入计费审计）')
      return
    }
    const amountMicro = Math.round(Number(values.credits ?? 0) * 1_000_000)
    if (amountMicro <= 0) {
      setAdjustError('积分数量必须大于 0')
      return
    }
    if (values.type === 'deduct' && detail.wallet && amountMicro > detail.wallet.available_micro) {
      setAdjustError('扣除数量不能超过当前可用积分（后端禁止负余额）')
      return
    }
    setSaving(true)
    setAdjustError(null)
    setAdjustResult(null)
    try {
      let result: CreditAdjustResult
      if (values.type === 'grant') {
        const days = Math.round(Number(values.validity_days ?? 0))
        const expiresAt = days > 0
          ? new Date(Date.now() + days * 86_400_000).toISOString()
          : ''
        result = await billingOpsApi.grantCredits(
          detail.account.account_id,
          { amount_micro: amountMicro, source: 'ADJUST_GRANT', expires_at: expiresAt, reason },
          reason,
        )
      } else {
        result = await billingOpsApi.adjustCredits(
          detail.account.account_id,
          { type: values.type as 'deduct' | 'compensate' | 'grant', amount_micro: amountMicro, reason },
          reason,
        )
      }
      setAdjustResult(result)
      if (result.status === 'created') {
        message.success(
          values.type === 'deduct'
            ? `已扣除 ${formatCredits(amountMicro)} 积分`
            : `已发放 ${formatCredits(amountMicro)} 积分`,
        )
      } else if (result.status === 'duplicate') {
        message.info('该请求已处理（幂等重复，不重复发放）')
      } else {
        message.warning(result.detail || `操作返回：${result.status}`)
      }
      await load()
    } catch (err) {
      setAdjustError(errorMessage(err, '资金调整失败'))
    } finally {
      setSaving(false)
    }
  }

  if (error && !detail) {
    return (
      <div className="cq-ops-page">
        <div className="cq-ops-page-header">
          <div className="cq-ops-page-header-left">
            <h2>账户详情</h2>
          </div>
          <div className="cq-ops-page-actions">
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/billing/accounts')}>返回列表</Button>
          </div>
        </div>
        <Alert type="error" showIcon title={error} />
      </div>
    )
  }

  const wallet = detail?.wallet ?? null
  const account = detail?.account
  const adjustable = canAdjust && account?.status === 'active' && wallet?.status === 'active'

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>账户详情</h2>
          <p className="cq-ops-page-desc">
            {account ? (
              <>
                账户 <span className="cq-ops-code">{account.account_id}</span>
                {' '}· 用户 {account.masked_user_id}
              </>
            ) : '正在加载账户信息…'}
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/billing/accounts')}>返回列表</Button>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
          {canAdjust && (
            <Button
              type="primary"
              disabled={!adjustable}
              onClick={openAdjust}
            >
              发放 / 扣除 / 补偿
            </Button>
          )}
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}
      {detail && !adjustable && canAdjust && (
        <Alert
          type="warning"
          showIcon
          title="当前账户/钱包不是正常状态，暂不提供发放/扣除/补偿入口"
          description="冻结或关闭状态的账户禁止任何资金调整（后端强制），仅可只读查看余额、批次与流水；如需处理请联系管理员核验。"
        />
      )}

      {detail && (
        <>
          <div className="cq-ops-provider-card">
            <div className="cq-ops-provider-card-body">
              <div className="cq-ops-section-title">账户与钱包摘要</div>
              <Descriptions
                bordered
                size="small"
                column={3}
                items={[
                  {
                    key: 'account_id',
                    label: '账户 ID',
                    children: <span className="cq-ops-code">{detail.account.account_id}</span>,
                  },
                  {
                    key: 'user',
                    label: '用户（脱敏）',
                    children: detail.account.masked_user_id || '—',
                  },
                  {
                    key: 'account_status',
                    label: '账户状态',
                    children: statusLabel(BILLING_ACCOUNT_STATUS_MAP, detail.account.status),
                  },
                  {
                    key: 'available',
                    label: '可用积分',
                    children: wallet ? formatCredits(wallet.available_micro) : '—',
                  },
                  {
                    key: 'frozen',
                    label: '冻结积分',
                    children: wallet ? formatCredits(wallet.frozen_micro) : '—',
                  },
                  {
                    key: 'wallet_status',
                    label: '钱包状态',
                    children: wallet ? statusLabel(BILLING_WALLET_STATUS_MAP, wallet.status) : '—',
                  },
                  {
                    key: 'topup',
                    label: '累计充值积分',
                    children: wallet ? formatCredits(wallet.lifetime_topup_micro) : '—',
                  },
                  {
                    key: 'consumed',
                    label: '累计消费积分',
                    children: wallet ? formatCredits(wallet.lifetime_consumed_micro) : '—',
                  },
                  {
                    key: 'created',
                    label: '创建时间',
                    children: formatDateTime(detail.account.created_at),
                  },
                ]}
              />
            </div>
          </div>

          <Tabs
            defaultActiveKey="lots"
            destroyOnHidden
            items={[
              {
                key: 'lots',
                label: `积分批次（${detail.lots.length}）`,
                children: (
                  <Table
                    rowKey="lot_id"
                    size="small"
                    columns={[
                      {
                        title: '来源',
                        key: 'source',
                        width: 140,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => (
                          <div className="cq-ops-stack-tight">
                            <span>{statusLabel(BILLING_LOT_SOURCE_MAP, record.source, record.source || '—')}</span>
                            <span className="cq-ops-inline-muted cq-ops-code">{record.lot_id}</span>
                          </div>
                        ),
                      },
                      {
                        title: '发放',
                        key: 'granted',
                        width: 100,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => formatCredits(record.granted_micro),
                      },
                      {
                        title: '剩余',
                        key: 'remaining',
                        width: 100,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => formatCredits(record.remaining_micro),
                      },
                      {
                        title: '冻结',
                        key: 'frozen',
                        width: 90,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => formatCredits(record.frozen_micro),
                      },
                      {
                        title: '已消耗',
                        key: 'consumed',
                        width: 100,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => formatCredits(record.consumed_micro),
                      },
                      {
                        title: '已过期',
                        key: 'expired',
                        width: 90,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => formatCredits(record.expired_micro),
                      },
                      {
                        title: '有效期至',
                        key: 'expires',
                        width: 170,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => (
                          record.expires_at ? formatDateTime(record.expires_at) : '长期有效'
                        ),
                      },
                      {
                        title: '状态',
                        key: 'status',
                        width: 100,
                        render: (_: unknown, record: BillingAccountDetail['lots'][number]) => (
                          <Tag color={record.status === 'active' ? 'green' : 'default'}>{record.status}</Tag>
                        ),
                      },
                    ]}
                    dataSource={detail.lots}
                    pagination={false}
                    scroll={{ x: 1000 }}
                  />
                ),
              },
              {
                key: 'transactions',
                label: `积分流水（${detail.transactions.length}，append-only 只读）`,
                children: (
                  <Table
                    rowKey="tx_id"
                    size="small"
                    columns={[
                      {
                        title: '时间',
                        key: 'created_at',
                        width: 170,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => formatDateTime(record.created_at),
                      },
                      {
                        title: '类型',
                        key: 'type',
                        width: 140,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => (
                          statusLabel(BILLING_TX_TYPE_MAP, record.type, record.type)
                        ),
                      },
                      {
                        title: '变动积分',
                        key: 'amount',
                        width: 110,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => formatCredits(record.amount_micro),
                      },
                      {
                        title: '可用变动',
                        key: 'available_delta',
                        width: 110,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => formatCredits(record.available_delta_micro),
                      },
                      {
                        title: '冻结变动',
                        key: 'frozen_delta',
                        width: 110,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => formatCredits(record.frozen_delta_micro),
                      },
                      {
                        title: '变动后可用',
                        key: 'balance_after',
                        width: 120,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => formatCredits(record.balance_after_micro),
                      },
                      {
                        title: '流水 ID',
                        key: 'tx_id',
                        width: 220,
                        render: (_: unknown, record: BillingAccountDetail['transactions'][number]) => (
                          <span className="cq-ops-inline-muted cq-ops-code">{record.tx_id}</span>
                        ),
                      },
                    ]}
                    dataSource={detail.transactions}
                    pagination={false}
                    scroll={{ x: 1000 }}
                  />
                ),
              },
              {
                key: 'reservations',
                label: `预扣记录（${detail.reservations.length}）`,
                children: (
                  <Table
                    rowKey="reservation_id"
                    size="small"
                    columns={[
                      {
                        title: '预扣 ID',
                        key: 'reservation_id',
                        width: 230,
                        render: (_: unknown, record: BillingAccountDetail['reservations'][number]) => (
                          <span className="cq-ops-code">{record.reservation_id}</span>
                        ),
                      },
                      {
                        title: '计费上下文',
                        key: 'context_id',
                        width: 230,
                        render: (_: unknown, record: BillingAccountDetail['reservations'][number]) => (
                          <span className="cq-ops-code">{record.context_id}</span>
                        ),
                      },
                      {
                        title: '预扣积分',
                        key: 'amount',
                        width: 110,
                        render: (_: unknown, record: BillingAccountDetail['reservations'][number]) => formatCredits(record.amount_micro),
                      },
                      {
                        title: '剩余未结',
                        key: 'outstanding',
                        width: 110,
                        render: (_: unknown, record: BillingAccountDetail['reservations'][number]) => formatCredits(record.outstanding_micro),
                      },
                      {
                        title: '状态',
                        key: 'status',
                        width: 120,
                        render: (_: unknown, record: BillingAccountDetail['reservations'][number]) => (
                          statusLabel(BILLING_RESERVATION_STATUS_MAP, record.status, record.status)
                        ),
                      },
                      {
                        title: '创建时间',
                        key: 'created_at',
                        width: 170,
                        render: (_: unknown, record: BillingAccountDetail['reservations'][number]) => formatDateTime(record.created_at),
                      },
                    ]}
                    dataSource={detail.reservations}
                    pagination={false}
                  />
                ),
              },
            ]}
          />
        </>
      )}

      <Modal
        open={adjustOpen}
        title="发放 / 扣除 / 补偿积分"
        okText="提交（写入流水）"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => { if (!saving) setAdjustOpen(false) }}
        onOk={() => void submitAdjust()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          {adjustError && <Alert type="error" showIcon title={adjustError} />}
          {adjustResult && (
            <Alert
              type={adjustResult.status === 'created' ? 'success' : 'info'}
              showIcon
              title={`操作结果：${adjustResult.status}`}
              description={(
                <span>
                  {adjustResult.detail || '已生成批次与流水，不直改余额'}
                  {adjustResult.available_micro !== undefined
                    ? `；当前可用 ${formatCredits(adjustResult.available_micro)} 积分`
                    : ''}
                </span>
              )}
            />
          )}
          <Alert
            type="warning"
            showIcon
            title="资金操作说明"
            description="发放/扣除/补偿只会生成积分批次与 append-only 流水，不直接改动历史记录；扣除不得超过可用余额（不允许负余额）。操作需二次验证并写入计费审计。"
          />
          <Form form={form} layout="vertical">
            <Form.Item label="操作类型" name="type" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: 'grant', label: '后台发放（ADJUST_GRANT）' },
                  { value: 'deduct', label: '后台扣除（DEDUCT，不超过可用余额）' },
                  { value: 'compensate', label: '补偿发放（ADJUST_COMPENSATION）' },
                ]}
              />
            </Form.Item>
            <Form.Item
              label="积分数量（1 积分起，可小数）"
              name="credits"
              rules={[{ required: true, message: '请输入积分数量' }]}
            >
              <InputNumber min={0} step={1} style={{ width: '100%' }} />
            </Form.Item>
            {adjustType === 'grant' && (
              <Form.Item label="有效期（天，0 = 长期有效）" name="validity_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
            )}
            {wallet && (
              <div className="cq-ops-form-hint">
                当前可用 {formatCredits(wallet.available_micro)} 积分 / 冻结 {formatCredits(wallet.frozen_micro)} 积分
              </div>
            )}
            <Form.Item
              label="操作原因（必填，将记入计费审计）"
              name="reason"
              rules={[{ required: true, message: '请填写操作原因' }]}
            >
              <Input.TextArea rows={2} maxLength={500} placeholder="例如：任务异常补偿 / 人工调整" />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
