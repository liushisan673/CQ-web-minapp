import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Input, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type BillingPackage } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import PageHeader from '../../components/common/PageHeader'
import SummaryStrip from '../../components/common/SummaryStrip'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatCentsToYuan, formatCreditsUnit, formatDateTime } from '../../utils/format'
import BillingPackageEditorModal from './BillingPackageEditorModal'

const TYPE_LABEL: Record<string, string> = { member: '会员套餐', credits: '积分套餐' }

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  on_sale: 'green',
  off_sale: 'orange',
}

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  on_sale: '在售',
  off_sale: '已下架',
}

type GroupStatus = 'on_sale' | 'draft' | 'off_sale'

type PackageGroup = {
  code: string
  name: string
  type: BillingPackage['type']
  description: string
  /** 当前在售版本（真实 status='on_sale'） */
  onSale: BillingPackage | null
  /** 最新草稿版本（按版本号最高） */
  draft: BillingPackage | null
  draftCount: number
  /** 历史版本：已下架等非在售、非草稿版本 */
  history: BillingPackage[]
  versions: BillingPackage[]
  /** 列表主展示版本：在售优先，其次草稿，最后最新版本 */
  primary: BillingPackage
  status: GroupStatus
  updatedAt: string
  sortOrder: number
}

function clientsLabel(clients?: string[]): string {
  const list = clients ?? []
  return list.map((item) => (item === 'web' ? 'Web' : item === 'miniapp' ? '小程序' : item)).join(' / ') || '—'
}

function limitLabel(item: BillingPackage): string {
  if (item.purchase_limit <= 0) return '不限购'
  return `${item.purchase_limit_window_days} 天内限 ${item.purchase_limit} 次`
}

function aggregatePackages(items: BillingPackage[]): PackageGroup[] {
  const byCode = new Map<string, BillingPackage[]>()
  for (const item of items) {
    const list = byCode.get(item.code)
    if (list) list.push(item)
    else byCode.set(item.code, [item])
  }
  const groups: PackageGroup[] = []
  for (const [code, versions] of byCode.entries()) {
    const sorted = [...versions].sort((a, b) => b.version - a.version)
    const onSale = sorted.find((item) => item.status === 'on_sale') ?? null
    const drafts = sorted.filter((item) => item.status === 'draft')
    const draft = drafts[0] ?? null
    const history = sorted.filter((item) => item.status !== 'on_sale' && item.status !== 'draft')
    const primary = onSale ?? draft ?? sorted[0]
    const status: GroupStatus = onSale ? 'on_sale' : draft ? 'draft' : 'off_sale'
    const updatedAt = sorted.reduce(
      (latest, item) => (String(item.updated_at || '') > latest ? String(item.updated_at || '') : latest),
      '',
    )
    groups.push({
      code,
      name: primary.name,
      type: primary.type,
      description: primary.description,
      onSale,
      draft,
      draftCount: drafts.length,
      history,
      versions: sorted,
      primary,
      status,
      updatedAt,
      sortOrder: primary.sort_order ?? 0,
    })
  }
  return groups.sort((a, b) => (
    a.sortOrder - b.sortOrder
    || a.code.localeCompare(b.code)
  ))
}

