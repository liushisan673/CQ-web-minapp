import { useEffect, useState } from 'react'
import { App, Button, Select } from 'antd'
import { api } from '../api'
import type { AuthUser, ConsumerProfile, GradeOption } from '../types'

/** 首次登录未绑定年级时的必选门：必须选择年级后才能进入知题 AI。 */
export default function GradeGate({
  user,
  onDone,
  onLogout,
}: {
  user: AuthUser
  onDone: (user: AuthUser) => void
  onLogout: () => void
}) {
  const { message } = App.useApp()
  const [profile, setProfile] = useState<ConsumerProfile | null>(null)
  const [grades, setGrades] = useState<GradeOption[]>([])
  const [grade, setGrade] = useState<string | undefined>(undefined)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    void (async () => {
      setLoading(true)
      setError('')
      try {
        const result = await api.consumerProfile()
        if (cancelled) return
        setProfile(result)
        setGrades(result.grade_options || [])
        if (result.grade) setGrade(result.grade)
      } catch (caught) {
        if (!cancelled) setError((caught as Error).message || '个人资料加载失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  async function save() {
    if (!grade) {
      message.warning('请选择年级')
      return
    }
    setSaving(true)
    try {
      const result = await api.updateConsumerProfile(grade)
      message.success('年级已绑定')
      onDone({
        ...user,
        grade: result.profile.grade,
        grade_label: result.profile.grade_label,
        grade_bound: true,
      })
    } catch (caught) {
      message.error((caught as Error).message || '保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="cq-gate-page">
      <div className="cq-gate-card">
        <div className="cq-login-card-head">
          <span className="cq-login-brand-mark">知</span>
          <h2 className="cq-login-brand-name">知题 AI</h2>
        </div>
        <h3 className="cq-gate-title">先选择你的年级</h3>
        <p className="cq-gate-desc">
          年级用于匹配对应的学习内容、题目难度与讲解方式。绑定后可在「我的」页面随时修改。
        </p>
        {error ? (
          <div className="cq-login-error" role="alert">{error}</div>
        ) : (
          <div className="cq-login-field">
            <label className="cq-login-label" htmlFor="cq-gate-grade">
              当前年级{profile?.display_name ? `（${profile.display_name}）` : ''}
            </label>
            <Select
              id="cq-gate-grade"
              style={{ width: '100%' }}
              size="large"
              showSearch
              optionFilterProp="label"
              loading={loading}
              value={grade}
              onChange={(value) => setGrade(value)}
              placeholder="请选择年级"
              options={grades.map((item) => ({ value: item.value, label: item.label }))}
            />
          </div>
        )}
        <div className="cq-row-between" style={{ marginTop: 16 }}>
          <Button type="text" onClick={onLogout}>退出登录</Button>
          <Button type="primary" loading={saving} disabled={loading || Boolean(error)} onClick={() => void save()}>
            完成并进入
          </Button>
        </div>
      </div>
    </div>
  )
}
