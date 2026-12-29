import { useEffect, useState } from 'react'
import { Alert, Input, Modal } from 'antd'

type Props = {
  open: boolean
  title: string
  label?: string
  confirmText?: string
  loading?: boolean
  onCancel: () => void
  onConfirm: (reason: string) => Promise<void> | void
}

export default function ReasonModal({
  open,
  title,
  label = '原因（必填）',
  confirmText = '提交',
  loading = false,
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
    if (!trimmed) {
      setError('请填写原因')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      await onConfirm(trimmed)
    } catch (err) {
      setError(err instanceof Error ? err.message : '提交失败，请重试')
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
      confirmLoading={loading || submitting}
      onCancel={() => {
        if (!(loading || submitting)) onCancel()
      }}
      onOk={() => void handleOk()}
      destroyOnHidden
    >
      <div className="cq-ops-stack">
        {error && <Alert type="error" showIcon title={error} />}
        <div>
          <div className="cq-ops-muted">{label}</div>
          <Input.TextArea
            rows={3}
            value={reason}
            maxLength={500}
            showCount
            placeholder="请填写原因"
            onChange={(event) => setReason(event.target.value)}
          />
        </div>
      </div>
    </Modal>
  )
}
