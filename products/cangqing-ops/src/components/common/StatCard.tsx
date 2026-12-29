import type { ReactNode } from 'react'

type Props = {
  label: string
  value?: ReactNode
  hint?: string
  definition?: string
}

/** 指标卡：无数据时显示「—」，不填假 0。 */
export default function StatCard({ label, value, hint, definition }: Props) {
  const display = value === null || value === undefined || value === '' ? '—' : value
  return (
    <div className="cq-ops-stat-card" title={definition}>
      <div className="cq-ops-stat-label">{label}</div>
      <div className="cq-ops-stat-value">{display}</div>
      {hint && <div className="cq-ops-stat-hint">{hint}</div>}
    </div>
  )
}
