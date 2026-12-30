type Props = {
  title?: string
  description?: string
  /** 数据表兜底列头（空数据时以数据表展示，不画假曲线/不填假 0） */
  columns?: string[]
}

/** 空图表态：不画假曲线，以数据表兜底并说明数据来源口径。 */
export default function EmptyChart({
  title = '暂无图表数据',
  description = '当前筛选条件下暂无聚合数据，不绘制假曲线、不填假 0；数据按 T+1 批量聚合，可稍后刷新。',
  columns,
}: Props) {
  return (
    <div className="cq-ops-chart-empty">
      <div className="cq-ops-chart-empty-head">
        <strong>{title}</strong>
        <span>{description}</span>
      </div>
      {columns && columns.length > 0 && (
        <table className="cq-ops-chart-fallback">
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column}>{column}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr>
              <td colSpan={columns.length}>暂无数据</td>
            </tr>
          </tbody>
        </table>
      )}
    </div>
  )
}
