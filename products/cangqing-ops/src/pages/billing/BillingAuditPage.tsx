import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Pagination, Select,
} from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type BillingAuditItem } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import OperationHistory, { type OperationHistoryItem } from '../../components/common/OperationHistory'
import PageHeader from '../../components/common/PageHeader'
import SummaryStrip from '../../components/common/SummaryStrip'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { formatDateTime } from '../../utils/format'

const AUDIT_ACTION_LABEL: Record<string, string> = {
  'billing.rule.upsert': '修改计费规则',
  'billing.mode.update': '切换计费模式',
  'billing.simulate': '执行计费试算',
  'billing.account.grant': '账户积分发放',
  'billing.account.deduct': '账户积分扣除',
  'billing.account.compensate': '账户积分补偿',
  'billing.account.view': '查看账户详情',
  'billing.account.close_on_deletion': '账户注销关闭',
  'billing.audit.view': '查看计费审计',
  'billing.pricing_version.create': '新建价格版本',
  'billing.pricing_version.update': '编辑价格版本',
  'billing.pricing_version.publish': '发布价格版本',
  'billing.pricing_version.archive': '归档价格版本',
  'billing.pricing_version.copy': '复制价格版本',
  'billing.model_pricing.upsert': '保存模型倍率',
  'billing.model_pricing.delete': '删除模型倍率',
  'billing.resource_pricing.upsert': '保存资源定价',
  'billing.resource_pricing.delete': '删除资源定价',
  'billing.package.create': '新建套餐草稿',
  'billing.package.update': '编辑套餐草稿',
  'billing.package.publish': '发布套餐',
  'billing.package.unpublish': '下架套餐',
  'billing.package.new_version': '复制套餐新版本',
  'billing.channel.update': '配置支付渠道',
  'billing.channel.enable': '启用支付渠道',
  'billing.channel.disable': '停用支付渠道',
  'billing.channel.test': '测试支付渠道',
  'billing.order.close': '关闭订单',
  'billing.order.replay_fulfillment': '重放履约',
  'billing.order.view': '查看订单',
  'billing.reconciliation.create': '新建对账批次',
  'billing.reconciliation.run': '执行对账核对',
  'billing.reconciliation.close': '关闭对账批次',
  'billing.reconciliation.diff_resolve': '对账差异处置',
  'billing.reconciliation.import': '导入外部账单',
}

const ACTION_OPTIONS = Object.entries(AUDIT_ACTION_LABEL)
  .map(([value, label]) => ({ value, label }))
  .sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'))

function formatAuditValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'string') return value.length > 160 ? `${value.slice(0, 160)}…` : value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  const text = JSON.stringify(value)
  return text.length > 160 ? `${text.slice(0, 160)}…` : text
}

type ChangeLine = { field: string; before: string; after: string; changed: boolean }

function buildChangeLines(before: unknown, after: unknown): ChangeLine[] {
  const b = (before && typeof before === 'object' && !Array.isArray(before)) ? before as Record<string, unknown> : {}
  const a = (after && typeof after === 'object' && !Array.isArray(after)) ? after as Record<string, unknown> : {}
  const keys = [...new Set([...Object.keys(b), ...Object.keys(a)])]
  return keys.map((field) => {
    const beforeText = formatAuditValue(b[field])
    const afterText = formatAuditValue(a[field])
    return {
      field,
      before: beforeText,
      after: afterText,
      changed: beforeText !== afterText,
    }
  })
}

function AuditChangeBlock({ item }: { item: BillingAuditItem }) {
  const lines = useMemo(() => buildChangeLines(item.before, item.after), [item.before, item.after])
  const hasBefore = item.before && Object.keys(item.before).length > 0
  const hasAfter = item.after && Object.keys(item.after).length > 0
  if (!hasBefore && !hasAfter) {
    return <span className="cq-ops-muted">本次操作无前后数据记录</span>
  }
  return (
    <div className="cq-ops-stack-tight">
      <div className="cq-ops-diff-summary">
        {lines.map((line) => (
          <div className="cq-ops-diff-summary-item" key={line.field}>
            <span className="cq-ops-diff-summary-label">{line.field}</span>
            <span className="cq-ops-diff-summary-value">
              {line.changed ? `${line.before} → ${line.after}` : line.after}
            </span>
          </div>
        ))}
      </div>
      <details>
        <summary className="cq-ops-muted">查看 before / after 原始数据</summary>
        <pre className="cq-ops-code">{JSON.stringify({ before: item.before, after: item.after }, null, 2)}</pre>
      </details>
    </div>
  )
}

