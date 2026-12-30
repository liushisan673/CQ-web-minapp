import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Descriptions, Table, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  minorModeApi,
  type MinorModePolicy,
  type MinorModeVersion,
} from '../../api/minorMode'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import ErrorState from '../../components/common/ErrorState'
import ConfirmDangerModal from '../../components/sensitive/ConfirmDangerModal'
import { formatDateTime } from '../../utils/format'

const FIELD_LABELS: Record<string, string> = {
  restricted_modules: '受限功能模块',
  content_scope: '内容范围',
  usage_limit: '使用时长限制',
  payment_limit: '充值 / 付费限制',
}

function makeKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export default function MinorModePage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.minor_mode.manage')
  const [policy, setPolicy] = useState<MinorModePolicy | null>(null)
  const [versions, setVersions] = useState<MinorModeVersion[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string>('')
  const [publishOpen, setPublishOpen] = useState<{ key: string } | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [policyRes, versionsRes] = await Promise.all([
        minorModeApi.policy(),
        minorModeApi.versions(),
      ])
      setPolicy(policyRes)
      setVersions(versionsRes.items ?? [])
      setNotice(versionsRes.notice || policyRes.notice || '')
    } catch (err) {
      setError(errorMessage(err, '未成年人模式配置加载失败'))
      setPolicy(null)
      setVersions([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  if (error && !policy) {
    return (
      <div className="cq-ops-page">
        <ErrorState title="未成年人模式配置加载失败" message={error} onRetry={() => void load()} />
      </div>
    )
  }

  const unavailable = !policy || !policy.available || !policy.p01_confirmed
  const configurableFields = policy?.configurable_fields?.length
    ? policy.configurable_fields
    : ['restricted_modules', 'content_scope', 'usage_limit', 'payment_limit']

  const versionColumns: ColumnsType<MinorModeVersion> = [
    { title: '版本', dataIndex: 'version', key: 'version', width: 90, render: (v: number) => `v${v}` },
    { title: '变更摘要', dataIndex: 'change_summary', key: 'summary', render: (v: string) => v || '—' },
    { title: '发布人', dataIndex: 'published_by', key: 'by', width: 140, render: (v: string) => v || '—' },
    { title: '发布时间', dataIndex: 'published_at', key: 'at', width: 180, render: (v: string) => formatDateTime(v) },
  ]

  async function handlePublish(reason: string) {
    if (!publishOpen) return
    await minorModeApi.publish({}, { reason, idempotencyKey: publishOpen.key })
    setPublishOpen(null)
    await load()
  }

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>未成年人模式</h2>
          <p className="cq-ops-page-desc">
            未成年人模式受限功能配置结构与版本化发布入口。
            <strong>P-01 未确认前仅呈现可配置结构与未开通态，不硬编码任何规则、不绕过限制。</strong>
            账号级模式状态在 Web 与小程序两端一致执行，仅小程序提供切换入口，Web 无切换入口。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      {loading && !policy ? (
        <EmptyState title="正在加载未成年人模式配置…" />
      ) : (
        <>
          {unavailable && (
            <Alert
              type="warning"
              showIcon
              title="未成年人模式配置暂未开通（P-01 规则待确认）"
              description={
                notice ||
                '受限功能模块/内容范围/使用时长/充值付费限制规则待 P-01 确认；确认前仅提供可配置结构与版本化记录，不提供绕过限制能力，配置保存与发布由后端拒绝。'
              }
            />
          )}

          <Descriptions bordered column={2} size="small" title="当前策略结构">
            <Descriptions.Item label="策略标识">{policy?.policy_id || 'default'}</Descriptions.Item>
            <Descriptions.Item label="开通状态">
              <Tag color={policy?.available ? 'green' : 'orange'}>
                {policy?.available ? '已开通' : '未开通（待 P-01 确认）'}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="P-01 确认状态">
              {policy?.p01_confirmed ? '已确认' : '未确认'}
            </Descriptions.Item>
            <Descriptions.Item label="当前版本">
              {policy?.version ? `v${policy.version}` : '尚无已发布版本'}
            </Descriptions.Item>
            <Descriptions.Item label="策略状态" span={2}>
              {policy?.status === 'published' ? '已发布' : '草稿 / 占位'}
            </Descriptions.Item>
            <Descriptions.Item label="更新时间" span={2}>
              {formatDateTime(policy?.updated_at)}
            </Descriptions.Item>
          </Descriptions>

          <div className="cq-ops-stack">
            <div className="cq-ops-section-title">可配置结构（规则待 P-01 确认，不硬编码）</div>
            <Alert
              type="info"
              showIcon
              title="以下仅为可配置结构占位，尚未配置任何具体规则值"
              description="待 P-01 确认受限功能模块/内容范围/使用时长/充值付费限制/监护人验证/关闭条件/已有积分消费规则后，再经版本化发布、差异摘要、原因、二次确认、reauth、幂等与审计生效。"
            />
            <Table
              rowKey={(row) => row.field}
              size="small"
              pagination={false}
              dataSource={configurableFields.map((field) => ({ field }))}
              columns={[
                { title: '配置项', key: 'label', width: 220, render: (_: unknown, row) => FIELD_LABELS[row.field] || row.field },
                { title: '配置状态', key: 'state', width: 140, render: () => <Tag>待 P-01 确认</Tag> },
                { title: '当前规则值', key: 'value', render: () => <span className="cq-ops-muted">未配置（未开通）</span> },
              ]}
            />
          </div>

          <div className="cq-ops-stack">
            <div className="cq-ops-section-title">版本记录</div>
            <Table<MinorModeVersion>
              rowKey="version_id"
              size="small"
              columns={versionColumns}
              dataSource={versions}
              pagination={false}
              locale={{ emptyText: <EmptyState title="暂无已发布版本" description="P-01 确认前不生成生效版本" /> }}
            />
          </div>

          <div className="cq-ops-stack">
            <div className="cq-ops-section-title">操作</div>
            <div className="cq-ops-row">
              <Button
                type="primary"
                disabled={unavailable || !canManage}
                title={unavailable ? 'P-01 未确认前不可发布（后端将 409 拒绝）' : undefined}
                onClick={() => setPublishOpen({ key: makeKey() })}
              >
                发布版本
              </Button>
              {!canManage && !unavailable && (
                <span className="cq-ops-muted">当前账号缺少 ops.minor_mode.manage 权限，仅可只读查看。</span>
              )}
              {unavailable && (
                <span className="cq-ops-muted">
                  P-01 未确认前页面仅展示结构与未开通态，不提供绕过限制能力。
                </span>
              )}
            </div>
          </div>
        </>
      )}

      <ConfirmDangerModal
        open={Boolean(publishOpen)}
        title="发布未成年人模式配置版本"
        description="发布需填写原因并触发二次确认/再验证；P-01 未确认时后端将拒绝，不生成生效版本。"
        confirmText="确认发布"
        onCancel={() => { setPublishOpen(null) }}
        onConfirm={handlePublish}
      />
    </div>
  )
}
