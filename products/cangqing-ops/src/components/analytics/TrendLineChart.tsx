import type { BarItem } from './BarChart'

type Props = { items: BarItem[]; ariaLabel?: string }

const WIDTH = 960
const HEIGHT = 224
const LEFT = 24
const RIGHT = 24
const TOP = 16
const BOTTOM = 190

/** 真实指标驱动的响应式折线图；空数据由调用方使用 EmptyChart 展示。 */
export default function TrendLineChart({ items, ariaLabel = '指标趋势折线图' }: Props) {
  if (items.length === 0) return null
  const values = items.map((item) => Number.isFinite(item.value) ? item.value : 0)
  const min = Math.min(0, ...values)
  const max = Math.max(1, ...values)
  const span = max - min || 1
  const plotWidth = WIDTH - LEFT - RIGHT
  const plotHeight = BOTTOM - TOP
  const points = items.map((item, index) => {
    const x = items.length === 1 ? WIDTH / 2 : LEFT + (index / (items.length - 1)) * plotWidth
    const y = TOP + ((max - item.value) / span) * plotHeight
    return { ...item, x, y }
  })
  const linePath = points.map((point, index) =>
    `${index === 0 ? 'M' : 'L'} ${point.x.toFixed(1)} ${point.y.toFixed(1)}`,
  ).join(' ')
  const areaPath = `${linePath} L ${points[points.length - 1].x.toFixed(1)} ${BOTTOM} L ${points[0].x.toFixed(1)} ${BOTTOM} Z`
  const labelIndices = Array.from(new Set(
    items.length <= 5 ? items.map((_item, index) => index)
      : [0, 1, 2, 3, 4].map((step) => Math.round((items.length - 1) * step / 4)),
  ))

  return (
    <div className="cq-ops-line-chart">
      <svg className="cq-ops-line-chart-svg" viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={ariaLabel} preserveAspectRatio="none">
        {[0, 1, 2, 3].map((step) => {
          const y = TOP + (plotHeight * step) / 3
          return <line key={step} x1={LEFT} x2={WIDTH - RIGHT} y1={y} y2={y} className="cq-ops-line-chart-grid" />
        })}
        <path d={areaPath} className="cq-ops-line-chart-area" />
        <path d={linePath} className="cq-ops-line-chart-line" />
        {points.map((point) => (
          <circle key={point.key} cx={point.x} cy={point.y} r="4" className="cq-ops-line-chart-point">
            <title>{point.label}：{point.display ?? point.value.toLocaleString('zh-CN')}</title>
          </circle>
        ))}
      </svg>
      <div className="cq-ops-line-chart-axis" aria-hidden="true">
        {labelIndices.map((index) => (
          <span key={items[index].key} style={{ left: `${(points[index].x / WIDTH) * 100}%` }}>{items[index].label}</span>
        ))}
      </div>
    </div>
  )
}
