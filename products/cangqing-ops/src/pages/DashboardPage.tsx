import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Alert, App, Button, DatePicker, Select, Table, Tag } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import type { ColumnsType } from 'antd/es/table'
import {
  BarChartOutlined,
  CalendarOutlined,
  ClockCircleOutlined,
  CommentOutlined,
  DownloadOutlined,
  FilterOutlined,
  FireOutlined,
  LineChartOutlined,
  MessageOutlined,
  ReloadOutlined,
  TeamOutlined,
  UserAddOutlined,
  WalletOutlined,
} from '@ant-design/icons'
import {
  analyticsApi,
  type ActivityResponse,
  type AnalyticsFilters,
  type AnalyticsOverview,
  type BillingMetricResponse,
  type DevicesResponse,
  type DistributionResponse,
  type MetricEnvelope,
  type RetentionResponse,
  type TrendsResponse,
} from '../api/analytics'
import { errorMessage } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import BarChart, { ChartDataTable } from '../components/analytics/BarChart'
import TrendLineChart from '../components/analytics/TrendLineChart'
import EmptyChart from '../components/analytics/EmptyChart'
import MetricCardWithDefinition, { type MetricDefinition } from '../components/analytics/MetricCardWithDefinition'
import EmptyState from '../components/common/EmptyState'
import ErrorState from '../components/common/ErrorState'
import ModuleUnavailableNotice from '../components/common/ModuleUnavailableNotice'
import ConfirmDangerModal from '../components/sensitive/ConfirmDangerModal'
import { navigate } from '../router/hash'
import {
  formatCentsToYuan,
  formatCredits,
  formatDuration,
  formatNumber,
} from '../utils/format'
import { BILLING_MODE_MAP, statusLabel } from '../utils/statusMaps'

type RangeValue = [Dayjs | null, Dayjs | null] | null
type Granularity = 'day' | 'week' | 'month'

const CLIENT_OPTIONS = [
  { value: 'all', label: '全部客户端' },
  { value: 'web', label: '网页版' },
  { value: 'miniapp', label: '小程序' },
]

const GRANULARITY_OPTIONS: Array<{ value: Granularity; label: string }> = [
  { value: 'day', label: '按日' },
  { value: 'week', label: '按周' },
  { value: 'month', label: '按月' },
]

const TREND_METRIC_OPTIONS = [
  { value: 'dau', label: 'DAU（日活跃用户数）' },
  { value: 'new_users', label: '新增用户数' },
  { value: 'active_seconds', label: '有效使用时长' },
  { value: 'session_count', label: '会话数量' },
  { value: 'message_count', label: '消息数' },
  { value: 'recharge_cents', label: '充值金额' },
  { value: 'refund_cents', label: '退款金额' },
  { value: 'credits_consumed', label: '积分消费' },
]

function formatMetricValue(metric: string, value: number): string {
  if (metric === 'active_seconds') return formatDuration(value)
  if (metric === 'recharge_cents' || metric === 'refund_cents') return formatCentsToYuan(value)
  if (metric === 'credits_consumed') return `${formatCredits(value)} 积分`
  return formatNumber(value)
}

function OverviewValue({ metricKey, value, definition }: {
  metricKey: string
  value: unknown
  definition?: MetricDefinition
}) {
  if (!definition || definition.available === false || definition.empty) return null
  if (value === null || value === undefined) return null
  if (typeof value !== 'number') return String(value)
  return metricKey === 'active_seconds' ? formatDuration(value) : formatNumber(value)
}

const SECTIONS = [
  { key: 'registered_users', label: '注册用户总数', icon: <TeamOutlined />, tone: 1 },
  { key: 'new_users', label: '新增用户数', icon: <UserAddOutlined />, tone: 3 },
  { key: 'dau', label: 'DAU（日活跃用户数）', icon: <FireOutlined />, tone: 4 },
  { key: 'wau', label: 'WAU（周活跃用户数）', icon: <CalendarOutlined />, tone: 5 },
  { key: 'mau', label: 'MAU（月活跃用户数）', icon: <CalendarOutlined />, tone: 6 },
  { key: 'active_seconds', label: '有效使用时长', icon: <ClockCircleOutlined />, tone: 2 },
  { key: 'session_count', label: '会话数量', icon: <MessageOutlined />, tone: 5 },
  { key: 'message_count', label: '消息数', icon: <CommentOutlined />, tone: 1 },
] as const

