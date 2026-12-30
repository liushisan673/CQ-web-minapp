import {
  formatCentsToYuan,
  formatCredits,
  formatNumber,
  formatTokens,
} from '../../utils/format'

type CreditsProps = {
  micro?: number | null
  /** 追加底层 micro 辅助值（定价/账务核对场景）。 */
  showMicro?: boolean
  /** 不显示单位（用于表格紧凑列）。 */
  bare?: boolean
}

/** 人民币金额（元）。 */
export function MoneyText({ cents }: { cents?: number | null }) {
  return <span className="cq-ops-money">{formatCentsToYuan(cents)}</span>
}

/** 积分（主单位“积分”，micro 仅作辅助信息）。 */
export function CreditsText({ micro, showMicro = false, bare = false }: CreditsProps) {
  if (micro === null || micro === undefined) return <span className="cq-ops-money">—</span>
  const value = formatCredits(micro)
  return (
    <span className="cq-ops-credits">
      {bare ? value : `${value} 积分`}
      {showMicro && (
        <span className="cq-ops-unit-hint">（{formatNumber(micro)} micro）</span>
      )}
    </span>
  )
}

/** Token 数。 */
export function TokenText({ value }: { value?: number | null }) {
  return <span className="cq-ops-token">{formatTokens(value)}</span>
}

/** 底层技术单位辅助展示（如 micro 成本）。 */
export function MicroHint({ value, label = 'micro' }: { value?: number | null; label?: string }) {
  return (
    <span className="cq-ops-unit-hint">
      {value === null || value === undefined ? '—' : `${formatNumber(value)} ${label}`}
    </span>
  )
}
