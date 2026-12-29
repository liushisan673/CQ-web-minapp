import { useState } from 'react'
import { Alert, Button, Card, Form, Input } from 'antd'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { navigate } from '../router/hash'

type Props = {
  redirect?: string
}

type LoginFormValues = {
  username: string
  password: string
  totp?: string
}

export default function LoginPage({ redirect = '/' }: Props) {
  const { login, backendUnavailable, backendMessage } = useAuth()
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleFinish(values: LoginFormValues) {
    setSubmitting(true)
    setError(null)
    try {
      await login(values.username.trim(), values.password, values.totp?.trim() || undefined)
      const target = redirect.startsWith('/') && !redirect.startsWith('/login') ? redirect : '/'
      navigate(target, { replace: true })
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setError('账号或密码错误')
        } else if (err.status === 429) {
          setError(`登录尝试过于频繁，请 ${err.retryAfter ?? 60} 秒后重试`)
        } else if (err.status === 404 || err.status === 501 || err.status === 503) {
          setError('运营登录接口暂未开通（依赖运营独立身份 B3-1：/api/ops/auth/*）')
        } else if (err.status === 0) {
          setError('无法连接运营后端服务，请确认服务已启动或稍后重试')
        } else {
          setError(err.message)
        }
      } else {
        setError(err instanceof Error ? err.message : '登录失败，请稍后重试')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="cq-ops-login">
      <Card className="cq-ops-login-card">
        <div className="cq-ops-login-brand">
          <span className="cq-ops-login-brand-mark">知</span>
          <span className="cq-ops-login-brand-text">
            <strong>知题 AI</strong>
            <small>平台运营管理端 · 独立运营身份</small>
          </span>
        </div>

        <div className="cq-ops-stack">
          {backendUnavailable && (
            <Alert
              type="warning"
              showIcon
              title="运营后端暂未开通"
              description={`运营独立身份与会话接口尚未就绪（依赖 B3-1：/api/ops/auth/*）。${backendMessage ? `当前信息：${backendMessage}` : ''}`}
            />
          )}
          {error && <Alert type="error" showIcon title={error} />}

          <Form<LoginFormValues> layout="vertical" onFinish={(values) => void handleFinish(values)} requiredMark={false}>
            <Form.Item
              label="运营账号"
              name="username"
              rules={[{ required: true, message: '请输入运营账号' }]}
            >
              <Input autoComplete="username" placeholder="请输入运营账号" />
            </Form.Item>
            <Form.Item
              label="密码"
              name="password"
              rules={[{ required: true, message: '请输入密码' }]}
            >
              <Input.Password autoComplete="current-password" placeholder="请输入密码" />
            </Form.Item>
            <Form.Item label="TOTP（如已启用，可选）" name="totp">
              <Input autoComplete="one-time-code" placeholder="6 位动态验证码" />
            </Form.Item>
            <Form.Item>
              <Button type="primary" htmlType="submit" block loading={submitting}>
                登录
              </Button>
            </Form.Item>
          </Form>

          <div className="cq-ops-muted">
            仅限内部运营人员使用；运营身份与会话独立于消费端及租户控制台，不共用 Cookie。
          </div>
        </div>
      </Card>
    </div>
  )
}
