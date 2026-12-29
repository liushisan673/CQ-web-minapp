import { Alert, Button } from 'antd'

type Props = {
  title?: string
  message?: string
  onRetry?: () => void
  retryText?: string
}

export default function ErrorState({
  title = '加载失败',
  message = '请稍后重试',
  onRetry,
  retryText = '重试',
}: Props) {
  return (
    <div className="cq-ops-stack">
      <Alert type="error" showIcon title={title} description={message} />
      {onRetry && (
        <div>
          <Button onClick={onRetry}>{retryText}</Button>
        </div>
      )}
    </div>
  )
}
