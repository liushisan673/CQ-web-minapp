import { useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Checkbox, Form, Input, InputNumber, Modal, Select, Tag,
} from 'antd'
import {
  billingOpsApi,
  type BillingPackage,
  type PackageInput,
  type PackagePatch,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { formatCentsToYuan, formatCreditsUnit } from '../../utils/format'

type FormValues = {
  code?: string
  name: string
  type: 'member' | 'credits'
  description?: string
  price_yuan: number
  credits: number
  validity_days: number
  member_days: number
  purchase_limit: number
  purchase_limit_window_days: number
  sort_order: number
  applicable_clients: Array<'web' | 'miniapp'>
  benefits_json?: string
  reason: string
}

type Props = {
  open: boolean
  mode: 'create' | 'edit'
  record?: BillingPackage | null
  onClose: () => void
  onSaved: (record: BillingPackage | null) => void
}

type ChangeRow = { field: string; before: string; after: string }

const TYPE_LABEL: Record<string, string> = { member: '会员套餐', credits: '积分套餐' }

function parseBenefits(raw?: string): { value: Record<string, unknown>; error: string } {
  const text = String(raw ?? '').trim()
  if (!text) return { value: {}, error: '' }
  try {
    const parsed = JSON.parse(text)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { value: {}, error: '权益/附加参数必须是 JSON 对象（不能是数组或基础类型）' }
    }
    return { value: parsed as Record<string, unknown>, error: '' }
  } catch {
    return { value: {}, error: '权益/附加参数不是合法 JSON，请检查格式' }
  }
}

function clientsLabel(clients?: string[]): string {
  const list = clients ?? []
  return list.map((item) => (item === 'web' ? 'Web 网页端' : item === 'miniapp' ? '微信小程序' : item)).join(' / ') || '—'
}

/**
 * 套餐草稿新建/编辑弹窗：按业务语义分区填写，提交前展示变更摘要并再次确认；
 * 原因由后端写入计费审计，reauth 与幂等键由 api/client 统一补齐。
 */
