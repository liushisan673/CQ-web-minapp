import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Input, InputNumber, Modal, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type BillingMode, type BillingModeStatus, type BillingRuleItem } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatCredits } from '../../utils/format'
import { BILLING_MODE_MAP, statusLabel } from '../../utils/statusMaps'

type RuleKind = 'micro' | 'int' | 'float'

type RuleMeta = {
  label: string
  description: string
  kind: RuleKind
  group: 'grant' | 'preauth'
  unit?: string
}

/**
 * 规则中文展示元信息（只做展示与单位换算；规则键、当前值、是否已配置均以后端 GET 返回为准，
 * 未知键也会如实展示且支持 JSON 原值编辑，不在前端写死任何业务数值）。
 */
const RULE_META: Record<string, RuleMeta> = {
  register_grant_micro: {
    label: '新用户注册赠送积分', kind: 'micro', group: 'grant', unit: '积分',
    description: '新账号注册时一次性发放的积分；未配置则不发放（不写死默认值）。',
  },
  register_grant_validity_days: {
    label: '注册赠送积分有效期', kind: 'int', group: 'grant', unit: '天',
    description: '注册赠送积分批次的有效天数；0 = 长期有效。',
  },
  checkin_grant_micro: {
    label: '每日签到奖励（普通用户）', kind: 'micro', group: 'grant', unit: '积分',
    description: '普通用户每日签到发放的积分；未配置则签到暂未开通（409）。',
  },
  checkin_member_grant_micro: {
    label: '每日签到奖励（会员）', kind: 'micro', group: 'grant', unit: '积分',
    description: '有效会员每日签到发放的积分；未配置则会员签到暂未开通。',
  },
  preauth_safety_factor: {
    label: '预授权安全系数', kind: 'float', group: 'preauth',
    description: '按估算 Token 计算预授权额度时的倍率系数（越大冻结越多）。',
  },
  input_token_estimate_divisor: {
    label: '输入 Token 估算除数', kind: 'float', group: 'preauth',
    description: '预授权估算：输入字符数 ÷ 该除数 ≈ 估算输入 Token。',
  },
  max_output_tokens: {
    label: '预授权估算最大输出 Token', kind: 'int', group: 'preauth', unit: 'Token',
    description: '预授权估算时额外计入的输出 Token 上限。',
  },
  min_preauth_micro: {
    label: '最小预授权额度', kind: 'micro', group: 'preauth', unit: '积分',
    description: '单次 Run 预授权的最低冻结额度（0 表示不设下限）。',
  },
  max_preauth_micro: {
    label: '最大预授权额度', kind: 'micro', group: 'preauth', unit: '积分',
    description: '单次 Run 预授权的最高冻结额度（0 表示不设上限）。',
  },
  low_balance_threshold_micro: {
    label: '低余额提醒阈值', kind: 'micro', group: 'preauth', unit: '积分',
    description: '可用积分低于该阈值时提示余额不足。',
  },
  reservation_ttl_seconds: {
    label: '预授权有效期', kind: 'int', group: 'preauth', unit: '秒',
    description: '预扣冻结的最长保留时间，超时由过期处理流程释放。',
  },
  settlement_retry_max: {
    label: '结算最大重试次数', kind: 'int', group: 'preauth', unit: '次',
    description: '终态结算失败后由 outbox 恢复扫描重试的最大次数。',
  },
  outbox_retry_max: {
    label: 'Outbox 最大重试次数', kind: 'int', group: 'preauth', unit: '次',
    description: '计费 outbox 事件的最大重试次数。',
  },
}

