import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Input, Select, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { AuditOutlined, ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type BillingAccountListItem } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import PageHeader from '../../components/common/PageHeader'
import SummaryStrip from '../../components/common/SummaryStrip'
import { CreditsText } from '../../components/common/AmountText'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatDateTime, formatNumber } from '../../utils/format'
import { opsLink, rememberListQuery } from '../../utils/links'
import {
  BILLING_ACCOUNT_STATUS_MAP,
  BILLING_WALLET_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'

const ACCOUNT_STATUS_COLOR: Record<string, string> = {
  active: 'green',
  frozen: 'orange',
  closed: 'default',
  disabled: 'default',
}

const ACCOUNT_LIST_SCOPE = 'billing-accounts'

/** 账户管理列表：真实账户/钱包状态与积分资产；详情（批次/流水/预扣/调整）进入独立详情页。 */
export default function BillingAccountsPage() {
  const { hasPerm } = useAuth()
  const canAdjust = hasPerm('billing.account.adjust')
  const canAudit = hasPerm('billing.audit.read')
  const url = useUrlQuery()

  const keyword = url.get('q', '')
  const status = url.get('status', '')
  const page = Math.max(1, url.getNumber('page', 1))
  const pageSize = 20

  const [keywordInput, setKeywordInput] = useState(keyword)
  const [items, setItems] = useState<BillingAccountListItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [summary, setSummary] = useState<{
    total: number
    active: number
    frozen: number
    closed: number
  } | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(false)

  useEffect(() => { setKeywordInput(keyword) }, [keyword])
  useEffect(() => { rememberListQuery(ACCOUNT_LIST_SCOPE, url.query) }, [url.query])

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listAccounts({
        keyword: keyword || undefined,
        status: status || undefined,
        page,
        page_size: pageSize,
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
  }, [keyword, status, page])

  useEffect(() => { void load() }, [load])

  const loadSummary = useCallback(async () => {
    setSummaryLoading(true)
    try {
      const [all, active, frozen, closed] = await Promise.all([
        billingOpsApi.listAccounts({ page: 1, page_size: 1 }),
        billingOpsApi.listAccounts({ status: 'active', page: 1, page_size: 1 }),
        billingOpsApi.listAccounts({ status: 'frozen', page: 1, page_size: 1 }),
        billingOpsApi.listAccounts({ status: 'closed', page: 1, page_size: 1 }),
      ])
      setSummary({
        total: all.total ?? 0,
        active: active.total ?? 0,
        frozen: frozen.total ?? 0,
        closed: closed.total ?? 0,
      })
    } catch {
      setSummary(null)
    } finally {
      setSummaryLoading(false)
    }
  }, [])

  useEffect(() => { void loadSummary() }, [loadSummary])

  function resetFilters() {
    url.setParams({ q: undefined, status: undefined, page: undefined })
  }

  const columns: ColumnsType<BillingAccountListItem> = useMemo(() => [
    {
      title: '用户（脱敏）/ 账户 ID',
      key: 'user',
      width: 280,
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
      key: 'wallet_status',
      width: 110,
      render: (_, record) => (
        <Tag color={record.wallet_status === 'active' ? 'green' : 'orange'}>
          {statusLabel(BILLING_WALLET_STATUS_MAP, record.wallet_status)}
        </Tag>
      ),
    },
    {
      title: '可用积分',
      key: 'available',
      width: 160,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.available_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.available_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '冻结积分',
      key: 'frozen',
      width: 160,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.frozen_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.frozen_micro)} micro</span>
        </div>
      ),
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
      width: 120,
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
  ], [])

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="账户管理"
        description="个人计费账户与积分资产查询：账户/钱包状态、可用与冻结积分；积分批次、流水、预扣记录与调整入口在独立账户详情页。资金操作只生成批次与 append-only 流水、不直改余额。"
        actions={(
          <>
            {canAudit && (
              <Button
                icon={<AuditOutlined />}
                onClick={() => navigate(opsLink('/billing/audit'))}
              >
                计费审计
              </Button>
            )}
            <Button
              icon={<ReloadOutlined />}
              loading={loading || summaryLoading}
              onClick={() => { void load(); void loadSummary() }}
            >
              刷新
            </Button>
          </>
        )}
      />

      <SummaryStrip
        loading={summaryLoading && !summary}
        items={[
          {
            key: 'total',
            label: '账户总数',
            value: summary ? summary.total : undefined,
            hint: '后端 list total（全部账户）',
            tone: 'primary',
            definition: '账户列表接口不带筛选的真实 total，统计时点为本次刷新',
          },
          {
            key: 'active',
            label: '正常账户',
            value: summary ? summary.active : undefined,
            hint: 'status = active',
            tone: 'success',
            active: status === 'active',
            definition: 'status=active 的账户真实总数，点击筛选',
            onClick: () => url.setParams({ status: status === 'active' ? undefined : 'active', page: undefined }),
          },
          {
            key: 'frozen',
            label: '已冻结账户',
            value: summary ? summary.frozen : undefined,
            hint: 'status = frozen',
            tone: summary && summary.frozen > 0 ? 'warning' : 'default',
            active: status === 'frozen',
            definition: 'status=frozen 的账户真实总数，点击筛选',
            onClick: () => url.setParams({ status: status === 'frozen' ? undefined : 'frozen', page: undefined }),
          },
          {
            key: 'closed',
            label: '已关闭账户',
            value: summary ? summary.closed : undefined,
            hint: 'status = closed',
            active: status === 'closed',
            definition: 'status=closed 的账户真实总数，点击筛选',
            onClick: () => url.setParams({ status: status === 'closed' ? undefined : 'closed', page: undefined }),
          },
        ]}
      />

      <FilterBar actions={<Button onClick={resetFilters}>重置筛选</Button>}>
        <FilterField label="账户状态">
          <Select
            allowClear
            style={{ width: 150 }}
            placeholder="全部状态"
            value={status || undefined}
            options={[
              { value: 'active', label: '正常' },
              { value: 'frozen', label: '已冻结' },
              { value: 'closed', label: '已关闭' },
            ]}
            onChange={(value) => url.setParams({ status: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="按 account_id 或完整 user_id 搜索（后端模糊匹配）" grow>
          <Input.Search
            allowClear
            enterButton="搜索"
            placeholder="输入 account_id 或完整 user_id（不能用脱敏值搜索）"
            value={keywordInput}
            onChange={(event) => {
              const next = event.target.value
              setKeywordInput(next)
              if (!next) url.setParams({ q: undefined, page: undefined })
            }}
            onSearch={(value) => url.setParams({ q: value.trim() || undefined, page: undefined })}
          />
        </FilterField>
      </FilterBar>

      <div className="cq-ops-inline-notice">
        <div>
          <strong>搜索能力说明：</strong>账户列表接口仅支持按 <span className="cq-ops-code">account_id</span> 或完整{' '}
          <span className="cq-ops-code">user_id</span> 模糊匹配；列表仅展示脱敏 user_id，<strong>不能用脱敏值精确搜索</strong>；
          不支持用户名/手机号搜索（接口缺口）。
        </div>
        <div>
          <strong>列表字段说明：</strong>接口未返回预扣积分、最近变动时间，也不支持钱包状态/冻结/预扣筛选（接口缺口）；
          预扣明细与最近记录请进入账户详情查看。当前账号{canAdjust ? '具备' : '缺少'} billing.account.adjust 权限
          {canAdjust ? '，调整入口在账户详情页。' : '，仅在详情页只读查看，不展示调整入口。'}
        </div>
      </div>

      {error && (
        <Alert
          type="error"
          showIcon
          title={error}
          action={<Button size="small" onClick={() => void load()}>重试</Button>}
        />
      )}

      <Table<BillingAccountListItem>
        rowKey="account_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1180 }}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>没有符合条件的账户</strong>
              <span>调整筛选条件或重置筛选后重试；账户在用户首次产生计费行为时懒创建。</span>
            </div>
          ),
        }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 个账户`,
          onChange: (next) => url.setParams({ page: next > 1 ? next : undefined }),
        }}
      />
    </div>
  )
}