function DefinitionNote({ definition }: { definition?: Record<string, unknown> }) {
  if (!definition) return null
  const text = String(definition.definition || '')
  const source = String(definition.source || '')
  const period = String(definition.period || '')
  const status = String(definition.definition_status || '')
  const filterNote = String(definition.filter_note || '')
  if (!text && !source && !period && !status && !filterNote) return null
  return (
    <div className="cq-ops-muted">
      {text}
      {source && <> · 来源：{source}</>}
      {period && <> · 周期：{period}</>}
      {status && <> · <Tag>{status}</Tag></>}
      {filterNote && <> · {filterNote}</>}
    </div>
  )
}

function BillingBlock({ title, data, children }: {
  title: string
  data: BillingMetricResponse | null
  children: (value: Record<string, unknown>) => ReactNode
}) {
  if (!data) return <EmptyState title={`${title}加载中…`} />
  if (data.available === false) {
    return (
      <Alert
        type="info"
        showIcon
        title={`${title}：依赖计费/未开通`}
        description={data.unavailable_reason || '计费依赖未就绪或当前计费模式 off，不展示伪造数据。'}
      />
    )
  }
  if (data.empty || !data.value) {
    return (
      <div className="cq-ops-stack">
        <Alert type="info" showIcon title={`${title}暂无数据（不填假 0）`} />
        <EmptyChart title={`${title}暂无数据`} columns={['指标', '数值']} />
      </div>
    )
  }
  return <>{children(data.value)}</>
}