const GROUP_TITLES: Record<string, string> = {
  grant: '注册赠送与每日签到',
  preauth: '预授权、结算与估算参数',
  other: '其他规则（后端返回）',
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

type EditorState = {
  key: string
  item?: BillingRuleItem
}

export default function BillingRulesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.pricing.manage')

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
      }
    } catch (err) {
      setError(errorMessage(err, '计费规则加载失败'))
      setRules([])
      setAvailableKeys([])
    } finally {
      setLoading(false)
    }
  }, [])

  async function handleModeChange(reasonText: string) {
    const res = await billingOpsApi.updateBillingMode(targetMode, reasonText)
    message.success(`计费模式已切换为「${statusLabel(BILLING_MODE_MAP, res.billing_mode)}」`)
    await load()
  }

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
    const grant = allKeys.filter((key) => RULE_META[key]?.group === 'grant')
    const preauth = allKeys.filter((key) => RULE_META[key]?.group === 'preauth')
    const other = allKeys.filter((key) => !RULE_META[key])
    return { grant, preauth, other }
  }, [allKeys])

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
      setDraftValue(meta.kind === 'float' ? 0 : 0)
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
    if (meta && meta.kind === 'int' && (value as number) < 0) {
      setEditorError('不能为负数')
      return
    }
    if (meta && meta.kind === 'micro' && (value as number) < 0) {
      setEditorError('不能为负积分')
      return
    }
    setSaving(true)
    setEditorError(null)
    try {
      await billingOpsApi.updateRule(editor.key, value, trimmedReason)
      message.success('规则已保存并立即生效')
      setEditor(null)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '规则保存失败'))
    } finally {
      setSaving(false)
    }
  }

  function buildColumns(keys: string[]): ColumnsType<string> {
    return [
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
              {meta?.description && (
                <div className="cq-ops-inline-muted">{meta.description}</div>
              )}
            </div>
          )
        },
      },
      {
        title: '当前值',
        key: 'value',
        width: 260,
        render: (_, key) => {
          const item = itemMap.get(key)
          return (
            <div className="cq-ops-stack-tight">
              <span>{displayValue(key, item)}</span>
              {item?.configured ? (
                <Tag color="green">已配置</Tag>
              ) : (
                <Tag>未配置（不生效）</Tag>
              )}
            </div>
          )
        },
      },
      {
        title: '操作',
        key: 'actions',
        width: 180,
        render: (_, key) => {
          if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
          return (
            <Button size="small" onClick={() => openEditor(key)}>
              {itemMap.get(key)?.configured ? '修改' : '配置'}
            </Button>
          )
        },
      },
    ]
  }

  const currentMeta = editor ? RULE_META[editor.key] : undefined
  const currentItem = editor ? itemMap.get(editor.key) : undefined

  const sections: Array<{ key: string; title: string; keys: string[]; desc: string }> = [
    {
      key: 'grant',
      title: GROUP_TITLES.grant,
      keys: grouped.grant,
      desc: '注册赠送与每日签到积分数值全部由这里配置；未配置时对应用户端功能显示「暂未开通」，不写死默认数值。',
    },
    {
      key: 'preauth',
      title: GROUP_TITLES.preauth,
      keys: grouped.preauth,
      desc: '预授权预扣、终态结算与 outbox 重试参数由这里配置；修改后对新请求生效。',
    },
    {
      key: 'other',
      title: GROUP_TITLES.other,
      keys: grouped.other,
      desc: '后端返回但前端未建中文说明的规则键，按 JSON 原值配置。',
    },
  ].filter((section) => section.keys.length > 0)

  return (
    <div className="cq-ops-page cq-ops-billing-rules-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>计费规则</h2>
          <p className="cq-ops-page-desc">
            注册赠送、每日签到、预授权估算与结算参数全部由运营端配置，保存后立即生效并写入计费审计
            （一条一改一审计，不写死代码默认业务数值）；计费模式（off/shadow/enforce）可在本页切换，
            受权限、原因、二次验证与审计约束；部署侧可用 CQ_BILLING_MODE_LOCK=1 锁定为只读环境变量模式。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <Alert
        type={modeStatus?.locked ? 'warning' : 'info'}
        showIcon
        title={(
          <Space size={8} wrap>
            <span>当前计费模式：</span>
            <Tag color={statusColor(mode)}>{statusLabel(BILLING_MODE_MAP, mode)}</Tag>
            <span className="cq-ops-muted">
              {modeStatus?.locked
                ? `已由部署环境变量锁定（${modeStatus.lock_env}=1，CQ_BILLING_MODE=${modeStatus.env_mode}），运营端不可切换`
                : modeStatus?.source === 'db'
                  ? '由运营端设置（立即生效，写入计费审计）'
                  : modeStatus?.source === 'env'
                    ? `来自部署环境变量 CQ_BILLING_MODE=${modeStatus.env_mode}；运营端保存后以运营端设置为准`
                    : '未设置，默认 off；可在下方切换'}
            </span>
          </Space>
        )}
        description="off：不写计费表，交易/签到未开通、用户端隐藏充值入口；shadow：可模拟计量与履约但不冻结、不写积分账务；enforce：真实预扣、结算与交易到账。运营端切换后立即对新请求生效。"
      />

      {modeStatus && !modeStatus.locked && (
        <div className="cq-ops-provider-card">
          <div className="cq-ops-provider-card-body">
            <div className="cq-ops-section-title">切换计费模式</div>
            {canManage ? (
              <Space size={8} wrap>
                <Select
                  style={{ width: 200 }}
                  value={targetMode}
                  options={[
                    { value: 'off', label: 'off · 计费关闭' },
                    { value: 'shadow', label: 'shadow · 影子计费（不写账）' },
                    { value: 'enforce', label: 'enforce · 正式计费' },
                  ]}
                  onChange={(value) => setTargetMode(value as BillingMode)}
                />
                <SensitiveAction
                  buttonText="保存计费模式"
                  type="primary"
                  disabled={targetMode === mode}
                  title={`切换计费模式为「${statusLabel(BILLING_MODE_MAP, targetMode)}」`}
                  description={targetMode === 'off'
                    ? '关闭计费：不写计费表，交易/签到/用量接口显示未开通，用户端隐藏充值入口；已有历史订单与账务数据不变。'
                    : targetMode === 'shadow'
                      ? '影子计费：创建计费上下文与模拟计算，但不冻结预授权、不写积分账务与流水；交易支付可走通但不会发积分到账。'
                      : '正式计费：真实预扣与结算、充值到账、退款双轴与渠道可用性校验生效。切换后立即对新请求生效。'}
                  impact={(
                    <Alert
                      type="warning"
                      showIcon
                      title="计费模式影响资金与账务行为，保存后立即生效；需二次验证并写入计费审计。"
                      description="部署侧可用环境变量 CQ_BILLING_MODE_LOCK=1 锁定模式，锁定后运营端不可切换。"
                    />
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
            <div className="cq-ops-form-hint">
              优先级：环境变量锁定（CQ_BILLING_MODE_LOCK=1） &gt; 运营端设置 &gt; 环境变量 CQ_BILLING_MODE &gt; 默认 off
              {modeStatus.env_mode ? `；当前环境变量值为 ${modeStatus.env_mode}` : ''}
              {modeStatus.db_mode ? `，运营端已设置为 ${modeStatus.db_mode}` : '，运营端尚未设置'}。
            </div>
          </div>
        </div>
      )}

      {error && <Alert type="error" showIcon title={error} />}

      {sections.map((section) => (
        <section key={section.key} className={`cq-ops-rule-section cq-ops-rule-section--${section.key}`}>
          <div className="cq-ops-rule-section-head">
            <div><div className="cq-ops-rule-section-kicker">BILLING CONFIGURATION</div><h3>{section.title}</h3><p>{section.desc}</p></div>
            <Tag>{section.keys.length} 项规则</Tag>
          </div>
          <Table
            rowKey={(key) => key}
            loading={loading}
            size="small"
            pagination={false}
            columns={buildColumns(section.keys)}
            dataSource={section.keys}
          />
        </section>
      ))}

      {!loading && !error && sections.length === 0 && (
        <Alert
          type="warning"
          showIcon
          title="暂无可配置的计费规则"
          description="请确认已执行 migration 077 且以具有 billing.read 权限的运营账号登录。"
        />
      )}

      <Modal
        open={Boolean(editor)}
        title={editor ? `配置规则：${currentMeta?.label ?? editor.key}` : '配置规则'}
        okText="保存并生效"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => { if (!saving) setEditor(null) }}
        onOk={() => void submitEditor()}
        destroyOnHidden
      >
        {editor && (
          <div className="cq-ops-stack">
            {editorError && <Alert type="error" showIcon title={editorError} />}
            <div className="cq-ops-muted">
              规则键：<span className="cq-ops-code">{editor.key}</span>
              {currentItem?.configured ? '（已配置，当前值见列表）' : '（当前未配置）'}
            </div>
            {currentMeta && (
              <div className="cq-ops-muted">{currentMeta.description}</div>
            )}
            {currentMeta ? (
              <div>
                <div className="cq-ops-muted">
                  {currentMeta.kind === 'micro'
                    ? `新值（单位：积分；保存时换算为 micro，1 积分 = 1,000,000 micro）`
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
                <div className="cq-ops-muted">规则值（JSON）</div>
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
