import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Divider, Empty, Form, Input, Modal, Segmented, Select, Space,
  Switch, Table, Tag, message,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { contentOpsApi, type ClientType, type EndConfigResponse, type EndConfigVersion } from '../../api/contentOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime } from '../../utils/format'

type DraftForm = {
  maintenance_mode: boolean
  maintenance_notice: string
  welcome_message: string
  placeholder_message: string
  chat_prompt: string
  quick_entries_text: string
}

function parseQuickEntries(raw: unknown): string {
  if (Array.isArray(raw)) return raw.map((item) => (typeof item === 'string' ? item : JSON.stringify(item))).join('\n')
  return ''
}

function buildSnapshot(values: DraftForm, entryVisibility: Record<string, unknown>, featureSwitches: Record<string, unknown>) {
  return {
    maintenance_mode: Boolean(values.maintenance_mode),
    maintenance_notice: String(values.maintenance_notice ?? ''),
    welcome_message: String(values.welcome_message ?? ''),
    placeholder_message: String(values.placeholder_message ?? ''),
    chat_prompt: String(values.chat_prompt ?? ''),
    quick_entries: String(values.quick_entries_text ?? '')
      .split('\n').map((line) => line.trim()).filter(Boolean),
    entry_visibility: entryVisibility,
    feature_switches: featureSwitches,
  }
}

