import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, DatePicker, Input, Select, Table, Tag, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { Dayjs } from 'dayjs'
import { ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import { usersApi, type UserItem, type UserListFilters, type UserStatus } from '../../api/users'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import { navigate } from '../../router/hash'
import { formatCredits, formatDateTime, formatDuration } from '../../utils/format'
import { USER_STATUS_MAP, statusLabel } from '../../utils/statusMaps'

type RangeValue = [Dayjs | null, Dayjs | null] | null

const STATUS_COLOR: Record<string, string> = {
  active: 'green',
  disabled: 'red',
  pending_deletion: 'orange',
  deleted: 'default',
}

const STATUS_OPTIONS: Array<{ value: UserStatus; label: string }> = [
  { value: 'active', label: '正常' },
  { value: 'disabled', label: '已封禁' },
  { value: 'pending_deletion', label: '注销冷静期' },
  { value: 'deleted', label: '已注销' },
]

const SORT_OPTIONS = [
  { value: 'created_at_desc', label: '注册时间从新到旧' },
  { value: 'created_at_asc', label: '注册时间从旧到新' },
  { value: 'updated_at_desc', label: '最近更新' },
]

export default function UsersPage() {
  const { hasPerm } = useAuth()
  const canReadCredit = hasPerm('billing.read')
  const canPii = hasPerm('ops.user.pii.read')

  const [items, setItems] = useState<UserItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<UserStatus | undefined>()
  const [sort, setSort] = useState<UserListFilters['sort']>('created_at_desc')
  const [range, setRange] = useState<RangeValue>(null)
  const [showPii, setShowPii] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const filters: UserListFilters = {
        q: query.trim() || undefined,
        status,
        sort,
        page,
        page_size: pageSize,
        registered_from: range?.[0] ? range[0].startOf('day').toISOString() : undefined,
        registered_to: range?.[1] ? range[1].endOf('day').toISOString() : undefined,
      }
      const res = await usersApi.list(filters)
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '用户列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [query, status, sort, page, pageSize, range])

  useEffect(() => { void load() }, [load])

  const columns: ColumnsType<UserItem> = [
    {
      title: '用户',
      key: 'user',
      width: 240,
      fixed: 'left',
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Typography.Text className="cq-ops-code" copyable={{ text: record.user_id }}>
            {record.user_id}
          </Typography.Text>
          <span className="cq-ops-inline-muted">
            {record.display_name || '—'} · 来源 {record.source || '—'}
          </span>
        </div>
      ),
    },
    {
      title: '手机号',
      key: 'phone',
      width: 140,
      render: (_, record) => (
        <span>
          {showPii && canPii && record.phone_full ? record.phone_full : (record.phone_masked || '—')}
        </span>
      ),
    },
    {
      title: '微信关联（分字段）',
      key: 'wechat',
      width: 230,
      render: (_, record) => (
        record.wechat_bound ? (
          <div className="cq-ops-stack-tight">
            <span className="cq-ops-inline-muted">
              open_id：{record.open_id_masked || '—'}
              {record.wechat_provider_type ? `（${record.wechat_provider_type === 'miniapp' ? '小程序' : '网站应用'}）` : ''}
            </span>
            <span className="cq-ops-inline-muted">union_id：{record.union_id_masked || '—'}</span>
            <span className="cq-ops-inline-muted">昵称：{record.wechat_nickname || '—'}</span>
          </div>
        ) : (
          <span className="cq-ops-muted">未绑定</span>
        )
      ),
    },
    {
      title: '注册时间',
      dataIndex: 'registered_at',
      key: 'registered_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '上次登录',
      dataIndex: 'last_login_at',
      key: 'last_login_at',
      width: 170,
      render: (value: string | null) => formatDateTime(value),
    },
    {
      title: '状态',
      key: 'status',
      width: 110,
      render: (_, record) => (
        <Tag color={STATUS_COLOR[record.status] ?? 'default'}>
          {statusLabel(USER_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '可用 / 冻结积分',
      key: 'credit',
      width: 160,
      render: (_, record) => {
        if (!canReadCredit || !record.credit || record.credit.available === false) {
          return <span className="cq-ops-muted">无权限/未开通</span>
        }
        return (
          <div className="cq-ops-stack-tight">
            <span>{formatCredits(record.credit.available_micro)}</span>
            <span className="cq-ops-inline-muted">冻结 {formatCredits(record.credit.frozen_micro)}</span>
          </div>
        )
      },
    },
    {
      title: '累计充值 / 消费',
      key: 'totals',
      width: 170,
      render: (_, record) => {
        if (!canReadCredit || !record.credit || record.credit.available === false) {
          return <span className="cq-ops-muted">无权限/未开通</span>
        }
        return (
          <div className="cq-ops-stack-tight">
            <span>充值 {record.credit.recharge_cents !== undefined ? `¥${(record.credit.recharge_cents / 100).toFixed(2)}` : '—'}</span>
            <span className="cq-ops-inline-muted">消费 {formatCredits(record.credit.credits_consumed_micro)} 积分</span>
          </div>
        )
      },
    },
    {
      title: '使用时长',
      key: 'usage',
      width: 120,
      render: (_, record) => (
        record.usage ? formatDuration(record.usage.active_seconds) : '—'
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      fixed: 'right',
      render: (_, record) => (
        <Button
          size="small"
          onClick={() => navigate(`/users/${encodeURIComponent(record.user_id)}`)}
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
          <h2>用户列表</h2>
          <p className="cq-ops-page-desc">
            消费用户脱敏查询：UUID、手机号（默认脱敏，完整需 <code>ops.user.pii.read</code> + 审计）、
            微信字段分列（open_id / union_id / 昵称，不称“微信号”）、状态、积分与使用时长；
            不展示私人会话正文、个人文件与 Core 执行数据。
            {canPii && ' 当前账号具备完整手机号权限，切换显示会记录审计。'}
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canPii && (
            <Button onClick={() => setShowPii((value) => !value)}>
              {showPii ? '隐藏完整手机号' : '显示完整手机号（留审计）'}
            </Button>
          )}
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item cq-ops-filter-item-grow">
          <Input.Search
            allowClear
            placeholder="按 user_id / 用户名 / 手机号搜索"
            enterButton="搜索"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onSearch={() => { setPage(1); void load() }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="账号状态"
            value={status}
            style={{ width: 150 }}
            options={STATUS_OPTIONS}
            onChange={(value) => { setStatus(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Select
            value={sort}
            style={{ width: 180 }}
            options={SORT_OPTIONS}
            onChange={(value) => { setSort(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <DatePicker.RangePicker
            format="YYYY-MM-DD"
            value={range}
            onChange={(value) => { setRange(value as RangeValue); setPage(1) }}
          />
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<UserItem>
        rowKey="user_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1480 }}
        locale={{ emptyText: <EmptyState title="暂无用户数据" description="调整筛选条件后重试" /> }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 个用户`,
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
