import { useEffect, useRef, useState } from 'react'
import type { FormEvent, MouseEvent } from 'react'
import { App } from 'antd'
import { ApiError, api } from '../api'
import type { AuthUser, SsoProvider } from '../types'

export default function LoginPage({ onSuccess }: { onSuccess: (user: AuthUser) => void }) {
  const { message } = App.useApp()
  const pageRef = useRef<HTMLDivElement>(null)
  const [loading, setLoading] = useState(false)
  const [retryAfter, setRetryAfter] = useState(0)
  const [error, setError] = useState('')
  const [username, setUsername] = useState('')
  const [tenant, setTenant] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [providers, setProviders] = useState<SsoProvider[]>([])
  const [ldapProvider, setLdapProvider] = useState<SsoProvider | null>(null)
  const [ldapUsername, setLdapUsername] = useState('')
  const [ldapPassword, setLdapPassword] = useState('')
  const [ssoLoading, setSsoLoading] = useState(false)

  /** 鼠标位置写入 CSS 变量：光斑跟随 + 品牌/登录卡轻微视差 */
  function trackPointer(event: MouseEvent<HTMLDivElement>) {
    const el = pageRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    const x = (event.clientX - rect.left) / rect.width
    const y = (event.clientY - rect.top) / rect.height
    el.style.setProperty('--pointer-x', `${(x * 100).toFixed(2)}%`)
    el.style.setProperty('--pointer-y', `${(y * 100).toFixed(2)}%`)
    el.style.setProperty('--parallax-x', ((x - 0.5) * 2).toFixed(3))
    el.style.setProperty('--parallax-y', ((y - 0.5) * 2).toFixed(3))
  }

  function resetPointer() {
    const el = pageRef.current
    if (!el) return
    el.style.setProperty('--pointer-x', '50%')
    el.style.setProperty('--pointer-y', '38%')
    el.style.setProperty('--parallax-x', '0')
    el.style.setProperty('--parallax-y', '0')
  }

  useEffect(() => {
    if (retryAfter <= 0) return
    const timer = window.setInterval(() => {
      setRetryAfter((seconds) => Math.max(0, seconds - 1))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [retryAfter > 0])

  useEffect(() => {
    void api.ssoProviders()
      .then((result) => setProviders(result.items))
      .catch(() => setProviders([]))
    // 从 SSO 回调失败跳回时展示原因，并清掉地址栏参数。
    const params = new URLSearchParams(window.location.search)
    const ssoMessage = params.get('sso_message')
    if (params.get('sso_error')) {
      setError(ssoMessage || '企业账号登录失败，请重试或使用密码登录')
      params.delete('sso_error')
      params.delete('sso_message')
      const query = params.toString()
      window.history.replaceState(
        null, '', `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`,
      )
    }
  }, [])

  async function submitSso(provider: SsoProvider) {
    if (ssoLoading) return
    if (!ldapUsername.trim() || !ldapPassword) {
      setError('请输入企业账号和密码')
      return
    }
    setError('')
    setSsoLoading(true)
    try {
      const result = await api.ssoLogin(provider.id, ldapUsername.trim(), ldapPassword)
      message.success(`欢迎，${result.user.username}`)
      onSuccess(result.user)
    } catch (caught) {
      const reason = caught instanceof Error ? caught.message : '企业账号登录失败'
      setError(reason)
      message.error(reason)
    } finally {
      setSsoLoading(false)
    }
  }

  async function submit(event?: FormEvent) {
    event?.preventDefault()
    if (loading || retryAfter > 0) return
    const name = username.trim()
    if (!name) {
      setError('请输入账号')
      return
    }
    if (!password) {
      setError('请输入密码')
      return
    }
    setError('')
    setLoading(true)
    try {
      const result = await api.login(name, password, tenant.trim() || undefined)
      message.success(`欢迎，${result.user.username}`)
      onSuccess(result.user)
    } catch (caught) {
      const reason = caught instanceof Error ? caught.message : '登录失败'
      setError(reason)
      if (caught instanceof ApiError && caught.status === 429 && caught.retryAfter) {
        setRetryAfter(caught.retryAfter)
        message.warning(`登录尝试过于频繁，请 ${caught.retryAfter} 秒后再试`)
      } else {
        message.error(reason)
      }
    } finally {
      setLoading(false)
    }
  }

  return (
    <div
      className="cq-login-page"
      ref={pageRef}
      onMouseMove={trackPointer}
      onMouseLeave={resetPointer}
    >
      <div className="cq-login-spotlight" aria-hidden="true" />
      <div className="cq-login-top">
        <span className="cq-login-top-icon">
          <img src="/brand/nanobot_watermark.svg" alt="栈上月明" />
        </span>
        <span className="cq-login-top-name">栈上月明</span>
      </div>

      <section className="cq-login-brand">
        <div className="cq-login-brand-badge">
          <span className="cq-login-badge">苍擎 AI · 企业数字员工平台</span>
        </div>
        <div className="cq-login-brand-head">
          <h1 className="cq-login-title">
            让 AI
            <br />
            真正上岗。
          </h1>
        </div>
        <div className="cq-login-brand-desc">
          <p className="cq-login-subtitle">
            从会议室，到产线。
            <br />
            <span className="cq-login-at">@</span>一下，它去查、去写、去交付。
          </p>
        </div>
      </section>

      <section className="cq-login-panel">
        <div className="cq-login-card">
          <div className="cq-login-brand-row">
            <svg className="cq-login-brand-mark" viewBox="0 0 28 32" fill="none" aria-hidden="true">
              <path
                d="M14 1.8 25 5.7v9.1c0 7.1-4.6 12.1-11 15.1C7.6 26.9 3 21.9 3 14.8V5.7L14 1.8Z"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinejoin="round"
              />
              <path
                d="m9.2 15.5 3.2 3.1 6.5-7.1"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            <h2 className="cq-login-brand-name">苍擎 AI</h2>
          </div>
          <p className="cq-login-brand-sub">企业数字员工控制台 · 请登录</p>

          {error ? (
            <div className={`cq-login-error${retryAfter > 0 ? ' is-warning' : ''}`} role="alert">
              <span>{error}</span>
              {retryAfter > 0 ? (
                <span className="cq-login-error-desc">请等待 {retryAfter} 秒后再尝试登录。</span>
              ) : null}
            </div>
          ) : null}

          <form onSubmit={(event) => void submit(event)} noValidate>
            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-username">
                账号
              </label>
              <div className="cq-login-input">
                <svg className="cq-login-field-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                  <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
                  <circle cx="12" cy="7" r="4" />
                </svg>
                <input
                  id="cq-login-username"
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  placeholder="管理员或操作员账号"
                  autoComplete="username"
                />
              </div>
            </div>

            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-tenant">
                租户（可选）
              </label>
              <div className="cq-login-input">
                <input
                  id="cq-login-tenant"
                  value={tenant}
                  onChange={(event) => setTenant(event.target.value)}
                  placeholder="default"
                  autoComplete="organization"
                />
              </div>
              <p className="cq-login-note">数据库账号不属于 default 租户时填写；环境变量账号留空即可。</p>
            </div>

            <div className="cq-login-field">
              <label className="cq-login-label" htmlFor="cq-login-password">
                密码
              </label>
              <div className="cq-login-input">
                <svg className="cq-login-field-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                  <rect x="4" y="10" width="16" height="11" rx="2" />
                  <path d="M8 10V7a4 4 0 1 1 8 0v3" />
                  <path d="M12 14v3" />
                </svg>
                <input
                  id="cq-login-password"
                  type={showPassword ? 'text' : 'password'}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="密码"
                  autoComplete="current-password"
                />
                <button
                  type="button"
                  className="cq-login-eye"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label="显示或隐藏密码"
                >
                  {showPassword ? (
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
                      <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24" />
                      <line x1="1" y1="1" x2="23" y2="23" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
                      <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z" />
                      <circle cx="12" cy="12" r="3" />
                    </svg>
                  )}
                </button>
              </div>
            </div>

            <button type="submit" className="cq-login-submit" disabled={loading || retryAfter > 0}>
              {retryAfter > 0 ? `请等待 ${retryAfter} 秒` : loading ? '登录中…' : '登录'}
            </button>
          </form>

          {providers.length > 0 && (
            <div className="cq-login-sso">
              <div className="cq-login-divider">或使用企业账号登录</div>
              {providers.map((provider) => (
                provider.type === 'ldap' ? (
                  <div key={provider.id}>
                    <button
                      type="button"
                      className="cq-login-sso-btn"
                      onClick={() => {
                        setLdapProvider(ldapProvider?.id === provider.id ? null : provider)
                        setError('')
                      }}
                    >
                      {provider.label}
                    </button>
                    {ldapProvider?.id === provider.id && (
                      <div className="cq-login-sso-inline" style={{ marginTop: 8 }}>
                        <input
                          className="cq-login-sso-input"
                          value={ldapUsername}
                          onChange={(event) => setLdapUsername(event.target.value)}
                          placeholder="域账号"
                          autoComplete="username"
                        />
                        <input
                          className="cq-login-sso-input"
                          type="password"
                          value={ldapPassword}
                          onChange={(event) => setLdapPassword(event.target.value)}
                          placeholder="域密码"
                          autoComplete="current-password"
                        />
                        <div className="cq-login-sso-actions">
                          <button
                            type="button"
                            className="cq-login-sso-btn"
                            onClick={() => {
                              setLdapProvider(null)
                              setLdapPassword('')
                            }}
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            className="cq-login-sso-btn"
                            disabled={ssoLoading}
                            onClick={() => void submitSso(provider)}
                          >
                            {ssoLoading ? '登录中…' : '登录'}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <button
                    key={provider.id}
                    type="button"
                    className="cq-login-sso-btn"
                    onClick={() => {
                      window.location.href = `/api/auth/sso/${encodeURIComponent(provider.id)}/login`
                    }}
                  >
                    {provider.label}
                  </button>
                )
              ))}
            </div>
          )}

          <p className="cq-login-hint">如需账号或权限，请联系管理员。</p>
        </div>
      </section>

      <footer className="cq-login-copyright">
        © 2026{' '}
        <a href="https://www.zsoftym.com/" target="_blank" rel="noreferrer noopener">
          西安栈上月明软件科技有限公司
        </a>{' '}
        保留所有权利
      </footer>
    </div>
  )
}
