import type { ReactNode } from 'react'

export type BarItem = {
  key: string
  label: string
  value: number
  /** 悬停/无障碍展示文本（默认 value） */
  display?: string
}

type Props = {
  items: BarItem[]
  ariaLabel?: string
  /** 每 N 个显示一个横轴标签，避免 24 小时等密集数据重叠 */
  labelEvery?: number
  /** 图形色序号（对应 --cq-chart-1..6） */
  colorIndex?: number
}

function formatNumber(value: number): string {
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

/** 轻量柱状图：真实数据驱动，纯 CSS 变量着色，空数据由调用方使用 EmptyChart 兜底。 */
export default function BarChart({ items, ariaLabel, labelEvery = 1, colorIndex = 1 }: Props) {
  if (items.length === 0) return null
  const max = Math.max(...items.map((item) => item.value), 0)
  const tone = ((colorIndex - 1) % 6) + 1

  return (
    <div className="cq-ops-bar-chart" role="img" aria-label={ariaLabel || '柱状图'}>
      {items.map((item, index) => {
        const heightPct = max > 0 ? Math.max(0, (item.value / max) * 100) : 0
        const showLabel = index % Math.max(1, labelEvery) === 0
        return (
          <div className="cq-ops-bar-col" key={item.key} title={`${item.label}：${item.display ?? formatNumber(item.value)}`}>
            <div className="cq-ops-bar-track">
              <div
                className={`cq-ops-bar-fill cq-ops-chart-tone-${tone}`}
                style={{ height: `${heightPct}%` }}
              />
            </div>
            <div
              className={`cq-ops-bar-label${showLabel ? '' : ' is-hidden'}`}
              aria-hidden={showLabel ? undefined : true}
            >
              {showLabel ? item.label : ''}
            </div>
          </div>
        )
      })}
    </div>
  )
}

/** 图例/数据表兜底（非空时也可作为数据明细表展示）。 */
export function ChartDataTable({
  columns,
  rows,
}: {
  columns: string[]
  rows: Array<Array<ReactNode>>
}) {
  return (
    <table className="cq-ops-chart-fallback">
      <thead>
        <tr>
          {columns.map((column) => (
            <th key={column}>{column}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, index) => (
          <tr key={index}>
            {row.map((cell, cellIndex) => (
              <td key={cellIndex}>{cell}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
