import type { ReactNode } from 'react'

export type SummaryTone = 'default' | 'primary' | 'success' | 'warning' | 'danger'

export type SummaryItem = {
  key: string
  label: string
  /** 真实统计值；未知/未加载传 undefined，统一显示「—」，不填假 0。 */
  value?: ReactNode
  hint?: string
  tone?: SummaryTone
  /** 指标口径说明（hover 展示）。 */
  definition?: string
  /** 可选快捷筛选入口（仅传真实可执行的筛选回调）。 */
  onClick?: () => void
  active?: boolean
}

type Props = {
  items: SummaryItem[]
  loading?: boolean
}

/** 列表页业务摘要条：只展示真实口径指标，支持作为快捷筛选项。 */
export default function SummaryStrip({ items, loading = false }: Props) {
  if (items.length === 0) return null
  return (
    <div className={`cq-ops-summary-grid${loading ? ' is-loading' : ''}`} aria-busy={loading}>
      {items.map((item) => {
        const display = item.value === null || item.value === undefined || item.value === ''
          ? '—'
          : item.value
        const tone = item.tone ?? 'default'
        const className = [
          'cq-ops-summary-card',
          `is-${tone}`,
          item.onClick ? 'is-clickable' : '',
          item.active ? 'is-active' : '',
        ].filter(Boolean).join(' ')
        const content = (
          <>
            <span className="cq-ops-summary-label">{item.label}</span>
            <span className="cq-ops-summary-value">{display}</span>
            {item.hint && <span className="cq-ops-summary-hint">{item.hint}</span>}
          </>
        )
        if (item.onClick) {
          return (
            <button
              type="button"
              key={item.key}
              className={className}
              title={item.definition}
              onClick={item.onClick}
            >
              {content}
            </button>
          )
        }
        return (
          <div key={item.key} className={className} title={item.definition}>
            {content}
          </div>
        )
      })}
    </div>
  )
}