export default function DashboardPage() {
  const { message } = App.useApp()
  const { user, devMode, backendUnavailable, systemStatus, hasPerm, systemStatusError } = useAuth()
  const [range, setRange] = useState<RangeValue>(() => [dayjs().subtract(29, 'day').startOf('day'), dayjs().endOf('day')])
  const [datePreset, setDatePreset] = useState<'7d' | '30d' | '90d' | 'latest' | 'custom'>('30d')
  const [client, setClient] = useState('all')
  const [granularity, setGranularity] = useState<Granularity>('day')
  const [trendMetric, setTrendMetric] = useState('dau')
  const [exportOpen, setExportOpen] = useState(false)

  const [overview, setOverview] = useState<AnalyticsOverview | null>(null)
  const [trends, setTrends] = useState<TrendsResponse | null>(null)
  const [trendError, setTrendError] = useState<string | null>(null)
  const [trendLoading, setTrendLoading] = useState(false)
  const [activity, setActivity] = useState<ActivityResponse | null>(null)
  const [retention, setRetention] = useState<RetentionResponse | null>(null)
  const [conversion, setConversion] = useState<BillingMetricResponse | null>(null)
  const [credits, setCredits] = useState<BillingMetricResponse | null>(null)
  const [cost, setCost] = useState<BillingMetricResponse | null>(null)
  const [distribution, setDistribution] = useState<DistributionResponse | null>(null)
  const [devices, setDevices] = useState<DevicesResponse | null>(null)
  const [loading, setLoading] = useState(!devMode)
  const [error, setError] = useState<string | null>(null)
  const loadAllRequestId = useRef(0)
  const loadTrendsRequestId = useRef(0)

  const filters = useMemo<AnalyticsFilters>(() => ({
    from: range?.[0]?.format('YYYY-MM-DD'),
    to: range?.[1]?.format('YYYY-MM-DD'),
    client: client === 'all' ? undefined : client,
  }), [range, client])

  const applyDatePreset = (preset: '7d' | '30d' | '90d' | 'latest') => {
    setDatePreset(preset)
    if (preset === 'latest') {
      setRange(null)
      return
    }
    const days = Number(preset.slice(0, -1))
    setRange([dayjs().subtract(days - 1, 'day').startOf('day'), dayjs().endOf('day')])
  }

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    const requestId = ++loadAllRequestId.current
    setLoading(true)
    setError(null)
    try {
      const results = await Promise.allSettled([
        analyticsApi.overview(filters, signal),
        analyticsApi.activity(filters, signal),
        analyticsApi.retention(filters, signal),
        analyticsApi.conversion({}, signal),
        analyticsApi.credits({ from: filters.from, to: filters.to }, signal),
        analyticsApi.cost({}, signal),
        analyticsApi.distribution(filters, signal),
        analyticsApi.devices(filters, signal),
      ])
      if (signal?.aborted || requestId !== loadAllRequestId.current) return
      const failed: string[] = []
      const [ov, act, ret, conv, cred, costRes, dist, dev] = results
      // 筛选条件变化后，失败区块必须清空旧结果，避免把上一次筛选的数据误显示为当前数据。
      if (ov.status === 'fulfilled') setOverview(ov.value); else { setOverview(null); failed.push('总览') }
      if (act.status === 'fulfilled') setActivity(act.value); else { setActivity(null); failed.push('活跃时段') }
      if (ret.status === 'fulfilled') setRetention(ret.value); else { setRetention(null); failed.push('留存') }
      if (conv.status === 'fulfilled') setConversion(conv.value); else { setConversion(null); failed.push('转化') }
      if (cred.status === 'fulfilled') setCredits(cred.value); else { setCredits(null); failed.push('积分金额') }
      if (costRes.status === 'fulfilled') setCost(costRes.value); else { setCost(null); failed.push('成本') }
      if (dist.status === 'fulfilled') setDistribution(dist.value); else { setDistribution(null); failed.push('用户画像') }
      if (dev.status === 'fulfilled') setDevices(dev.value); else { setDevices(null); failed.push('设备分布') }
      setError(failed.length ? `部分数据区块加载失败：${failed.join('、')}` : null)
    } catch (err) {
      if (signal?.aborted || requestId !== loadAllRequestId.current) return
      setError(errorMessage(err, '可视化面板数据加载失败'))
    } finally {
      if (!signal?.aborted && requestId === loadAllRequestId.current) setLoading(false)
    }
  }, [filters])

  const loadTrends = useCallback(async (signal?: AbortSignal) => {
    const requestId = ++loadTrendsRequestId.current
    setTrendLoading(true)
    setTrendError(null)
    try {
      const res = await analyticsApi.trends({
        metric: trendMetric, granularity,
        from: filters.from, to: filters.to, client: filters.client,
      }, signal)
      if (signal?.aborted || requestId !== loadTrendsRequestId.current) return
      setTrends(res)
    } catch (err) {
      if (signal?.aborted || requestId !== loadTrendsRequestId.current) return
      setTrendError(errorMessage(err, '趋势数据加载失败'))
      setTrends(null)
    } finally {
      if (!signal?.aborted && requestId === loadTrendsRequestId.current) setTrendLoading(false)
    }
  }, [trendMetric, granularity, filters])

  useEffect(() => {
    if (devMode) { setLoading(false); return undefined }
    const controller = new AbortController()
    void loadAll(controller.signal)
    return () => controller.abort()
  }, [devMode, loadAll])

  useEffect(() => {
    if (devMode) return undefined
    const controller = new AbortController()
    void loadTrends(controller.signal)
    return () => controller.abort()
  }, [devMode, loadTrends])

  async function handleExport(reason: string) {
    try {
      await analyticsApi.exportCsv(filters, reason)
      message.success('已导出 CSV（脱敏、CSV 注入防护并写入操作审计）')
    } catch (err) {
      throw new Error(errorMessage(err, '导出失败'))
    }
  }

  const canExport = hasPerm('ops.analytics.export')
  const canDrillUser = hasPerm('ops.user.read')
  const canDrillBilling = hasPerm('billing.read')

  if (devMode || backendUnavailable) {
    return (
      <div className="cq-ops-page cq-ops-dashboard">
        <ModuleUnavailableNotice
          title="可视化面板数据暂未开通"
          description="指标口径与经营分析保持一致；接口未就绪时不展示假数字、不填假 0。"
          apiDeps={['GET /api/ops/analytics/*', 'POST /api/ops/analytics/export']}
          migrationDeps={['080 日聚合表', 'B9-2 活动事件与经营聚合接口']}
        />
      </div>
    )
  }

  if (error && !overview && !activity && !retention && !conversion && !credits && !cost && !distribution && !devices) {
    return (
      <div className="cq-ops-page cq-ops-dashboard">
        <div className="cq-ops-stack">
          <ErrorState title="可视化面板加载失败" message={error} onRetry={() => void loadAll()} />
        </div>
      </div>
    )
  }

  const metrics = overview?.metrics ?? {}
  const definitionOf = (key: string): MetricDefinition | undefined =>
    metrics[key] as MetricEnvelope | undefined

  const trendItems = (trends?.points ?? []).map((point) => ({
    key: point.date,
    label: granularity === 'day' ? String(point.date).slice(5) : point.bucket,
    value: point.value,
    display: formatMetricValue(trendMetric, point.value),
  }))

  const activityItems = (activity?.hours ?? []).map((hour) => ({
    key: String(hour.hour),
    label: `${hour.hour}`,
    value: hour.active_users,
    display: `活跃用户 ${hour.active_users} · 事件 ${hour.events} · 时长 ${formatDuration(hour.active_seconds)}`,
  }))

  const retentionColumns: ColumnsType<RetentionResponse['rows'][number]> = [
    { title: 'cohort 注册日', dataIndex: 'cohort', key: 'cohort', width: 130 },
    { title: '新注册用户数', dataIndex: 'users', key: 'users', width: 120 },
    ...(retention?.periods ?? [1, 7, 30]).map((period) => ({
      title: `${period} 日留存`,
      key: `d${period}`,
      width: 120,
      render: (_: unknown, row: RetentionResponse['rows'][number]) => {
        const value = row.rates?.[`d${period}`]
        return value === null || value === undefined ? '—' : `${value}%`
      },
    })),
  ]

  return (
    <div className="cq-ops-page cq-ops-dashboard">
      <section className="cq-ops-dashboard-welcome">
        <div>
          <div className="cq-ops-dashboard-kicker">OPERATION ANALYTICS</div>
          <h2>可视化面板</h2>
          <p>
            欢迎回来，{user?.display_name || user?.username || '运营管理员'}。这里汇总用户增长、活跃表现、使用趋势与经营数据；指标口径和数据范围以服务端统计结果为准。
          </p>
        </div>
        <div className="cq-ops-dashboard-welcome-meta">
          <Tag color="blue">{user?.role_label || '平台运营'}</Tag>
          {overview?.stat_date && <Tag>数据日期 {overview.stat_date}</Tag>}
          {overview && (
            <Tag color={overview.today_increment_enabled ? 'green' : 'default'}>
              当日增量 {overview.today_increment_enabled ? '已开启' : '未开启'}
            </Tag>
          )}
          {systemStatus?.billing_mode && (
            <Tag>计费模式：{statusLabel(BILLING_MODE_MAP, systemStatus.billing_mode)}</Tag>
          )}
          {loading && <Tag color="processing">加载中…</Tag>}
        </div>
      </section>

      <div className="cq-ops-filter-bar cq-ops-dashboard-filter-bar">
        <div className="cq-ops-dashboard-filter-heading">
          <div><span className="cq-ops-dashboard-filter-icon"><FilterOutlined /></span><strong>数据筛选</strong><span>调整条件后自动刷新统计结果</span></div>
          <span className="cq-ops-dashboard-filter-caption">FILTERS</span>
        </div>
        <div className="cq-ops-dashboard-presets" role="group" aria-label="快捷日期范围">
          <span>快捷范围</span>
          <Button size="small" type={datePreset === '7d' ? 'primary' : 'default'} onClick={() => applyDatePreset('7d')}>近 7 天</Button>
          <Button size="small" type={datePreset === '30d' ? 'primary' : 'default'} onClick={() => applyDatePreset('30d')}>近 30 天</Button>
          <Button size="small" type={datePreset === '90d' ? 'primary' : 'default'} onClick={() => applyDatePreset('90d')}>近 90 天</Button>
          <Button size="small" type={datePreset === 'latest' ? 'primary' : 'default'} onClick={() => applyDatePreset('latest')}>最新统计日</Button>
        </div>
        <div className="cq-ops-dashboard-filter-controls">
          <div className="cq-ops-filter-item">
            <span className="cq-ops-form-hint">统计日期范围</span>
            <DatePicker.RangePicker
              format="YYYY-MM-DD"
              value={range}
              onChange={(value) => { setRange(value as RangeValue); setDatePreset('custom') }}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span className="cq-ops-form-hint">客户端</span>
            <Select
              style={{ width: 150 }}
              value={client}
              options={CLIENT_OPTIONS}
              onChange={(value) => setClient(value)}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span className="cq-ops-form-hint">趋势指标</span>
            <Select
              style={{ width: 200 }}
              value={trendMetric}
              options={TREND_METRIC_OPTIONS}
              onChange={(value) => setTrendMetric(value)}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span className="cq-ops-form-hint">趋势周期</span>
            <Select
              style={{ width: 110 }}
              value={granularity}
              options={GRANULARITY_OPTIONS}
              onChange={(value) => setGranularity(value)}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span className="cq-ops-form-hint">&nbsp;</span>
            <div className="cq-ops-row">
              <Button icon={<ReloadOutlined />} loading={loading || trendLoading} onClick={() => { void loadAll(); void loadTrends() }}>
                刷新
              </Button>
              {canExport && (
                <Button icon={<DownloadOutlined />} onClick={() => setExportOpen(true)}>
                  导出 CSV
                </Button>
              )}
              {canDrillUser && (
                <Button onClick={() => navigate('/users')}>下钻：用户列表（脱敏）</Button>
              )}
              {canDrillBilling && (
                <Button onClick={() => navigate('/billing/accounts')}>下钻：计费账户（只读）</Button>
              )}
            </div>
          </div>
        </div>
      </div>

      {error && (overview || activity || retention || conversion || credits || cost || distribution || devices) && (
        <Alert type="warning" showIcon title="部分数据区块暂不可用" description={error} />
      )}

      {overview && !overview.stat_date && (
        <Alert
          type="info"
          showIcon
          title="暂无聚合数据（不填假 0）"
          description="尚无日聚合结果；可等待聚合任务生成后刷新。注册用户总数等实时计数来自后端真实查询。"
        />
      )}

      <section className="cq-ops-dashboard-section">
        <div className="cq-ops-dashboard-section-heading">
          <div>
            <h3><TeamOutlined /> 用户数量 · 活跃 · 使用时长</h3>
            <p>
              时区 Asia/Shanghai · 客户端筛选仅作用于具备客户端维度的指标 · 口径版本 v{metrics.dau?.version || '1.0'} · 更新时间
              {metrics.dau?.updated_at ? ` ${metrics.dau.updated_at}` : ' 暂无'} · 最小分组阈值 {overview?.min_group_threshold ?? '—'}
            </p>
          </div>
          <span className="cq-ops-dashboard-caption">OVERVIEW</span>
        </div>
        <div className="cq-ops-stat-grid">
          {SECTIONS.map(({ key, label, icon }) => {
            const metric = metrics[key]
            const definition = definitionOf(key)
            return (
              <MetricCardWithDefinition
                key={key}
                label={metric?.label || label}
                value={
                  <OverviewValue metricKey={key} value={metric?.value} definition={definition} />
                }
                definition={definition}
                hint={metric?.definition_status || undefined}
                icon={icon}
                tone={SECTIONS.find((section) => section.key === key)?.tone}
              />
            )
          })}
        </div>
      </section>

      <div className="cq-ops-analytics-grid-2">
        <section className="cq-ops-analytics-section">
          <div className="cq-ops-analytics-section-head">
            <div>
              <h3><LineChartOutlined /> 趋势（{TREND_METRIC_OPTIONS.find((item) => item.value === trendMetric)?.label}）</h3>
              <DefinitionNote definition={trends ? {
                ...trends.definition,
                filter_note: client !== 'all' && !trends.client_filter_applied
                  ? '该指标不支持客户端拆分，当前展示全端数据'
                  : trends.client_filter_applied ? `当前仅统计${client === 'web' ? '网页版' : '小程序'}` : '',
              } : undefined} />
            </div>
          </div>
          {trendError ? (
            <ErrorState title="趋势加载失败" message={trendError} onRetry={() => void loadTrends()} />
          ) : trendLoading ? (
            <EmptyState title="正在加载趋势数据…" />
          ) : !trends || trends.empty || trendItems.length === 0 ? (
            <EmptyChart
              title="暂无趋势数据"
              description="当前筛选条件下无日聚合指标，不绘制假曲线、不填假 0；可放宽日期范围或等待聚合任务生成。"
              columns={['日期/周期', '指标值']}
            />
          ) : (
            <>
              <TrendLineChart items={trendItems} ariaLabel="指标趋势折线图" />
              <ChartDataTable
                columns={['日期/周期', '数值']}
                rows={trendItems.map((item) => [item.label, item.display])}
              />
            </>
          )}
        </section>

        <section className="cq-ops-analytics-section">
          <div className="cq-ops-analytics-section-head">
            <div>
              <h3><ClockCircleOutlined /> 活跃时间段分布</h3>
              <DefinitionNote definition={activity?.definition} />
            </div>
            {activity && (
              <div className="cq-ops-tag-list">
                <Tag>{activity.timezone}</Tag>
                <Tag>总计时长 {formatDuration(activity.total_active_seconds)}</Tag>
              </div>
            )}
          </div>
          {activity?.method && <div className="cq-ops-muted">统计方法：{activity.method}</div>}
          {!activity || activity.empty ? (
            <EmptyChart
              title="暂无活跃时间段数据"
              description="尚无有效活跃事件上报或聚合；不绘制假曲线、不填假 0。"
              columns={['时段（小时）', '有效活跃事件数', '活跃用户数', '有效使用时长']}
            />
          ) : (
            <>
              <BarChart items={activityItems} ariaLabel="24 小时活跃用户分布柱状图" labelEvery={3} colorIndex={2} />
              <ChartDataTable
                columns={['时段（小时）', '活跃事件数', '活跃用户数', '有效使用时长']}
                rows={(activity.hours ?? []).filter((h) => h.events > 0 || h.active_seconds > 0 || h.active_users > 0)
                  .map((h) => [`${h.hour}:00`, formatNumber(h.events), formatNumber(h.active_users), formatDuration(h.active_seconds)])}
              />
            </>
          )}
        </section>
      </div>

      <div className="cq-ops-analytics-grid-2">
        <section className="cq-ops-analytics-section">
          <div className="cq-ops-analytics-section-head">
            <div>
              <h3><BarChartOutlined /> 新用户留存（cohort）</h3>
              <DefinitionNote definition={retention?.definition} />
            </div>
          </div>
          {!retention || retention.empty ? (
            <EmptyChart
              title="暂无留存数据"
              description="尚无新注册 cohort 或有效活跃事件；不填假 0。"
              columns={['cohort 注册日', '新注册用户数', '次日留存', '7 日留存', '30 日留存']}
            />
          ) : (
            <Table
              rowKey="cohort"
              size="small"
              columns={retentionColumns}
              dataSource={retention.rows ?? []}
              pagination={false}
            />
          )}
        </section>

        <section className="cq-ops-analytics-section">
          <div className="cq-ops-analytics-section-head">
            <div>
              <h3><TeamOutlined /> 用户画像分布</h3>
              <DefinitionNote definition={distribution?.definition} />
            </div>
            {distribution && <Tag>最小分组阈值 {distribution.min_group_threshold}</Tag>}
          </div>
          {!distribution || distribution.empty ? (
            <EmptyChart
              title="暂无画像分布数据"
              description="尚无年级绑定或活跃客户端分布；聚合脱敏并满足最小分组阈值，不展示完整 PII。"
              columns={['画像维度', '分组', '用户数']}
            />
          ) : (
            <div className="cq-ops-stack">
              <ChartDataTable
                columns={['学段 / 年级', '用户数']}
                rows={(distribution.rows?.grade ?? []).map((row) => [row.label, formatNumber(row.users)])}
              />
              <ChartDataTable
                columns={['客户端', '用户数']}
                rows={(distribution.rows?.client ?? []).map((row) => [row.label, formatNumber(row.users)])}
              />
            </div>
          )}
        </section>
      </div>

      <section className="cq-ops-analytics-section">
        <div className="cq-ops-analytics-section-head">
          <div>
            <h3><BarChartOutlined /> 设备分布</h3>
            <DefinitionNote definition={devices?.definition} />
          </div>
          {devices && <Tag>最小分组阈值 {devices.min_group_threshold}</Tag>}
        </div>
        {!devices || devices.empty ? (
          <EmptyChart
            title="暂无设备分布数据"
            description="基于用户设备最小必要字段聚合（型号/OS/浏览器/版本），小样本分组合并；不展示设备哈希与原始标识。"
            columns={['设备型号 / OS / 浏览器 / 版本', '活跃用户数']}
          />
        ) : (
          <ChartDataTable
            columns={['设备型号 / OS / 浏览器 / 版本', '活跃用户数']}
            rows={(devices.rows ?? []).map((row) => [row.label, formatNumber(row.users)])}
          />
        )}
      </section>

      <div className="cq-ops-analytics-grid-2">
        <section className="cq-ops-analytics-section">
          <div className="cq-ops-analytics-section-head">
            <div>
              <h3><WalletOutlined /> 付费转化与会员概况（全量）</h3>
            <p>累计口径，不受日期和客户端筛选；转化率分子/分母尚待财务确认，因此只展示可核对计数。</p>
              {conversion && <DefinitionNote definition={conversion as unknown as Record<string, unknown>} />}
            </div>
          </div>
          <BillingBlock title="付费/会员转化" data={conversion}>
            {(value) => (
              <div className="cq-ops-stat-grid">
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">注册用户总数</div>
                  <div className="cq-ops-stat-value">{formatNumber(Number(value.registered_users ?? 0))}</div>
                </div>
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">付费用户数</div>
                  <div className="cq-ops-stat-value">{formatNumber(Number(value.paying_users ?? 0))}</div>
                </div>
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">活跃会员数</div>
                  <div className="cq-ops-stat-value">{formatNumber(Number(value.active_members ?? 0))}</div>
                </div>
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">转化率</div>
                  <div className="cq-ops-stat-value">
                    {value.rate === null || value.rate === undefined ? '口径待确认' : `${Number(value.rate)}%`}
                  </div>
                  <div className="cq-ops-stat-hint">转化率分子/分母口径待产品/财务确认，不计算假比率</div>
                </div>
              </div>
            )}
          </BillingBlock>
        </section>

        <section className="cq-ops-analytics-section">
          <div className="cq-ops-analytics-section-head">
            <div>
              <h3><WalletOutlined /> 积分与金额（所选日期范围）</h3>
            <p>按日期范围汇总，当前账务指标不按 Web / 小程序拆分。</p>
              {credits && <DefinitionNote definition={credits as unknown as Record<string, unknown>} />}
            </div>
          </div>
          <BillingBlock title="积分与金额" data={credits}>
            {(value) => (
              <div className="cq-ops-stat-grid">
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">积分消费总量</div>
                  <div className="cq-ops-stat-value">{formatCredits(Number(value.credits_consumed ?? 0))}</div>
                </div>
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">充值金额</div>
                  <div className="cq-ops-stat-value">{formatCentsToYuan(Number(value.recharge_cents ?? 0))}</div>
                  <div className="cq-ops-stat-hint">积分发行量 ≠ 收入</div>
                </div>
                <div className="cq-ops-stat-card">
                  <div className="cq-ops-stat-label">退款金额</div>
                  <div className="cq-ops-stat-value">{formatCentsToYuan(Number(value.refund_cents ?? 0))}</div>
                  <div className="cq-ops-stat-hint">不含仅积分回收</div>
                </div>
              </div>
            )}
          </BillingBlock>
        </section>
      </div>

      <section className="cq-ops-analytics-section">
        <div className="cq-ops-analytics-section-head">
          <div>
            <h3><BarChartOutlined /> 成本（全量累计）</h3>
            <p>当前成本数据为累计值，尚未提供可靠的日期维度，避免显示误导性的筛选结果。</p>
            {cost && <DefinitionNote definition={cost as unknown as Record<string, unknown>} />}
          </div>
        </div>
        <BillingBlock title="成本" data={cost}>
          {(value) => (
            <div className="cq-ops-stat-grid">
              <div className="cq-ops-stat-card">
                <div className="cq-ops-stat-label">供应商/模型成本（micro）</div>
                <div className="cq-ops-stat-value">
                  {value.cost_micro === null || value.cost_micro === undefined
                    ? '—'
                    : formatNumber(Number(value.cost_micro))}
                </div>
                <div className="cq-ops-stat-hint">
                  {String(value.currency || 'CNY')} · {String(value.note || '口径待财务确认（P-02）')}
                </div>
              </div>
            </div>
          )}
        </BillingBlock>
      </section>

      {systemStatusError && (
        <Alert type="info" showIcon title="系统状态暂不可用" description={systemStatusError} />
      )}

      <ConfirmDangerModal
        open={exportOpen}
        title="导出经营分析 CSV"
        description="导出当前筛选范围内聚合数据（脱敏，CSV 单元格注入防护，操作将写入操作审计并留存原因）；未确认导出格式不伪造成功。"
        confirmText="确认导出"
        onCancel={() => setExportOpen(false)}
        onConfirm={async (reason) => {
          await handleExport(reason)
          setExportOpen(false)
        }}
      />
    </div>
  )
}
