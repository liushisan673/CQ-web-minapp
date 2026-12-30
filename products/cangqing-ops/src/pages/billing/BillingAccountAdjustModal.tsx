import { useEffect, useMemo } from 'react'
import {
  Alert, Button, Descriptions, Form, Input, InputNumber, Modal, Select, Tag,
} from 'antd'
import {
  billingOpsApi,
  type BillingAccountDetail,
  type CreditAdjustResult,
} from '../../api/billingOps'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatCredits, formatCreditsUnit, formatNumber } from '../../utils/format'

type AdjustType = 'grant' | 'deduct' | 'compensate'

type AdjustFormValues = {
  type: AdjustType
  credits: number
  validity_days: number
}

type PendingAdjust = {
  type: AdjustType
  amountMicro: number
  validityDays: number
  estimatedAvailable: number | null
}

type Props = {
  open: boolean
  detail: BillingAccountDetail
  preauthOutstanding: number
  onClose: () => void
  onSuccess: (result: CreditAdjustResult, meta: {
    type: AdjustType
    amountMicro: number
    validityDays: number
    reason: string
  }) => void
}

const TYPE_META: Record<AdjustType, { label: string; direction: '+' | '-' }> = {
  grant: { label: '后台发放（ADJUST_GRANT）', direction: '+' },
  deduct: { label: '后台扣除（DEDUCT，不超过可用余额）', direction: '-' },
  compensate: { label: '补偿发放（ADJUST_COMPENSATION）', direction: '+' },
}

/**
 * 账户积分调整弹窗：表单实时预览调整影响，提交通过 SensitiveAction（原因必填 + 风险确认 + 后端 reauth/幂等/审计）完成。
 * 调账不直改历史记录：发放生成积分批次与 append-only 流水，扣除按到期顺序扣批且不产生负余额。
 */
