import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, Table, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { opsAuthApi } from '../api/opsAuth'
import { isBackendUnavailableError } from '../api/client'
import type { OpsSessionInfo } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import ModuleUnavailableNotice from '../components/common/ModuleUnavailableNotice'
import { formatDateTime } from '../utils/format'
import { BILLING_MODE_MAP, statusLabel } from '../utils/statusMaps'

type PasswordForm = {
  current_password: string
  new_password: string
  confirm_password: string
}

export default function SettingsPage() {
  const { user, devMode, systemStatus, systemStatusError } = useAuth()
  const [sessions, setSessions] = useState<OpsSessionInfo[]>([])
  const [sessionsError, setSessionsError] = useState<unknown>(null)
  const [sessionsLoading, setSessionsLoading] = useState(!devMode)
  const [passwordSaving, setPasswordSaving] = useState(false)
  const [passwordMessage, setPasswordMessage] = useState<string | null>(null)
  const [passwordError, setPasswordError] = useState<string | null>(null)
  const [passwordUnavailable, setPasswordUnavailable] = useState(false)

  const loadSessions = useCallback(async () => {
    if (devMode) {
      setSessionsLoading(false)
      return
    }
    setSessionsLoading(true)
    setSessionsError(null)
    try {
      const response = await opsAuthApi.sessions()
      const items = Array.isArray(response) ? response : (response.items ?? [])
      setSessions(items)
    } catch (err) {
      setSessions([])
      setSessionsError(err)
    } finally {
      setSessionsLoading(false)
    }
  }, [devMode])

  useEffect(() => {
    void loadSessions()
  }, [loadSessions])

  async function handleChangePassword(values: PasswordForm) {
    setPasswordSaving(true)
    setPasswordMessage(null)
    setPasswordError(null)
    setPasswordUnavailable(false)
    try {
      await opsAuthApi.changePassword({
        current_password: values.current_password,
        new_password: values.new_password,
      })
      setPasswordMessage('密码已修改，请使用新密码重新登录')
    } catch (err) {
      if (isBackendUnavailableError(err)) {
        setPasswordUnavailable(true)
        setPasswordError('修改密码接口暂未开通（依赖 /api/ops/auth/password）')
      } else {
        setPasswordError(err instanceof Error ? err.message : '修改密码失败')
      }
    } finally {
      setPasswordSaving(false)
    }
  }

  async function revokeOtherSessions() {
    try {
      await opsAuthApi.revokeOtherSessions()
      await loadSessions()
    } catch (err) {
      setSessionsError(err)
    }
  }

  const sessionsErrorMessage =
    sessionsError instanceof Error ? sessionsError.message : '会话列表不可用'

  const sessionColumns: ColumnsType<OpsSessionInfo> = [
    { title: '会话 ID', dataIndex: 'session_id', key: 'session_id', ellipsis: true },
    { title: 'IP', dataIndex: 'ip', key: 'ip', render: (value?: string) => value || '—' },
    {
      title: '客户端',
      dataIndex: 'user_agent',
      key: 'user_agent',
      ellipsis: true,
      render: (value?: string) => value || '—',
    },
    {
      title: '最近活跃',
      dataIndex: 'last_seen_at',
      key: 'last_seen_at',
      render: (value?: string) => formatDateTime(value),
    },
    {
      title: '到期时间',
      dataIndex: 'expires_at',
      key: 'expires_at',
      render: (value?: string) => formatDateTime(value),
    },
  ]

  return (
    <div className="cq-ops-page">
      <Card title="当前账号">
        <div className="cq-ops-stack">
          <div className="cq-ops-row">
            <Tag color="blue">{user?.display_name || user?.username || '—'}</Tag>
            {user?.role_label && <Tag>{user.role_label}</Tag>}
            {user?.status && <Tag>{user.status}</Tag>}
            {devMode && <Tag color="orange">本地开发身份 · 只读壳</Tag>}
            {user?.must_change_password && <Tag color="red">需要修改初始密码</Tag>}
          </div>
          <div className="cq-ops-muted">
            账号：{user?.username || '—'}
            {user?.department_name ? ` · 部门：${user.department_name}` : ''}
            {user?.account_id ? ` · ID：${user.account_id}` : ''}
          </div>
        </div>
      </Card>

      <Card title="修改密码">
        {devMode ? (
          <Alert
            type="info"
            showIcon
            title="本地开发只读壳不开放修改密码"
            description="接入运营后端独立身份接口后可在此修改密码。"
          />
        ) : (
          <div className="cq-ops-stack">
            {passwordMessage && <Alert type="success" showIcon title={passwordMessage} />}
            {passwordError && <Alert type="error" showIcon title={passwordError} />}
            {passwordUnavailable && (
              <ModuleUnavailableNotice
                title="修改密码暂未开通"
                apiDeps={['POST /api/ops/auth/password']}
              />
            )}
            <Form<PasswordForm>
              layout="vertical"
              requiredMark={false}
              onFinish={(values) => void handleChangePassword(values)}
              style={{ maxWidth: 420 }}
            >
              <Form.Item
                label="当前密码"
                name="current_password"
                rules={[{ required: true, message: '请输入当前密码' }]}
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
                <Button type="primary" htmlType="submit" loading={passwordSaving}>
                  修改密码
                </Button>
              </Form.Item>
            </Form>
          </div>
        )}
      </Card>

      <Card
        title="登录设备"
        extra={
          !devMode && sessions.length > 0 ? (
            <Button size="small" onClick={() => void revokeOtherSessions()}>
              退出其他设备
            </Button>
          ) : undefined
        }
      >
        {devMode ? (
          <Alert
            type="info"
            showIcon
            title="本地开发只读壳未连接运营后端"
            description="登录设备会话依赖 GET /api/ops/auth/sessions。"
          />
        ) : sessionsError ? (
          <div className="cq-ops-stack">
            {isBackendUnavailableError(sessionsError) ? (
              <ModuleUnavailableNotice
                title="登录设备暂未开通"
                apiDeps={[
                  'GET /api/ops/auth/sessions',
                  'DELETE /api/ops/auth/sessions/{id}',
                  'POST /api/ops/auth/sessions/revoke-others',
                ]}
                description={sessionsErrorMessage}
              />
            ) : (
              <Alert type="error" showIcon title={sessionsErrorMessage} />
            )}
            <div>
              <Button size="small" onClick={() => void loadSessions()}>
                重试
              </Button>
            </div>
          </div>
        ) : (
          <Table<OpsSessionInfo>
            size="small"
            rowKey="session_id"
            loading={sessionsLoading}
            columns={sessionColumns}
            dataSource={sessions}
            pagination={false}
            locale={{ emptyText: '暂无登录设备记录' }}
          />
        )}
      </Card>

      <Card title="系统状态（只读）">
        {devMode ? (
          <Alert
            type="info"
            showIcon
            title="本地开发只读壳未连接运营后端"
            description="系统状态与计费模式依赖 GET /api/ops/system/status。"
          />
        ) : systemStatus ? (
          <div className="cq-ops-row">
            <Tag color="blue">
              计费模式：{statusLabel(BILLING_MODE_MAP, systemStatus.billing_mode)}
            </Tag>
            {systemStatus.version && <Tag>版本 {systemStatus.version}</Tag>}
            {systemStatus.migration_version && (
              <Tag>迁移版本 {systemStatus.migration_version}</Tag>
            )}
          </div>
        ) : (
          <Alert
            type="info"
            showIcon
            title="系统状态接口暂未开通"
            description={systemStatusError ?? '依赖 GET /api/ops/system/status'}
          />
        )}
      </Card>
    </div>
  )
}
