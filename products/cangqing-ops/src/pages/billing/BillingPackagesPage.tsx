import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Checkbox, Form, Input, InputNumber, Modal, Select, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type BillingPackage,
  type ClientType,
  type PackageInput,
  type PackagePatch,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatCentsToYuan, formatCredits, formatDateTime } from '../../utils/format'
import { BILLING_PACKAGE_STATUS_MAP, statusLabel } from '../../utils/statusMaps'

const TYPE_LABEL: Record<string, string> = { member: '会员套餐', credits: '积分套餐' }

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  on_sale: 'success',
  off_sale: 'default',
}

type EditorState = { mode: 'create' | 'edit'; record?: BillingPackage }

type PackageFormValues = {
  code: string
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
  applicable_clients: ClientType[]
  benefits_json?: string
  reason: string
}

function toFormValues(record?: BillingPackage): Partial<PackageFormValues> {
  if (!record) {
    return {
      code: '', name: '', type: 'member', description: '',
      price_yuan: 0, credits: 0, validity_days: 0, member_days: 0,
      purchase_limit: 0, purchase_limit_window_days: 0, sort_order: 0,
      applicable_clients: ['web', 'miniapp'], benefits_json: '{}', reason: '',
    }
  }
  return {
    name: record.name, type: record.type, description: record.description,
    price_yuan: record.price_cents / 100, credits: record.credits_micro / 1_000_000,
    validity_days: record.validity_days, member_days: record.member_days,
    purchase_limit: record.purchase_limit,
    purchase_limit_window_days: record.purchase_limit_window_days,
    sort_order: record.sort_order,
    applicable_clients: record.applicable_clients,
    benefits_json: JSON.stringify(record.benefits ?? {}, null, 2),
    reason: '',
  }
}

