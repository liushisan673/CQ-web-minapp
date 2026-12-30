import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Input, InputNumber, Modal, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { AuditOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type BillingMode,
  type BillingModeStatus,
  type BillingRuleItem,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import DetailPanel from '../../components/common/DetailPanel'
import PageHeader from '../../components/common/PageHeader'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { navigate } from '../../router/hash'
import { formatCredits } from '../../utils/format'
import { BILLING_MODE_MAP, statusLabel } from '../../utils/statusMaps'

type RuleKind = 'micro' | 'int' | 'float'
type RuleGroup = 'grant' | 'checkin' | 'preauth' | 'settle' | 'balance' | 'other'

type RuleMeta = {
  label: string
  description: string
  kind: RuleKind
  group: RuleGroup
  unit?: string
  /** 未配置时后端实际行为（按后端代码核对，不推测默认业务数值）。 */
  unconfigured: string
  /** 该规则影响的业务范围（按后端实际读取位置说明）。 */
  scope: string
  /** 后端当前是否存在读取该键的业务代码。 */
  consumed: boolean
}

/**
 * 规则展示元信息：规则键、当前值、是否已配置均以后端 GET 返回为准；
 * 未配置行为与影响范围按后端实现核对（billing.py / billing_commerce.py / billing_metering.py）。
 */
const RULE_META: Record<string, RuleMeta> = {
  register_grant_micro: {
    label: '新用户注册赠送积分', kind: 'micro', group: 'grant', unit: '积分', consumed: true,
    description: '新账号注册时一次性发放的积分。',
    unconfigured: '未配置或小于等于 0 时注册不发放积分（不写死默认值）。',
    scope: '注册赠送（注册成功后的积分批次发放）',
  },
  register_grant_validity_days: {
    label: '注册赠送积分有效期', kind: 'int', group: 'grant', unit: '天', consumed: true,
    description: '注册赠送积分批次的有效天数。',
    unconfigured: '未配置或为 0 时注册赠送积分长期有效。',
    scope: '注册赠送积分批次有效期',
  },
  checkin_grant_micro: {
    label: '每日签到奖励（普通用户）', kind: 'micro', group: 'checkin', unit: '积分', consumed: true,
    description: '非会员用户每日签到发放的积分。',
    unconfigured: '未配置或小于等于 0 时普通用户签到返回不可用（签到暂未开通）；计费模式为 off 时签到整体未开通。',
    scope: '每日签到（普通用户）',
  },
  checkin_member_grant_micro: {
    label: '每日签到奖励（会员）', kind: 'micro', group: 'checkin', unit: '积分', consumed: true,
    description: '有效会员每日签到发放的积分。',
    unconfigured: '未配置或小于等于 0 时会员签到返回不可用（签到奖励未配置，暂未开通）。',
    scope: '每日签到（有效会员）',
  },
  preauth_safety_factor: {
    label: '预授权安全系数', kind: 'float', group: 'preauth', consumed: true,
    description: '按估算 Token 计算预授权额度时的倍率系数（越大冻结越多）。',
    unconfigured: '未配置时后端按中性算法兜底 1.0（算法兜底，不是业务数值）。',
    scope: 'Run 级预授权额度估算（enforce 模式冻结金额）',
  },
  input_token_estimate_divisor: {
    label: '输入 Token 估算除数', kind: 'float', group: 'preauth', consumed: true,
    description: '预授权估算：输入字符数 ÷ 该除数 ≈ 估算输入 Token。',
    unconfigured: '未配置时后端按中性算法兜底 4.0（且最小按 1 处理）。',
    scope: 'Run 级预授权额度估算',
  },
  max_output_tokens: {
    label: '预授权估算最大输出 Token', kind: 'int', group: 'preauth', unit: 'Token', consumed: true,
    description: '预授权估算时额外计入的输出 Token 上限。',
    unconfigured: '未配置或为 0 时估算不额外计入输出 Token。',
    scope: 'Run 级预授权额度估算',
  },
  min_preauth_micro: {
    label: '最小预授权额度', kind: 'micro', group: 'preauth', unit: '积分', consumed: true,
    description: '单次 Run 预授权的最低冻结额度。',
    unconfigured: '未配置或为 0 时不设单次 Run 预授权下限。',
    scope: 'Run 级预授权冻结金额下限',
  },
  max_preauth_micro: {
    label: '最大预授权额度', kind: 'micro', group: 'preauth', unit: '积分', consumed: true,
    description: '单次 Run 预授权的最高冻结额度。',
    unconfigured: '未配置或为 0 时不设单次 Run 预授权上限。',
    scope: 'Run 级预授权冻结金额上限',
  },
  reservation_ttl_seconds: {
    label: '预授权有效期', kind: 'int', group: 'preauth', unit: '秒', consumed: true,
    description: '预扣冻结的最长保留时间，超时由过期处理流程释放。',
    unconfigured: '未配置时后端兜底 3600 秒；后端固定按最小 60 秒生效（小于 60 按 60 处理）。',
    scope: '计费上下文预扣冻结有效期',
  },
  settlement_retry_max: {
    label: '结算最大重试次数', kind: 'int', group: 'settle', unit: '次', consumed: false,
    description: '结算重试次数上限的配置键。',
    unconfigured: '当前后端仅将本键纳入白名单与存储，未发现读取该键的业务代码；修改不影响现有重试行为。',
    scope: '后端当前未接入读取（仅存储配置）',
  },
  outbox_retry_max: {
    label: 'Outbox 最大重试次数', kind: 'int', group: 'settle', unit: '次', consumed: false,
    description: '计费 outbox 事件最大重试次数的配置键。',
    unconfigured: '当前后端仅将本键纳入白名单与存储，未发现读取该键的业务代码；修改不影响现有重试行为。',
    scope: '后端当前未接入读取（仅存储配置）',
  },
  low_balance_threshold_micro: {
    label: '低余额提醒阈值', kind: 'micro', group: 'balance', unit: '积分', consumed: false,
    description: '低余额提醒阈值的配置键。',
    unconfigured: '当前后端仅将本键纳入白名单与存储，未发现读取该键的业务代码；修改不影响现有提醒/拦截行为。',
    scope: '后端当前未接入读取（仅存储配置）',
  },
}

const GROUP_ORDER: RuleGroup[] = ['grant', 'checkin', 'preauth', 'settle', 'balance', 'other']

const GROUP_META: Record<RuleGroup, { title: string; desc: string }> = {
  grant: {
    title: '注册赠送',
    desc: '新用户注册时一次性发放的积分与有效期；未配置不发放，不写死默认数值。',
  },
  checkin: {
    title: '每日签到',
    desc: '普通用户与有效会员分别配置签到奖励；未配置时签到接口返回未开通。',
  },
  preauth: {
    title: '预授权',
    desc: 'Run 级预授权估算与冻结参数；修改后对新请求生效（中性兜底值来自后端算法，不是业务数值）。',
  },
  settle: {
    title: '结算与重试',
    desc: '结算/Outbox 重试次数配置项；当前后端未发现读取这些键的业务代码，仅保存配置记录。',
  },
  balance: {
    title: '余额保护',
    desc: '低余额提醒阈值配置项；当前后端未发现读取该键的业务代码，仅保存配置记录。',
  },
  other: {
    title: '其他扩展规则（接口返回未内置说明）',
    desc: '后端返回但前端未内置语义说明的规则键，按 JSON 原值配置；未配置行为与影响范围以接口/后端为准。',
  },
}

const MODE_IMPACT: Record<BillingMode, { label: string; items: string[] }> = {
  off: {
    label: 'off · 计费关闭',
    items: [
      '用户积分消费：不写计费表，不创建计费上下文（open_context 直接返回）。',
      '订单与充值：消费端套餐/订单/支付/退款/会员/签到/用量接口返回未开通。',
      '退款：消费端退款接口未开通；已有历史订单与账务数据保留不清理。',
      '签到赠送：签到接口返回未开通；注册赠送跳过。',
      '预授权与结算：不创建计费上下文，不预扣、不结算。',
    ],
  },
  shadow: {
    label: 'shadow · 影子计费',
    items: [
      '用户积分消费：可创建计费上下文并模拟计算；预授权估算为 0、不冻结，结算仅记录 shadow_computed，不写积分流水。',
      '订单与充值：套餐/订单/支付可用；履约阶段不发放购买套餐积分（仅 enforce 发放），会员周期仍按订单延长。',
      '退款：退款审核与双轴执行可用；积分回收会按原批次实际扣减（后端积分回收未按计费模式跳过）。',
      '签到赠送：签到与注册赠送仍会实际发放积分（后端仅校验 off），与“影子不写账”预期存在差异，切换前请知悉。',
      '预授权与结算：创建计费上下文但不冻结预授权，终态不写积分账务。',
    ],
  },
  enforce: {
    label: 'enforce · 正式计费',
    items: [
      '用户积分消费：Run 开始按估算冻结预授权（可用→冻结），终态按实际用量结算扣费，不产生负余额。',
      '订单与充值：支付成功≠积分到账；履约阶段发放套餐积分并延长会员周期（手动续费，不自动续费）。',
      '退款：审核通过后执行支付退款轴；支付退款成功后按原批次未消耗剩余回收积分，不产生负余额。',
      '签到赠送：按规则发放；未配置对应规则时签到返回未开通。',
      '预授权与结算：真实预扣、结算与 Outbox 重试按现有后端逻辑执行。',
    ],
  },
}

function rawValue(value: unknown): unknown {
  if (value && typeof value === 'object' && !Array.isArray(value) && 'value' in (value as Record<string, unknown>)) {
    return (value as Record<string, unknown>).value
  }
  return value
}

function displayValue(key: string, item?: BillingRuleItem): string {
  if (!item || !item.configured) return '未配置'
  const meta = RULE_META[key]
  const value = rawValue(item.value)
  if (meta?.kind === 'micro' && typeof value === 'number') {
    return `${formatCredits(value)} 积分（${value} micro）`
  }
  if (typeof value === 'number') return meta?.unit ? `${value} ${meta.unit}` : String(value)
  if (typeof value === 'string') return value
  return JSON.stringify(value)
}

function statusColor(mode: BillingMode): string {
  if (mode === 'enforce') return 'green'
  if (mode === 'shadow') return 'blue'
  return 'default'
}

function modeSourceText(modeStatus: BillingModeStatus | null): string {
  if (!modeStatus) return '模式详情接口暂不可用，当前模式来自规则接口返回'
  if (modeStatus.locked) {
    return `已由部署环境变量锁定（${modeStatus.lock_env}=1，CQ_BILLING_MODE=${modeStatus.env_mode}），运营端不可切换`
  }
  if (modeStatus.source === 'db') return '由运营端设置（立即生效，写入计费审计）'
  if (modeStatus.source === 'env') return `来自部署环境变量 CQ_BILLING_MODE=${modeStatus.env_mode}；运营端保存后以运营端设置为准`
  return '未设置，默认 off；可在本页切换'
}

type EditorState = {
  key: string
  item?: BillingRuleItem
}

export default function BillingRulesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.pricing.manage')
  const canAudit = hasPerm('billing.audit.read')

  const [mode, setMode] = useState<BillingMode>('off')
  const [modeStatus, setModeStatus] = useState<BillingModeStatus | null>(null)
  const [targetMode, setTargetMode] = useState<BillingMode>('off')
  const [rules, setRules] = useState<BillingRuleItem[]>([])
  const [availableKeys, setAvailableKeys] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [editor, setEditor] = useState<EditorState | null>(null)
  const [draftValue, setDraftValue] = useState<number | string>(0)
  const [draftJson, setDraftJson] = useState('')
  const [reason, setReason] = useState('')
  const [editorError, setEditorError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listRules()
      setMode(res.billing_mode)
      setRules(res.rules ?? [])
      setAvailableKeys(res.available_keys ?? [])
      try {
        const status = await billingOpsApi.getBillingMode()
        setModeStatus(status)
        setMode(status.billing_mode)
        setTargetMode(status.billing_mode)
      } catch {
        // 模式详情接口不可用时退回仅展示 listRules 返回的当前模式
        setModeStatus(null)
        setTargetMode(res.billing_mode)
      }
    } catch (err) {
      setError(errorMessage(err, '计费规则加载失败'))
      setRules([])
      setAvailableKeys([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const itemMap = useMemo(() => {
    const map = new Map<string, BillingRuleItem>()
    for (const item of rules) map.set(item.rule_key, item)
    return map
  }, [rules])

  const allKeys = useMemo(() => {
    const seen = new Set<string>()
    const keys: string[] = []
    for (const key of [...availableKeys, ...rules.map((r) => r.rule_key)]) {
      if (!seen.has(key)) {
        seen.add(key)
        keys.push(key)
      }
    }
    return keys
  }, [availableKeys, rules])

  const grouped = useMemo(() => {
    const map = new Map<RuleGroup, string[]>()
    for (const group of GROUP_ORDER) map.set(group, [])
    for (const key of allKeys) {
      const group = RULE_META[key]?.group ?? 'other'
      map.get(group)?.push(key)
    }
    return map
  }, [allKeys])

  const configuredCount = rules.filter((item) => item.configured).length

  async function handleModeChange(reasonText: string) {
    const res = await billingOpsApi.updateBillingMode(targetMode, reasonText)
    message.success(`计费模式已切换为「${statusLabel(BILLING_MODE_MAP, res.billing_mode)}」`)
    await load()
  }

  function openEditor(key: string) {
    const item = itemMap.get(key)
    const meta = RULE_META[key]
    const value = rawValue(item?.value)
    setEditor({ key, item })
    setEditorError(null)
    setReason('')
    if (!meta) {
      setDraftJson(item?.configured ? JSON.stringify(value, null, 2) : '')
      setDraftValue(0)
    } else if (meta.kind === 'micro') {
      setDraftValue(typeof value === 'number' ? value / 1_000_000 : 0)
    } else if (typeof value === 'number') {
      setDraftValue(value)
    } else {
      setDraftValue(0)
    }
  }

  async function submitEditor() {
    if (!editor) return
    const trimmedReason = reason.trim()
    if (!trimmedReason) {
      setEditorError('请填写操作原因（将记入计费审计）')
      return
    }
    const meta = RULE_META[editor.key]
    let value: unknown
    if (!meta) {
      const raw = draftJson.trim()
      if (!raw) {
        setEditorError('请输入规则值（JSON）')
        return
      }
      try {
        value = JSON.parse(raw)
      } catch {
        setEditorError('规则值不是合法 JSON')
        return
      }
    } else if (meta.kind === 'micro') {
      value = Math.round(Number(draftValue ?? 0) * 1_000_000)
    } else if (meta.kind === 'int') {
      value = Math.round(Number(draftValue ?? 0))
    } else {
      value = Number(draftValue ?? 0)
    }
    if (meta && (typeof value !== 'number' || Number.isNaN(value))) {
      setEditorError('请输入有效数值')
      return
    }
    if (meta && (value as number) < 0) {
      setEditorError('不能为负数')
      return
    }
    setSaving(true)
    setEditorError(null)
    try {
      await billingOpsApi.updateRule(editor.key, value, trimmedReason)
      message.success('规则已保存并立即生效（写入计费审计）')
      setEditor(null)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '规则保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const ruleColumns: ColumnsType<string> = [
    {
      title: '规则项',
      key: 'label',
      width: 320,
      render: (_, key) => {
        const meta = RULE_META[key]
        return (
          <div className="cq-ops-stack-tight">
            <strong>{meta?.label ?? key}</strong>
            <div className="cq-ops-inline-muted">
              <span className="cq-ops-code">{key}</span>
            </div>
            {meta?.description && <div className="cq-ops-inline-muted">{meta.description}</div>}
          </div>
        )
      },
    },
    {
      title: '当前配置',
      key: 'value',
      width: 250,
      render: (_, key) => {
        const item = itemMap.get(key)
        const meta = RULE_META[key]
        return (
          <div className="cq-ops-stack-tight">
            <span>{displayValue(key, item)}</span>
            <div className="cq-ops-row">
              {item?.configured ? <Tag color="green">已配置</Tag> : <Tag>未配置</Tag>}
              {meta && !meta.consumed && (
                <Tooltip title="后端当前仅存储该配置键，未发现读取该键的业务代码">
                  <Tag color="orange">后端暂未读取</Tag>
                </Tooltip>
              )}
            </div>
          </div>
        )
      },
    },
    {
      title: '未配置时行为',
      key: 'unconfigured',
      width: 280,
      render: (_, key) => (
        <span className="cq-ops-muted">
          {RULE_META[key]?.unconfigured ?? '当前接口未提供该项未配置行为说明（规则键由接口返回）'}
        </span>
      ),
    },
    {
      title: '影响业务',
      key: 'scope',
      width: 220,
      render: (_, key) => (
        <span className="cq-ops-muted">
          {RULE_META[key]?.scope ?? '当前接口未提供该项影响范围数据'}
        </span>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, key) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读（缺少 billing.pricing.manage）</span>
        return (
          <Button size="small" onClick={() => openEditor(key)}>
            {itemMap.get(key)?.configured ? '修改' : '配置'}
          </Button>
        )
      },
    },
  ]

  const currentMeta = editor ? RULE_META[editor.key] : undefined
  const currentItem = editor ? itemMap.get(editor.key) : undefined
  const currentDisplay = editor ? displayValue(editor.key, currentItem) : ''
  const nextDisplay = useMemo(() => {
    if (!editor) return ''
    if (!currentMeta) return draftJson.trim() || '—'
    const raw = Number(draftValue ?? 0)
    if (Number.isNaN(raw)) return '—'
    if (currentMeta.kind === 'micro') return `${formatCredits(Math.round(raw * 1_000_000))} 积分`
    return currentMeta.unit ? `${raw} ${currentMeta.unit}` : String(raw)
  }, [editor, currentMeta, draftValue, draftJson])

  const sections = GROUP_ORDER
    .map((group) => ({ group, keys: grouped.get(group) ?? [] }))
    .filter((section) => section.keys.length > 0)

  const targetImpact = MODE_IMPACT[targetMode]

  return (
    <div className="cq-ops-page cq-ops-billing-rules-page">
      <PageHeader
        title="计费规则"
        description="注册赠送、每日签到、预授权估算参数由运营端配置，保存后立即生效并写入计费审计；计费模式（off/shadow/enforce）受权限、原因、二次验证与审计约束，部署侧可用 CQ_BILLING_MODE_LOCK=1 锁定为只读环境变量模式。"
        actions={(
          <>
            {canAudit && (
              <Button
                icon={<AuditOutlined />}
                onClick={() => navigate('/billing/audit')}
              >
                计费审计记录
              </Button>
            )}
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
          </>
        )}
      />

      <DetailPanel
        title="当前计费模式与规则状态"
        description="优先级：环境变量锁定（CQ_BILLING_MODE_LOCK=1） > 运营端设置 > 环境变量 CQ_BILLING_MODE > 默认 off。"
      >
        <div className="cq-ops-stack">
          <div className="cq-ops-key-value">
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">当前计费模式</span>
              <span className="cq-ops-key-value-value">
                <Space size={8} wrap>
                  <Tag color={statusColor(mode)}>{statusLabel(BILLING_MODE_MAP, mode)}</Tag>
                  <span className="cq-ops-muted">{mode}</span>
                </Space>
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">模式来源</span>
              <span className="cq-ops-key-value-value">{modeSourceText(modeStatus)}</span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">规则配置情况</span>
              <span className="cq-ops-key-value-value">
                已配置 {configuredCount} / {allKeys.length} 项规则
              </span>
            </div>
            <div className="cq-ops-key-value-item">
              <span className="cq-ops-key-value-label">适用范围</span>
              <span className="cq-ops-key-value-value">全部租户 / 全部端（后端按单一产品租户口径运行）</span>
            </div>
          </div>

          {modeStatus?.locked && (
            <Alert
              type="warning"
              showIcon
              title={`计费模式已被部署环境变量锁定（${modeStatus.lock_env}=1，CQ_BILLING_MODE=${modeStatus.env_mode}）`}
              description="锁定状态下运营端不可切换计费模式，仅可查看；如需调整请在服务端修改环境变量并重启。"
            />
          )}

          {modeStatus && !modeStatus.locked && (
            <div className="cq-ops-stack">
              <div className="cq-ops-section-title">切换计费模式</div>
              {canManage ? (
                <Space size={8} wrap>
                  <Select
                    style={{ width: 240 }}
                    value={targetMode}
                    options={[
                      { value: 'off', label: 'off · 计费关闭' },
                      { value: 'shadow', label: 'shadow · 影子计费' },
                      { value: 'enforce', label: 'enforce · 正式计费' },
                    ]}
                    onChange={(value) => setTargetMode(value as BillingMode)}
                  />
                  <SensitiveAction
                    buttonText="保存计费模式"
                    type="primary"
                    disabled={targetMode === mode}
                    title={`切换计费模式为「${statusLabel(BILLING_MODE_MAP, targetMode)}」`}
                    description="切换后立即对新请求生效；请确认下方影响清单。"
                    impact={(
                      <div className="cq-ops-stack">
                        <Alert
                          type="warning"
                          showIcon
                          title="计费模式影响资金与账务行为，保存后立即生效；需二次验证并写入计费审计。"
                        />
                        <div className="cq-ops-section-title">{targetImpact.label} 的实际影响</div>
                        <ul className="cq-ops-dep-list">
                          {targetImpact.items.map((item) => <li key={item}>{item}</li>)}
                        </ul>
                      </div>
                    )}
                    confirmText="确认切换"
                    danger={targetMode === 'off'}
                    onConfirm={handleModeChange}
                  />
                </Space>
              ) : (
                <div className="cq-ops-muted">
                  当前账号缺少 billing.pricing.manage 权限，仅可只读查看计费模式。
                </div>
              )}
              <div className="cq-ops-inline-notice">
                <div className="cq-ops-section-title" style={{ marginBottom: 6 }}>
                  当前模式「{statusLabel(BILLING_MODE_MAP, mode)}」的实际影响
                </div>
                <ul className="cq-ops-dep-list">
                  {MODE_IMPACT[mode].items.map((item) => <li key={item}>{item}</li>)}
                </ul>
              </div>
              <div className="cq-ops-form-hint">
                以上影响按当前后端实现核对；{modeStatus.env_mode ? `环境变量值 ${modeStatus.env_mode}` : '未设置环境变量'}
                {modeStatus.db_mode ? `，运营端当前设置 ${modeStatus.db_mode}` : '，运营端尚未设置'}。
              </div>
            </div>
          )}
          {!modeStatus && (
            <div className="cq-ops-form-hint">模式详情接口（/api/billing/ops/mode）不可用，仅展示规则接口返回的当前模式。</div>
          )}
        </div>
      </DetailPanel>

      {error && <Alert type="error" showIcon title={error} />}

      {sections.map((section) => (
        <section key={section.group} className={`cq-ops-rule-section cq-ops-rule-section--${section.group}`}>
          <div className="cq-ops-rule-section-head">
            <div>
              <h3>{GROUP_META[section.group].title}</h3>
              <p>{GROUP_META[section.group].desc}</p>
            </div>
            <Tag>{section.keys.length} 项规则</Tag>
          </div>
          <Table
            rowKey={(key) => key}
            loading={loading}
            size="small"
            pagination={false}
            columns={ruleColumns}
            dataSource={section.keys}
            scroll={{ x: 1180 }}
          />
        </section>
      ))}

      {!loading && !error && sections.length === 0 && (
        <Alert
          type="warning"
          showIcon
          title="暂无可配置的计费规则"
          description="请确认后端规则接口可用且当前账号具有 billing.read 权限。"
        />
      )}

      {!canAudit && (
        <div className="cq-ops-form-hint">
          计费审计记录入口需要 billing.audit.read 权限；当前账号未授予该权限，不展示审计数据。
        </div>
      )}

      <Modal
        open={Boolean(editor)}
        title={editor ? `配置规则：${currentMeta?.label ?? editor.key}` : '配置规则'}
        okText="保存并生效"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => { if (!saving) setEditor(null) }}
        onOk={() => void submitEditor()}
        width={640}
        destroyOnHidden
      >
        {editor && (
          <div className="cq-ops-stack">
            {editorError && <Alert type="error" showIcon title={editorError} />}
            {currentMeta && !currentMeta.consumed && (
              <Alert
                type="warning"
                showIcon
                title="该规则键当前未被后端业务代码读取"
                description="保存会更新 billing_rule 配置记录并写入审计，但当前不会改变结算/重试/提醒等现有行为。"
              />
            )}
            <div className="cq-ops-muted">
              规则键：<span className="cq-ops-code">{editor.key}</span>
              {currentItem?.configured ? '（已配置）' : '（当前未配置）'}
            </div>
            {currentMeta && (
              <div className="cq-ops-inline-notice">
                <div><strong>说明：</strong>{currentMeta.description}</div>
                <div><strong>未配置时行为：</strong>{currentMeta.unconfigured}</div>
                <div><strong>影响业务：</strong>{currentMeta.scope}</div>
              </div>
            )}
            {currentMeta && currentMeta.kind === 'micro' && (
              <div className="cq-ops-form-hint">单位：积分；保存时换算为 micro（1 积分 = 1,000,000 micro）。</div>
            )}
            <div className="cq-ops-row">
              <span className="cq-ops-muted">当前值：</span>
              <span>{currentDisplay}</span>
              <span className="cq-ops-muted">→ 新值：</span>
              <Tag color="blue">{nextDisplay}</Tag>
            </div>
            {currentMeta ? (
              <div>
                <div className="cq-ops-muted">
                  {currentMeta.kind === 'micro'
                    ? '新值（单位：积分；保存时换算为 micro）'
                    : `新值${currentMeta.unit ? `（单位：${currentMeta.unit}）` : ''}`}
                </div>
                <InputNumber
                  style={{ width: '100%' }}
                  min={0}
                  step={currentMeta.kind === 'micro' ? 1 : currentMeta.kind === 'float' ? 0.1 : 1}
                  precision={currentMeta.kind === 'int' ? 0 : undefined}
                  value={typeof draftValue === 'number' ? draftValue : undefined}
                  onChange={(value) => setDraftValue(value ?? 0)}
                />
                {currentMeta.kind === 'micro' && typeof draftValue === 'number' && (
                  <div className="cq-ops-form-hint">
                    换算：{formatCredits(Math.round(draftValue * 1_000_000))} 积分 = {Math.round(draftValue * 1_000_000)} micro
                  </div>
                )}
              </div>
            ) : (
              <div>
                <div className="cq-ops-muted">规则值（JSON 原值）</div>
                <Input.TextArea
                  rows={4}
                  value={draftJson}
                  onChange={(event) => setDraftJson(event.target.value)}
                  placeholder='例如 {"value": 1}'
                />
              </div>
            )}
            <div>
              <div className="cq-ops-muted">操作原因（必填，将记入计费审计）</div>
              <Input.TextArea
                rows={2}
                maxLength={500}
                showCount
                value={reason}
                placeholder="例如：配置注册赠送 100 积分"
                onChange={(event) => setReason(event.target.value)}
              />
            </div>
          </div>
        )}
      </Modal>

    </div>
  )
}
