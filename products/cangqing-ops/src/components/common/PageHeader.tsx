import type { ReactNode } from 'react'

type Props = {
  title: ReactNode
  description?: ReactNode
  /** 页面级主要操作（新建 / 刷新 / 导出等真实可用操作）。 */
  actions?: ReactNode
}

/** 统一页面标题区：页面名称 + 简短业务说明 + 主要操作。 */
export default function PageHeader({ title, description, actions }: Props) {
  return (
    <div className="cq-ops-page-header">
      <div className="cq-ops-page-header-left">
        <h2>{title}</h2>
        {description && <p className="cq-ops-page-desc">{description}</p>}
      </div>
      {actions && <div className="cq-ops-page-actions">{actions}</div>}
    </div>
  )
}
