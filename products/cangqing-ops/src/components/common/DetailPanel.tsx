import type { ReactNode } from 'react'

type Props = {
  title?: ReactNode
  description?: ReactNode
  /** 标题右侧操作区（真实可用的操作按钮）。 */
  extra?: ReactNode
  children: ReactNode
  className?: string
  /** 内容区去掉内边距（用于放表格等自带边距的内容）。 */
  flush?: boolean
}

/** 统一详情信息区：页面主体按业务区域拆分展示，避免把所有信息堆在一张表里。 */
export default function DetailPanel({
  title,
  description,
  extra,
  children,
  className,
  flush = false,
}: Props) {
  return (
    <section className={`cq-ops-detail-panel${className ? ` ${className}` : ''}`}>
      {(title || extra) && (
        <div className="cq-ops-detail-panel-head">
          <div className="cq-ops-detail-panel-heading">
            {title && <div className="cq-ops-detail-panel-title">{title}</div>}
            {description && <div className="cq-ops-detail-panel-desc">{description}</div>}
          </div>
          {extra && <div className="cq-ops-detail-panel-extra">{extra}</div>}
        </div>
      )}
      <div className={`cq-ops-detail-panel-body${flush ? ' is-flush' : ''}`}>{children}</div>
    </section>
  )
}
