import { useEffect, useState } from 'react'
import { Alert, Input, Modal } from 'antd'

type Props = {
  open: boolean
  title?: string
  description?: string
  loading?: boolean
  onCancel: () => void
  onSubmit: (password: string, totp?: string) => Promise<void> | void
}

/**
 * 敏感操作再验证弹窗（当前密码 + 可选 TOTP）。
 * 返回的短时令牌只保存在内存中由调用方使用，不写入 Cookie/本地存储。
 */
export default function ReauthModal({
  open,
  title = '再验证身份',
  description = '敏感操作需要再次验证当前密码；验证令牌仅在内存中短时有效。',
  loading = false,
  onCancel,
  onSubmit,
}: Props) {
  const [password, setPassword] = useState('')
  const [totp, setTotp] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (open) {
      setPassword('')
      setTotp('')
      setError(null)
      setSubmitting(false)
    }
  }, [open])

  async function handleOk() {
    if (!password) {
      setError('请输入当前密码')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      await onSubmit(password, totp.trim() || undefined)
    } catch (err) {
      setError(err instanceof Error ? err.message : '验证失败，请重试')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title={title}
      okText="验证"
      cancelText="取消"
      confirmLoading={loading || submitting}
      onCancel={() => {
        if (!(loading || submitting)) onCancel()
      }}
      onOk={() => void handleOk()}
      destroyOnHidden
    >
      <div className="cq-ops-stack">
        <div className="cq-ops-page-desc">{description}</div>
        {error && <Alert type="error" showIcon title={error} />}
        <div>
          <div className="cq-ops-muted">当前密码</div>
          <Input.Password
            value={password}
            autoComplete="current-password"
            placeholder="请输入当前密码"
            onChange={(event) => setPassword(event.target.value)}
          />
        </div>
        <div>
          <div className="cq-ops-muted">TOTP（如已启用，可选）</div>
          <Input
            value={totp}
            autoComplete="one-time-code"
            placeholder="6 位动态验证码"
            onChange={(event) => setTotp(event.target.value)}
          />
        </div>
      </div>
    </Modal>
  )
}
