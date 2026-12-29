import { useEffect, useRef, useState, type FormEvent } from 'react'
import { App, Modal, Select } from 'antd'
import { ApiError, api } from '../api'
import PrivacyDocModal from '../components/PrivacyDocModal'
import type { AuthUser, GradeOption, PrivacyDocument } from '../types'

type Mode = 'login' | 'register'
type LoginMethod = 'phone' | 'password'

const SEND_COOLDOWN_SECONDS = 60

export default function LoginPage({
  onSuccess,
}: {
  onSuccess: (user: AuthUser, needsGrade: boolean) => void
}) {
  const { message } = App.useApp()
  const [mode, setMode] = useState<Mode>('login')
  const [loginMethod, setLoginMethod] = useState<LoginMethod>('phone')
  const [loading, setLoading] = useState(false)
  const [retryAfter, setRetryAfter] = useState(0)
  const [error, setError] = useState('')
  const [grades, setGrades] = useState<GradeOption[]>([])
  const [gradeLoading, setGradeLoading] = useState(false)
  const [gradeError, setGradeError] = useState('')

  const [phone, setPhone] = useState('')
  const [phoneCode, setPhoneCode] = useState('')
  const [devCode, setDevCode] = useState('')
  const [cooldown, setCooldown] = useState(0)
  const [sendLoading, setSendLoading] = useState(false)
  const [account, setAccount] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [grade, setGrade] = useState<string | undefined>(undefined)
  const [wechatEnabled, setWechatEnabled] = useState<boolean | null>(null)
  const sentPurposeRef = useRef<'register' | 'login' | 'reset_password'>('login')
  const [agreed, setAgreed] = useState(false)
  const [privacyDocs, setPrivacyDocs] = useState<Record<string, PrivacyDocument | null>>({})
  const [docModal, setDocModal] = useState<{ open: boolean; docType: string; title: string }>({
    open: false, docType: '', title: '',
  })
  const [resetOpen, setResetOpen] = useState(false)
  const [resetPhone, setResetPhone] = useState('')
  const [resetCode, setResetCode] = useState('')
  const [resetDevCode, setResetDevCode] = useState('')
  const [resetPassword, setResetPassword] = useState('')
  const [resetConfirm, setResetConfirm] = useState('')
  const [resetCooldown, setResetCooldown] = useState(0)
  const [resetSending, setResetSending] = useState(false)
  const [resetLoading, setResetLoading] = useState(false)
  const [resetError, setResetError] = useState('')

  async function loadGrades() {
    setGradeLoading(true)
    setGradeError('')
    try {
      const result = await api.gradeOptions()
      setGrades(result.items || [])
    } catch (caught) {
      setGradeError((caught as Error).message || '年级选项加载失败')
    } finally {
      setGradeLoading(false)
    }
  }

  useEffect(() => {
    void loadGrades()
    const docTypes = ['user_agreement', 'privacy_policy', 'third_party_services', 'personal_info_collection_list']
    void Promise.all(docTypes.map(async (docType) => {
      try {
        const result = await api.privacyDocument(docType)
        return [docType, result.document] as const
      } catch {
        return [docType, null] as const
      }
    })).then((entries) => {
      const map: Record<string, PrivacyDocument | null> = {}
      for (const [docType, doc] of entries) map[docType] = doc
      setPrivacyDocs(map)
    })
    void api.wechatStatus()
      .then((result) => setWechatEnabled(Boolean(result.enabled)))
      .catch(() => setWechatEnabled(false))
    // 微信回调落地 /#/login?wechat=ok：会话 Cookie 已种下，直接换取登录态。
    const params = new URLSearchParams(window.location.hash.split('?')[1] || '')
    if (params.get('wechat') === 'ok') {
      void api.authMe().then((me) => {
        if (me.authenticated && me.user) {
          message.success(`欢迎，${me.user.display_name || me.user.username}`)
          onSuccess(me.user, Boolean(me.needs_grade))
        }
      }).catch(() => setError('微信登录状态获取失败，请重试'))
      window.history.replaceState(null, '', window.location.pathname + window.location.search + '#/login')
    }
    // 微信/SSO 失败回跳展示原因并清理地址栏参数。
    const search = new URLSearchParams(window.location.search)
    if (search.get('sso_error')) {
      setError(search.get('sso_message') || '微信登录失败，请重试')
      search.delete('sso_error')
      search.delete('sso_message')
      const query = search.toString()
      window.history.replaceState(
        null, '', `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`,
      )
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (retryAfter <= 0) return
    const timer = window.setInterval(() => {
      setRetryAfter((seconds) => Math.max(0, seconds - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [retryAfter > 0])

  useEffect(() => {
    if (cooldown <= 0) return
    const timer = window.setInterval(() => {
      setCooldown((seconds) => Math.max(0, seconds - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [cooldown > 0])

  useEffect(() => {
    if (resetCooldown <= 0) return
    const timer = window.setInterval(() => {
      setResetCooldown((seconds) => Math.max(0, seconds - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [resetCooldown > 0])

  async function recordConsentsOnLogin() {
    const entries = Object.entries(privacyDocs).filter(
      (entry): entry is [string, PrivacyDocument] => Boolean(entry[1]),
    )
    await Promise.allSettled(entries.map(([docType, doc]) =>
      api.acceptPrivacyConsent(docType, doc.version, 'web'),
    ))
  }

  async function sendResetCode() {
    const value = resetPhone.trim()
    if (!/^1[3-9]\d{9}$/.test(value)) {
      setResetError('请输入正确的中国大陆手机号')
      return
    }
    if (resetSending || resetCooldown > 0) return
    setResetSending(true)
    setResetError('')
    try {
      const result = await api.sendPhoneCode(value, 'reset_password')
      if (result.dev_code) {
        setResetDevCode(result.dev_code)
        message.info(`开发模式验证码：${result.dev_code}`)
      } else {
        message.success('验证码已发送，请查收短信')
        setResetDevCode('')
      }
      setResetCooldown(60)
    } catch (caught) {
      const reason = (caught as Error).message || '验证码发送失败'
      setResetError(reason)
      message.error(reason)
    } finally {
      setResetSending(false)
    }
  }

  async function submitResetPassword() {
    if (resetLoading) return
    setResetError('')
    const phoneValue = resetPhone.trim()
    if (!/^1[3-9]\d{9}$/.test(phoneValue)) {
      setResetError('请输入正确的中国大陆手机号')
      return
    }
    if (!resetCode.trim()) {
      setResetError('请输入短信验证码')
      return
    }
    if (resetPassword.length < 6) {
      setResetError('新密码至少 6 位')
      return
    }
    if (resetPassword !== resetConfirm) {
      setResetError('两次输入的密码不一致')
      return
    }
    setResetLoading(true)
    try {
      await api.passwordReset(phoneValue, resetCode.trim(), resetPassword)
      message.success('密码已重置，请使用新密码登录')
      setResetOpen(false)
      setResetCode('')
      setResetPassword('')
      setResetConfirm('')
      setResetDevCode('')
      setMode('login')
      setLoginMethod('password')
      setAccount(phoneValue)
      setPassword('')
    } catch (caught) {
      const reason = (caught as Error).message || '密码重置失败'
      setResetError(reason)
      message.error(reason)
    } finally {
      setResetLoading(false)
    }
  }

  function switchMode(next: Mode) {
    setMode(next)
    setError('')
    setPassword('')
    setConfirmPassword('')
    setGrade(undefined)
    setPhoneCode('')
    setDevCode('')
    setLoginMethod('phone')
  }

  function validPhone(): string | null {
    const value = phone.trim()
    if (!/^1[3-9]\d{9}$/.test(value)) {
      setError('请输入正确的中国大陆手机号')
      return null
    }
    return value
  }

  async function sendCode() {
    if (sendLoading || cooldown > 0) return
    const value = validPhone()
    if (!value) return
    const purpose: 'register' | 'login' | 'reset_password' = mode === 'register' ? 'register' : 'login'
    sentPurposeRef.current = purpose
    setSendLoading(true)
    setError('')
    try {
      const result = await api.sendPhoneCode(value, purpose)
      setCooldown(result.ttl_minutes ? SEND_COOLDOWN_SECONDS : SEND_COOLDOWN_SECONDS)
      if (result.dev_code) {
        setDevCode(result.dev_code)
        message.info(`开发模式验证码：${result.dev_code}（未配置短信服务商，仅本地开发回显）`)
      } else {
        setDevCode('')
        message.success('验证码已发送，请查收短信')
      }
    } catch (caught) {
      const reason = caught instanceof Error ? caught.message : '验证码发送失败'
      setError(reason)
      if (caught instanceof ApiError && caught.status === 429 && caught.retryAfter) {
        setCooldown(caught.retryAfter)
      } else {
        message.error(reason)
      }
    } finally {
      setSendLoading(false)
    }
  }

  async function submit(event?: FormEvent) {
    event?.preventDefault()
    if (loading || retryAfter > 0) return
    setError('')
    if (!agreed) {
      setError('请先阅读并勾选同意用户协议与隐私政策')
      return
    }
    if (mode === 'register') {
      const value = phone.trim()
      if (!/^1[3-9]\d{9}$/.test(value)) {
        setError('请输入正确的中国大陆手机号')
        return
      }
      if (!phoneCode.trim()) {
        setError('请输入短信验证码')
        return
      }
      if (!grade) {
        setError('请选择年级')
        return
      }
      if (password && password.length < 6) {
        setError('密码至少 6 位（不设置也可用验证码登录）')
        return
      }
      if (password && password !== confirmPassword) {
        setError('两次输入的密码不一致')
        return
      }
      setLoading(true)
      try {
        const result = await api.phoneRegister({
          phone: value,
          code: phoneCode.trim(),
          grade: grade || '',
          ...(password ? { password } : {}),
        })
        await recordConsentsOnLogin()
        message.success('注册成功，欢迎使用知题 AI')
        onSuccess(result.user, Boolean(result.needs_grade))
      } catch (caught) {
        handleAuthError(caught, '注册失败')
      } finally {
        setLoading(false)
      }
      return
    }
    if (loginMethod === 'phone') {
      const value = phone.trim()
      if (!/^1[3-9]\d{9}$/.test(value)) {
        setError('请输入正确的中国大陆手机号')
        return
      }
      if (!phoneCode.trim()) {
        setError('请输入短信验证码')
        return
      }
      setLoading(true)
      try {
        const result = await api.phoneLogin(value, phoneCode.trim())
        await recordConsentsOnLogin()
        message.success(`欢迎回来，${result.user.display_name || result.user.username}`)
        onSuccess(result.user, Boolean(result.needs_grade))
      } catch (caught) {
        handleAuthError(caught, '登录失败')
      } finally {
        setLoading(false)
      }
      return
    }
    const name = account.trim()
    if (!name) {
      setError('请输入用户名或手机号')
      return
    }
    if (!password) {
      setError('请输入密码')
      return
    }
    setLoading(true)
    try {
      const result = /^1[3-9]\d{9}$/.test(name)
        ? await api.passwordLogin(name, password)
        : await api.login(name, password, { ...(grade ? { grade } : {}) })
      await recordConsentsOnLogin()
      message.success(`欢迎回来，${result.user.display_name || result.user.username}`)
      onSuccess(result.user, Boolean(result.needs_grade))
    } catch (caught) {
      handleAuthError(caught, '登录失败')
    } finally {
      setLoading(false)
    }
  }

  function handleAuthError(caught: unknown, fallback: string) {
    const reason = caught instanceof Error ? caught.message : fallback
    setError(reason)
    if (caught instanceof ApiError && caught.status === 429 && caught.retryAfter) {
      setRetryAfter(caught.retryAfter)
      message.warning(`尝试过于频繁，请 ${caught.retryAfter} 秒后再试`)
    } else {
      message.error(reason)
    }
  }

  function openWechatLogin() {
    if (wechatEnabled) {
      window.location.href = '/api/auth/wechat/login'
    } else {
      message.info('微信扫码登录暂未开通：请先在服务端配置微信开放平台凭据（CQ_WECHAT_WEB_APP_ID/SECRET）')
    }
  }

  const showPhone = mode === 'register' || loginMethod === 'phone'

  return (
    <div className="cq-login-page">
      <section className="cq-login-hero">
        <span className="cq-login-badge">知题 AI · 教育行业专用 AI 学习助手</span>
        <h1 className="cq-login-title">
          每一道题，
          <br />
          都讲得明白。
        </h1>
        <p className="cq-login-subtitle">
          从解疑问答到组题组卷、讲义整理与试卷分析，
          <br />
          让 AI 陪你理清思路、按步骤学会。
        </p>
        <ul className="cq-login-points">
          <li>按年级匹配学习内容与表达方式</li>
          <li>对话、文件与学习资料统一沉淀在个人空间</li>
          <li>网页端与微信小程序共用同一账号与数据</li>
        </ul>
      </section>

      <section className="cq-login-card">
        <div className="cq-login-card-head">
          <span className="cq-login-brand-mark">知</span>
          <h2 className="cq-login-brand-name">知题 AI</h2>
        </div>
        <p className="cq-login-brand-sub">
          {mode === 'login' ? '欢迎回来，请登录你的账号' : '使用手机号创建统一账号'}
        </p>

        <div className="cq-login-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={`cq-login-tab${mode === 'login' ? ' is-active' : ''}`}
            onClick={() => switchMode('login')}
          >
            登录
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={`cq-login-tab${mode === 'register' ? ' is-active' : ''}`}
            onClick={() => switchMode('register')}
          >
            注册
          </button>
        </div>

        {error && (
          <div className="cq-login-error" role="alert">
            <span>{error}</span>
            {retryAfter > 0 && (
              <span>（请等待 {retryAfter} 秒后再试）</span>
            )}
          </div>
        )}

        {mode === 'login' && (
          <div className="cq-login-method" role="tablist" aria-label="登录方式">
            <button
              type="button"
              role="tab"
              aria-selected={loginMethod === 'phone'}
              className={`cq-login-method-tab${loginMethod === 'phone' ? ' is-active' : ''}`}
              onClick={() => { setLoginMethod('phone'); setError(''); setPassword('') }}
            >
              验证码登录
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={loginMethod === 'password'}
              className={`cq-login-method-tab${loginMethod === 'password' ? ' is-active' : ''}`}
              onClick={() => { setLoginMethod('password'); setError(''); setPhoneCode(''); setDevCode('') }}
            >
              密码登录
            </button>
          </div>
        )}

        <form onSubmit={(event) => void submit(event)} noValidate>
          {showPhone && (
            <>
              <div className="cq-login-field">
                <label className="cq-login-label" htmlFor="cq-login-phone">手机号</label>
                <div className="cq-login-input">
                  <input
                    id="cq-login-phone"
                    value={phone}
                    onChange={(event) => setPhone(event.target.value)}
                    placeholder="请输入手机号"
                    autoComplete="tel"
                    inputMode="tel"
                    maxLength={11}
                  />
                </div>
              </div>

              <div className="cq-login-field">
                <label className="cq-login-label" htmlFor="cq-login-code">短信验证码</label>
                <div className="cq-login-input cq-login-code-row">
                  <input
                    id="cq-login-code"
                    value={phoneCode}
                    onChange={(event) => setPhoneCode(event.target.value)}
                    placeholder="6 位验证码"
                    autoComplete="one-time-code"
                    inputMode="numeric"
                    maxLength={6}
                  />
                  <button
                    type="button"
                    className="cq-login-send-btn"
                    onClick={() => void sendCode()}
                    disabled={sendLoading || cooldown > 0}
                  >
                    {sendLoading ? '发送中…' : (cooldown > 0 ? `${cooldown}s` : '获取验证码')}
                  </button>
                </div>
                {devCode && (
                  <p className="cq-login-hint" style={{ textAlign: 'left' }}>
                    开发模式回显验证码：<strong>{devCode}</strong>（生产环境配置短信服务商后改为真实发送）
                  </p>
                )}
              </div>
            </>
          )}

          {mode === 'register' && (
            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-display">昵称（可选）</label>
              <div className="cq-login-input">
                <input
                  id="cq-login-display"
                  value={displayName}
                  onChange={(event) => setDisplayName(event.target.value)}
                  placeholder="其他人如何称呼你"
                  autoComplete="nickname"
                  maxLength={64}
                />
              </div>
            </div>
          )}

          {(mode === 'register' || (mode === 'login' && loginMethod === 'password')) && (
            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-grade">
                年级{mode === 'login' ? '（首次登录需选择）' : ''}
              </label>
              <Select
                id="cq-login-grade"
                style={{ width: '100%' }}
                size="large"
                showSearch
                optionFilterProp="label"
                loading={gradeLoading}
                allowClear={mode === 'login'}
                value={grade}
                onChange={(value) => setGrade(value)}
                placeholder={gradeError ? '年级选项加载失败' : '请选择当前年级'}
                options={grades.map((item) => ({ value: item.value, label: item.label }))}
                status={gradeError ? 'error' : undefined}
                notFoundContent={gradeError ? '加载失败' : '暂无年级选项'}
              />
              {gradeError && (
                <p className="cq-login-hint" style={{ textAlign: 'left' }}>
                  {gradeError}，<button type="button" className="cq-run-expand-btn" onClick={() => void loadGrades()}>点击重试</button>
                </p>
              )}
            </div>
          )}

          {(mode === 'register' || (mode === 'login' && loginMethod === 'password')) && (
            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-password">
                密码{mode === 'register' ? '（可选，设置后可用密码登录）' : ''}
              </label>
              <div className="cq-login-input">
                <input
                  id="cq-login-password"
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder={mode === 'register' ? '至少 6 位，可留空' : '请输入密码'}
                  autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                  maxLength={128}
                />
              </div>
            </div>
          )}

          {mode === 'login' && loginMethod === 'password' && (
            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-account">用户名或手机号</label>
              <div className="cq-login-input">
                <input
                  id="cq-login-account"
                  value={account}
                  onChange={(event) => setAccount(event.target.value)}
                  placeholder="用户名或手机号"
                  autoComplete="username"
                  maxLength={64}
                />
              </div>
              <p className="cq-login-hint" style={{ textAlign: 'right', marginTop: 6 }}>
                <button
                  type="button"
                  className="cq-run-expand-btn"
                  onClick={() => {
                    setResetPhone(phone || account)
                    setResetError('')
                    setResetOpen(true)
                  }}
                >
                  忘记密码？
                </button>
              </p>
            </div>
          )}

          {mode === 'register' && password !== '' && (
            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-confirm">确认密码</label>
              <div className="cq-login-input">
                <input
                  id="cq-login-confirm"
                  type="password"
                  value={confirmPassword}
                  onChange={(event) => setConfirmPassword(event.target.value)}
                  placeholder="再次输入密码"
                  autoComplete="new-password"
                  maxLength={128}
                />
              </div>
            </div>
          )}

          <label className="cq-login-agree">
            <input
              type="checkbox"
              checked={agreed}
              onChange={(event) => setAgreed(event.target.checked)}
            />
            <span>我已阅读并同意</span>
            <button
              type="button"
              className="cq-run-expand-btn"
              onClick={() => setDocModal({ open: true, docType: 'user_agreement', title: '用户服务协议' })}
            >
              《用户服务协议》
            </button>
            <span>与</span>
            <button
              type="button"
              className="cq-run-expand-btn"
              onClick={() => setDocModal({ open: true, docType: 'privacy_policy', title: '隐私政策' })}
            >
              《隐私政策》
            </button>
            <span>及</span>
            <button
              type="button"
              className="cq-run-expand-btn"
              onClick={() => setDocModal({ open: true, docType: 'third_party_services', title: '第三方服务说明' })}
            >
              《第三方服务说明》
            </button>
            <span>与</span>
            <button
              type="button"
              className="cq-run-expand-btn"
              onClick={() => setDocModal({ open: true, docType: 'personal_info_collection_list', title: '个人信息收集清单' })}
            >
              《个人信息收集清单》
            </button>
            <span>（当前生效版本以服务端为准）</span>
          </label>
          <button type="submit" className="cq-login-submit" disabled={loading || retryAfter > 0}>
            {loading
              ? (mode === 'register' ? '正在注册…' : '正在登录…')
              : (mode === 'register' ? '注册并登录' : '登录')}
          </button>
        </form>

        {mode === 'login' && (
          <>
            <div className="cq-login-divider"><span>或</span></div>
            <button
              type="button"
              className="cq-login-wechat-btn"
              onClick={openWechatLogin}
              disabled={loading}
            >
              <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className="cq-login-wechat-icon">
                <path d="M9.5 4C5.36 4 2 6.8 2 10.25c0 1.97 1.09 3.73 2.8 4.9l-.7 2.1 2.44-1.22c.9.28 1.9.44 2.96.44.27 0 .54-.01.8-.03a5.4 5.4 0 0 1-.22-1.53c0-3.09 2.96-5.6 6.62-5.6.24 0 .47.01.7.03C16.7 6.34 13.44 4 9.5 4Zm-2.2 3.1a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Zm4.4 0a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8ZM15.7 11c-3.31 0-6 2.24-6 5 0 2.76 2.69 5 6 5 .86 0 1.68-.14 2.43-.4l2.12 1.06-.6-1.82C20.99 18.84 21.7 17.5 21.7 16c0-2.76-2.69-5-6-5Zm-1.9 2.6a.78.78 0 1 1 0 1.56.78.78 0 0 1 0-1.56Zm3.8 0a.78.78 0 1 1 0 1.56.78.78 0 0 1 0-1.56Z" />
              </svg>
              {wechatEnabled === false ? '微信扫码登录（暂未开通）' : '微信扫码登录'}
            </button>
          </>
        )}

        <p className="cq-login-hint">
          网页端与小程序共用同一账号；积分、会员与在线支付暂未开通，不影响当前对话使用。
        </p>
      </section>

      <Modal
        open={resetOpen}
        title="找回密码"
        onCancel={() => { setResetOpen(false); setResetError('') }}
        onOk={() => void submitResetPassword()}
        okText="重置密码"
        cancelText="取消"
        confirmLoading={resetLoading}
        destroyOnHidden
      >
        {resetError && <div className="cq-login-error" role="alert">{resetError}</div>}
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-reset-phone">手机号</label>
          <input
            id="cq-reset-phone"
            className="cq-privacy-input"
            value={resetPhone}
            onChange={(event) => setResetPhone(event.target.value)}
            placeholder="请输入注册手机号"
            inputMode="tel"
            maxLength={11}
          />
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-reset-code">短信验证码</label>
          <div className="cq-row">
            <input
              id="cq-reset-code"
              className="cq-privacy-input"
              value={resetCode}
              onChange={(event) => setResetCode(event.target.value)}
              placeholder="6 位验证码"
              inputMode="numeric"
              maxLength={6}
              style={{ flex: 1 }}
            />
            <button
              type="button"
              className="cq-login-send-btn"
              onClick={() => void sendResetCode()}
              disabled={resetSending || resetCooldown > 0}
            >
              {resetSending ? '发送中…' : (resetCooldown > 0 ? `${resetCooldown}s` : '获取验证码')}
            </button>
          </div>
          {resetDevCode && (
            <p className="cq-login-hint" style={{ textAlign: 'left' }}>
              开发模式回显验证码：<strong>{resetDevCode}</strong>
            </p>
          )}
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-reset-password">新密码（至少 6 位）</label>
          <input
            id="cq-reset-password"
            className="cq-privacy-input"
            type="password"
            value={resetPassword}
            onChange={(event) => setResetPassword(event.target.value)}
            autoComplete="new-password"
            maxLength={128}
          />
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-reset-confirm">确认新密码</label>
          <input
            id="cq-reset-confirm"
            className="cq-privacy-input"
            type="password"
            value={resetConfirm}
            onChange={(event) => setResetConfirm(event.target.value)}
            autoComplete="new-password"
            maxLength={128}
          />
        </div>
      </Modal>

      <PrivacyDocModal
        open={docModal.open}
        docType={docModal.docType}
        title={docModal.title}
        onClose={() => setDocModal({ open: false, docType: '', title: '' })}
      />
    </div>
  )
}
