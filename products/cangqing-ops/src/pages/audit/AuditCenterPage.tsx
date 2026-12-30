import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  DatePicker,
  Descriptions,
  Drawer,
  Input,
  Segmented,
  Select,
  Table,
  Tabs,
  Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { Dayjs } from 'dayjs'
import { ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  opsAuditApi,
  type AuditDetail,
  type AuditFacet,
  type AuditFilters,
  type AuditListItem,
  type LoginRecordScope,
  type UnifiedLoginRecord,
} from '../../api/opsAudit'
import { useAuth } from '../../auth/AuthContext'
import DiffSummary, { type DiffItem } from '../../components/sensitive/DiffSummary'
import EmptyState from '../../components/common/EmptyState'
import ErrorState from '../../components/common/ErrorState'
import { billingOpsApi, type BillingAuditItem } from '../../api/billingOps'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'

type RangeValue = [Dayjs | null, Dayjs | null] | null

const RESULT_OPTIONS = [
  { value: 'success', label: '成功' },
  { value: 'failed', label: '失败' },
]

const LOGIN_RESULT_OPTIONS = [
  { value: 'success', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'locked', label: '锁定' },
]

const CONSUMER_LOGIN_STATUS_OPTIONS = [
  { value: 'active', label: '有效会话' },
  { value: 'revoked', label: '已下线' },
  { value: 'expired', label: '已过期' },
]

const CONSUMER_LOGIN_STATUS_MAP: Record<string, string> = {
  active: '有效会话',
  revoked: '已下线',
  expired: '已过期',
}

const CLIENT_TYPE_MAP: Record<string, string> = {
  web: '网页版',
  miniapp: '小程序',
  wechat_channel: '微信渠道',
}

const LOGIN_REASON_MAP: Record<string, string> = {
  ok: '登录成功',
  invalid_credentials: '账号或密码错误',
  unknown_user: '账号不存在',
  account_disabled: '账号已停用',
  account_locked: '账号锁定中',
  rate_limited: '失败次数过多限流',
}

const TARGET_TYPE_OPTIONS = [
  { value: 'ops_account', label: '运营账号' },
  { value: 'ops_role', label: '运营角色' },
  { value: 'ops_session', label: '运营会话' },
  { value: 'ops_agent', label: '内部智能体' },
  { value: 'ops_skill', label: '技能' },
  { value: 'privacy_document', label: '隐私协议' },
  { value: 'ops_audit', label: '审计记录' },
  { value: 'consumer_user', label: '消费用户' },
  { value: 'ops_feedback', label: '用户反馈' },
  { value: 'minor_mode_policy', label: '未成年人模式策略' },
  { value: 'ops_analytics', label: '经营分析' },
]

function rangeToIso(range: RangeValue): { start?: string; end?: string } {
  if (!range) return {}
  const [start, end] = range
  return {
    start: start ? start.toISOString() : undefined,
    end: end ? end.toISOString() : undefined,
  }
}

function resultTag(result: string) {
  if (result === 'success') return <Tag color="green">成功</Tag>
  if (result === 'failed') return <Tag color="red">失败</Tag>
  if (result === 'locked') return <Tag color="orange">锁定</Tag>
  return <Tag>{result || '—'}</Tag>
}

export default function AuditCenterPage() {
  const { hasPerm } = useAuth()
  const canOpsAudit = hasPerm('ops.audit.read')
  const canBillingAudit = hasPerm('billing.audit.read')
  const canUserRead = hasPerm('ops.user.read')

  const tabItems = useMemo(() => {
    const items: Array<{ key: string; label: string; children: React.ReactNode }> = []
    if (canOpsAudit) {
      items.push({ key: 'ops', label: '操作审计', children: <OpsAuditTab /> })
    }
    if (canBillingAudit) {
      items.push({ key: 'billing', label: '计费审计', children: <BillingAuditTab /> })
    }
    if (canOpsAudit || canUserRead) {
      items.push({ key: 'login', label: '登录记录', children: <LoginAuditTab /> })
    }
    return items
  }, [canOpsAudit, canBillingAudit, canUserRead])

  const defaultKey = canOpsAudit ? 'ops' : canBillingAudit ? 'billing' : 'login'

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>审计中心</h2>
          <p className="cq-ops-page-desc">
            运营操作审计、计费审计与登录记录只读可检索；审计记录 append-only，不提供修改/删除/还原入口。
            计费审计已接入真实 /api/billing/ops/audit（只读，含字段级 before/after）。
          </p>
        </div>
      </div>
      <Tabs defaultActiveKey={defaultKey} items={tabItems} destroyOnHidden />
    </div>
  )
}

