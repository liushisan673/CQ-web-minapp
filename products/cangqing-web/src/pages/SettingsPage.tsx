import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { App, Button, Modal, Spin } from 'antd'
import {
  BellOutlined,
  CloseOutlined,
  DesktopOutlined,
  FileTextOutlined,
  GlobalOutlined,
  InfoCircleOutlined,
  KeyOutlined,
  LockOutlined,
  LogoutOutlined,
  MobileOutlined,
  MoonOutlined,
  PhoneOutlined,
  RestOutlined,
  RightOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  SunOutlined,
  UserOutlined,
  WechatOutlined,
} from '@ant-design/icons'
import { ApiError, api } from '../api'
import { navigate } from '../router'
import ReauthModal from '../components/ReauthModal'
import PrivacyDocModal from '../components/PrivacyDocModal'
import type {
  AuthSession,
  AuthUser,
  PrivacyConsent,
  PrivacyDocument,
  UserDevice,
  WechatIdentity,
} from '../types'

type SettingsSection = 'account' | 'general' | 'privacy' | 'devices' | 'about'

const SECTIONS: Array<{
  key: SettingsSection
  label: string
  icon: ReactNode
  tone: string
}> = [
  { key: 'account', label: '账号与安全', icon: <SafetyCertificateOutlined />, tone: 'blue' },
  { key: 'general', label: '通用', icon: <SettingOutlined />, tone: 'gray' },
  { key: 'privacy', label: '隐私与协议', icon: <LockOutlined />, tone: 'purple' },
  { key: 'devices', label: '登录设备', icon: <DesktopOutlined />, tone: 'green' },
  { key: 'about', label: '关于', icon: <InfoCircleOutlined />, tone: 'orange' },
]

const PRIVACY_DOCS: Array<{ type: string; label: string }> = [
  { type: 'privacy_policy', label: '隐私政策' },
  { type: 'user_agreement', label: '用户服务协议' },
  { type: 'third_party_services', label: '第三方服务说明' },
  { type: 'personal_info_collection_list', label: '个人信息收集清单' },
]
const DEVICE_NOTICE = { type: 'device_info_notice', label: '设备信息采集告知' }

function formatTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

function getDeviceKey(): string {
  try {
    const existing = localStorage.getItem('cq_web_device_key')
    if (existing) return existing
    const key = globalThis.crypto?.randomUUID?.()
      || `web-${Date.now()}-${Math.random().toString(36).slice(2)}`
    localStorage.setItem('cq_web_device_key', key)
    return key
  } catch {
    return `web-${Date.now()}`
  }
}

