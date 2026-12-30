import type { ReactNode } from 'react'

type Props = {
  children: ReactNode
  /** 右侧附加操作（重置筛选等）。 */
  actions?: ReactNode
  className?: string
}

/** 统一筛选工具栏容器。 */
export default function FilterBar({ children, actions, className }: Props) {
  return (
    <div className={`cq-ops-filter-bar cq-ops-filter-bar--kit${className ? ` ${className}` : ''}`}>
      <div className="cq-ops-filter-fields">{children}</div>
      {actions && <div className="cq-ops-filter-actions">{actions}</div>}
    </div>
  )
}

type FieldProps = {
  label?: string
  children: ReactNode
  /** 占满剩余宽度（用于关键字搜索）。 */
  grow?: boolean
}

/** 筛选工具栏内单个筛选项：统一标签 + 控件布局。 */
export function FilterField({ label, children, grow = false }: FieldProps) {
  return (
    <div className={`cq-ops-filter-field${grow ? ' is-grow' : ''}`}>
      {label && <span className="cq-ops-filter-label">{label}</span>}
      {children}
    </div>
  )
}