export default function BillingPackageEditorModal({
  open,
  mode,
  record,
  onClose,
  onSaved,
}: Props) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [step, setStep] = useState<'form' | 'confirm'>('form')
  const [saving, setSaving] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [pending, setPending] = useState<FormValues | null>(null)
  const [pendingChanges, setPendingChanges] = useState<ChangeRow[]>([])

  useEffect(() => {
    if (!open) return
    setStep('form')
    setSubmitError(null)
    setPending(null)
    setPendingChanges([])
    if (mode === 'edit' && record) {
      form.setFieldsValue({
        name: record.name,
        type: record.type,
        description: record.description ?? '',
        price_yuan: record.price_cents / 100,
        credits: record.credits_micro / 1_000_000,
        validity_days: record.validity_days,
        member_days: record.member_days,
        purchase_limit: record.purchase_limit,
        purchase_limit_window_days: record.purchase_limit_window_days,
        sort_order: record.sort_order,
        applicable_clients: (record.applicable_clients ?? ['web', 'miniapp']) as Array<'web' | 'miniapp'>,
        benefits_json: record.benefits && Object.keys(record.benefits).length
          ? JSON.stringify(record.benefits, null, 2)
          : '',
        reason: '',
      })
    } else {
      form.resetFields()
      form.setFieldsValue({
        type: 'member',
        price_yuan: 0,
        credits: 0,
        validity_days: 0,
        member_days: 0,
        purchase_limit: 0,
        purchase_limit_window_days: 0,
        sort_order: 0,
        applicable_clients: ['web', 'miniapp'],
        benefits_json: '',
        reason: '',
      })
    }
  }, [open, mode, record, form])

  const benefitsPreview = Form.useWatch('benefits_json', form)
  const parsedBenefits = useMemo(() => parseBenefits(benefitsPreview), [benefitsPreview])

  function describeValues(values: FormValues): Record<string, string> {
    const benefits = parseBenefits(values.benefits_json)
    return {
      code: values.code ?? '—',
      name: values.name,
      type: TYPE_LABEL[values.type] ?? values.type,
      price: formatCentsToYuan(Math.round((values.price_yuan ?? 0) * 100)),
      credits: formatCreditsUnit(Math.round((values.credits ?? 0) * 1_000_000)),
      validity: values.validity_days > 0 ? `${values.validity_days} 天` : '长期有效',
      member: values.member_days > 0 ? `${values.member_days} 天` : '不含会员',
      limit: values.purchase_limit > 0
        ? `${values.purchase_limit_window_days} 天内限 ${values.purchase_limit} 次`
        : '不限购',
      sort: String(values.sort_order ?? 0),
      clients: clientsLabel(values.applicable_clients),
      description: values.description?.trim() || '—',
      benefits: Object.keys(benefits.value).length ? JSON.stringify(benefits.value) : '—',
    }
  }

  function describeRecord(item: BillingPackage): Record<string, string> {
    return {
      code: item.code,
      name: item.name,
      type: TYPE_LABEL[item.type] ?? item.type,
      price: formatCentsToYuan(item.price_cents),
      credits: formatCreditsUnit(item.credits_micro),
      validity: item.validity_days > 0 ? `${item.validity_days} 天` : '长期有效',
      member: item.member_days > 0 ? `${item.member_days} 天` : '不含会员',
      limit: item.purchase_limit > 0
        ? `${item.purchase_limit_window_days} 天内限 ${item.purchase_limit} 次`
        : '不限购',
      sort: String(item.sort_order ?? 0),
      clients: clientsLabel(item.applicable_clients),
      description: item.description?.trim() || '—',
      benefits: item.benefits && Object.keys(item.benefits).length
        ? JSON.stringify(item.benefits)
        : '—',
    }
  }

  const FIELD_LABELS: Record<string, string> = {
    code: '套餐编码',
    name: '套餐名称',
    type: '套餐类型',
    price: '售价',
    credits: '包含积分',
    validity: '积分有效期',
    member: '会员周期',
    limit: '限购规则',
    sort: '排序',
    clients: '适用客户端',
    description: '套餐说明',
    benefits: '权益/附加参数',
  }

  async function handleNext() {
    let values: FormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const benefits = parseBenefits(values.benefits_json)
    if (benefits.error) {
      message.error(benefits.error)
      return
    }
    if (!values.applicable_clients || values.applicable_clients.length === 0) {
      message.error('请至少选择一个适用客户端')
      return
    }
    const nextDesc = describeValues(values)
    let changes: ChangeRow[]
    if (mode === 'edit' && record) {
      const prevDesc = describeRecord(record)
      changes = Object.keys(FIELD_LABELS)
        .filter((key) => prevDesc[key] !== nextDesc[key])
        .map((key) => ({ field: FIELD_LABELS[key], before: prevDesc[key], after: nextDesc[key] }))
      if (changes.length === 0) {
        message.warning('未检测到任何变更')
        return
      }
    } else {
      changes = Object.keys(FIELD_LABELS).map((key) => ({
        field: FIELD_LABELS[key], before: '—', after: nextDesc[key],
      }))
    }
    setPending(values)
    setPendingChanges(changes)
    setSubmitError(null)
    setStep('confirm')
  }

  async function handleSave() {
    if (!pending) return
    setSaving(true)
    setSubmitError(null)
    try {
      const benefits = parseBenefits(pending.benefits_json).value
      const reason = pending.reason.trim()
      if (mode === 'create') {
        const payload: PackageInput = {
          code: String(pending.code ?? '').trim().toLowerCase(),
          name: pending.name.trim(),
          type: pending.type,
          description: pending.description?.trim() ?? '',
          price_cents: Math.round((pending.price_yuan ?? 0) * 100),
          credits_micro: Math.round((pending.credits ?? 0) * 1_000_000),
          validity_days: Number(pending.validity_days ?? 0),
          member_days: Number(pending.member_days ?? 0),
          purchase_limit: Number(pending.purchase_limit ?? 0),
          purchase_limit_window_days: Number(pending.purchase_limit_window_days ?? 0),
          sort_order: Number(pending.sort_order ?? 0),
          applicable_clients: pending.applicable_clients,
          benefits,
        }
        const res = await billingOpsApi.createPackage(payload, reason)
        message.success(`已创建套餐草稿：${res.package.name}（${res.package.code} v${res.package.version}）`)
        onSaved(res.package)
      } else if (record) {
        const payload: PackagePatch = {
          name: pending.name.trim(),
          type: pending.type,
          description: pending.description?.trim() ?? '',
          price_cents: Math.round((pending.price_yuan ?? 0) * 100),
          credits_micro: Math.round((pending.credits ?? 0) * 1_000_000),
          validity_days: Number(pending.validity_days ?? 0),
          member_days: Number(pending.member_days ?? 0),
          purchase_limit: Number(pending.purchase_limit ?? 0),
          purchase_limit_window_days: Number(pending.purchase_limit_window_days ?? 0),
          sort_order: Number(pending.sort_order ?? 0),
          applicable_clients: pending.applicable_clients,
          benefits,
        }
        const res = await billingOpsApi.updatePackage(record.package_id, payload, reason)
        message.success(`已保存套餐草稿：${res.package.name} v${res.package.version}`)
        onSaved(res.package)
      }
      onClose()
    } catch (err) {
      setSubmitError(errorMessage(err, '保存套餐失败'))
    } finally {
      setSaving(false)
    }
  }

  const title = mode === 'create'
    ? '新建套餐草稿'
    : `编辑套餐草稿：${record?.name ?? ''}（v${record?.version ?? '—'}）`

  return (
    <Modal
      open={open}
      title={title}
      width={720}
      onCancel={() => {
        if (saving) return
        if (step === 'confirm') {
          setStep('form')
          return
        }
        onClose()
      }}
      footer={step === 'confirm' ? (
        <div className="cq-ops-row" style={{ justifyContent: 'flex-end' }}>
          <Button onClick={() => setStep('form')} disabled={saving}>返回修改</Button>
          <Button type="primary" loading={saving} onClick={() => void handleSave()}>
            确认保存草稿
          </Button>
        </div>
      ) : (
        <div className="cq-ops-row" style={{ justifyContent: 'flex-end' }}>
          <Button onClick={onClose} disabled={saving}>取消</Button>
          <Button type="primary" onClick={() => void handleNext()}>下一步：确认变更</Button>
        </div>
      )}
      destroyOnHidden
    >
      {step === 'form' ? (
        <Form form={form} layout="vertical" className="cq-ops-stack">
          <div className="cq-ops-form-section">
            <div className="cq-ops-form-section-title">基础信息</div>
            {mode === 'create' && (
              <Form.Item
                label="套餐编码（唯一，小写字母/数字/_-）"
                name="code"
                rules={[
                  { required: true, message: '请输入套餐编码' },
                  { pattern: /^[a-z0-9_-]+$/, message: '仅支持小写字母、数字、下划线和连字符' },
                ]}
              >
                <Input placeholder="如 credits_1000 / vip_30d" maxLength={64} />
              </Form.Item>
            )}
            <Form.Item label="套餐名称" name="name" rules={[{ required: true, message: '请输入套餐名称' }]}>
              <Input maxLength={120} placeholder="用户端展示的套餐名称" />
            </Form.Item>
            <div className="cq-ops-form-grid">
              <Form.Item label="套餐类型" name="type" rules={[{ required: true }]}>
                <Select
                  options={[
                    { value: 'member', label: '会员套餐' },
                    { value: 'credits', label: '积分套餐' },
                  ]}
                />
              </Form.Item>
              <Form.Item
                label="售价（元）"
                name="price_yuan"
                rules={[{ required: true, message: '请输入售价' }]}
              >
                <InputNumber min={0} step={1} precision={2} style={{ width: '100%' }} />
              </Form.Item>
            </div>
            <Form.Item label="套餐说明" name="description">
              <Input.TextArea rows={2} maxLength={2000} placeholder="用户端套餐说明文案（可选）" />
            </Form.Item>
          </div>

          <div className="cq-ops-form-section">
            <div className="cq-ops-form-section-title">价格与积分权益</div>
            <div className="cq-ops-form-grid">
              <Form.Item
                label="包含积分（1 积分起，可小数）"
                name="credits"
                extra="保存按 1 积分 = 1,000,000 micro 换算"
              >
                <InputNumber min={0} step={10} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="积分有效期（天，0 = 长期有效）" name="validity_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="会员周期（天，0 = 不含会员）" name="member_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="排序（小在前）" name="sort_order">
                <InputNumber precision={0} style={{ width: '100%' }} />
              </Form.Item>
            </div>
          </div>

          <div className="cq-ops-form-section">
            <div className="cq-ops-form-section-title">购买限制与销售范围</div>
            <div className="cq-ops-form-grid">
              <Form.Item label="限购次数（0 = 不限购）" name="purchase_limit">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="限购窗口（天，限购 > 0 时生效）" name="purchase_limit_window_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
            </div>
            <Form.Item
              label="适用客户端"
              name="applicable_clients"
              rules={[{ required: true, message: '至少选择一个适用端' }]}
            >
              <Checkbox.Group
                options={[
                  { value: 'web', label: 'Web 网页端' },
                  { value: 'miniapp', label: '微信小程序' },
                ]}
              />
            </Form.Item>
          </div>

          <div className="cq-ops-form-section">
            <div className="cq-ops-form-section-title">附加配置</div>
            <Form.Item
              label="权益/附加参数（JSON 对象，可留空）"
              name="benefits_json"
              validateStatus={parsedBenefits.error ? 'error' : undefined}
              help={parsedBenefits.error || '仅保存为套餐权益快照，具体可选值由后端/运营确认，不在此前端推断用途'}
            >
              <Input.TextArea rows={3} placeholder='如 {"badge": "会员"}' />
            </Form.Item>
          </div>

          <Alert
            type="info"
            showIcon
            title="保存为草稿不影响线上在售版本；已发布版本不可修改价格，改价请复制新版本。"
            description="保存需填写原因（写入计费审计）；提交时会按现有安全流程完成二次确认与幂等控制。"
          />
          <Form.Item
            label="操作原因（必填，将记入计费审计）"
            name="reason"
            rules={[{ required: true, message: '请填写操作原因' }]}
          >
            <Input.TextArea rows={2} maxLength={500} showCount placeholder="例如：首次配置积分套餐 / 调整会员周期" />
          </Form.Item>
        </Form>
      ) : (
        <div className="cq-ops-stack">
          {submitError && <Alert type="error" showIcon title={submitError} />}
          <Alert
            type="warning"
            showIcon
            title={mode === 'create' ? '请确认将创建的套餐草稿内容' : '请确认本次修改内容'}
            description="以下为本次变更项；确认后提交保存草稿并记录计费审计。"
          />
          <div className="cq-ops-change-list">
            {pendingChanges.map((change) => (
              <div className="cq-ops-change-row" key={change.field}>
                <span className="cq-ops-change-field">{change.field}</span>
                <span className="cq-ops-change-before">{change.before}</span>
                <span className="cq-ops-change-arrow">→</span>
                <span className="cq-ops-change-after">{change.after}</span>
              </div>
            ))}
          </div>
          {pending && (
            <div className="cq-ops-row">
              <Tag color="blue">{TYPE_LABEL[pending.type] ?? pending.type}</Tag>
              <span className="cq-ops-muted">操作原因：{pending.reason}</span>
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}