function detectClientInfo(): {
  device_type: string
  os_name: string
  os_version: string
  browser_name: string
  browser_version: string
} {
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent : ''
  let osName = ''
  if (/Windows/i.test(ua)) osName = 'Windows'
  else if (/Android/i.test(ua)) osName = 'Android'
  else if (/iPhone|iPad|iPod/i.test(ua)) osName = 'iOS'
  else if (/Mac OS X/i.test(ua)) osName = 'macOS'
  else if (/Linux/i.test(ua)) osName = 'Linux'
  let osVersion = ''
  const winVer = /Windows NT ([\d.]+)/i.exec(ua)
  if (winVer) osVersion = winVer[1]
  const androidVer = /Android ([\d.]+)/i.exec(ua)
  if (androidVer) osVersion = androidVer[1]
  let browserName = ''
  if (/Edg\//i.test(ua)) browserName = 'Edge'
  else if (/Chrome\//i.test(ua)) browserName = 'Chrome'
  else if (/Firefox\//i.test(ua)) browserName = 'Firefox'
  else if (/Safari\//i.test(ua)) browserName = 'Safari'
  let browserVersion = ''
  const browserVer = /(?:Edg|Chrome|Firefox|Version)\/([\d.]+)/i.exec(ua)
  if (browserVer) browserVersion = browserVer[1]
  const deviceType = /Mobile|Android|iPhone/i.test(ua) ? 'mobile' : 'desktop'
  return {
    device_type: deviceType,
    os_name: osName,
    os_version: osVersion,
    browser_name: browserName,
    browser_version: browserVersion,
  }
}

export default function SettingsPage({
  open,
  onClose,
  user,
  theme,
  onSetTheme,
  onUserChange,
  onLogout,
  onOpenProfile,
}: {
  open: boolean
  onClose: () => void
  user: AuthUser
  theme: 'light' | 'dark'
  onSetTheme: (theme: 'light' | 'dark') => void
  onUserChange?: (user: AuthUser) => void
  onLogout?: () => void
  onOpenProfile?: () => void
}) {
  const { message, modal } = App.useApp()
  const [section, setSection] = useState<SettingsSection>('account')
  const [sessions, setSessions] = useState<AuthSession[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [identities, setIdentities] = useState<WechatIdentity[]>([])
  const [identitiesLoading, setIdentitiesLoading] = useState(true)
  const [privacyDocs, setPrivacyDocs] = useState<Record<string, PrivacyDocument | null>>({})
  const [deviceNotice, setDeviceNotice] = useState<PrivacyDocument | null>(null)
  const [consents, setConsents] = useState<PrivacyConsent[]>([])
  const [devices, setDevices] = useState<UserDevice[]>([])
  const [privacyLoading, setPrivacyLoading] = useState(true)
  const [privacyError, setPrivacyError] = useState('')
  const [docModal, setDocModal] = useState<{ open: boolean; docType: string; title?: string; allowAccept?: boolean }>({
    open: false, docType: '', title: '',
  })

  const [reauth, setReauth] = useState<{
    open: boolean
    title: string
    handler: ((token: string) => Promise<void> | void) | null
  }>({ open: false, title: '安全验证', handler: null })

  const [pendingToken, setPendingToken] = useState('')
  const [passwordModal, setPasswordModal] = useState(false)
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [phoneModal, setPhoneModal] = useState(false)
  const [newPhone, setNewPhone] = useState('')
  const [phoneCode, setPhoneCode] = useState('')
  const [phoneDevCode, setPhoneDevCode] = useState('')
  const [phoneCooldown, setPhoneCooldown] = useState(0)
  const [phoneSending, setPhoneSending] = useState(false)
  const [deleteModal, setDeleteModal] = useState(false)
  const [withdrawing, setWithdrawing] = useState(false)

  const latestConsentByType = useMemo(() => {
    const map: Record<string, PrivacyConsent> = {}
    for (const item of consents) {
      const existing = map[item.doc_type]
      if (!existing || String(item.accepted_at || '') > String(existing.accepted_at || '')) {
        map[item.doc_type] = item
      }
    }
    return map
  }, [consents])

  async function refreshUser() {
    try {
      const me = await api.authMe()
      if (me.user && onUserChange) onUserChange(me.user)
    } catch {
      // 忽略用户信息刷新失败
    }
  }

  async function loadSessions() {
    setLoading(true)
    setError('')
    try {
      const result = await api.authSessions()
      setSessions(result.items || [])
    } catch (caught) {
      setError((caught as Error).message || '登录设备加载失败')
    } finally {
      setLoading(false)
    }
  }

  async function loadIdentities() {
    setIdentitiesLoading(true)
    try {
      const result = await api.identities()
      setIdentities(result.items || [])
    } catch {
      setIdentities([])
    } finally {
      setIdentitiesLoading(false)
    }
  }

  async function registerCurrentDevice(consentVersion: string) {
    try {
      const info = detectClientInfo()
      await api.registerDevice({
        client_type: 'web',
        device_key: getDeviceKey(),
        ...info,
        app_version: '0.1.0',
        consent_version: consentVersion,
      })
    } catch {
      // 设备登记失败不阻断核心功能
    }
  }

  async function loadPrivacy() {
    setPrivacyLoading(true)
    setPrivacyError('')
    try {
      const docTypes = [...PRIVACY_DOCS.map((item) => item.type), DEVICE_NOTICE.type]
      const results = await Promise.all(docTypes.map(async (docType) => {
        try {
          const result = await api.privacyDocument(docType)
          return [docType, result.document] as const
        } catch (caught) {
          if (caught instanceof ApiError && caught.status === 404) {
            return [docType, null] as const
          }
          throw caught
        }
      }))
      const docsMap: Record<string, PrivacyDocument | null> = {}
      for (const [docType, doc] of results) docsMap[docType] = doc
      setPrivacyDocs(docsMap)
      const notice = docsMap[DEVICE_NOTICE.type] || null
      setDeviceNotice(notice)
      const [consentResult, deviceResult] = await Promise.all([
        api.privacyConsents(),
        api.devices(),
      ])
      setConsents(consentResult.items || [])
      setDevices(deviceResult.items || [])
      const deviceConsent = (consentResult.items || [])
        .filter((item) => item.doc_type === DEVICE_NOTICE.type)
        .sort((a, b) => String(b.accepted_at).localeCompare(String(a.accepted_at)))[0]
      if (notice && deviceConsent && deviceConsent.doc_version === notice.version) {
        await registerCurrentDevice(notice.version)
        const refreshed = await api.devices()
        setDevices(refreshed.items || [])
      }
    } catch (caught) {
      setPrivacyError((caught as Error).message || '隐私与设备信息加载失败')
    } finally {
      setPrivacyLoading(false)
    }
  }

  useEffect(() => {
    if (!open) return
    void loadSessions()
    void loadIdentities()
    void loadPrivacy()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  useEffect(() => {
    if (phoneCooldown <= 0) return
    const timer = window.setInterval(() => setPhoneCooldown((v) => Math.max(0, v - 1)), 1000)
    return () => window.clearInterval(timer)
  }, [phoneCooldown > 0])

  function requireReauth(title: string, handler: (token: string) => Promise<void> | void) {
    setReauth({ open: true, title, handler })
  }

  function revoke(session: AuthSession) {
    if (session.current) {
      modal.confirm({
        title: '退出当前设备？',
        content: '当前浏览器将退出登录并返回登录页。',
        okText: '退出',
        okButtonProps: { danger: true },
        cancelText: '取消',
        onOk: async () => {
          try {
            await api.revokeAuthSession(session.id)
            window.dispatchEvent(new CustomEvent('cq:unauthorized'))
          } catch (caught) {
            message.error((caught as Error).message || '退出失败')
          }
        },
      })
      return
    }
    setBusy(true)
    api.revokeAuthSession(session.id)
      .then(() => {
        message.success('已退出该设备')
        return loadSessions()
      })
      .catch((caught) => message.error((caught as Error).message || '操作失败'))
      .finally(() => setBusy(false))
  }

  function revokeOthers() {
    modal.confirm({
      title: '退出其他全部设备？',
      content: '除当前浏览器外的其他登录会话将立即失效。',
      okText: '退出其他设备',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          const result = await api.revokeOtherSessions()
          message.success(`已退出 ${result.revoked ?? 0} 个其他设备`)
          await loadSessions()
        } catch (caught) {
          message.error((caught as Error).message || '操作失败')
        } finally {
          setBusy(false)
        }
      },
    })
  }

  function startPasswordChange() {
    setPassword('')
    setConfirmPassword('')
    requireReauth(user.password_usable ? '修改密码' : '设置密码', (token) => {
      setPendingToken(token)
      setPasswordModal(true)
    })
  }

  async function submitPassword() {
    if (password.length < 6) {
      message.warning('密码至少 6 位')
      return
    }
    if (password !== confirmPassword) {
      message.warning('两次输入的密码不一致')
      return
    }
    try {
      await api.passwordSet(password, pendingToken)
      setPendingToken('')
      setPasswordModal(false)
      await refreshUser()
      message.success('密码已更新')
    } catch (caught) {
      message.error((caught as Error).message || '密码更新失败')
    }
  }

  function startPhoneChange() {
    setNewPhone('')
    setPhoneCode('')
    setPhoneDevCode('')
    setPhoneCooldown(0)
    requireReauth('换绑手机号', (token) => {
      setPendingToken(token)
      setPhoneModal(true)
    })
  }

  async function sendChangePhoneCode() {
    const value = newPhone.trim()
    if (!/^1[3-9]\d{9}$/.test(value)) {
      message.warning('请输入正确的中国大陆手机号')
      return
    }
    if (phoneSending || phoneCooldown > 0) return
    setPhoneSending(true)
    try {
      const result = await api.sendPhoneCode(value, 'change_phone_new')
      if (result.dev_code) {
        setPhoneDevCode(result.dev_code)
        message.info(`开发模式验证码：${result.dev_code}`)
      } else {
        message.success('验证码已发送')
      }
      setPhoneCooldown(60)
    } catch (caught) {
      message.error((caught as Error).message || '验证码发送失败')
    } finally {
      setPhoneSending(false)
    }
  }

  async function submitPhoneChange() {
    const value = newPhone.trim()
    if (!/^1[3-9]\d{9}$/.test(value)) {
      message.warning('请输入正确的中国大陆手机号')
      return
    }
    if (!phoneCode.trim()) {
      message.warning('请输入短信验证码')
      return
    }
    try {
      const result = await api.phoneChange(value, phoneCode.trim(), pendingToken)
      setPendingToken('')
      setPhoneModal(false)
      await refreshUser()
      message.success(result.detail || '手机号已更换')
    } catch (caught) {
      message.error((caught as Error).message || '换绑失败')
    }
  }

  function startUnbind(identity: WechatIdentity) {
    requireReauth('解绑微信登录', async (token) => {
      try {
        await api.unbindIdentity(identity.identity_id, token)
        message.success('已解绑微信登录')
        await loadIdentities()
        await refreshUser()
      } catch (caught) {
        message.error((caught as Error).message || '解绑失败')
        throw caught
      }
    })
  }

  function closeAfterNavigate(path: string) {
    onClose()
    navigate(path)
  }

  function handleLogoutClick() {
    if (!onLogout) return
    modal.confirm({
      title: '退出登录？',
      content: '退出后需重新登录才能同步对话与学习记录。',
      okText: '退出登录',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: onLogout,
    })
  }

  function startDeleteAccount() {
    setDeleteModal(true)
  }

  function confirmDeleteAccount() {
    setDeleteModal(false)
    requireReauth('注销账号', async (token) => {
      try {
        const result = await api.deleteAccountRequest(token)
        message.success(`已提交注销申请（冷静期 ${result.cooling_off_days} 天），期间可重新登录撤销`)
        setReauth((prev) => ({ ...prev, open: false }))
        onClose()
        window.dispatchEvent(new CustomEvent('cq:unauthorized'))
        navigate('/login', true)
      } catch (caught) {
        message.error((caught as Error).message || '注销申请失败')
        throw caught
      }
    })
  }

  async function withdrawDeletion() {
    setWithdrawing(true)
    try {
      await api.deleteAccountWithdraw()
      message.success('已撤销注销申请')
      await refreshUser()
    } catch (caught) {
      message.error((caught as Error).message || '撤销失败')
    } finally {
      setWithdrawing(false)
    }
  }

  async function acceptPrivacyDoc(doc: PrivacyDocument) {
    await api.acceptPrivacyConsent(doc.doc_type, doc.version, 'web')
    await loadPrivacy()
  }

  function removeDevice(device: UserDevice) {
    modal.confirm({
      title: '移除该设备关联？',
      content: '移除后不再关联该设备；仅移除关联关系，不承诺彻底删除历史安全审计记录。',
      okText: '移除关联',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          await api.removeDevice(device.device_id)
          message.success('已移除设备关联')
          await loadPrivacy()
        } catch (caught) {
          message.error((caught as Error).message || '移除失败')
        }
      },
    })
  }

  const displayName = user.display_name || user.username
  const initial = displayName.slice(0, 1).toUpperCase()
  const activeSection = SECTIONS.find((item) => item.key === section) || SECTIONS[0]
  const docModalEntry = [...PRIVACY_DOCS, DEVICE_NOTICE].find((item) => item.type === docModal.docType)
  const modalHasDoc = docModal.docType === DEVICE_NOTICE.type
    ? Boolean(deviceNotice)
    : Boolean(privacyDocs[docModal.docType])
  const acceptedVersion = latestConsentByType[docModal.docType]?.doc_version

  return (
    <>
      <Modal
        open={open}
        onCancel={onClose}
        footer={null}
        closable={false}
        width={980}
        centered
        className="cq-settings-modal"
        classNames={{ mask: 'cq-settings-mask', container: 'cq-settings-container' }}
        destroyOnHidden
      >
        <div className="cq-settings-shell">
          <aside className="cq-settings-aside">
            <button
              type="button"
              className="cq-settings-account"
              aria-label="查看账号与安全"
              onClick={() => setSection('account')}
            >
              <span className="cq-settings-avatar">{initial}</span>
              <div className="cq-settings-account-info">
                <div className="cq-settings-account-name" title={displayName}>{displayName}</div>
                <div className="cq-settings-account-sub">{user.masked_phone || user.username}</div>
              </div>
              <RightOutlined className="cq-settings-account-arrow" />
            </button>
            <nav className="cq-settings-nav" aria-label="设置分类">
              {SECTIONS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  className={`cq-settings-nav-item${section === item.key ? ' is-active' : ''}`}
                  onClick={() => setSection(item.key)}
                >
                  <span className={`cq-settings-nav-icon is-${item.tone}`}>{item.icon}</span>
                  <span className="cq-settings-nav-label">{item.label}</span>
                </button>
              ))}
            </nav>
          </aside>

          <section className="cq-settings-main">
            <header className="cq-settings-header">
              <h2 className="cq-settings-title">{activeSection.label}</h2>
              <button type="button" className="cq-settings-close" aria-label="关闭设置" onClick={onClose}>
                <CloseOutlined />
              </button>
            </header>

            <div className="cq-settings-content" key={section}>
              {section === 'account' && (
                <>
                  {user.deletion_pending && (
                    <div className="cq-ios-banner is-warning">
                      <div>
                        <div className="cq-ios-banner-title">注销申请冷静期</div>
                        <div className="cq-ios-banner-desc">
                          冷静期至 {formatTime(user.deletion_effective_at)}；期间限制新业务，可撤销并沿用原账号。
                        </div>
                      </div>
                      <Button size="small" danger loading={withdrawing} onClick={() => void withdrawDeletion()}>
                        撤销申请
                      </Button>
                    </div>
                  )}

                  <div className="cq-ios-section-label">账号信息</div>
                  <div className="cq-ios-group">
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-blue"><UserOutlined /></span>
                      <span className="cq-ios-label">用户名</span>
                      <span className="cq-ios-value">{user.username}</span>
                    </div>
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-green"><PhoneOutlined /></span>
                      <span className="cq-ios-label">手机号</span>
                      <span className="cq-ios-value">{user.masked_phone || '未绑定'}</span>
                    </div>
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-green"><WechatOutlined /></span>
                      <span className="cq-ios-label">微信登录</span>
                      <span className="cq-ios-value">
                        {user.wechat_bound ? `已绑定 ${user.wechat_identity_count || 1} 个` : '未绑定'}
                      </span>
                    </div>
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-orange"><SafetyCertificateOutlined /></span>
                      <span className="cq-ios-label">年级</span>
                      <span className="cq-ios-value">{user.grade_label || '未绑定'}</span>
                      <button
                        type="button"
                        className="cq-ios-link"
                        onClick={() => {
                          if (onOpenProfile) onOpenProfile()
                          else closeAfterNavigate('/profile')
                        }}
                      >
                        修改
                      </button>
                    </div>
                  </div>

                  <div className="cq-ios-section-label">安全设置</div>
                  <div className="cq-ios-group">
                    <button type="button" className="cq-ios-row is-action" onClick={startPasswordChange}>
                      <span className="cq-ios-icon is-blue"><KeyOutlined /></span>
                      <span className="cq-ios-label">{user.password_usable ? '修改登录密码' : '设置登录密码'}</span>
                      <span className="cq-ios-value">{user.password_usable ? '已设置' : '未设置'}</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                    <button type="button" className="cq-ios-row is-action" onClick={startPhoneChange}>
                      <span className="cq-ios-icon is-green"><PhoneOutlined /></span>
                      <span className="cq-ios-label">换绑手机号</span>
                      <span className="cq-ios-value">{user.masked_phone || '未绑定'}</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                    {identitiesLoading ? (
                      <div className="cq-ios-row"><Spin size="small" /></div>
                    ) : identities.length === 0 ? (
                      <div className="cq-ios-row">
                        <span className="cq-ios-icon is-green"><WechatOutlined /></span>
                        <span className="cq-ios-label">微信登录绑定</span>
                        <span className="cq-ios-value">暂无绑定</span>
                      </div>
                    ) : identities.map((item) => (
                      <div className="cq-ios-row" key={item.identity_id}>
                        <span className="cq-ios-icon is-green"><WechatOutlined /></span>
                        <div className="cq-ios-row-main">
                          <span className="cq-ios-label">
                            {item.provider_type === 'miniapp' ? '微信小程序' : item.provider_type === 'web' ? '微信扫码' : '微信'}
                            {item.nickname ? ` · ${item.nickname}` : ''}
                          </span>
                          <span className="cq-ios-sublabel">{item.openid_masked} · {formatTime(item.bound_at)}</span>
                        </div>
                        <button
                          type="button"
                          className="cq-ios-danger-link"
                          disabled={!item.can_unbind}
                          onClick={() => startUnbind(item)}
                        >
                          {item.can_unbind ? '解绑' : '唯一登录方式'}
                        </button>
                      </div>
                    ))}
                  </div>

                  <div className="cq-ios-section-label">账号操作</div>
                  <div className="cq-ios-group">
                    <button type="button" className="cq-ios-row is-action is-danger" onClick={startDeleteAccount}>
                      <span className="cq-ios-icon is-red"><LogoutOutlined /></span>
                      <span className="cq-ios-label">注销账号</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                  </div>
                  <p className="cq-ios-footnote">
                    注销进入冷静期且可撤销；消费端数据按规则清理，Core 执行数据保留，不承诺彻底删除。
                  </p>
                </>
              )}

              {section === 'general' && (
                <>
                  <div className="cq-ios-section-label">偏好设置</div>
                  <div className="cq-ios-group">
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-blue">
                        {theme === 'dark' ? <MoonOutlined /> : <SunOutlined />}
                      </span>
                      <span className="cq-ios-label">外观主题</span>
                      <div className="cq-ios-segment" role="group" aria-label="外观主题">
                        <button
                          type="button"
                          className={theme === 'light' ? 'is-active' : ''}
                          onClick={() => onSetTheme('light')}
                        >
                          浅色
                        </button>
                        <button
                          type="button"
                          className={theme === 'dark' ? 'is-active' : ''}
                          onClick={() => onSetTheme('dark')}
                        >
                          深色
                        </button>
                      </div>
                    </div>
                    <button type="button" className="cq-ios-row is-action" onClick={() => closeAfterNavigate('/minor-mode')}>
                      <span className="cq-ios-icon is-purple"><SafetyCertificateOutlined /></span>
                      <span className="cq-ios-label">未成年模式</span>
                      <span className="cq-ios-value">暂未开通</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-orange"><BellOutlined /></span>
                      <span className="cq-ios-label">消息通知</span>
                      <span className="cq-ios-value">暂未开通</span>
                    </div>
                  </div>

                  <div className="cq-ios-section-label">内容与产物</div>
                  <div className="cq-ios-group">
                    <button type="button" className="cq-ios-row is-action" onClick={() => closeAfterNavigate('/trash')}>
                      <span className="cq-ios-icon is-green"><RestOutlined /></span>
                      <span className="cq-ios-label">回收站</span>
                      <span className="cq-ios-value">已删除项目 / 对话 / 文件</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                    <button type="button" className="cq-ios-row is-action" onClick={() => closeAfterNavigate('/wechat-bot')}>
                      <span className="cq-ios-icon is-green"><WechatOutlined /></span>
                      <span className="cq-ios-label">我的机器人</span>
                      <span className="cq-ios-value">微信个人号绑定</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                    <button type="button" className="cq-ios-row is-action" onClick={() => closeAfterNavigate('/schedules')}>
                      <span className="cq-ios-icon is-purple"><GlobalOutlined /></span>
                      <span className="cq-ios-label">定时任务</span>
                      <span className="cq-ios-value">只读</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                  </div>

                  {onLogout && (
                    <>
                      <div className="cq-ios-section-label">账号</div>
                      <div className="cq-ios-group">
                        <button type="button" className="cq-ios-row is-action is-danger" onClick={handleLogoutClick}>
                          <span className="cq-ios-icon is-red"><LogoutOutlined /></span>
                          <span className="cq-ios-label">退出登录</span>
                          <RightOutlined className="cq-ios-arrow" />
                        </button>
                      </div>
                    </>
                  )}
                </>
              )}

              {section === 'privacy' && (
                <>
                  {privacyLoading ? (
                    <div className="cq-ios-empty"><Spin description="正在加载隐私与协议…" /></div>
                  ) : privacyError ? (
                    <div className="cq-ios-empty">
                      <div>{privacyError}</div>
                      <Button size="small" onClick={() => void loadPrivacy()}>重试</Button>
                    </div>
                  ) : (
                    <>
                      <div className="cq-ios-section-label">协议文档（当前生效版本）</div>
                      <div className="cq-ios-group">
                        {PRIVACY_DOCS.map((entry) => {
                          const doc = privacyDocs[entry.type] || null
                          const accepted = latestConsentByType[entry.type]
                          const isAccepted = Boolean(doc && accepted && accepted.doc_version === doc.version)
                          return (
                            <button
                              key={entry.type}
                              type="button"
                              className="cq-ios-row is-action"
                              disabled={!doc}
                              onClick={() => setDocModal({ open: true, docType: entry.type, title: entry.label, allowAccept: true })}
                            >
                              <span className="cq-ios-icon is-purple"><FileTextOutlined /></span>
                              <div className="cq-ios-row-main">
                                <span className="cq-ios-label">{doc?.title || entry.label}</span>
                                <span className="cq-ios-sublabel">
                                  {doc
                                    ? `${doc.version} · 生效 ${formatTime(doc.effective_at)}${isAccepted ? ' · 已接受当前版本' : ' · 待接受'}`
                                    : '协议文本暂未开通（运营端尚未发布当前生效版本）'}
                                </span>
                              </div>
                              <RightOutlined className="cq-ios-arrow" />
                            </button>
                          )
                        })}
                      </div>

                      <div className="cq-ios-section-label">设备信息与设备管理</div>
                      <div className="cq-ios-group">
                        <button
                          type="button"
                          className="cq-ios-row is-action"
                          disabled={!deviceNotice}
                          onClick={() => setDocModal({ open: true, docType: DEVICE_NOTICE.type, title: DEVICE_NOTICE.label, allowAccept: true })}
                        >
                          <span className="cq-ios-icon is-blue"><LockOutlined /></span>
                          <div className="cq-ios-row-main">
                            <span className="cq-ios-label">{deviceNotice?.title || DEVICE_NOTICE.label}</span>
                            <span className="cq-ios-sublabel">
                              {deviceNotice
                                ? `${deviceNotice.version} · ${latestConsentByType[DEVICE_NOTICE.type]?.doc_version === deviceNotice.version ? '已同意当前版本' : '待同意'} · 仅采集最小必要字段`
                                : '设备信息采集告知暂未开通；未同意前不采集非必要设备信息'}
                            </span>
                          </div>
                          <RightOutlined className="cq-ios-arrow" />
                        </button>
                      </div>

                      <div className="cq-ios-section-label">我的设备</div>
                      <div className="cq-ios-group">
                        {devices.length === 0 ? (
                          <div className="cq-ios-row">
                            <span className="cq-ios-icon is-gray"><DesktopOutlined /></span>
                            <div className="cq-ios-row-main">
                              <span className="cq-ios-label">暂无设备记录</span>
                              <span className="cq-ios-sublabel">同意设备告知后登记，不影响核心对话使用</span>
                            </div>
                          </div>
                        ) : devices.map((device) => (
                          <div className="cq-ios-row" key={device.device_id}>
                            <span className="cq-ios-icon is-gray"><DesktopOutlined /></span>
                            <div className="cq-ios-row-main">
                              <span className="cq-ios-label">
                                {device.device_label || (device.client_type === 'miniapp' ? '微信小程序' : '网页浏览器')}
                              </span>
                              <span className="cq-ios-sublabel">
                                最近活跃：{formatTime(device.last_seen_at)}
                                {device.app_version ? ` · 客户端 ${device.app_version}` : ''}
                              </span>
                            </div>
                            <button type="button" className="cq-ios-danger-link" onClick={() => removeDevice(device)}>
                              移除
                            </button>
                          </div>
                        ))}
                      </div>

                      <div className="cq-ios-section-label">我的接受记录</div>
                      <div className="cq-ios-group">
                        {consents.length === 0 ? (
                          <div className="cq-ios-row">
                            <span className="cq-ios-icon is-gray"><FileTextOutlined /></span>
                            <span className="cq-ios-label">暂无接受记录</span>
                          </div>
                        ) : consents.map((item) => (
                          <div className="cq-ios-row" key={item.consent_id}>
                            <span className="cq-ios-icon is-purple"><FileTextOutlined /></span>
                            <div className="cq-ios-row-main">
                              <span className="cq-ios-label">
                                {[...PRIVACY_DOCS, DEVICE_NOTICE].find((doc) => doc.type === item.doc_type)?.label || item.doc_type}
                                <span className="cq-ios-badge">{item.doc_version}</span>
                              </span>
                              <span className="cq-ios-sublabel">
                                接受时间：{formatTime(item.accepted_at)} · {item.client_type === 'miniapp' ? '小程序' : '网页'}
                              </span>
                            </div>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </>
              )}

              {section === 'devices' && (
                <>
                  <div className="cq-ios-section-label">登录设备</div>
                  {loading ? (
                    <div className="cq-ios-empty"><Spin /></div>
                  ) : error ? (
                    <div className="cq-ios-empty">
                      <div>{error}</div>
                      <Button size="small" onClick={() => void loadSessions()}>重试</Button>
                    </div>
                  ) : (
                    <div className="cq-ios-group">
                      {sessions.length === 0 ? (
                        <div className="cq-ios-row">
                          <span className="cq-ios-icon is-gray"><DesktopOutlined /></span>
                          <span className="cq-ios-label">暂无登录设备记录</span>
                        </div>
                      ) : sessions.map((session) => (
                        <div className="cq-ios-row" key={session.id}>
                          <span className="cq-ios-icon is-blue">
                            {session.device_type === 'mobile' || session.device_type === 'tablet'
                              ? <MobileOutlined />
                              : <DesktopOutlined />}
                          </span>
                          <div className="cq-ios-row-main">
                            <span className="cq-ios-label">
                              {session.device_label || (session.client_type === 'miniapp' ? '微信小程序' : '网页浏览器')}
                              {session.current && <span className="cq-ios-badge is-success">当前设备</span>}
                            </span>
                            <span className="cq-ios-sublabel">
                              最近活跃：{formatTime(session.last_seen_at)} · 登录时间：{formatTime(session.created_at)}
                            </span>
                          </div>
                          <button
                            type="button"
                            className="cq-ios-danger-link"
                            disabled={busy}
                            onClick={() => revoke(session)}
                          >
                            退出
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                  <div className="cq-ios-section-label">操作</div>
                  <div className="cq-ios-group">
                    <button
                      type="button"
                      className="cq-ios-row is-action is-danger"
                      disabled={busy || sessions.length <= 1}
                      onClick={revokeOthers}
                    >
                      <span className="cq-ios-icon is-red"><LogoutOutlined /></span>
                      <span className="cq-ios-label">退出其他全部设备</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                  </div>
                  <p className="cq-ios-footnote">同一设备重新登录会自动替换旧会话；退出设备后该设备需重新登录。</p>
                </>
              )}

              {section === 'about' && (
                <>
                  <div className="cq-ios-section-label">产品信息</div>
                  <div className="cq-ios-group">
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-blue"><GlobalOutlined /></span>
                      <span className="cq-ios-label">产品</span>
                      <span className="cq-ios-value">知题 AI · 教育行业专用 AI 学习助手</span>
                    </div>
                    <div className="cq-ios-row">
                      <span className="cq-ios-icon is-gray"><InfoCircleOutlined /></span>
                      <span className="cq-ios-label">版本</span>
                      <span className="cq-ios-value">Web 0.1.0</span>
                    </div>
                  </div>
                  <div className="cq-ios-section-label">协议与说明（当前生效版本）</div>
                  <div className="cq-ios-group">
                    {PRIVACY_DOCS.map((entry) => (
                      <button
                        key={entry.type}
                        type="button"
                        className="cq-ios-row is-action"
                        onClick={() => setDocModal({ open: true, docType: entry.type, title: entry.label })}
                      >
                        <span className="cq-ios-icon is-purple"><FileTextOutlined /></span>
                        <span className="cq-ios-label">{entry.label}</span>
                        <RightOutlined className="cq-ios-arrow" />
                      </button>
                    ))}
                    <button
                      type="button"
                      className="cq-ios-row is-action"
                      onClick={() => setDocModal({ open: true, docType: DEVICE_NOTICE.type, title: DEVICE_NOTICE.label })}
                    >
                      <span className="cq-ios-icon is-blue"><LockOutlined /></span>
                      <span className="cq-ios-label">{DEVICE_NOTICE.label}</span>
                      <RightOutlined className="cq-ios-arrow" />
                    </button>
                  </div>
                  <p className="cq-ios-footnote">
                    网页端与小程序共用统一账号、个人工作区与年级绑定；协议文本以服务端当前生效版本为准，未发布时显示「暂未开通」，不展示占位文本。
                  </p>
                  <p className="cq-ios-footnote">
                    数据保留边界：删除项目/对话/文件与注销账号仅清理消费端自身数据；Core 执行数据按现有机制保留，不承诺彻底删除或全链路清除。
                  </p>
                </>
              )}
            </div>
          </section>
        </div>
      </Modal>

      <ReauthModal
        open={reauth.open}
        user={user}
        actionTitle={reauth.title}
        onCancel={() => setReauth({ open: false, title: '安全验证', handler: null })}
        onSuccess={async (token) => {
          const handler = reauth.handler
          if (handler) await handler(token)
          setReauth({ open: false, title: '安全验证', handler: null })
        }}
      />

      <Modal
        open={passwordModal}
        title={user.password_usable ? '修改登录密码' : '设置登录密码'}
        onCancel={() => { setPasswordModal(false); setPendingToken(''); setPassword(''); setConfirmPassword('') }}
        onOk={() => void submitPassword()}
        okText="保存密码"
        cancelText="取消"
        destroyOnHidden
      >
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-new-password">新密码（至少 6 位）</label>
          <input
            id="cq-new-password"
            className="cq-privacy-input"
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="new-password"
            maxLength={128}
          />
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-new-password2">确认新密码</label>
          <input
            id="cq-new-password2"
            className="cq-privacy-input"
            type="password"
            value={confirmPassword}
            onChange={(event) => setConfirmPassword(event.target.value)}
            autoComplete="new-password"
            maxLength={128}
          />
        </div>
      </Modal>

      <Modal
        open={phoneModal}
        title="换绑手机号"
        onCancel={() => { setPhoneModal(false); setPendingToken('') }}
        onOk={() => void submitPhoneChange()}
        okText="确认换绑"
        cancelText="取消"
        destroyOnHidden
      >
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-new-phone">新手机号</label>
          <input
            id="cq-new-phone"
            className="cq-privacy-input"
            value={newPhone}
            onChange={(event) => setNewPhone(event.target.value)}
            placeholder="请输入新手机号"
            inputMode="tel"
            maxLength={11}
          />
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-new-phone-code">新手机号验证码</label>
          <div className="cq-row">
            <input
              id="cq-new-phone-code"
              className="cq-privacy-input"
              value={phoneCode}
              onChange={(event) => setPhoneCode(event.target.value)}
              placeholder="6 位验证码"
              inputMode="numeric"
              maxLength={6}
              style={{ flex: 1 }}
            />
            <Button onClick={() => void sendChangePhoneCode()} loading={phoneSending} disabled={phoneCooldown > 0}>
              {phoneCooldown > 0 ? `${phoneCooldown}s` : '获取验证码'}
            </Button>
          </div>
          {phoneDevCode && (
            <p className="cq-login-hint" style={{ textAlign: 'left' }}>
              开发模式回显验证码：<strong>{phoneDevCode}</strong>
            </p>
          )}
        </div>
      </Modal>

      <Modal
        open={deleteModal}
        title="注销账号"
        onCancel={() => setDeleteModal(false)}
        onOk={confirmDeleteAccount}
        okText="继续并二次验证"
        okButtonProps={{ danger: true }}
        cancelText="取消"
        destroyOnHidden
      >
        <p className="cq-card-desc">
          注销申请提交后进入 30 天冷静期（具体天数以服务端配置为准），期间账号将限制新业务并可重新登录撤销；
          冷静期满后消费端个人数据将按规则清理，Core 执行数据与财务/审计必要记录按现有机制保留，
          不承诺彻底删除。确认后需完成二次验证。
        </p>
      </Modal>

      <PrivacyDocModal
        open={docModal.open}
        docType={docModal.docType}
        title={docModalEntry?.label || docModal.title}
        acceptedVersion={acceptedVersion}
        onClose={() => setDocModal({ open: false, docType: '', title: '' })}
        onAccept={
          docModal.allowAccept && modalHasDoc
            ? async (doc) => {
                await acceptPrivacyDoc(doc)
                if (doc.doc_type === DEVICE_NOTICE.type) {
                  await registerCurrentDevice(doc.version)
                  await loadPrivacy()
                }
              }
            : undefined
        }
      />
    </>
  )
}
