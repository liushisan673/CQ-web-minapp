import type { ReactNode } from 'react'
import { Tag, Tooltip } from 'antd'
import { InfoCircleOutlined } from '@ant-design/icons'

export type MetricDefinition = {
  definition?: string
  definition_status?: string
  source?: string
  period?: string
  updated_at?: string
  timezone?: string
  version?: string
  available?: boolean
  unavailable_reason?: string
  empty?: boolean
}

type Props = {
  label: string
  /** 已格式化展示值；空数据请传 null（不填假 0） */
  value: ReactNode | null
  hint?: string
  definition?: MetricDefinition
  icon?: ReactNode
  tone?: 1 | 2 | 3 | 4 | 5 | 6
}

/** 指标卡：带口径说明 tooltip；空数据/未开通不填假 0，明确标注。 */
export default function MetricCardWithDefinition({ label, value, hint, definition, icon, tone = 1 }: Props) {
  const available = definition?.available !== false
  const empty = definition?.empty === true || value === null || value === undefined
  const display = !available ? '未开通' : empty ? '—' : value

  const tip = definition ? (
    <div className="cq-ops-metric-tooltip">
      {definition.definition && (
        <div>
          <strong>口径定义：</strong>
          {definition.definition}
        </div>
      )}
      {definition.definition_status && (
        <div>
          <strong>口径状态：</strong>
          {definition.definition_status}
        </div>
      )}
      {definition.source && (
        <div>
          <strong>数据来源：</strong>
          {definition.source}
        </div>
      )}
      {definition.period && (
        <div>
          <strong>统计周期：</strong>
          {definition.period}
        </div>
      )}
      {(definition.timezone || definition.version) && (
        <div>
          <strong>时区 / 口径版本：</strong>
          {definition.timezone || 'Asia/Shanghai'} / v{definition.version || '1.0'}
        </div>
      )}
      <div>
        <strong>更新时间：</strong>
        {definition.updated_at || '暂无聚合数据'}
      </div>
      <div>
        <strong>可用性：</strong>
        {available ? '可用' : (definition.unavailable_reason || '依赖计费/未开通')}
      </div>
    </div>
  ) : undefined

  return (
    <div className={`cq-ops-stat-card cq-ops-metric-card${available ? '' : ' is-unavailable'}`}>
      <div className="cq-ops-metric-card-head">
        <div className="cq-ops-metric-card-title">
          {icon && <span className={`cq-ops-metric-icon is-tone-${tone}`} aria-hidden="true">{icon}</span>}
          <div className="cq-ops-stat-label">
            {label}
            {tip && (
              <Tooltip title={tip} placement="top">
                <InfoCircleOutlined className="cq-ops-metric-info" aria-label={`${label}口径说明`} />
              </Tooltip>
            )}
          </div>
        </div>
        {!available && <Tag color="default">未开通</Tag>}
      </div>
      <div className="cq-ops-stat-value">{display}</div>
      {!available && definition?.unavailable_reason && (
        <div className="cq-ops-stat-hint">{definition.unavailable_reason}</div>
      )}
      {available && empty && <div className="cq-ops-stat-hint">暂无数据（不填假 0）</div>}
      {hint && <div className="cq-ops-stat-hint">{hint}</div>}
    </div>
  )
}
