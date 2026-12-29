import { useCallback, useEffect, useState } from 'react'
import { Alert, Card, Tag } from 'antd'
import { systemApi } from '../api/system'
import { isBackendUnavailableError } from '../api/client'
import type { DashboardOverview } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import EmptyState from '../components/common/EmptyState'
import ErrorState from '../components/common/ErrorState'
import ModuleUnavailableNotice from '../components/common/ModuleUnavailableNotice'
import StatCard from '../components/common/StatCard'
import { BILLING_MODE_MAP, statusLabel } from '../utils/statusMaps'

const OVERVIEW_METRICS: Array<{ key: string; label: string; hint?: string }> = [
  { key: 'registered_users', label: '注册用户总数' },
  { key: 'new_users', label: '新增用户' },
  { key: 'dau', label: 'DAU' },
  { key: 'wau', label: 'WAU' },
  { key: 'mau', label: 'MAU' },
  { key: 'sessions', label: '会话数量' },
  { key: 'credits_consumed', label: '积分消费总量', hint: '口径来自后端接口' },
  { key: 'recharge_amount_cents', label: '充值金额', hint: '口径来自后端接口' },
]

function pickMetrics(data: DashboardOverview | null): Array<{ label: string; value: string; hint?: string }> {
  if (!data) return []
  const metrics: Array<{ label: string; value: string; hint?: string }> = []
  for (const item of OVERVIEW_METRICS) {
    const value = data[item.key]
    if (typeof value === 'number' || typeof value === 'string') {
      metrics.push({ label: item.label, value: String(value), hint: item.hint })
    }
  }
  return metrics
}

export default function DashboardPage() {
  const { user, devMode, backendUnavailable, systemStatus, systemStatusError } = useAuth()
  const [loading, setLoading] = useState(!devMode)
  const [overview, setOverview] = useState<DashboardOverview | null>(null)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async () => {
    if (devMode) {
      setLoading(false)
      return
    }
    setLoading(true)
    setError(null)
    try {
      const data = await systemApi.dashboardOverview()
      setOverview(data)
    } catch (err) {
      setOverview(null)
      setError(err)
    } finally {
      setLoading(false)
    }
  }, [devMode])

  useEffect(() => {
    void load()
  }, [load])

  const metrics = pickMetrics(overview)
  const unavailable = Boolean(error) || devMode
  const errorMessage = error instanceof Error ? error.message : '工作台接口不可用'

  return (
    <div className="cq-ops-page">
      <Card title="当前运营身份">
        <div className="cq-ops-row">
          <Tag color="blue">{user?.display_name || user?.username || '—'}</Tag>
          {user?.role_label && <Tag>{user.role_label}</Tag>}
          {devMode && <Tag color="orange">本地开发身份 · 只读壳</Tag>}
          <span className="cq-ops-muted">
            权限码 {user?.permissions?.length ?? 0} 项（以 GET /api/ops/permissions 为准）
          </span>
        </div>
      </Card>

      <Card title="可视化面板概览">
        {devMode || backendUnavailable ? (
          <ModuleUnavailableNotice
            title="可视化面板数据暂未开通（运营后端接口未就绪）"
            description="可视化面板指标口径与经营分析一致；接口未就绪时不展示假数字、不填假 0。"
            apiDeps={['GET /api/ops/dashboard/overview']}
            migrationDeps={['B3-1 运营身份/权限/审计', '后续 O1/O2/O4 数据在接口就绪后填充']}
          />
        ) : loading ? (
          <EmptyState title="正在加载工作台概览…" />
        ) : error ? (
          <div className="cq-ops-stack">
            <ErrorState
              title="可视化面板概览加载失败"
              message={errorMessage}
              onRetry={() => void load()}
            />
            {isBackendUnavailableError(error) && (
              <ModuleUnavailableNotice
                title="可视化面板接口暂未开通"
                apiDeps={['GET /api/ops/dashboard/overview']}
              />
            )}
          </div>
        ) : metrics.length > 0 ? (
          <div className="cq-ops-stat-grid">
            {metrics.map((metric) => (
              <StatCard
                key={metric.label}
                label={metric.label}
                value={metric.value}
                hint={metric.hint}
              />
            ))}
          </div>
        ) : (
          <EmptyState title="暂无可用指标" description="接口返回中暂无已定义展示口径的指标数据。" />
        )}
      </Card>

      <Card title="系统状态（只读）">
        {devMode ? (
          <Alert
            type="info"
            showIcon
            title="本地开发只读壳未连接运营后端"
            description="系统状态与计费模式需要接入 GET /api/ops/system/status 后展示。"
          />
        ) : systemStatus ? (
          <div className="cq-ops-stack">
            <div className="cq-ops-row">
              <Tag color="blue">
                计费模式：{statusLabel(BILLING_MODE_MAP, systemStatus.billing_mode)}
              </Tag>
              {systemStatus.version && <Tag>版本 {systemStatus.version}</Tag>}
              {systemStatus.migration_version && (
                <Tag>迁移 {systemStatus.migration_version}</Tag>
              )}
            </div>
            <div className="cq-ops-tag-list">
              {systemStatus.modules && Object.keys(systemStatus.modules).length > 0 ? (
                Object.entries(systemStatus.modules).map(([key, state]) => {
                  const available =
                    typeof state === 'boolean' ? state : Boolean(state?.available)
                  return (
                    <Tag key={key} color={available ? 'green' : 'default'}>
                      {key}：{available ? '已开通' : '未开通'}
                    </Tag>
                  )
                })
              ) : (
                <span className="cq-ops-muted">未返回模块可用性清单</span>
              )}
            </div>
          </div>
        ) : (
          <Alert
            type="info"
            showIcon
            title="系统状态接口暂未开通"
            description={systemStatusError ?? '依赖 GET /api/ops/system/status（B3-1）'}
          />
        )}
      </Card>

      {unavailable && (
        <div className="cq-ops-muted">
          运营端规划详见 docs/CQ-Web-miniapp/ops/（O0–O6），当前为重建后的页面骨架。
        </div>
      )}
    </div>
  )
}