export default function BillingAccountAdjustModal({
  open,
  detail,
  preauthOutstanding,
  onClose,
  onSuccess,
}: Props) {
  const [form] = Form.useForm<AdjustFormValues>()
  const type = (Form.useWatch('type', form) as AdjustType | undefined) ?? 'grant'
  const creditsWatch = Form.useWatch('credits', form)
  const validityWatch = Form.useWatch('validity_days', form)

  useEffect(() => {
    if (!open) return
    form.resetFields()
    form.setFieldsValue({ type: 'grant', credits: 0, validity_days: 0 })
  }, [open, form])

  const available = detail.wallet?.available_micro ?? 0
  const frozen = detail.wallet?.frozen_micro ?? 0

  const pending: PendingAdjust = useMemo(() => {
    const credits = Number(creditsWatch ?? 0)
    const amountMicro = Number.isFinite(credits) && credits > 0 ? Math.round(credits * 1_000_000) : 0
    const validityDays = Math.max(0, Math.round(Number(validityWatch ?? 0)))
    const meta = TYPE_META[type] ?? TYPE_META.grant
    let estimatedAvailable: number | null = null
    if (amountMicro > 0) {
      const next = meta.direction === '+' ? available + amountMicro : available - amountMicro
      estimatedAvailable = next >= 0 ? next : null
    }
    return { type, amountMicro, validityDays, estimatedAvailable }
  }, [type, creditsWatch, validityWatch, available])

  const overDeduct = type === 'deduct' && pending.amountMicro > available
  const canSubmit = pending.amountMicro > 0 && !overDeduct
  const meta = TYPE_META[pending.type] ?? TYPE_META.grant
  const typeLabel = meta.label

  const summaryBlock = (
    <div className="cq-ops-stack">
      <Descriptions
        bordered
        size="small"
        column={2}
        items={[
          { key: 'available', label: '当前可用积分', children: `${formatCreditsUnit(available)}（${formatNumber(available)} micro）` },
          { key: 'frozen', label: '当前冻结积分', children: `${formatCreditsUnit(frozen)}（${formatNumber(frozen)} micro）` },
          {
            key: 'preauth',
            label: '预扣未结（记录汇总）',
            children: `${formatCreditsUnit(preauthOutstanding)}（${formatNumber(preauthOutstanding)} micro）`,
          },
          { key: 'account', label: '账户状态', children: `${detail.account.status}${detail.wallet ? ` / 钱包 ${detail.wallet.status}` : ' / 无钱包'}` },
          { key: 'type', label: '本次调整类型', children: typeLabel },
          {
            key: 'delta',
            label: '调整方向与数量',
            children: (
              <Tag color={meta.direction === '+' ? 'green' : 'red'}>
                {meta.direction} {formatCreditsUnit(pending.amountMicro)}
              </Tag>
            ),
          },
          {
            key: 'validity',
            label: '积分有效期',
            children: pending.type === 'grant'
              ? (pending.validityDays > 0 ? `${pending.validityDays} 天` : '长期有效')
              : '不适用',
          },
          {
            key: 'after',
            label: '预计调整后可用（前端预估）',
            children: pending.estimatedAvailable !== null
              ? `${formatCreditsUnit(pending.estimatedAvailable)}（${formatNumber(pending.estimatedAvailable)} micro）`
              : '超出当前可用余额（不可提交）',
          },
        ]}
      />
      <Alert
        type="warning"
        showIcon
        title="资金操作影响说明"
        description="调整不会直接改动历史记录：发放/补偿生成积分批次与 append-only 流水；扣除按批次到期顺序扣减且不得超过可用余额（后端禁止负余额）。需填写原因、二次确认、reauth 与幂等控制，并写入计费审计。预计调整后余额仅为前端预估，最终以后端返回与真实账务为准。"
      />
    </div>
  )

  return (
    <Modal
      open={open}
      title="调整账户积分"
      width={720}
      onCancel={() => { if (!open) return; onClose() }}
      footer={(
        <div className="cq-ops-row" style={{ justifyContent: 'flex-end' }}>
          <Button onClick={onClose}>取消</Button>
          <SensitiveAction
            buttonText="提交调整"
            type="primary"
            danger={type === 'deduct'}
            disabled={!canSubmit}
            title={`确认账户积分调整：${typeLabel}`}
            description="请核对本次调整的账户、方向、数量与原因；确认后会先进行二次验证并写入计费审计。"
            impact={summaryBlock}
            confirmText="确认提交调整"
            onConfirm={async (reason) => {
              let result: CreditAdjustResult
              if (pending.type === 'grant') {
                const expiresAt = pending.validityDays > 0
                  ? new Date(Date.now() + pending.validityDays * 86_400_000).toISOString()
                  : ''
                result = await billingOpsApi.grantCredits(
                  detail.account.account_id,
                  {
                    amount_micro: pending.amountMicro,
                    source: 'ADJUST_GRANT',
                    expires_at: expiresAt,
                    reason,
                  },
                  reason,
                )
              } else {
                result = await billingOpsApi.adjustCredits(
                  detail.account.account_id,
                  { type: pending.type, amount_micro: pending.amountMicro, reason },
                  reason,
                )
              }
              onSuccess(result, {
                type: pending.type,
                amountMicro: pending.amountMicro,
                validityDays: pending.validityDays,
                reason,
              })
            }}
          />
        </div>
      )}
      destroyOnHidden
    >
      <div className="cq-ops-stack">
        <Alert
          type="info"
          showIcon
          title={`账户 ${detail.account.account_id} · 用户 ${detail.account.masked_user_id || '—'}`}
          description="后端调整接口仅支持调整类型、积分数量与原因字段，无独立业务说明/关联单号字段；原因同时写入流水 reason 与计费审计（接口缺口）。"
        />
        <div className="cq-ops-form-section">
          <div className="cq-ops-form-section-title">当前资产与本次调整</div>
          <Form form={form} layout="vertical">
            <Form.Item label="调整类型" name="type" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: 'grant', label: TYPE_META.grant.label },
                  { value: 'deduct', label: TYPE_META.deduct.label },
                  { value: 'compensate', label: TYPE_META.compensate.label },
                ]}
              />
            </Form.Item>
            <Form.Item
              label="调整积分数量（1 积分起，可小数；1 积分 = 1,000,000 micro）"
              name="credits"
              rules={[{ required: true, message: '请输入积分数量' }]}
            >
              <InputNumber min={0} step={1} style={{ width: '100%' }} />
            </Form.Item>
            {type === 'grant' && (
              <Form.Item label="新增批次有效期（天，0 = 长期有效）" name="validity_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
            )}
          </Form>
          <div className="cq-ops-form-hint">
            当前可用 {formatCreditsUnit(available)}（{formatNumber(available)} micro） · 冻结 {formatCreditsUnit(frozen)} ·
            预扣未结 {formatCreditsUnit(preauthOutstanding)}（由已返回预扣记录汇总）。
          </div>
        </div>

        {pending.amountMicro > 0 && (
          <div className="cq-ops-inline-notice">
            <div className="cq-ops-diff-summary">
              <div className="cq-ops-diff-summary-item">
                <span className="cq-ops-diff-summary-label">调整方向与数量</span>
                <span className="cq-ops-diff-summary-value">
                  {meta.direction} {formatCreditsUnit(pending.amountMicro)}
                </span>
              </div>
              <div className="cq-ops-diff-summary-item">
                <span className="cq-ops-diff-summary-label">当前可用积分</span>
                <span className="cq-ops-diff-summary-value">{formatCreditsUnit(available)}</span>
              </div>
              <div className="cq-ops-diff-summary-item">
                <span className="cq-ops-diff-summary-label">预计调整后可用（前端预估）</span>
                <span className="cq-ops-diff-summary-value">
                  {pending.estimatedAvailable !== null
                    ? formatCreditsUnit(pending.estimatedAvailable)
                    : '超出可用余额'}
                </span>
              </div>
            </div>
          </div>
        )}

        {overDeduct && (
          <Alert
            type="error"
            showIcon
            title="扣除数量超过当前可用积分"
            description={`当前可用 ${formatCreditsUnit(available)}（${formatNumber(available)} micro）；后端禁止负余额，将拒绝本次扣除。请调整数量后重试。`}
          />
        )}
        {pending.amountMicro > 0 && !overDeduct && pending.estimatedAvailable === null && (
          <Alert
            type="error"
            showIcon
            title="预计调整后余额为负，无法提交"
            description="前端预估显示调整后可用余额不足；实际以后端校验为准，请调整数量。"
          />
        )}
        {pending.amountMicro <= 0 && (
          <div className="cq-ops-form-hint">请输入大于 0 的积分数量；提交前需完成原因填写与二次确认。</div>
        )}
        <div className="cq-ops-form-hint">
          预估口径：前端仅按「当前可用 ± 本次数量」做算术预估，不包含后端任何未知规则；最终结果以接口返回的 available_micro / frozen_micro 为准。
        </div>
      </div>
    </Modal>
  )
}
