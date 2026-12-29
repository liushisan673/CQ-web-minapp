import { useEffect, useState } from 'react'
import { App, Button, Modal, Radio } from 'antd'
import { api } from '../api'
import type { AuthUser } from '../types'

/**
 * 敏感操作二次验证弹窗：手机验证码或账号密码换取短时 reauth_token。
 * reauth_token 仅通过 onSuccess 交给调用方立即使用，不写入本地存储/URL。
 */
export default function ReauthModal({
  open,
  user,
  actionTitle = '安全验证',
  onCancel,
  onSuccess,
}: {
  open: boolean
  user: AuthUser
  actionTitle?: string
  onCancel: () => void
  onSuccess: (reauthToken: string) => void | Promise<void>
}) {
  const { message } = App.useApp()
  const canCode = Boolean(user.phone_bound)
  const canPassword = Boolean(user.password_usable)
  const [method, setMethod] = useState<'code' | 'password'>(canCode ? 'code' : 'password')
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')
  const [devCode, setDevCode] = useState('')
  const [cooldown, setCooldown] = useState(0)
  const [sending, setSending] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setMethod(canCode ? 'code' : 'password')
    setCode('')
    setPassword('')
    setDevCode('')
    setError('')
    setCooldown(0)
  }, [open, canCode])

  useEffect(() => {
    if (cooldown <= 0) return
    const timer = window.setInterval(() => setCooldown((v) => Math.max(0, v - 1)), 1000)
    return () => window.clearInterval(timer)
  }, [cooldown > 0])

  async function sendCode() {
    if (sending || cooldown > 0) return
    setSending(true)
    setError('')
    try {
      const result = await api.reauthSendCode()
      if (result.dev_code) {
        setDevCode(result.dev_code)
        message.info(`开发模式验证码：${result.dev_code}`)
      } else {
        message.success('验证码已发送至当前手机号')
      }
      setCooldown(60)
    } catch (caught) {
      const reason = (caught as Error).message || '验证码发送失败'
      setError(reason)
      message.error(reason)
    } finally {
      setSending(false)
    }
  }

  async function verify() {
    if (verifying) return
    setError('')
    if (method === 'code' && !code.trim()) {
      setError('请输入短信验证码')
      return
    }
    if (method === 'password' && !password) {
      setError('请输入当前密码')
      return
    }
    setVerifying(true)
    try {
      const body = method === 'code' ? { code: code.trim() } : { password }
      const result = await api.reauthVerify(body)
      await onSuccess(result.reauth_token)
    } catch (caught) {
      const reason = (caught as Error).message || '验证失败'
      setError(reason)
      message.error(reason)
    } finally {
      setVerifying(false)
    }
  }

  return (
    <Modal
      open={open}
      title={actionTitle}
      onCancel={onCancel}
      onOk={() => void verify()}
      okText="验证并继续"
      cancelText="取消"
      confirmLoading={verifying}
      destroyOnHidden
    >
      <p className="cq-card-desc" style={{ marginBottom: 12 }}>
        此操作涉及账号安全，请先完成二次验证。
      </p>
      {(canCode || canPassword) && (
        <Radio.Group
          value={method}
          onChange={(event) => { setMethod(event.target.value as 'code' | 'password'); setError('') }}
          style={{ marginBottom: 14 }}
        >
          {canCode && <Radio value="code">手机验证码</Radio>}
          {canPassword && <Radio value="password">账号密码</Radio>}
        </Radio.Group>
      )}
      {!canCode && !canPassword && (
        <div className="cq-soon-banner" style={{ marginBottom: 12 }}>
          当前账号尚未绑定手机号且未设置密码，暂无法完成安全验证，请先绑定手机号或设置密码。
        </div>
      )}
      {error && <div className="cq-login-error" role="alert">{error}</div>}
      {method === 'code' && canCode && (
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-reauth-code">
            短信验证码（发送至 {user.masked_phone || '当前手机号'}）
          </label>
          <div className="cq-row">
            <input
              id="cq-reauth-code"
              className="cq-privacy-input"
              value={code}
              onChange={(event) => setCode(event.target.value)}
              placeholder="6 位验证码"
              inputMode="numeric"
              maxLength={6}
              style={{ flex: 1 }}
            />
            <Button onClick={() => void sendCode()} loading={sending} disabled={cooldown > 0}>
              {cooldown > 0 ? `${cooldown}s` : '获取验证码'}
            </Button>
          </div>
          {devCode && (
            <p className="cq-login-hint" style={{ textAlign: 'left' }}>
              开发模式回显验证码：<strong>{devCode}</strong>
            </p>
          )}
        </div>
      )}
      {method === 'password' && canPassword && (
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-reauth-password">当前密码</label>
          <input
            id="cq-reauth-password"
            className="cq-privacy-input"
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="请输入当前密码"
            autoComplete="current-password"
            maxLength={128}
          />
        </div>
      )}
    </Modal>
  )
}
