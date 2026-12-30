import type { ReactNode } from 'react'
import { RightOutlined } from '@ant-design/icons'

export type RelatedLinkItem = {
  key: string
  title: string
  description?: string
  /** 关联对象摘要（如单号/状态）。 */
  meta?: ReactNode
  /** 真实关联目标；缺数据时传 disabled，不构造虚假跳转。 */
  onClick?: () => void
  disabled?: boolean
  disabledReason?: string
}

type Props = {
  items: RelatedLinkItem[]
  title?: string
}

/** 关联业务入口区：订单/退款/账户/渠道/对账之间带上下文跳转。 */
export default function RelatedLinks({ items, title }: Props) {
  if (items.length === 0) return null
  return (
    <div className="cq-ops-stack">
      {title && <div className="cq-ops-related-title">{title}</div>}
      <div className="cq-ops-related-grid">
        {items.map((item) => {
          const inner = (
            <>
              <span className="cq-ops-related-main">
                <span className="cq-ops-related-name">{item.title}</span>
                {item.description && <span className="cq-ops-related-desc">{item.description}</span>}
                {item.meta && <span className="cq-ops-related-meta">{item.meta}</span>}
              </span>
              {!item.disabled && <RightOutlined className="cq-ops-related-arrow" />}
            </>
          )
          if (item.disabled || !item.onClick) {
            return (
              <div
                key={item.key}
                className="cq-ops-related-card is-disabled"
                title={item.disabledReason || '暂无可跳转的关联对象'}
              >
                {inner}
              </div>
            )
          }
          return (
            <button
              type="button"
              key={item.key}
              className="cq-ops-related-card is-clickable"
              onClick={item.onClick}
            >
              {inner}
            </button>
          )
        })}
      </div>
    </div>
  )
}