function OpsAuditTab() {
  const { message } = App.useApp()
  const { hasAnyPerm } = useAuth()
  const [draftAccount, setDraftAccount] = useState('')
  const [draftKeyword, setDraftKeyword] = useState('')
  const [draftAction, setDraftAction] = useState<string | undefined>(undefined)
  const [draftTargetType, setDraftTargetType] = useState<string | undefined>(undefined)
  const [draftTargetId, setDraftTargetId] = useState('')
  const [draftResult, setDraftResult] = useState<string | undefined>(undefined)
  const [draftRange, setDraftRange] = useState<RangeValue>(null)

  const [filters, setFilters] = useState<AuditFilters>({})
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [items, setItems] = useState<AuditListItem[]>([])
  const [total, setTotal] = useState(0)
  const [facets, setFacets] = useState<{ actions: AuditFacet[]; target_types: AuditFacet[] }>({
    actions: [],
    target_types: [],
  })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [exporting, setExporting] = useState(false)

  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [detail, setDetail] = useState<AuditDetail | null>(null)

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true)
      setError(null)
      try {
        const response = await opsAuditApi.list({ ...filters, page, page_size: pageSize }, signal)
        setItems(response.items ?? [])
        setTotal(response.total ?? 0)
        setFacets({
          actions: response.facets?.actions ?? [],
          target_types: response.facets?.target_types ?? [],
        })
      } catch (err) {
        if (signal?.aborted) return
        setError(err)
        setItems([])
        setTotal(0)
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [filters, page, pageSize],
  )

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function applyFilters() {
    const range = rangeToIso(draftRange)
    setFilters({
      account: draftAccount.trim() || undefined,
      keyword: draftKeyword.trim() || undefined,
      action: draftAction || undefined,
      target_type: draftTargetType || undefined,
      target_id: draftTargetId.trim() || undefined,
      result: draftResult || undefined,
      start: range.start,
      end: range.end,
    })
    setPage(1)
  }

  function resetFilters() {
    setDraftAccount('')
    setDraftKeyword('')
    setDraftAction(undefined)
    setDraftTargetType(undefined)
    setDraftTargetId('')
    setDraftResult(undefined)
    setDraftRange(null)
    setFilters({})
    setPage(1)
  }

  async function openDetail(auditId: string) {
    setDetailOpen(true)
    setDetailLoading(true)
    setDetailError(null)
    setDetail(null)
    try {
      const response = await opsAuditApi.detail(auditId)
      setDetail(response.item)
    } catch (err) {
      setDetailError(errorMessage(err, '审计详情加载失败'))
    } finally {
      setDetailLoading(false)
    }
  }

  async function handleExport() {
    setExporting(true)
    try {
      await opsAuditApi.exportCsv(filters)
      message.success('审计记录已导出（导出操作已记入审计）')
    } catch (err) {
      message.error(errorMessage(err, '导出审计记录失败'))
    } finally {
      setExporting(false)
    }
  }

  function objectLink(audit: AuditListItem): { path: string; label: string } | null {
    const id = audit.target_id
    if (!id) return null
    if (
      audit.target_type === 'ops_account' &&
      hasAnyPerm(['ops.account.manage', 'ops.role.manage'])
    ) {
      return { path: '/ops-accounts', label: '查看运营账号' }
    }
    if (audit.target_type === 'ops_role' && hasAnyPerm(['ops.account.manage', 'ops.role.manage'])) {
      return { path: '/ops-accounts', label: '查看运营角色' }
    }
    if (audit.target_type === 'privacy_document' && hasAnyPerm(['ops.privacy.read'])) {
      return { path: '/privacy', label: '查看隐私协议' }
    }
    if (audit.target_type === 'ops_agent' && hasAnyPerm(['ops.agent.read'])) {
      return { path: `/agents/${encodeURIComponent(id)}`, label: '查看智能体详情' }
    }
    return null
  }

  const diffItems: DiffItem[] = (detail?.diff ?? []).map((entry) => ({
    field: entry.label || entry.field,
    before: entry.before,
    after: entry.after,
    masked: entry.masked,
  }))

  const link = detail
    ? objectLink(detail)
    : null

  const columns: ColumnsType<AuditListItem> = [
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 176,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作人',
      key: 'account',
      width: 180,
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>{row.account_name || '—'}</span>
          {row.account_id && <span className="cq-ops-inline-muted">{row.account_id}</span>}
        </div>
      ),
    },
    {
      title: '动作',
      key: 'action',
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>{row.action_label}</span>
          <span className="cq-ops-inline-muted">{row.action}</span>
        </div>
      ),
    },
    {
      title: '对象',
      key: 'target',
      render: (_, row) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>{row.target_type_label}</span>
          {row.target_id && <span className="cq-ops-inline-muted">{row.target_id}</span>}
        </div>
      ),
    },
    {
      title: '结果',
      dataIndex: 'result',
      key: 'result',
      width: 90,
      render: (value: string) => resultTag(value),
    },
    {
      title: 'IP',
      dataIndex: 'ip',
      key: 'ip',
      width: 130,
      render: (value: string) => value || '—',
    },
    {
      title: '操作',
      key: 'ops',
      width: 90,
      render: (_, row) => (
        <Button type="link" size="small" onClick={() => void openDetail(row.audit_id)}>
          详情
        </Button>
      ),
    },
  ]

  const actionOptions = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of facets.actions) map.set(item.value, item.label)
    if (draftAction && !map.has(draftAction)) map.set(draftAction, draftAction)
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }))
  }, [facets.actions, draftAction])

  const targetTypeOptions = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of TARGET_TYPE_OPTIONS) map.set(item.value, item.label)
    for (const item of facets.target_types) {
      if (!map.has(item.value)) map.set(item.value, item.label)
    }
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }))
  }, [facets.target_types])

  return (
    <div className="cq-ops-stack">
      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">关键词</span>
          <Input
            allowClear
            placeholder="动作/对象/原因"
            value={draftKeyword}
            onChange={(event) => setDraftKeyword(event.target.value)}
            onPressEnter={applyFilters}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">操作人</span>
          <Input
            allowClear
            placeholder="账号/账号 ID"
            value={draftAccount}
            onChange={(event) => setDraftAccount(event.target.value)}
            onPressEnter={applyFilters}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">动作类型</span>
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="全部动作"
            style={{ width: 190 }}
            options={actionOptions}
            value={draftAction}
            onChange={(value) => setDraftAction(value)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">对象类型</span>
          <Select
            allowClear
            placeholder="全部对象"
            style={{ width: 150 }}
            options={targetTypeOptions}
            value={draftTargetType}
            onChange={(value) => setDraftTargetType(value)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">对象 ID</span>
          <Input
            allowClear
            placeholder="对象 ID"
            value={draftTargetId}
            onChange={(event) => setDraftTargetId(event.target.value)}
            onPressEnter={applyFilters}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">结果</span>
          <Select
            allowClear
            placeholder="全部结果"
            style={{ width: 120 }}
            options={RESULT_OPTIONS}
            value={draftResult}
            onChange={(value) => setDraftResult(value)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">时间范围</span>
          <DatePicker.RangePicker
            showTime={{ format: 'HH:mm' }}
            format="YYYY-MM-DD HH:mm"
            value={draftRange}
            onChange={(value) => setDraftRange(value as RangeValue)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">&nbsp;</span>
          <div className="cq-ops-row">
            <Button type="primary" onClick={applyFilters}>
              查询
            </Button>
            <Button onClick={resetFilters}>重置</Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void load()}
              title="刷新"
              aria-label="刷新审计列表"
            />
            <Button loading={exporting} onClick={() => void handleExport()}>
              导出 CSV
            </Button>
          </div>
        </div>
      </div>

      {error ? (
        <ErrorState
          title="操作审计加载失败"
          message={errorMessage(error, '请稍后重试')}
          onRetry={() => void load()}
        />
      ) : (
        <Table<AuditListItem>
          size="small"
          rowKey="audit_id"
          loading={loading}
          columns={columns}
          dataSource={items}
          locale={{
            emptyText: (
              <EmptyState
                title="暂无审计记录"
                description="调整筛选条件或等待运营操作产生审计记录"
              />
            ),
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (count) => `共 ${count} 条`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage)
              setPageSize(nextSize)
            },
          }}
        />
      )}

      <Drawer
        open={detailOpen}
        width={640}
        title="审计详情"
        onClose={() => setDetailOpen(false)}
        destroyOnHidden
      >
        {detailLoading ? (
          <div className="cq-ops-muted">正在加载审计详情…</div>
        ) : detailError ? (
          <Alert type="error" showIcon title={detailError} />
        ) : detail ? (
          <div className="cq-ops-stack">
            <Descriptions column={1} size="small" bordered>
              <Descriptions.Item label="时间">{formatDateTime(detail.created_at)}</Descriptions.Item>
              <Descriptions.Item label="操作人">
                {detail.account_name || '—'}
                {detail.account_id ? `（${detail.account_id}）` : ''}
              </Descriptions.Item>
              <Descriptions.Item label="动作">
                {detail.action_label} <span className="cq-ops-inline-muted">{detail.action}</span>
              </Descriptions.Item>
              <Descriptions.Item label="对象">
                {detail.target_type_label}
                {detail.target_id ? ` · ${detail.target_id}` : ''}
                {link && (
                  <Button
                    type="link"
                    size="small"
                    onClick={() => {
                      setDetailOpen(false)
                      navigate(link.path)
                    }}
                  >
                    {link.label}
                  </Button>
                )}
              </Descriptions.Item>
              <Descriptions.Item label="结果">{resultTag(detail.result)}</Descriptions.Item>
              <Descriptions.Item label="IP">{detail.ip || '—'}</Descriptions.Item>
              <Descriptions.Item label="请求关联编号">
                {detail.request_id || '—'}
              </Descriptions.Item>
              <Descriptions.Item label="原因/备注">{detail.reason || '—'}</Descriptions.Item>
              {detail.error_summary && (
                <Descriptions.Item label="错误摘要">{detail.error_summary}</Descriptions.Item>
              )}
              {detail.user_agent && (
                <Descriptions.Item label="客户端摘要">{detail.user_agent}</Descriptions.Item>
              )}
            </Descriptions>

            <div>
              <div className="cq-ops-section-title">字段级变更</div>
              <DiffSummary items={diffItems} emptyText="无字段级变更" />
              <div className="cq-ops-muted cq-ops-margin-top-sm">
                敏感字段/凭证仅展示「已配置 / 已更新」，不展示原值；手机号、邮箱等个人信息已脱敏。
              </div>
            </div>
          </div>
        ) : null}
      </Drawer>
    </div>
  )
}

