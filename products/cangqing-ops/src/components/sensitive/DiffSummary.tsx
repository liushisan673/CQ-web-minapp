import type { ReactNode } from 'react'

export type DiffItem = {
  field: string
  before?: ReactNode
  after?: ReactNode
  /** 敏感字段：仅显示「已更新」，不回显原值 */
  masked?: boolean
}

type Props = {
  items: DiffItem[]
  emptyText?: string
}

/** 字段级可读差异摘要（敏感字段只显示「已更新」）。 */
export default function DiffSummary({ items, emptyText = '无字段差异' }: Props) {
  if (items.length === 0) {
    return <div className="cq-ops-muted">{emptyText}</div>
  }
  return (
    <table className="cq-ops-diff-table">
      <thead>
        <tr>
          <th>字段</th>
          <th>变更前</th>
          <th>变更后</th>
        </tr>
      </thead>
      <tbody>
        {items.map((item) => (
          <tr key={item.field}>
            <td>{item.field}</td>
            <td>{item.masked ? '已配置' : (item.before ?? '—')}</td>
            <td>
              {item.masked ? (
                '已更新'
              ) : (
                <>
                  {item.before !== undefined && item.before !== item.after && (
                    <span className="cq-ops-diff-arrow">→</span>
                  )}
                  {item.after ?? '—'}
                </>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
