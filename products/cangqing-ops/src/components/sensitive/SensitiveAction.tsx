import { useState, type ReactNode } from 'react'
import { Button, type ButtonProps } from 'antd'
import ConfirmDangerModal from './ConfirmDangerModal'

type Props = {
  buttonText: string
  title: string
  description?: ReactNode
  impact?: ReactNode
  requireReason?: boolean
  confirmText?: string
  danger?: boolean
  disabled?: boolean
  type?: ButtonProps['type']
  size?: ButtonProps['size']
  onConfirm: (reason: string) => Promise<void> | void
}

/** 敏感操作入口按钮 + 统一确认弹窗（后续写操作均复用该组件）。 */
export default function SensitiveAction({
  buttonText,
  title,
  description,
  impact,
  requireReason = true,
  confirmText,
  danger = false,
  disabled = false,
  type = 'default',
  size,
  onConfirm,
}: Props) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button
        type={type}
        size={size}
        danger={danger}
        disabled={disabled}
        onClick={() => setOpen(true)}
      >
        {buttonText}
      </Button>
      <ConfirmDangerModal
        open={open}
        title={title}
        description={description}
        impact={impact}
        requireReason={requireReason}
        confirmText={confirmText}
        danger={danger}
        onCancel={() => setOpen(false)}
        onConfirm={async (reason) => {
          await onConfirm(reason)
          setOpen(false)
        }}
      />
    </>
  )
}