function LoginAuditTab() {
  const { hasPerm } = useAuth()
  const canOps = hasPerm('ops.audit.read')
  const canConsumer = hasPerm('ops.user.read') || hasPerm('ops.audit.read')
  const [scope, setScope] = useState<LoginRecordScope>(canOps ? 'ops' : 'consumer')
  const [draftKeyword, setDraftKeyword] = useState('')
  const [draftResult, setDraftResult] = useState<string | undefined>(undefined)
  const [draftRange, setDraftRange] = useState<RangeValue>(null)
  const [filters, setFilters] = useState<{
    keyword?: string
    result?: string
    start?: string
    end?: string
  }>({})
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [items, setItems] = useState<UnifiedLoginRecord[]>([])
  const [total, setTotal] = useState(0)
  const [boundary, setBoundary] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true)
      setError(null)
      try {
        const response = await opsAuditApi.loginRecords(
          { scope, ...filters, page, page_size: pageSize },
          signal,
        )
        setItems(response.items ?? [])
        setTotal(response.total ?? 0)
        setBoundary(response.boundary ?? '')
      } catch (err) {
        if (signal?.aborted) return
        setError(err)
        setItems([])
        setTotal(0)
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [scope, filters, page, pageSize],
  )

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function applyFilters() {
    const range = rangeToIso(draftRange)
    setFilters({
      keyword: draftKeyword.trim() || undefined,
      result: draftResult || undefined,
      start: range.start,
      end: range.end,
    })
    setPage(1)
  }

  function resetFilters() {
    setDraftKeyword('')
    setDraftResult(undefined)
    setDraftRange(null)
    setFilters({})
    setPage(1)
  }

  function switchScope(next: LoginRecordScope) {
    setScope(next)
    setDraftResult(undefined)
    setFilters({})
    setPage(1)
  }

  const scopeOptions = [
    ...(canOps ? [{ value: 'ops', label: '运营端登录' }] : []),
    ...(canConsumer ? [{ value: 'consumer', label: '消费端登录 / 会话（脱敏）' }] : []),
  ]

  const resultOptions = scope === 'ops' ? LOGIN_RESULT_OPTIONS : CONSUMER_LOGIN_STATUS_OPTIONS

  const opsColumns: ColumnsType<UnifiedLoginRecord> = [
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 180,
      render: (value: string) => formatDateTime(value),
    },
    { title: '账号', dataIndex: 'username', key: 'username', render: (value: string) => value || '—' },
    {
      title: '结果',
      dataIndex: 'result',
      key: 'result',
      width: 100,
      render: (value: string) => resultTag(value),
    },
    {
      title: '原因',
      dataIndex: 'reason',
      key: 'reason',
      render: (value: string) => LOGIN_REASON_MAP[value] ?? (value || '—'),
    },
    {
      title: 'IP（脱敏）',
      dataIndex: 'ip',
      key: 'ip',
      render: (value: string) => value || '—',
    },
  ]

  const consumerColumns: ColumnsType<UnifiedLoginRecord> = [
    {
      title: '会话创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 180,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '用户（脱敏）',
      key: 'user',
      width: 240,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.user_id || '—'}</span>
          <span className="cq-ops-inline-muted">{record.username_masked || '—'}</span>
        </div>
      ),
    },
    {
      title: '客户端',
      dataIndex: 'client_type',
      key: 'client_type',
      width: 100,
      render: (value: string) => CLIENT_TYPE_MAP[value] ?? (value || '—'),
    },
    {
      title: '设备摘要',
      dataIndex: 'device_summary',
      key: 'device_summary',
      render: (value: string) => value || '—',
    },
    {
      title: '最近活跃',
      dataIndex: 'last_seen_at',
      key: 'last_seen_at',
      width: 180,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '会话状态',
      key: 'status',
      width: 180,
      render: (_, record) => (
        <Tag color={record.status === 'active' ? 'green' : record.status === 'revoked' ? 'default' : 'orange'}>
          {CONSUMER_LOGIN_STATUS_MAP[record.status ?? ''] ?? (record.status || '—')}
          {record.status === 'revoked' && record.revoked_reason ? `（${record.revoked_reason}）` : ''}
        </Tag>
      ),
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Alert
        type="info"
        showIcon
        title="运营端登录记录（账号/结果/原因/IP 脱敏）与消费端登录/会话记录（脱敏摘要，不展示私人会话与文件内容）"
        description={
          boundary ||
          '消费端登录记录按权限边界展示脱敏/合规字段（user_id、账号脱敏、客户端、设备摘要、会话状态）；分页与筛选由服务端控制。'
        }
      />
      <div className="cq-ops-row">
        <Segmented
          value={scope}
          options={scopeOptions}
          onChange={(value) => switchScope(value as LoginRecordScope)}
        />
      </div>
      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">
            {scope === 'ops' ? '运营账号' : '用户 user_id / 手机号关键字'}
          </span>
          <Input
            allowClear
            placeholder={scope === 'ops' ? '运营账号' : 'user_id 或手机号'}
            value={draftKeyword}
            onChange={(event) => setDraftKeyword(event.target.value)}
            onPressEnter={applyFilters}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">{scope === 'ops' ? '结果' : '会话状态'}</span>
          <Select
            allowClear
            placeholder="全部"
            style={{ width: 140 }}
            options={resultOptions}
            value={draftResult}
            onChange={(value) => setDraftResult(value)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">时间范围</span>
          <DatePicker.RangePicker
            showTime={{ format: 'HH:mm' }}
            format="YYYY-MM-DD HH:mm"
            value={draftRange}
            onChange={(value) => setDraftRange(value as RangeValue)}
          />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-form-hint">&nbsp;</span>
          <div className="cq-ops-row">
            <Button type="primary" onClick={applyFilters}>
              查询
            </Button>
            <Button onClick={resetFilters}>重置</Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => void load()}
              title="刷新"
              aria-label="刷新登录记录"
            />
          </div>
        </div>
      </div>

      {error ? (
        <ErrorState
          title="登录记录加载失败"
          message={errorMessage(error, '请稍后重试')}
          onRetry={() => void load()}
        />
      ) : (
        <Table<UnifiedLoginRecord>
          size="small"
          rowKey={(record) => record.attempt_id || record.session_id || ''}
          loading={loading}
          columns={scope === 'ops' ? opsColumns : consumerColumns}
          dataSource={items}
          scroll={scope === 'ops' ? undefined : { x: 1100 }}
          locale={{
            emptyText: (
              <EmptyState
                title="暂无登录记录"
                description={
                  scope === 'ops'
                    ? '运营账号登录后将在此记录结果与脱敏 IP'
                    : '消费端 Web / 小程序登录会话将在此展示脱敏摘要'
                }
              />
            ),
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (count) => `共 ${count} 条`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage)
              setPageSize(nextSize)
            },
          }}
        />
      )}
    </div>
  )
}

