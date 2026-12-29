import { useEffect, useState, type ReactNode } from 'react'
import { Alert, Input, Modal } from 'antd'

type Props = {
  open: boolean
  title: string
  description?: ReactNode
  impact?: ReactNode
  requireReason?: boolean
  reasonLabel?: string
  confirmText?: string
  danger?: boolean
  onCancel: () => void
  onConfirm: (reason: string) => Promise<void> | void
}

/**
 * 敏感操作统一确认弹窗：说明后果 + 影响预览 + 必填原因 + 二次确认。
 * 提交中禁用防重复；失败展示后端可读原因并保留输入。
 */
export default function ConfirmDangerModal({
  open,
  title,
  description,
  impact,
  requireReason = true,
  reasonLabel = '操作原因（必填，将记入审计）',
  confirmText = '确认执行',
  danger = false,
  onCancel,
  onConfirm,
}: Props) {
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (open) {
      setReason('')
      setError(null)
      setSubmitting(false)
    }
  }, [open])

  async function handleOk() {
    const trimmed = reason.trim()
    if (requireReason && !trimmed) {
      setError('请填写操作原因')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      await onConfirm(trimmed)
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败，请重试')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title={title}
      okText={confirmText}
      cancelText="取消"
      confirmLoading={submitting}
      okButtonProps={{ danger }}
      onCancel={() => {
        if (!submitting) onCancel()
      }}
      onOk={() => void handleOk()}
      destroyOnHidden
    >
      <div className="cq-ops-stack">
        {description && <div>{description}</div>}
        {impact && <div>{impact}</div>}
        {error && <Alert type="error" showIcon title={error} />}
        {requireReason && (
          <div>
            <div className="cq-ops-muted">{reasonLabel}</div>
            <Input.TextArea
              rows={3}
              value={reason}
              maxLength={500}
              showCount
              placeholder="请填写操作原因"
              onChange={(event) => setReason(event.target.value)}
            />
          </div>
        )}
      </div>
    </Modal>
  )
}
