import type { ReactNode } from 'react'
import { formatDateTime } from '../../utils/format'

export type OperationHistoryItem = {
  key: string
  time?: string
  title: ReactNode
  description?: ReactNode
  /** 结果/状态标签。 */
  tag?: ReactNode
  /** 操作人/原因等补充信息。 */
  meta?: ReactNode
  tone?: 'default' | 'success' | 'warning' | 'danger'
}

type Props = {
  items: OperationHistoryItem[]
  emptyText?: string
}

/** 统一操作记录 / 业务时间线：审核、重试、调整等历史留痕。 */
export default function OperationHistory({ items, emptyText = '暂无操作记录' }: Props) {
  if (items.length === 0) {
    return <div className="cq-ops-muted">{emptyText}</div>
  }
  return (
    <ol className="cq-ops-history">
      {items.map((item) => (
        <li key={item.key} className={`cq-ops-history-item is-${item.tone || 'default'}`}>
          <span className="cq-ops-history-dot" />
          <div className="cq-ops-history-body">
            <div className="cq-ops-history-head">
              <span className="cq-ops-history-title">{item.title}</span>
              {item.tag}
              <span className="cq-ops-history-time">{formatDateTime(item.time)}</span>
            </div>
            {item.description && <div className="cq-ops-history-desc">{item.description}</div>}
            {item.meta && <div className="cq-ops-history-meta">{item.meta}</div>}
          </div>
        </li>
      ))}
    </ol>
  )
}
