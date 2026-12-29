import { useEffect, useState } from 'react'
import { App, Button, Modal, Select, Spin } from 'antd'
import {
  CloseOutlined,
  CrownFilled,
  EditOutlined,
  PhoneOutlined,
  StarOutlined,
  UserOutlined,
  WechatOutlined,
} from '@ant-design/icons'
import { api } from '../api'
import type { AuthUser, BillingBalance, BillingMember, ConsumerProfile } from '../types'
import { formatCredits } from '../billingFormat'
import { navigate } from '../router'

export default function ProfileModal({
  open,
  onClose,
  user,
  onUserChange,
}: {
  open: boolean
  onClose: () => void
  user: AuthUser
  onUserChange: (user: AuthUser) => void
}) {
  const { message } = App.useApp()
  const [profile, setProfile] = useState<ConsumerProfile | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [grade, setGrade] = useState<string | undefined>(undefined)
  const [saving, setSaving] = useState(false)
  const [balance, setBalance] = useState<BillingBalance | null>(null)
  const [member, setMember] = useState<BillingMember | null>(null)

  async function load() {
    setLoading(true)
    setError('')
    setBalance(null)
    setMember(null)
    try {
      const result = await api.consumerProfile()
      setProfile(result)
      setGrade(result.grade || undefined)
    } catch (caught) {
      setError((caught as Error).message || '个人资料加载失败')
    } finally {
      setLoading(false)
    }
    // 积分与会员来自真实计费接口；off/未开通时忽略，界面显示「暂未开通」
    try {
      const b = await api.billingBalance()
      if (b.enabled) setBalance(b)
    } catch {
      // 计费未开通不阻断个人资料展示
    }
    try {
      const m = await api.billingMember()
      if (m.enabled) setMember(m)
    } catch {
      // 会员能力未开通不阻断个人资料展示
    }
  }

  useEffect(() => {
    if (!open) return
    void load()
  }, [open])

  async function saveGrade() {
    if (!grade) {
      message.warning('请选择年级')
      return
    }
    if (grade === profile?.grade) {
      message.info('年级未变化')
      return
    }
    setSaving(true)
    try {
      const result = await api.updateConsumerProfile(grade)
      setProfile(result.profile)
      onUserChange({
        ...user,
        grade: result.profile.grade,
        grade_label: result.profile.grade_label,
        grade_bound: true,
      })
      message.success('年级已更新')
    } catch (caught) {
      message.error((caught as Error).message || '保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  const displayName = profile?.display_name || user.display_name || user.username
  const initial = displayName.slice(0, 1).toUpperCase()
  const gradeLabel = profile?.grade_label || user.grade_label || ''
  const gradeOptions = (profile?.grade_options || []).map((item) => ({
    value: item.value,
    label: item.label,
  }))
  const points = profile?.points
  const pointsValue = balance
    ? Number(balance.balance_micro ?? 0) / 1_000_000
    : (typeof points === 'number' && Number.isFinite(points) ? points : null)
  const isMember = member ? Boolean(member.is_member) : Boolean(profile?.is_member)
  const memberLabel = profile?.member_label || '会员'
  const memberExpires = member?.expires_at || ''

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      closable={false}
      width={580}
      centered
      maskClosable
      keyboard
      className="cq-profile-modal"
      classNames={{ mask: 'cq-profile-mask', container: 'cq-profile-container' }}
      destroyOnHidden
    >
      <div className="cq-profile-shell">
        <header className="cq-profile-header">
          <h2 className="cq-profile-title">个人资料</h2>
          <button type="button" className="cq-profile-close" title="收起个人资料" aria-label="收起个人资料" onClick={onClose}>
            <CloseOutlined />
            <span>收起</span>
          </button>
        </header>

        <div className="cq-profile-content">
          {loading ? (
            <div className="cq-ios-empty"><Spin description="正在加载个人资料…" /></div>
          ) : error ? (
            <div className="cq-ios-empty">
              <div>{error}</div>
              <Button size="small" onClick={() => void load()}>重试</Button>
            </div>
          ) : (
            <>
              <div className="cq-profile-hero">
                <span className="cq-profile-avatar">{initial}</span>
                <div className="cq-profile-hero-main">
                  <div className="cq-profile-hero-name-row">
                    <span className="cq-profile-hero-name" title={displayName}>{displayName}</span>
                    {isMember && (
                      <span className="cq-profile-member-badge">
                        <CrownFilled />
                        {memberLabel}
                      </span>
                    )}
                  </div>
                  <span className="cq-profile-hero-sub">
                    {user.masked_phone || profile?.username || user.username}
                  </span>
                </div>
              </div>

              <div className="cq-ios-section-label">基础资料</div>
              <div className="cq-ios-group">
                <div className="cq-ios-row">
                  <span className="cq-ios-icon is-blue"><UserOutlined /></span>
                  <span className="cq-ios-label">用户名</span>
                  <span className="cq-ios-value">{profile?.username || user.username}</span>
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
              </div>

              <div className="cq-ios-section-label">积分与权益</div>
              <div className="cq-profile-points-card">
                <div className="cq-profile-points-head">
                  <span className="cq-ios-icon is-orange"><StarOutlined /></span>
                  <div>
                    <div className="cq-profile-points-title">可用积分</div>
                    <div className="cq-profile-points-hint">
                      {balance
                        ? `当前余额（可用 ${formatCredits(balance.available_micro)} · 冻结 ${formatCredits(balance.frozen_micro)}）`
                        : pointsValue !== null
                          ? '当前账户可用积分余额'
                          : '积分账户与计费能力上线后展示余额'}
                    </div>
                  </div>
                </div>
                <div className={`cq-profile-points-value${pointsValue !== null ? '' : ' is-muted'}`}>
                  {pointsValue !== null ? pointsValue.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : '暂未开通'}
                </div>
                <div style={{ marginTop: 10, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <Button
                    size="small"
                    type="primary"
                    onClick={() => {
                      onClose()
                      navigate('/billing')
                    }}
                  >
                    查看明细 / 充值
                  </Button>
                  {member?.enabled && (
                    <span className="cq-muted">
                      {isMember
                        ? `会员到期：${memberExpires ? new Date(memberExpires).toLocaleString('zh-CN', { hour12: false }) : '—'}`
                        : '当前为普通用户'}
                    </span>
                  )}
                </div>
              </div>

              <div className="cq-ios-section-label">年级绑定</div>
              <div className="cq-ios-group">
                <div className="cq-ios-row cq-profile-grade-row">
                  <span className="cq-ios-icon is-purple"><EditOutlined /></span>
                  <span className="cq-ios-label">当前年级</span>
                  <Select
                    size="small"
                    className="cq-profile-grade-select"
                    value={grade}
                    onChange={(value) => setGrade(value)}
                    placeholder="请选择年级"
                    options={gradeOptions}
                  />
                  <Button
                    size="small"
                    type="primary"
                    loading={saving}
                    disabled={!grade || grade === profile?.grade}
                    onClick={() => void saveGrade()}
                  >
                    保存
                  </Button>
                </div>
              </div>

              <p className="cq-ios-footnote">
                个人资料与年级绑定在 Web 与小程序间共用同一账号{gradeLabel ? ` · 当前 ${gradeLabel}` : ''}。
              </p>
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}