export default function BillingPackagesPage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.product.manage')
  const url = useUrlQuery()

  const statusFilter = url.get('status', 'all') as 'all' | GroupStatus
  const typeFilter = url.get('type', 'all')
  const keyword = url.get('q', '')
  const page = Math.max(1, url.getNumber('page', 1))

  const [allItems, setAllItems] = useState<BillingPackage[]>([])
  const [loaded, setLoaded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editor, setEditor] = useState<{ mode: 'create'; record?: BillingPackage | null } | null>(null)
  const pageSize = 20

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      // 聚合需要同一编码的全部版本，按分页拉全（100/页，防止分页截断版本）。
      const collected: BillingPackage[] = []
      const size = 100
      for (let nextPage = 1; nextPage <= 50; nextPage += 1) {
        const res = await billingOpsApi.listPackages({ page: nextPage, page_size: size })
        collected.push(...res.items)
        if (res.items.length < size || collected.length >= res.total) break
      }
      setAllItems(collected)
      setLoaded(true)
    } catch (err) {
      setAllItems([])
      setLoaded(false)
      setError(errorMessage(err, '套餐列表加载失败'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const groups = useMemo(() => aggregatePackages(allItems), [allItems])

  const filteredGroups = useMemo(() => {
    const q = keyword.trim().toLowerCase()
    return groups.filter((group) => {
      if (statusFilter !== 'all' && group.status !== statusFilter) return false
      if (typeFilter !== 'all' && group.type !== typeFilter) return false
      if (q && !group.code.toLowerCase().includes(q) && !group.name.toLowerCase().includes(q)) return false
      return true
    })
  }, [groups, statusFilter, typeFilter, keyword])

  const totalPages = Math.max(1, Math.ceil(filteredGroups.length / pageSize))
  useEffect(() => {
    if (page > totalPages) {
      url.setParams({ page: totalPages > 1 ? totalPages : undefined })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, totalPages])

  const pagedGroups = useMemo(() => {
    const start = (page - 1) * pageSize
    return filteredGroups.slice(start, start + pageSize)
  }, [filteredGroups, page, pageSize])

  const summary = useMemo(() => {
    return {
      loaded,
      totalGroups: groups.length,
      onSale: groups.filter((item) => item.status === 'on_sale').length,
      draftVersions: groups.reduce((sum, item) => sum + item.draftCount, 0),
      historyVersions: groups.reduce((sum, item) => sum + item.history.length, 0),
      totalVersions: allItems.length,
    }
  }, [loaded, allItems.length, groups])

  function resetFilters() {
    url.setParams({ status: undefined, type: undefined, q: undefined, page: undefined })
  }

  function toggleStatusFilter(next: 'on_sale' | 'draft' | 'off_sale') {
    url.setParams({
      status: statusFilter === next ? undefined : next,
      page: undefined,
    })
  }

  const columns: ColumnsType<PackageGroup> = [
    {
      title: '套餐',
      key: 'package',
      width: 300,
      render: (_, group) => (
        <div className="cq-ops-stack-tight">
          <Space size={6} wrap>
            <strong>{group.name}</strong>
            <Tag>{TYPE_LABEL[group.type] ?? group.type}</Tag>
          </Space>
          <div className="cq-ops-inline-muted">
            <span className="cq-ops-code">{group.code}</span>
            {group.description ? ` · ${group.description.slice(0, 60)}` : ''}
          </div>
        </div>
      ),
    },
    {
      title: '状态 / 版本',
      key: 'status',
      width: 230,
      render: (_, group) => (
        <div className="cq-ops-stack-tight">
          <Space size={6} wrap>
            <Tag color={STATUS_COLOR[group.status]}>{STATUS_LABEL[group.status]}</Tag>
            {group.onSale ? (
              <span className="cq-ops-inline-muted">在售 v{group.onSale.version}</span>
            ) : (
              <span className="cq-ops-inline-muted">当前无在售版本</span>
            )}
          </Space>
          <div className="cq-ops-inline-muted">
            {group.draft ? `草稿 v${group.draft.version}${group.draftCount > 1 ? ` 等 ${group.draftCount} 个` : ''} · ` : ''}
            历史 {group.history.length} 个版本 · 共 {group.versions.length} 版
          </div>
        </div>
      ),
    },
    {
      title: '售价 / 积分',
      key: 'price',
      width: 200,
      render: (_, group) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-num">{formatCentsToYuan(group.primary.price_cents)}</span>
          <span className="cq-ops-inline-muted">
            {group.primary.credits_micro > 0 ? formatCreditsUnit(group.primary.credits_micro) : '不含积分'}
            {group.primary.validity_days > 0 ? ` · 有效 ${group.primary.validity_days} 天` : ' · 长期有效'}
          </span>
        </div>
      ),
    },
    {
      title: '会员周期',
      key: 'member',
      width: 110,
      render: (_, group) => (group.primary.member_days > 0 ? `${group.primary.member_days} 天` : '—'),
    },
    {
      title: '限购 / 适用端',
      key: 'limit',
      width: 180,
      render: (_, group) => (
        <div className="cq-ops-stack-tight">
          <span>{limitLabel(group.primary)}</span>
          <span className="cq-ops-inline-muted">{clientsLabel(group.primary.applicable_clients)}</span>
        </div>
      ),
    },
    {
      title: '更新时间',
      key: 'updated_at',
      width: 170,
      render: (_, group) => formatDateTime(group.updatedAt),
    },
    {
      title: '操作',
      key: 'actions',
      width: 190,
      fixed: 'right',
      render: (_, group) => (
        <Space size={6} wrap>
          <Button
            size="small"
            onClick={() => navigate(`/billing/packages/${encodeURIComponent(group.primary.package_id)}`)}
          >
            查看详情
          </Button>
          {canManage && group.draft && group.onSale && (
            <Tooltip title="查看待发布草稿版本">
              <Button
                size="small"
                onClick={() => navigate(`/billing/packages/${encodeURIComponent(group.draft!.package_id)}`)}
              >
                草稿
              </Button>
            </Tooltip>
          )}
        </Space>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="会员套餐"
        description="管理用户可购买的会员与积分商品：同一套餐编码聚合展示在售/草稿/历史版本；已发布版本不可改价，改价请复制新版本。注册赠送与每日签到数值在「计费规则」配置。"
        actions={(
          <>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
            {canManage && (
              <Button
                type="primary"
                icon={<PlusOutlined />}
                onClick={() => setEditor({ mode: 'create' })}
              >
                新建套餐
              </Button>
            )}
          </>
        )}
      />

      <SummaryStrip
        loading={loading && allItems.length === 0}
        items={[
          {
            key: 'all',
            label: '套餐数量',
            value: summary.loaded ? summary.totalGroups : undefined,
            hint: summary.loaded ? `共 ${summary.totalVersions} 个版本` : '加载中',
            tone: 'primary',
            active: statusFilter === 'all',
            definition: '按套餐编码聚合后的套餐数量，统计基于当前全部套餐版本',
            onClick: () => url.setParams({ status: undefined, page: undefined }),
          },
          {
            key: 'on_sale',
            label: '在售套餐',
            value: summary.loaded ? summary.onSale : undefined,
            hint: '当前有在售版本的编码',
            tone: 'success',
            active: statusFilter === 'on_sale',
            definition: '存在 status=on_sale 版本的套餐编码数量',
            onClick: () => toggleStatusFilter('on_sale'),
          },
          {
            key: 'draft',
            label: '待发布草稿',
            value: summary.loaded ? summary.draftVersions : undefined,
            hint: '草稿版本数量',
            tone: 'warning',
            active: statusFilter === 'draft',
            definition: 'status=draft 的套餐版本数量（按编码聚合后仍以版本计数）',
            onClick: () => toggleStatusFilter('draft'),
          },
          {
            key: 'history',
            label: '历史版本',
            value: summary.loaded ? summary.historyVersions : undefined,
            hint: '已下架等非在售版本',
            active: statusFilter === 'off_sale',
            definition: 'status 非 on_sale 且非 draft 的套餐版本数量',
            onClick: () => toggleStatusFilter('off_sale'),
          },
        ]}
      />

      <FilterBar actions={<Button onClick={resetFilters}>重置筛选</Button>}>
        <FilterField label="套餐状态">
          <Select
            allowClear
            style={{ width: 150 }}
            placeholder="全部状态"
            value={statusFilter === 'all' ? undefined : statusFilter}
            options={[
              { value: 'on_sale', label: '在售' },
              { value: 'draft', label: '草稿' },
              { value: 'off_sale', label: '已下架' },
            ]}
            onChange={(value) => url.setParams({ status: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="套餐类型">
          <Select
            allowClear
            style={{ width: 150 }}
            placeholder="全部类型"
            value={typeFilter === 'all' ? undefined : typeFilter}
            options={[
              { value: 'member', label: '会员套餐' },
              { value: 'credits', label: '积分套餐' },
            ]}
            onChange={(value) => url.setParams({ type: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="搜索" grow>
          <Input
            allowClear
            placeholder="按套餐名称或编码搜索"
            value={keyword}
            onChange={(event) => url.setParams({ q: event.target.value || undefined, page: undefined })}
          />
        </FilterField>
      </FilterBar>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<PackageGroup>
        rowKey="code"
        loading={loading}
        columns={columns}
        dataSource={pagedGroups}
        scroll={{ x: 1340 }}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>{groups.length === 0 ? '尚未配置套餐' : '没有符合筛选条件的套餐'}</strong>
              <span>
                {groups.length === 0
                  ? '点击右上角「新建套餐」创建草稿，发布上架后用户端可购买。'
                  : '调整筛选条件或重置筛选后重试。'}
              </span>
            </div>
          ),
        }}
        pagination={{
          current: Math.min(page, totalPages),
          pageSize,
          total: filteredGroups.length,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 个套餐（按编码聚合）`,
          onChange: (next) => url.setParams({ page: next > 1 ? next : undefined }),
        }}
      />

      {editor && (
        <BillingPackageEditorModal
          open
          mode={editor.mode}
          record={editor.record}
          onClose={() => setEditor(null)}
          onSaved={(record) => {
            void load()
            if (record) {
              navigate(`/billing/packages/${encodeURIComponent(record.package_id)}`)
            }
          }}
        />
      )}
    </div>
  )
}