export default function BillingPackagesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.product.manage')

  const [items, setItems] = useState<BillingPackage[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [codeFilter, setCodeFilter] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [editor, setEditor] = useState<EditorState | null>(null)
  const [editorError, setEditorError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm<PackageFormValues>()

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listPackages({
        status: statusFilter, code: codeFilter.trim() || undefined, page, page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '套餐列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [statusFilter, codeFilter, page, pageSize])

  useEffect(() => { void load() }, [load])

  function openEditor(mode: EditorState['mode'], record?: BillingPackage) {
    setEditor({ mode, record })
    setEditorError(null)
    form.resetFields()
    form.setFieldsValue(toFormValues(record))
  }

  async function submitEditor() {
    if (!editor) return
    let values: PackageFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const reason = String(values.reason ?? '').trim()
    if (!reason) {
      setEditorError('请填写操作原因（将记入计费审计）')
      return
    }
    let benefits: Record<string, unknown> = {}
    if (values.benefits_json && values.benefits_json.trim()) {
      try {
        const parsed = JSON.parse(values.benefits_json)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setEditorError('权益参数需为 JSON 对象')
          return
        }
        benefits = parsed as Record<string, unknown>
      } catch {
        setEditorError('权益参数不是合法 JSON')
        return
      }
    }
    const common = {
      name: String(values.name ?? '').trim(),
      type: values.type,
      description: String(values.description ?? ''),
      price_cents: Math.round(Number(values.price_yuan ?? 0) * 100),
      credits_micro: Math.round(Number(values.credits ?? 0) * 1_000_000),
      validity_days: Math.round(Number(values.validity_days ?? 0)),
      member_days: Math.round(Number(values.member_days ?? 0)),
      purchase_limit: Math.round(Number(values.purchase_limit ?? 0)),
      purchase_limit_window_days: Math.round(Number(values.purchase_limit_window_days ?? 0)),
      sort_order: Math.round(Number(values.sort_order ?? 0)),
      applicable_clients: values.applicable_clients ?? [],
      benefits,
    }
    setSaving(true)
    setEditorError(null)
    try {
      if (editor.mode === 'create') {
        const payload: PackageInput = { code: String(values.code ?? '').trim().toLowerCase(), ...common }
        await billingOpsApi.createPackage(payload, reason)
        message.success('套餐草稿已创建')
      } else if (editor.record) {
        const payload: PackagePatch = common
        await billingOpsApi.updatePackage(editor.record.package_id, payload, reason)
        message.success('套餐草稿已保存')
      }
      setEditor(null)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  async function runAction(action: () => Promise<unknown>, okText: string) {
    try {
      await action()
      message.success(okText)
      await load()
    } catch (err) {
      message.error(errorMessage(err, '操作失败'))
    }
  }

  const columns: ColumnsType<BillingPackage> = [
    {
      title: '套餐',
      key: 'package',
      width: 280,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Space size={6} wrap>
            <strong>{record.name}</strong>
            <Tag>{TYPE_LABEL[record.type] ?? record.type}</Tag>
            <Tag>v{record.version}</Tag>
          </Space>
          <div className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.code}</span>
            {record.description ? ` · ${record.description.slice(0, 70)}` : ''}
          </div>
        </div>
      ),
    },
    {
      title: '价格 / 积分',
      key: 'price',
      width: 180,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{formatCentsToYuan(record.price_cents)}</span>
          <span className="cq-ops-inline-muted">
            {record.credits_micro > 0 ? `${formatCredits(record.credits_micro)} 积分` : '不含积分'}
            {record.validity_days > 0 ? ` · 有效 ${record.validity_days} 天` : ' · 长期有效'}
          </span>
        </div>
      ),
    },
    {
      title: '会员周期',
      key: 'member',
      width: 130,
      render: (_, record) => (record.member_days > 0 ? `${record.member_days} 天` : '—'),
    },
    {
      title: '限购 / 适用端',
      key: 'limit',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>
            {record.purchase_limit > 0
              ? `${record.purchase_limit_window_days} 天内限 ${record.purchase_limit} 次`
              : '不限购'}
          </span>
          <span className="cq-ops-inline-muted">
            {(record.applicable_clients ?? []).map((c) => (c === 'web' ? 'Web' : '小程序')).join(' / ') || '—'}
          </span>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 90,
      render: (_, record) => (
        <Tag color={STATUS_COLOR[record.status] ?? 'default'}>
          {statusLabel(BILLING_PACKAGE_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 260,
      fixed: 'right',
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读（缺少 billing.product.manage）</span>
        return (
          <Space size={6} wrap className="cq-ops-table-actions">
            {record.status === 'draft' && (
              <Button size="small" onClick={() => openEditor('edit', record)}>编辑草稿</Button>
            )}
            {record.status !== 'on_sale' && (
              <SensitiveAction
                buttonText="发布上架"
                size="small"
                type="primary"
                title={`发布套餐：${record.name}（${record.code} v${record.version}）`}
                description="发布后用户可购买该版本；同编码其他在售版本会自动下架。已发布版本不可修改价格。"
                impact={(
                  <Alert
                    type="info"
                    showIcon
                    title="订单会保存下单时的套餐快照；后续改价请复制新版本，不影响已支付订单。"
                  />
                )}
                confirmText="确认发布"
                onConfirm={async (reason) => {
                  await runAction(() => billingOpsApi.publishPackage(record.package_id, reason), '套餐已上架')
                }}
              />
            )}
            {record.status === 'on_sale' && (
              <SensitiveAction
                buttonText="下架"
                size="small"
                danger
                title={`下架套餐：${record.name}（${record.code} v${record.version}）`}
                description="下架后新用户不可再购买；已有订单与快照不受影响。"
                confirmText="确认下架"
                onConfirm={async (reason) => {
                  await runAction(() => billingOpsApi.unpublishPackage(record.package_id, reason), '套餐已下架')
                }}
              />
            )}
            <SensitiveAction
              buttonText="复制新版本"
              size="small"
              title={`复制新版本：${record.name}（${record.code}）`}
              description="基于当前版本复制一个草稿新版本，原版本保持不变；改价后对新订单生效。"
              confirmText="创建新版本"
              onConfirm={async (reason) => {
                await runAction(() => billingOpsApi.newPackageVersion(record.package_id, reason), '已创建草稿新版本')
              }}
            />
          </Space>
        )
      },
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>会员套餐与积分规则</h2>
          <p className="cq-ops-page-desc">
            套餐版本化运营：草稿、发布上架、下架与复制新版本；订单保存下单时套餐快照，改价不影响已支付订单。
            注册赠送与每日签到等数值在「计费规则」页面配置（不写死）。会员套餐手动续费、不自动续费。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
          {canManage && (
            <Button type="primary" onClick={() => openEditor('create')}>新建套餐</Button>
          )}
        </div>
      </div>

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="状态"
            value={statusFilter}
            style={{ width: 140 }}
            options={[
              { value: 'draft', label: '草稿' },
              { value: 'on_sale', label: '在售' },
              { value: 'off_sale', label: '已下架' },
            ]}
            onChange={(value) => { setStatusFilter(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item cq-ops-filter-item-grow">
          <Input
            allowClear
            placeholder="按套餐编码筛选"
            value={codeFilter}
            onChange={(event) => { setCodeFilter(event.target.value); setPage(1) }}
          />
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<BillingPackage>
        rowKey="package_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1240 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 个套餐版本`,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage)
            if (nextSize !== pageSize) {
              setPageSize(nextSize)
              setPage(1)
            }
          },
        }}
      />

      <Modal
        open={Boolean(editor)}
        title={editor?.mode === 'create' ? '新建套餐草稿' : `编辑套餐草稿：${editor?.record?.name ?? ''}`}
        okText="保存草稿"
        cancelText="取消"
        width={680}
        confirmLoading={saving}
        onCancel={() => { if (!saving) setEditor(null) }}
        onOk={() => void submitEditor()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          {editorError && <Alert type="error" showIcon title={editorError} />}
          <Form form={form} layout="vertical">
            {editor?.mode === 'create' && (
              <Form.Item
                label="套餐编码（唯一，小写字母/数字/_-）"
                name="code"
                rules={[{ required: true, message: '请输入套餐编码' }]}
              >
                <Input placeholder="如 credits_1000 / vip_30d" maxLength={64} />
              </Form.Item>
            )}
            <Form.Item label="套餐名称" name="name" rules={[{ required: true, message: '请输入套餐名称' }]}>
              <Input maxLength={120} />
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
              <Form.Item label="售价（元）" name="price_yuan" rules={[{ required: true, message: '请输入售价' }]}>
                <InputNumber min={0} step={1} precision={2} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="包含积分（1 积分起，可小数）" name="credits">
                <InputNumber min={0} step={10} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="积分有效期（天，0 = 长期有效）" name="validity_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="会员周期（天，0 = 不含会员）" name="member_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="限购次数（0 = 不限购）" name="purchase_limit">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="限购窗口（天，限购 > 0 时生效）" name="purchase_limit_window_days">
                <InputNumber min={0} precision={0} style={{ width: '100%' }} />
              </Form.Item>
              <Form.Item label="排序（小在前）" name="sort_order">
                <InputNumber precision={0} style={{ width: '100%' }} />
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
            <Form.Item label="套餐说明" name="description">
              <Input.TextArea rows={2} maxLength={2000} />
            </Form.Item>
            <Form.Item
              label="权益/附加参数（JSON 对象，可留空，由运营按需配置）"
              name="benefits_json"
            >
              <Input.TextArea rows={3} placeholder='如 {"badge": "会员"}' />
            </Form.Item>
            <Form.Item
              label="操作原因（必填，将记入计费审计）"
              name="reason"
              rules={[{ required: true, message: '请填写操作原因' }]}
            >
              <Input.TextArea rows={2} maxLength={500} placeholder="例如：首次配置积分套餐" />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
