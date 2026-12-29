import { useState } from 'react'
import { Alert, Button, Card, Form, Input } from 'antd'
import { App } from 'antd'
import { errorMessage } from '../api/client'
import { opsAuthApi } from '../api/opsAuth'
import { useAuth } from '../auth/AuthContext'

type FormValues = {
  current_password: string
  new_password: string
  confirm_password: string
}

/** 首次登录强制改密：临时密码账号改密前不进入运营业务页面（后端同步拦截）。 */
export default function ForcePasswordChangePage() {
  const { message } = App.useApp()
  const { refreshAuth, logout, user } = useAuth()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleFinish(values: FormValues) {
    setSaving(true)
    setError(null)
    try {
      await opsAuthApi.changePassword({
        current_password: values.current_password,
        new_password: values.new_password,
      })
      message.success('初始密码已修改')
      await refreshAuth()
    } catch (err) {
      setError(errorMessage(err, '修改初始密码失败'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="cq-ops-login">
      <Card className="cq-ops-login-card">
        <div className="cq-ops-login-brand">
          <span className="cq-ops-login-brand-mark">知</span>
          <span className="cq-ops-login-brand-text">
            <strong>首次登录修改密码</strong>
            <small>运营账号：{user?.username ?? '—'}</small>
          </span>
        </div>
        <div className="cq-ops-stack">
          <Alert
            type="warning"
            showIcon
            title="当前账号使用一次性临时密码，首次登录必须先修改密码"
            description="修改成功后其他设备上的会话会被下线；完成后即可进入运营后台。"
          />
          {error && <Alert type="error" showIcon title={error} />}
          <Form<FormValues>
            layout="vertical"
            requiredMark={false}
            onFinish={(values) => void handleFinish(values)}
          >
            <Form.Item
              label="当前临时密码"
              name="current_password"
              rules={[{ required: true, message: '请输入当前临时密码' }]}
            >
              <Input.Password autoComplete="current-password" />
            </Form.Item>
            <Form.Item
              label="新密码"
              name="new_password"
              rules={[
                { required: true, message: '请输入新密码' },
                { min: 8, message: '新密码至少 8 位' },
              ]}
            >
              <Input.Password autoComplete="new-password" />
            </Form.Item>
            <Form.Item
              label="确认新密码"
              name="confirm_password"
              dependencies={['new_password']}
              rules={[
                { required: true, message: '请再次输入新密码' },
                ({ getFieldValue }) => ({
                  validator(_, value) {
                    if (!value || getFieldValue('new_password') === value) {
                      return Promise.resolve()
                    }
                    return Promise.reject(new Error('两次输入的新密码不一致'))
                  },
                }),
              ]}
            >
              <Input.Password autoComplete="new-password" />
            </Form.Item>
            <Form.Item>
              <div className="cq-ops-row">
                <Button type="primary" htmlType="submit" loading={saving}>
                  修改密码并继续
                </Button>
                <Button onClick={() => void logout()}>退出登录</Button>
              </div>
            </Form.Item>
          </Form>
        </div>
      </Card>
    </div>
  )
}