/** 计费审计：只读查询 billing_audit_log（需 billing.audit.read）；仅支持 action 精确筛选与分页。 */
export default function BillingAuditPage() {
  const { hasPerm } = useAuth()
  const canAudit = hasPerm('billing.audit.read')
  const url = useUrlQuery()

  const action = url.get('action', '')
  const page = Math.max(1, url.getNumber('page', 1))
  const pageSize = 20

  const [items, setItems] = useState<BillingAuditItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)

  const load = useCallback(async () => {
    if (!canAudit) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listAudit({
        action: action || undefined,
        page,
        page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
      setLoaded(true)
    } catch (err) {
      setError(errorMessage(err, '计费审计记录加载失败'))
      setItems([])
      setTotal(0)
      setLoaded(false)
    } finally {
      setLoading(false)
    }
  }, [canAudit, action, page])

  useEffect(() => { void load() }, [load])

  const historyItems: OperationHistoryItem[] = useMemo(() => items.map((item) => ({
    key: item.audit_id,
    time: item.created_at,
    title: (
      <span>
        {AUDIT_ACTION_LABEL[item.action] ?? '未识别动作'}
        <span className="cq-ops-inline-muted"> · {item.action}</span>
      </span>
    ),
    description: (
      <div className="cq-ops-stack-tight">
        <div className="cq-ops-key-value">
          <div className="cq-ops-key-value-item">
            <span className="cq-ops-key-value-label">操作对象</span>
            <span className="cq-ops-key-value-value">
              {item.target_type || '—'} / <span className="cq-ops-code">{item.target_id || '—'}</span>
            </span>
          </div>
          <div className="cq-ops-key-value-item">
            <span className="cq-ops-key-value-label">操作人</span>
            <span className="cq-ops-key-value-value">{item.actor_name || '—'}</span>
          </div>
          <div className="cq-ops-key-value-item">
            <span className="cq-ops-key-value-label">操作原因</span>
            <span className="cq-ops-key-value-value">{item.reason || '—'}</span>
          </div>
          <div className="cq-ops-key-value-item">
            <span className="cq-ops-key-value-label">执行结果</span>
            <span className="cq-ops-key-value-value">{item.result || '—'}</span>
          </div>
        </div>
        <AuditChangeBlock item={item} />
        <span className="cq-ops-inline-muted">
          审计 ID：<span className="cq-ops-code">{item.audit_id}</span> · 时间：{formatDateTime(item.created_at)}
        </span>
      </div>
    ),
    tone: (item.result && /fail|error|denied|rejected/i.test(item.result) ? 'danger' : 'default') as
      'danger' | 'default',
  })), [items])

  if (!canAudit) {
    return (
      <div className="cq-ops-page">
        <PageHeader title="计费审计" description="只读查询计费审计日志（billing_audit_log）。" />
        <Alert
          type="error"
          showIcon
          title="没有查看计费审计的权限"
          description="当前账号缺少 billing.audit.read 权限；本页未请求计费审计接口，也不展示任何审计数据。"
        />
      </div>
    )
  }

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="计费审计"
        description="只读查询计费审计日志（计费规则/模式、套餐与定价、支付渠道、账户调整、订单、退款、对账等写操作与查看动作）。数据来自 GET /api/billing/ops/audit，需要 billing.audit.read 权限。"
        actions={(
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        )}
      />

      <SummaryStrip
        loading={loading && !loaded}
        items={[
          {
            key: 'total',
            label: '审计记录数',
            value: loaded ? total : undefined,
            hint: action ? '当前操作动作筛选下真实总数' : '全部计费审计记录真实总数',
            tone: 'primary',
            definition: '后端 listAudit 返回的 total（受当前 action 筛选影响）',
          },
          {
            key: 'page_count',
            label: '本页记录数',
            value: loaded ? items.length : undefined,
            hint: `第 ${page} 页 · 每页 ${pageSize} 条`,
            definition: '当前页后端返回的审计记录条数',
          },
        ]}
      />

      <div className="cq-ops-inline-notice">
        后端审计接口当前仅支持：按 <span className="cq-ops-code">action</span> 精确筛选 + 分页（page / page_size，最大 100）。
        暂不支持按操作对象（target_type / target_id）、操作人、时间范围、结果、原因关键字筛选（接口缺口）；本页不提供这些条件的假筛选或前端全量过滤。
        注：查看计费审计的行为本身也会被后端记录为 <span className="cq-ops-code">billing.audit.view</span> 审计。
      </div>

      <FilterBar
        actions={(
          <Button
            onClick={() => url.setParams({ action: undefined, page: undefined })}
            disabled={!action && page === 1}
          >
            重置筛选
          </Button>
        )}
      >
        <FilterField label="操作动作（后端精确匹配）">
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            style={{ width: 280 }}
            placeholder="全部动作"
            value={action || undefined}
            options={ACTION_OPTIONS}
            onChange={(value) => url.setParams({ action: value, page: undefined })}
          />
        </FilterField>
      </FilterBar>

      {error && (
        <Alert
          type="error"
          showIcon
          title={error}
          action={<Button size="small" onClick={() => void load()}>重试</Button>}
        />
      )}

      <DetailPanel
        title="审计记录"
        description="结构化展示操作时间、操作人、操作动作、操作对象、原因、结果与前后数据摘要；原始 before/after JSON 折叠在详情内。"
      >
        {loading && items.length === 0 ? (
          <div className="cq-ops-muted">正在加载计费审计记录…</div>
        ) : (
          <div className="cq-ops-stack">
            <OperationHistory items={historyItems} emptyText="暂无计费审计记录" />
            {total > pageSize && (
              <div className="cq-ops-row" style={{ justifyContent: 'flex-end' }}>
                <Pagination
                  size="small"
                  current={page}
                  pageSize={pageSize}
                  total={total}
                  showSizeChanger={false}
                  showTotal={(count) => `共 ${count} 条审计记录`}
                  onChange={(next) => url.setParams({ page: next > 1 ? next : undefined })}
                />
              </div>
            )}
          </div>
        )}
      </DetailPanel>
    </div>
  )
}
