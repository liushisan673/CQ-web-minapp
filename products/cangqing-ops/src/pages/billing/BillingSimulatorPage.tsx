import { useState } from 'react'
import {
  Alert, Button, Descriptions, Form, Input, InputNumber, Tag, message,
} from 'antd'
import { CalculatorOutlined } from '@ant-design/icons'
import { ApiError, errorMessage } from '../../api/client'
import { billingOpsApi, type SimulateInput, type SimulateResponse } from '../../api/billingOps'
import { formatCredits } from '../../utils/format'

const TOKEN_FIELDS: Array<{ name: keyof SimulateInput; label: string }> = [
  { name: 'input_tokens', label: '输入 Token' },
  { name: 'output_tokens', label: '输出 Token' },
  { name: 'cache_read_tokens', label: '缓存读取 Token' },
  { name: 'cache_write_tokens', label: '缓存写入 Token' },
  { name: 'reasoning_tokens', label: '推理 Token' },
]

const MULTIPLIER_LABEL: Record<string, string> = {
  input_tokens: '输入 Token 倍率',
  output_tokens: '输出 Token 倍率',
  cache_read_tokens: '缓存读取 Token 倍率',
  cache_write_tokens: '缓存写入 Token 倍率',
  reasoning_tokens: '推理 Token 倍率',
}

export default function BillingSimulatorPage() {
  const [form] = Form.useForm<SimulateInput>()
  const [result, setResult] = useState<SimulateResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  async function handleSimulate() {
    let values: SimulateInput
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setLoading(true)
    setError(null)
    setResult(null)
    try {
      const payload: SimulateInput = {
        model: String(values.model ?? '').trim(),
        input_tokens: Number(values.input_tokens ?? 0),
        output_tokens: Number(values.output_tokens ?? 0),
        cache_read_tokens: Number(values.cache_read_tokens ?? 0),
        cache_write_tokens: Number(values.cache_write_tokens ?? 0),
        reasoning_tokens: Number(values.reasoning_tokens ?? 0),
      }
      const res = await billingOpsApi.simulate(payload)
      setResult(res)
      if (res.available === false) {
        setError(res.detail || '暂不可用（尚未发布生效价格版本）')
      }
    } catch (err) {
      if (err instanceof ApiError) {
        const raw = err.raw as Partial<SimulateResponse> | undefined
        setError(raw?.detail || err.message || '试算失败')
        if (raw && raw.available === false) setResult({ ...raw, available: false })
      } else {
        setError(errorMessage(err, '试算失败'))
      }
      message.error('试算未完成')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>计费模拟器</h2>
          <p className="cq-ops-page-desc">
            按当前生效价格版本做 dry-run 试算：只返回计算结果、公式与价格版本信息，
            <strong>不写账务、不产生流水、不预扣、不改余额</strong>。
          </p>
        </div>
      </div>

      <Alert
        type="success"
        showIcon
        title="dry-run 试算模式：不写账务 / 不产生流水 / 不冻结 / 不改余额"
        description="结果仅用于运营核对定价与倍率口径，不代表任何用户的真实扣费；前端不自行计算金额与积分，全部由后端试算接口返回。"
      />

      <div className="cq-ops-provider-card">
        <div className="cq-ops-provider-card-body">
          <div className="cq-ops-section-title">试算参数</div>
          <Form form={form} layout="vertical">
            <Form.Item label="模型名称" name="model" rules={[{ required: true, message: '请输入模型名称' }]}>
              <Input placeholder="与模型配置中的模型名一致，如 deepseek-chat" maxLength={120} />
            </Form.Item>
            <div className="cq-ops-form-grid">
              {TOKEN_FIELDS.map((field) => (
                <Form.Item key={field.name} label={field.label} name={field.name}>
                  <InputNumber min={0} precision={0} style={{ width: '100%' }} />
                </Form.Item>
              ))}
            </div>
            <Button
              type="primary"
              icon={<CalculatorOutlined />}
              loading={loading}
              onClick={() => void handleSimulate()}
            >
              试算（dry-run）
            </Button>
          </Form>
        </div>
      </div>

      {error && (
        <Alert
          type="warning"
          showIcon
          title="暂无法试算"
          description={error}
        />
      )}

      {result && result.available !== false && (
        <div className="cq-ops-provider-card">
          <div className="cq-ops-provider-card-body">
            <div className="cq-ops-section-title">
              试算结果
              <Tag color="green" style={{ marginInlineStart: 8 }}>dry-run · 未写账务</Tag>
            </div>
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                {
                  key: 'pricing',
                  label: '价格版本',
                  children: `${result.pricing_version_id ?? '—'} · v${result.version_no ?? '—'}`,
                },
                {
                  key: 'model',
                  label: '模型',
                  children: result.model || '—',
                },
                {
                  key: 'normalized',
                  label: '归一化 Token',
                  children: result.normalized_tokens !== undefined
                    ? String(result.normalized_tokens)
                    : '—',
                },
                {
                  key: 'rounding',
                  label: '舍入方式',
                  children: result.rounding_mode || '—',
                },
                {
                  key: 'credits',
                  label: '预计消耗积分',
                  children: result.estimated_credits_micro !== undefined ? (
                    <>
                      {formatCredits(result.estimated_credits_micro)} 积分
                      <span className="cq-ops-inline-muted">
                        {' '}（{result.estimated_credits_micro} micro）
                      </span>
                    </>
                  ) : '—',
                },
                {
                  key: 'writes',
                  label: '账务影响',
                  children: result.writes_ledger === false || result.dry_run === true
                    ? '无（不写账务、不产生流水、不预扣、不改余额）'
                    : '—',
                },
              ]}
            />

            {result.multipliers && Object.keys(result.multipliers).length > 0 && (
              <div className="cq-ops-stack">
                <div className="cq-ops-section-title">模型倍率</div>
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={Object.entries(result.multipliers).map(([key, value]) => ({
                    key,
                    label: MULTIPLIER_LABEL[key] ?? key,
                    children: String(value),
                  }))}
                />
              </div>
            )}

            {result.token_breakdown && Object.keys(result.token_breakdown).length > 0 && (
              <div className="cq-ops-stack">
                <div className="cq-ops-section-title">分桶加权 Token（倍率应用后）</div>
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={Object.entries(result.token_breakdown).map(([key, value]) => ({
                    key,
                    label: key,
                    children: String(value),
                  }))}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {!result && !error && !loading && (
        <div className="cq-ops-muted">
          填写参数后点击「试算（dry-run）」查看后端计算结果；未发布生效价格版本时会明确提示暂不可用，不显示假结果。
        </div>
      )}
    </div>
  )
}
