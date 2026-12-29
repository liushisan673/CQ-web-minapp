type Props = {
  title?: string
  description?: string
}

export default function EmptyState({ title = '暂无数据', description }: Props) {
  return (
    <div className="cq-ops-state-block">
      <strong>{title}</strong>
      {description && <span>{description}</span>}
    </div>
  )
}