function BillingAuditTab() {
  const [items, setItems] = useState<BillingAuditItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [actionFilter, setActionFilter] = useState('')
  const [loading, setLoading] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  const [selected, setSelected] = useState<BillingAuditItem | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setListError(null)
    try {
      const res = await billingOpsApi.listAudit({
        action: actionFilter.trim() || undefined,
        page,
        page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setListError(errorMessage(err, '计费审计加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [actionFilter, page, pageSize])

  useEffect(() => { void load() }, [load])

  const columns: ColumnsType<BillingAuditItem> = [
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '动作',
      key: 'action',
      width: 230,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.action}</span>
          <span className="cq-ops-inline-muted">
            {record.target_type || '—'}
            {record.target_id ? ` · ${record.target_id}` : ''}
          </span>
        </div>
      ),
    },
    {
      title: '操作人',
      dataIndex: 'actor_name',
      key: 'actor_name',
      width: 130,
      render: (value: string) => value || '—',
    },
    {
      title: '原因',
      dataIndex: 'reason',
      key: 'reason',
      width: 220,
      render: (value: string) => value || '—',
    },
    {
      title: '结果',
      key: 'result',
      width: 90,
      render: (_, record) => (
        <Tag color={record.result === 'success' ? 'green' : 'orange'}>{record.result || '—'}</Tag>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 90,
      fixed: 'right',
      render: (_, record) => (
        <Button size="small" onClick={() => setSelected(record)}>查看详情</Button>
      ),
    },
  ]

  return (
    <div className="cq-ops-stack">
      <Alert
        type="info"
        showIcon
        title="计费审计只读（append-only）"
        description="记录计费账户调整、规则修改、套餐/渠道变更、订单处置、退款审核、对账与差异处置等敏感操作；不提供修改/删除/还原入口，不记录密钥明文。"
      />
      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item cq-ops-filter-item-grow">
          <Input.Search
            allowClear
            placeholder="按动作精确筛选，如 billing.refund.approve / billing.account.grant"
            enterButton="搜索"
            value={actionFilter}
            onChange={(event) => setActionFilter(event.target.value)}
            onSearch={() => { setPage(1); void load() }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>
      {listError && <Alert type="error" showIcon title={listError} />}
      {!listError && !loading && items.length === 0 ? (
        <EmptyState title="暂无计费审计记录" description="计费敏感写操作发生后将在此展示，记录只读不可改删。" />
      ) : (
        <Table<BillingAuditItem>
          rowKey="audit_id"
          loading={loading}
          columns={columns}
          dataSource={items}
          scroll={{ x: 1000 }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (count) => `共 ${count} 条计费审计记录`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage)
              if (nextSize !== pageSize) {
                setPageSize(nextSize)
                setPage(1)
              }
            },
          }}
        />
      )}
      <Drawer
        open={Boolean(selected)}
        title="计费审计详情（只读）"
        width={620}
        onClose={() => setSelected(null)}
        destroyOnHidden
      >
        {selected && (
          <div className="cq-ops-stack">
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                { key: 'audit_id', label: '审计 ID', children: <span className="cq-ops-code">{selected.audit_id}</span> },
                { key: 'action', label: '动作', children: <span className="cq-ops-code">{selected.action}</span> },
                {
                  key: 'target',
                  label: '对象',
                  children: `${selected.target_type || '—'} · ${selected.target_id || '—'}`,
                },
                { key: 'actor', label: '操作人', children: selected.actor_name || '—' },
                { key: 'reason', label: '原因', children: selected.reason || '—' },
                { key: 'result', label: '结果', children: selected.result || '—' },
                { key: 'created_at', label: '时间', children: formatDateTime(selected.created_at) },
              ]}
            />
            <div>
              <div className="cq-ops-muted">变更前（before）</div>
              <pre className="cq-ops-code">{JSON.stringify(selected.before ?? {}, null, 2)}</pre>
            </div>
            <div>
              <div className="cq-ops-muted">变更后（after）</div>
              <pre className="cq-ops-code">{JSON.stringify(selected.after ?? {}, null, 2)}</pre>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  )
}
