import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Alert, App, Button, Descriptions, Space, Table, Tabs, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  usersApi,
  type CleanupJob,
  type ImpactPreview,
  type UserAuditItem,
  type UserDetail,
  type UserDevice,
  type UserLoginRecord,
} from '../../api/users'
import { useAuth } from '../../auth/AuthContext'
import ConfirmDangerModal from '../../components/sensitive/ConfirmDangerModal'
import EmptyState from '../../components/common/EmptyState'
import ErrorState from '../../components/common/ErrorState'
import StatCard from '../../components/common/StatCard'
import { navigate } from '../../router/hash'
import {
  formatCentsToYuan,
  formatCredits,
  formatDateTime,
  formatDuration,
} from '../../utils/format'
import {
  CLEANUP_JOB_STATUS_MAP,
  FEEDBACK_CLIENT_MAP,
  USER_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'

type ActionKind = 'disable' | 'enable' | 'force-logout' | 'deletion' | 'erase'

const STATUS_COLOR: Record<string, string> = {
  active: 'green',
  disabled: 'red',
  pending_deletion: 'orange',
  deleted: 'default',
}

const ACTION_TITLES: Record<ActionKind, string> = {
  disable: '封禁用户',
  enable: '解封用户',
  'force-logout': '强制下线',
  deletion: '注销处理',
  erase: '删除及消费端数据清理',
}

function makeKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function impactNode(impact: ImpactPreview): ReactNode {
  const d = impact.consumer_data
  return (
    <div className="cq-ops-stack-tight">
      <div className="cq-ops-muted">影响预览（仅消费端自身数据）：</div>
      <div>
        会话 {d.sessions} · 项目 {d.projects} · 设备 {d.devices} · 通知 {d.notifications} ·
        活动事件 {d.activity_events} · 活跃会话 {d.active_sessions}
      </div>
      <div className="cq-ops-muted">{impact.note}</div>
    </div>
  )
}

export default function UserDetailPage({ userId }: { userId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.user.manage')
  const canErase = hasPerm('ops.user.erase')
  const canReadPrivacy = hasPerm('ops.privacy.read')
  const [detail, setDetail] = useState<UserDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [action, setAction] = useState<{ kind: ActionKind; key: string } | null>(null)
  const [cleanupJob, setCleanupJob] = useState<CleanupJob | null>(null)
  const [cleanupLoading, setCleanupLoading] = useState(false)

  const load = useCallback(async () => {
    if (!userId) return
    setLoading(true)
    setError(null)
    try {
      const res = await usersApi.detail(userId)
      setDetail(res)
    } catch (err) {
      setError(errorMessage(err, '用户详情加载失败'))
      setDetail(null)
    } finally {
      setLoading(false)
    }
  }, [userId])

  useEffect(() => { void load() }, [load])

  const loadCleanupJob = useCallback(async (jobId: string) => {
    setCleanupLoading(true)
    try {
      setCleanupJob(await usersApi.cleanupJob(jobId))
    } catch (err) {
      message.warning(errorMessage(err, '清理任务状态加载失败'))
    } finally {
      setCleanupLoading(false)
    }
  }, [message])

  const openAction = (kind: ActionKind) => {
    setAction({ kind, key: makeKey() })
  }

  const submitAction = async (reason: string) => {
    if (!action) return
    const options = { reason, idempotencyKey: action.key }
    try {
      if (action.kind === 'disable') {
        const res = await usersApi.disable(userId, options)
        message.success(`已封禁，吊销会话 ${res.sessions_revoked ?? 0} 个`)
      } else if (action.kind === 'enable') {
        await usersApi.enable(userId, options)
        message.success('已解封（旧会话不复用，需重新登录）')
      } else if (action.kind === 'force-logout') {
        const res = await usersApi.forceLogout(userId, options)
        message.success(`已强制下线，吊销会话 ${res.sessions_revoked ?? 0} 个`)
      } else if (action.kind === 'deletion') {
        const res = await usersApi.processDeletion(userId, options)
        message.success(res.detail || '注销处理已完成')
      } else if (action.kind === 'erase') {
        const res = await usersApi.eraseConsumerData(userId, options)
        message.success(res.note || '已创建消费端数据清理任务')
        if (res.cleanup_job_id) {
          setCleanupJob(null)
          void loadCleanupJob(res.cleanup_job_id)
        }
      }
      setAction(null)
      await load()
    } catch (err) {
      throw new Error(errorMessage(err, `${ACTION_TITLES[action.kind]}失败`))
    }
  }

  const deviceColumns: ColumnsType<UserDevice> = useMemo(() => [
    {
      title: '客户端',
      key: 'client',
      width: 110,
      render: (_, record) => statusLabel(FEEDBACK_CLIENT_MAP, record.client_type),
    },
    {
      title: '设备 / 系统',
      key: 'device',
      width: 220,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{[record.device_model, record.os_name, record.os_version].filter(Boolean).join(' · ') || '—'}</span>
          <span className="cq-ops-inline-muted">
            {[record.browser_name, record.browser_version, record.app_version].filter(Boolean).join(' · ') || '—'}
          </span>
        </div>
      ),
    },
    { title: '首次活跃', dataIndex: 'first_seen_at', key: 'first', width: 170, render: (v: string) => formatDateTime(v) },
    { title: '最近活跃', dataIndex: 'last_seen_at', key: 'last', width: 170, render: (v: string) => formatDateTime(v) },
    { title: '最近 IP（脱敏）', dataIndex: 'last_ip_masked', key: 'ip', width: 140, render: (v: string) => v || '—' },
    { title: '状态', key: 'status', width: 90, render: (_, record) => (
      <Tag color={record.status === 'active' ? 'green' : 'default'}>{record.status === 'active' ? '活跃' : record.status}</Tag>
    ) },
  ], [])

  const loginColumns: ColumnsType<UserLoginRecord> = useMemo(() => [
    { title: '登录时间', dataIndex: 'created_at', key: 'created', width: 170, render: (v: string) => formatDateTime(v) },
    { title: '客户端', key: 'client', width: 100, render: (_, r) => statusLabel(FEEDBACK_CLIENT_MAP, r.client_type) },
    { title: '设备摘要', key: 'device', width: 260, render: (_, r) => r.device_summary || r.user_agent_summary || '—' },
    { title: '最近活跃', dataIndex: 'last_seen_at', key: 'last', width: 170, render: (v: string) => formatDateTime(v) },
    {
      title: '会话状态',
      key: 'state',
      width: 180,
      render: (_, r) => r.revoked_at
        ? <Tag color="default">已下线（{r.revoked_reason || '未知'}）</Tag>
        : <Tag color="green">有效会话</Tag>,
    },
    { title: 'IP（脱敏）', dataIndex: 'ip_masked', key: 'ip', width: 110, render: (v: string) => v || '—' },
  ], [])

  const auditColumns: ColumnsType<UserAuditItem> = useMemo(() => [
    { title: '时间', dataIndex: 'created_at', key: 'time', width: 170, render: (v: string) => formatDateTime(v) },
    { title: '动作', dataIndex: 'action', key: 'action', width: 200, render: (v: string) => v },
    { title: '结果', dataIndex: 'result', key: 'result', width: 90, render: (v: string) => (
      <Tag color={v === 'success' ? 'green' : 'red'}>{v === 'success' ? '成功' : v}</Tag>
    ) },
    { title: '原因', dataIndex: 'reason', key: 'reason', width: 220, render: (v: string) => v || '—' },
    {
      title: '变更摘要',
      key: 'after',
      render: (_, r) => (
        <span className="cq-ops-inline-muted">
          {Object.entries(r.after ?? {}).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`).join('；') || '—'}
        </span>
      ),
    },
  ], [])

  if (error && !detail) {
    return (
      <div className="cq-ops-page">
        <div className="cq-ops-page-actions">
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/users')}>返回列表</Button>
        </div>
        <ErrorState title="用户详情加载失败" message={error} onRetry={() => void load()} />
      </div>
    )
  }

  if (!detail) {
    return (
      <div className="cq-ops-page">
        <EmptyState title={loading ? '正在加载用户详情…' : '暂无用户数据'} />
      </div>
    )
  }

  const coolingOff = detail.status === 'pending_deletion' && Boolean(
    detail.deletion_effective_at && new Date(detail.deletion_effective_at).getTime() > Date.now(),
  )
  const credit = detail.credit_summary
  const usage = detail.usage

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <Space>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/users')}>返回列表</Button>
            <h2>用户详情</h2>
          </Space>
          <p className="cq-ops-page-desc">
            基本账号、聚合画像、设备与登录记录（脱敏）、积分摘要与受控管理操作；不展示私人会话正文、个人文件与 Core 数据。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <Descriptions bordered column={2} size="small">
        <Descriptions.Item label="用户 UUID" span={2}>
          <span className="cq-ops-code">{detail.user_id}</span>
        </Descriptions.Item>
        <Descriptions.Item label="手机号">
          {detail.phone_full ? (
            <Space>
              <span>{detail.phone_full}</span>
              <Tag color="orange">完整手机号（已记录审计）</Tag>
            </Space>
          ) : (
            <Space>
              <span>{detail.phone_masked || '—'}</span>
              <span className="cq-ops-muted">（完整手机号需 ops.user.pii.read 权限）</span>
            </Space>
          )}
        </Descriptions.Item>
        <Descriptions.Item label="账号状态">
          <Tag color={STATUS_COLOR[detail.status] ?? 'default'}>
            {statusLabel(USER_STATUS_MAP, detail.status)}
          </Tag>
        </Descriptions.Item>
        <Descriptions.Item label="显示名 / 用户名">
          {detail.display_name || '—'} / {detail.username || '—'}
        </Descriptions.Item>
        <Descriptions.Item label="来源">{detail.source || '—'}</Descriptions.Item>
        <Descriptions.Item label="注册时间">{formatDateTime(detail.registered_at)}</Descriptions.Item>
        <Descriptions.Item label="上次登录">{formatDateTime(detail.last_login_at)}</Descriptions.Item>
        <Descriptions.Item label="微信关联（open_id）" span={1}>
          {detail.wechat_bound ? (detail.open_id_masked || '—') : '未绑定'}
        </Descriptions.Item>
        <Descriptions.Item label="微信关联（union_id）" span={1}>
          {detail.wechat_bound ? (detail.union_id_masked || '—') : '未绑定'}
        </Descriptions.Item>
        <Descriptions.Item label="微信昵称" span={1}>
          {detail.wechat_bound ? (detail.wechat_nickname || '—') : '未绑定'}
        </Descriptions.Item>
        <Descriptions.Item label="注销状态" span={1}>
          {detail.status === 'pending_deletion' ? (
            <span>
              冷静期至 {formatDateTime(detail.deletion_effective_at)}
              {coolingOff ? '（不可提前完成或撤销运营侧操作）' : '（已到期，可受控完成）'}
            </span>
          ) : detail.status === 'deleted' ? '已完成注销' : '未申请注销'}
        </Descriptions.Item>
      </Descriptions>

      <div className="cq-ops-stat-grid">
        <StatCard label="活跃天数" value={usage?.active_days ?? '—'} hint="按有有效活跃事件的自然日计" />
        <StatCard label="有效使用时长" value={usage ? formatDuration(usage.active_seconds) : '—'} hint="有效活跃事件口径，非登录减退出" />
        <StatCard label="会话数" value={usage?.session_count ?? '—'} />
        <StatCard label="消息数" value={usage?.message_count ?? '—'} />
        <StatCard label="常用客户端" value={usage?.preferred_client ? statusLabel(FEEDBACK_CLIENT_MAP, usage.preferred_client) : '—'} />
      </div>

      <div className="cq-ops-stack">
        <div className="cq-ops-section-title">积分摘要（只读）</div>
        {credit?.available ? (
          <div className="cq-ops-stat-grid">
            <StatCard label="可用积分" value={formatCredits(credit.data?.available_micro)} />
            <StatCard label="冻结积分" value={formatCredits(credit.data?.frozen_micro)} />
            <StatCard label="累计充值" value={formatCentsToYuan(credit.data?.recharge_cents)} hint="T+1 聚合" />
            <StatCard label="累计退款" value={formatCentsToYuan(credit.data?.refund_cents)} hint="T+1 聚合" />
            <StatCard label="累计消费" value={formatCredits(credit.data?.credits_consumed_micro)} hint="T+1 聚合" />
          </div>
        ) : (
          <Alert type="info" showIcon title={credit?.reason || '依赖计费/未开通'} />
        )}
      </div>

      <div className="cq-ops-stack">
        <div className="cq-ops-section-title">账号安全与管理操作</div>
        <div className="cq-ops-row">
          {canManage && detail.status === 'active' && (
            <Button danger onClick={() => openAction('disable')}>封禁</Button>
          )}
          {canManage && detail.status === 'disabled' && (
            <Button onClick={() => openAction('enable')}>解封</Button>
          )}
          {canManage && detail.status !== 'deleted' && (
            <Button onClick={() => openAction('force-logout')}>强制下线</Button>
          )}
          {canManage && detail.status === 'pending_deletion' && (
            <Button
              disabled={coolingOff}
              onClick={() => openAction('deletion')}
              title={coolingOff ? '注销冷静期内不可提前完成' : undefined}
            >
              注销处理（期满受控完成）
            </Button>
          )}
          {canErase && detail.status !== 'deleted' && (
            <Button danger onClick={() => openAction('erase')}>删除及消费端数据清理</Button>
          )}
          {!canManage && !canErase && (
            <span className="cq-ops-muted">当前账号缺少 ops.user.manage / ops.user.erase 权限，仅可只读查看。</span>
          )}
        </div>
        <div className="cq-ops-muted">
          所有操作需必填原因、二次确认，敏感操作由系统触发再验证（reauth），幂等重放不重复执行并写入操作审计；
          消费端数据清理只创建 cleanup_job:consumer_erase，只清消费端数据，不触达 Core/审计/财务，不承诺全链路彻底删除。
        </div>
        {detail.impact && (
          <Alert type="warning" showIcon title="消费端数据影响预览" description={impactNode(detail.impact)} />
        )}
      </div>

      {cleanupJob && (
        <div className="cq-ops-stack">
          <div className="cq-ops-section-title">
            清理任务 {cleanupJob.job_id}（{statusLabel(CLEANUP_JOB_STATUS_MAP, cleanupJob.status)}）
            <Button
              size="small"
              loading={cleanupLoading}
              style={{ marginLeft: 12 }}
              onClick={() => void loadCleanupJob(cleanupJob.job_id)}
            >
              刷新任务状态
            </Button>
          </div>
          <Table
            rowKey={(row) => `${row.step_no}`}
            size="small"
            pagination={false}
            dataSource={cleanupJob.steps}
            columns={[
              { title: '步骤', dataIndex: 'step_no', width: 70 },
              { title: '名称', dataIndex: 'name' },
              {
                title: '状态',
                key: 'status',
                width: 110,
                render: (_: unknown, row) => (
                  <Tag color={row.status === 'succeeded' ? 'green' : row.status === 'failed' ? 'red' : 'default'}>
                    {row.status}
                  </Tag>
                ),
              },
              { title: '说明', dataIndex: 'detail', render: (v: string) => v || '—' },
            ]}
          />
        </div>
      )}

      <Tabs
        items={[
          {
            key: 'devices',
            label: '设备（脱敏）',
            children: (
              <DeviceTable userId={userId} columns={deviceColumns} />
            ),
          },
          {
            key: 'login',
            label: '登录记录',
            children: <LoginTable userId={userId} columns={loginColumns} />,
          },
          {
            key: 'privacy',
            label: '隐私协议接受记录',
            children: canReadPrivacy ? (
              detail.privacy_consents && detail.privacy_consents.length > 0 ? (
                <Table
                  rowKey={(row) => `${row.doc_type}-${row.doc_version}`}
                  size="small"
                  pagination={false}
                  dataSource={detail.privacy_consents}
                  columns={[
                    { title: '文档类型', dataIndex: 'doc_type' },
                    { title: '版本', dataIndex: 'doc_version' },
                    { title: '客户端', key: 'client', render: (_, row) => statusLabel(FEEDBACK_CLIENT_MAP, row.client_type) },
                    { title: '接受时间', dataIndex: 'accepted_at', render: (v: string) => formatDateTime(v) },
                  ]}
                />
              ) : <EmptyState title="暂无协议接受记录" />
            ) : (
              <Alert type="info" showIcon title="隐私协议接受记录需 ops.privacy.read 权限" />
            ),
          },
          {
            key: 'audit',
            label: '操作记录',
            children: <AuditTable userId={userId} columns={auditColumns} />,
          },
        ]}
      />

      <ConfirmDangerModal
        open={Boolean(action)}
        title={action ? ACTION_TITLES[action.kind] : ''}
        description={
          action?.kind === 'erase'
            ? '将创建 cleanup_job:consumer_erase，只清理该用户消费端自身数据（会话展示记录/消息、项目/文件、设备关联、通知/阅读状态、活动明细等）；不修改/删除 Core 执行数据、审计与财务账务，不承诺全链路彻底删除。'
            : action?.kind === 'deletion'
              ? '仅当注销冷静期已满时可受控完成；冷静期内或未申请注销时后端将拒绝，不绕过冷静期或撤销规则。'
              : action?.kind === 'disable'
                ? '封禁后该账号无法登录并被吊销全部 Web/小程序会话；不会修改财务与审计数据，可在本页解封。'
                : action?.kind === 'enable'
                  ? '解封后恢复登录；旧会话不复用，需重新登录。'
                  : '将吊销该用户全部 Web/小程序会话（含小程序 Refresh），不删除用户数据。'
        }
        impact={detail.impact ? impactNode(detail.impact) : undefined}
        danger={action?.kind === 'disable' || action?.kind === 'erase' || action?.kind === 'deletion'}
        confirmText={action?.kind === 'erase' ? '确认创建清理任务' : '确认执行'}
        onCancel={() => setAction(null)}
        onConfirm={submitAction}
      />
    </div>
  )
}

function DeviceTable({ userId, columns }: { userId: string; columns: ColumnsType<UserDevice> }) {
  const [items, setItems] = useState<UserDevice[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await usersApi.devices(userId)
      setItems(res.items ?? [])
    } catch (err) {
      setError(errorMessage(err, '设备列表加载失败'))
      setItems([])
    } finally {
      setLoading(false)
    }
  }, [userId])
  useEffect(() => { void load() }, [load])
  if (error) return <ErrorState title="设备加载失败" message={error} onRetry={() => void load()} />
  return (
    <Table<UserDevice>
      rowKey="device_id"
      size="small"
      loading={loading}
      columns={columns}
      dataSource={items}
      scroll={{ x: 1000 }}
      pagination={false}
      locale={{ emptyText: <EmptyState title="暂无设备记录" /> }}
    />
  )
}

function LoginTable({ userId, columns }: { userId: string; columns: ColumnsType<UserLoginRecord> }) {
  const [items, setItems] = useState<UserLoginRecord[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await usersApi.loginRecords(userId)
      setItems(res.items ?? [])
    } catch (err) {
      setError(errorMessage(err, '登录记录加载失败'))
      setItems([])
    } finally {
      setLoading(false)
    }
  }, [userId])
  useEffect(() => { void load() }, [load])
  if (error) return <ErrorState title="登录记录加载失败" message={error} onRetry={() => void load()} />
  return (
    <Table<UserLoginRecord>
      rowKey="session_id"
      size="small"
      loading={loading}
      columns={columns}
      dataSource={items}
      scroll={{ x: 1000 }}
      pagination={false}
      locale={{ emptyText: <EmptyState title="暂无登录记录" /> }}
    />
  )
}

function AuditTable({ userId, columns }: { userId: string; columns: ColumnsType<UserAuditItem> }) {
  const [items, setItems] = useState<UserAuditItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await usersApi.audit(userId)
      setItems(res.items ?? [])
    } catch (err) {
      setError(errorMessage(err, '操作记录加载失败'))
      setItems([])
    } finally {
      setLoading(false)
    }
  }, [userId])
  useEffect(() => { void load() }, [load])
  if (error) return <ErrorState title="操作记录加载失败" message={error} onRetry={() => void load()} />
  return (
    <Table<UserAuditItem>
      rowKey="audit_id"
      size="small"
      loading={loading}
      columns={columns}
      dataSource={items}
      scroll={{ x: 1000 }}
      pagination={false}
      locale={{ emptyText: <EmptyState title="暂无操作记录" /> }}
    />
  )
}