export default function EndConfigPage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.endconfig.manage')
  const canPublish = hasPerm('ops.endconfig.publish')
  const [client, setClient] = useState<ClientType>('web')
  const [data, setData] = useState<EndConfigResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [form] = Form.useForm()
  const [reason, setReason] = useState('')
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await contentOpsApi.getEndConfig(client)
      setData(res)
      const draft = res.draft ?? {}
      form.setFieldsValue({
        maintenance_mode: Boolean(draft.maintenance_mode),
        maintenance_notice: String(draft.maintenance_notice ?? ''),
        welcome_message: String(draft.welcome_message ?? ''),
        placeholder_message: String(draft.placeholder_message ?? ''),
        chat_prompt: String(draft.chat_prompt ?? ''),
        quick_entries_text: parseQuickEntries(draft.quick_entries),
      })
    } catch (err) {
      setError(errorMessage(err, '端配置加载失败'))
      setData(null)
    } finally {
      setLoading(false)
    }
  }, [client, form])

  useEffect(() => { void load() }, [load])

  async function handleSaveDraft() {
    if (!data) return
    const trimmed = reason.trim()
    if (!trimmed) {
      setSaveError('请填写操作原因（将记入审计）')
      return
    }
    let values: DraftForm
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    setSaveError(null)
    try {
      await contentOpsApi.saveEndConfigDraft(client, {
        draft_version: data.draft_version,
        snapshot: buildSnapshot(values, {}, {}),
        change_summary: trimmed,
      }, trimmed)
      message.success('草稿已保存（不影响线上生效版本）')
      await load()
    } catch (err) {
      setSaveError(errorMessage(err, '草稿保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const versionColumns: ColumnsType<EndConfigVersion> = [
    { title: '版本', dataIndex: 'version_no', width: 80, render: (v: number) => `#${v}` },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (v: string) => <Tag color={v === 'active' ? 'success' : 'default'}>{v === 'active' ? '当前生效' : '已归档'}</Tag>,
    },
    { title: '变更摘要', dataIndex: 'change_summary', render: (v: string) => v || '—' },
    { title: '发布人 / 发布时间', key: 'meta', width: 210, render: (_, r) => (
      <div className="cq-ops-stack-tight">
        <div className="cq-ops-inline-muted">{r.created_by || '—'}</div>
        <div className="cq-ops-inline-muted">{formatDateTime(r.published_at)}</div>
      </div>
    ) },
    {
      title: '操作',
      key: 'actions',
      width: 190,
      render: (_, r) => (
        <div className="cq-ops-table-actions">
          <Button size="small" onClick={() => setPreview(r.snapshot)}>预览</Button>
          {canPublish && r.status !== 'active' && (
            <SensitiveAction
              buttonText="回滚到此版本"
              title="回滚端配置"
              description="回滚将以历史快照生成新版本并生效，历史版本不可覆盖。"
              onConfirm={async (rollbackReason) => {
                await contentOpsApi.rollbackEndConfig(client, r.version_id, rollbackReason)
                message.success('已生成回滚版本并生效')
                await load()
              }}
            />
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>端配置</h2>
          <p className="cq-ops-page-desc">
            网页版/小程序端配置：端开关、维护模式、入口显隐、快捷入口与提示语；草稿 → 预览 → 发布 → 历史版本/回滚。
            仅白名单配置字段，不含智能体推荐/广场分类。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Segmented
            value={client}
            onChange={(value) => setClient(value as ClientType)}
            options={[{ label: '网页版', value: 'web' }, { label: '微信小程序', value: 'miniapp' }]}
          />
          <Button onClick={() => void load()} loading={loading}>刷新</Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      {data && (
        <>
          <div className="cq-ops-row">
            <Tag color="blue">客户端：{client}</Tag>
            <Tag color="default">草稿版本：v{data.draft_version}</Tag>
            <Tag color={data.active_version_id ? 'success' : 'default'}>
              {data.active_version_id ? `生效版本：${data.active_version_id.slice(0, 8)}` : '尚未发布（消费端返回默认空结构）'}
            </Tag>
          </div>

          <div className="cq-ops-permission-group">
            <h3 className="cq-ops-section-title">草稿编辑</h3>
            <Form form={form} layout="vertical">
              <div className="cq-ops-form-grid">
                <Form.Item name="maintenance_mode" label="维护模式" valuePropName="checked">
                  <Switch disabled={!canManage} />
                </Form.Item>
                <Form.Item name="welcome_message" label="欢迎语">
                  <Input disabled={!canManage} maxLength={500} />
                </Form.Item>
                <Form.Item name="placeholder_message" label="占位提示">
                  <Input disabled={!canManage} maxLength={500} />
                </Form.Item>
                <Form.Item name="chat_prompt" label="对话提示">
                  <Input disabled={!canManage} maxLength={500} />
                </Form.Item>
              </div>
              <Form.Item name="maintenance_notice" label="维护提示文案">
                <Input.TextArea disabled={!canManage} rows={2} maxLength={2000} />
              </Form.Item>
              <Form.Item name="quick_entries_text" label="快捷入口（每行一条，后端白名单目标）">
                <Input.TextArea disabled={!canManage} rows={3} maxLength={2000} />
              </Form.Item>
            </Form>
            {saveError && <Alert type="error" showIcon title={saveError} />}
            <div className="cq-ops-stack">
              <div>
                <div className="cq-ops-muted">变更摘要 / 操作原因（必填，将记入审计）</div>
                <Input.TextArea
                  rows={2}
                  value={reason}
                  maxLength={500}
                  disabled={!canManage}
                  placeholder="请填写变更摘要"
                  onChange={(event) => setReason(event.target.value)}
                />
              </div>
              <Space wrap>
                <Button
                  type="primary"
                  disabled={!canManage}
                  loading={saving}
                  onClick={() => {
                    form.validateFields().then((values) => {
                      setPreview(buildSnapshot(values as DraftForm, {}, {}))
                    }).catch(() => undefined)
                  }}
                >预览草稿</Button>
                <Button disabled={!canManage} loading={saving} onClick={() => void handleSaveDraft()}>
                  保存草稿（不影响线上）
                </Button>
                {canPublish && (
                  <SensitiveAction
                    buttonText="发布草稿"
                    title="发布端配置"
                    description="发布后消费端 /api/storefront/home 将返回新版本；旧版本归档保留。"
                    impact="请确认草稿已预览并校验通过。"
                    onConfirm={async (publishReason) => {
                      await contentOpsApi.publishEndConfig(client, data.draft_version, publishReason)
                      message.success('端配置已发布')
                      await load()
                    }}
                  />
                )}
              </Space>
            </div>
          </div>

          <Divider />
          <h3 className="cq-ops-section-title">历史版本（不可覆盖，回滚生成新版本）</h3>
          <Table
            rowKey="version_id"
            size="small"
            columns={versionColumns}
            dataSource={data.versions ?? []}
            locale={{ emptyText: <Empty description="暂无已发布版本" /> }}
            pagination={false}
          />
        </>
      )}

      <Modal
        open={preview !== null}
        title="草稿预览（仅白名单字段，不含智能体推荐/广场）"
        footer={<Button onClick={() => setPreview(null)}>关闭</Button>}
        onCancel={() => setPreview(null)}
        width={680}
      >
        <pre className="cq-ops-test-output">{preview ? JSON.stringify(preview, null, 2) : ''}</pre>
      </Modal>
    </div>
  )
}
