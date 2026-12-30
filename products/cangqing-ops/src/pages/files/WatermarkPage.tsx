import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  filesOpsApi,
  type FilesMeta,
  type WatermarkPolicy,
  type WatermarkPreview,
  type WatermarkVersion,
} from '../../api/filesOps'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

const STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  active: '生效中',
  disabled: '已停用',
  archived: '已归档',
  published: '已发布',
}

const VERSION_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  archived: '历史归档',
}

type WatermarkFormValues = {
  name: string
  scope_type: string
  scenario?: string
  priority: number
  client_types: string[]
  file_types: string[]
  content_template: string
  note?: string
  reason: string
  [key: string]: unknown
}

function statusColor(status: string): string {
  if (status === 'active') return 'green'
  if (status === 'disabled') return 'orange'
  if (status === 'archived') return 'default'
  return 'default'
}

export default function WatermarkPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.file.manage')
  const canPublish = hasPerm('ops.file.publish')
  const [form] = Form.useForm<WatermarkFormValues>()
  const [meta, setMeta] = useState<FilesMeta | null>(null)
  const [items, setItems] = useState<WatermarkPolicy[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<WatermarkPolicy | null>(null)
  const [saving, setSaving] = useState(false)
  const [editorError, setEditorError] = useState<string | null>(null)
  const [preview, setPreview] = useState<WatermarkPreview | null>(null)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [versionsOpen, setVersionsOpen] = useState(false)
  const [versions, setVersions] = useState<WatermarkVersion[]>([])
  const [versionsPolicy, setVersionsPolicy] = useState<WatermarkPolicy | null>(null)
  const scopeTypeWatch = Form.useWatch('scope_type', form) ?? 'global'

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [metaResult, listResult] = await Promise.all([
        filesOpsApi.meta(signal),
        filesOpsApi.listWatermarkPolicies(
          { status: statusFilter, q: keyword.trim() || undefined },
          signal,
        ),
      ])
      setMeta(metaResult)
      setItems(listResult.items ?? [])
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [statusFilter, keyword])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  function openEditor(record?: WatermarkPolicy) {
    setEditing(record ?? null)
    setEditorError(null)
    form.resetFields()
    const base = record?.draft_version || record?.active_version || record?.latest_version
    if (record) {
      const styleObj = (base?.style || {}) as Record<string, unknown>
      const fields: Record<string, unknown> = {
        name: record.name,
        scope_type: record.scope_type,
        scenario: String((record.scope_value || {}).scenario || ''),
        priority: record.priority,
        client_types: record.client_types || [],
        file_types: record.file_types || [],
        content_template: base?.content_template || '',
        note: base?.note || '',
        reason: '',
      }
      for (const [key, value] of Object.entries(styleObj)) {
        fields[`style_${key}`] = value
      }
      form.setFieldsValue(fields as unknown as WatermarkFormValues)
    } else {
      form.setFieldsValue({
        name: '',
        scope_type: 'global',
        scenario: '',
        priority: 100,
        client_types: [],
        file_types: meta?.supported_file_types?.length ? [meta.supported_file_types[0]] : [],
        content_template: '',
        note: '',
        reason: '',
      })
    }
    setEditorOpen(true)
  }

  function buildStyle(values: WatermarkFormValues): Record<string, unknown> {
    const style: Record<string, unknown> = {}
    for (const [key, spec] of Object.entries(meta?.style_schema || {})) {
      const raw = values[`style_${key}`]
      if (raw === undefined || raw === null || raw === '') continue
      const type = String(spec.type || '')
      if (type === 'number') style[key] = Number(raw)
      else if (type === 'boolean') style[key] = Boolean(raw)
      else style[key] = raw
    }
    return style
  }

  async function savePolicy() {
    const reason = String(form.getFieldValue('reason') ?? '').trim()
    if (!reason) {
      setEditorError('请填写操作原因（将记入审计）')
      return
    }
    let values: WatermarkFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    const scopeValue = values.scope_type === 'scenario' ? { scenario: (values.scenario || '').trim() } : {}
    const payload = {
      name: values.name.trim(),
      scope_type: values.scope_type,
      scope_value: scopeValue,
      client_types: values.client_types || [],
      file_types: values.file_types || [],
      priority: Number(values.priority) || 100,
      content_template: values.content_template.trim(),
      style: buildStyle(values),
      note: values.note?.trim() || '',
    }
    setSaving(true)
    setEditorError(null)
    try {
      if (editing) {
        await filesOpsApi.updateWatermarkPolicy(editing.policy_id, payload, reason)
        message.success('水印策略已更新（草稿版本）')
      } else {
        await filesOpsApi.createWatermarkPolicy(payload, reason)
        message.success('水印策略已创建（草稿）')
      }
      setEditorOpen(false)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存水印策略失败'))
    } finally {
      setSaving(false)
    }
  }

  async function openPreview(record?: WatermarkPolicy) {
    if (!record) return
    try {
      const values = editorOpen ? {
        content_template: String(form.getFieldValue('content_template') ?? ''),
        style: buildStyle(form.getFieldsValue() as WatermarkFormValues),
      } : {}
      const result = await filesOpsApi.previewWatermark(record.policy_id, values)
      setPreview(result)
      setPreviewOpen(true)
    } catch (err) {
      message.error(errorMessage(err, '预览失败'))
    }
  }

  async function openVersions(record: WatermarkPolicy) {
    setVersionsPolicy(record)
    setVersionsOpen(true)
    setVersions([])
    try {
      const result = await filesOpsApi.listVersions(record.policy_id)
      setVersions(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载历史版本失败'))
    }
  }

  const columns: ColumnsType<WatermarkPolicy> = [
    {
      title: '策略',
      dataIndex: 'name',
      width: 220,
      render: (value: string, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <strong>{value}</strong>
          <span className="cq-ops-inline-muted">
            范围 {record.scope_type} · 优先级 {record.priority}
          </span>
        </div>
      ),
    },
    {
      title: '适用范围',
      key: 'scope',
      width: 220,
      render: (_, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          <span>客户端：{(record.client_types || []).length ? record.client_types.join(', ') : '全部'}</span>
          <span>文件类型：{(record.file_types || []).length ? record.file_types.join(', ') : '未配置'}</span>
        </div>
      ),
    },
    {
      title: '当前生效版本',
      key: 'active',
      width: 200,
      render: (_, record) => (
        <div className="cq-ops-stack cq-ops-stack-tight">
          {record.active_version ? (
            <>
              <span>v{record.active_version.version_no} · {VERSION_STATUS_LABEL[record.active_version.status] || record.active_version.status}</span>
              <span className="cq-ops-inline-muted">{record.active_version.content_template}</span>
            </>
          ) : (
            <span className="cq-ops-inline-muted">尚未发布</span>
          )}
          {record.draft_version && (
            <Tag color="blue">存在草稿 v{record.draft_version.version_no}</Tag>
          )}
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 110,
      render: (value: string, record) => (
        <Space direction="vertical" size={2}>
          <Tag color={statusColor(value)}>{STATUS_LABEL[value] || value}</Tag>
          {record.available === false && <Tag color="orange">细则待确认/未开通</Tag>}
        </Space>
      ),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 430,
      render: (_, record) => (
        <div className="cq-ops-table-actions">
          <Button size="small" onClick={() => void openVersions(record)}>
            版本
          </Button>
          <Button size="small" onClick={() => void openPreview(record)}>
            预览
          </Button>
          {canManage && (
            <Button size="small" onClick={() => openEditor(record)}>
              编辑草稿
            </Button>
          )}
          {canPublish && (
            <>
              <SensitiveAction
                buttonText="发布"
                title={`发布水印策略 · ${record.name}`}
                description="发布当前草稿版本并生效于后端导出/下载链路；需二次验证与原因。细则未确认前后端将拒绝发布（未开通，不硬编码）。"
                impact="影响后续导出/下载的文本水印；历史版本归档只读不可覆盖。"
                size="small"
                disabled={!record.draft_version}
                onConfirm={async (reason) => {
                  await filesOpsApi.publishWatermark(record.policy_id, reason)
                  message.success('已发布并生效')
                  await load()
                }}
              />
              {record.status !== 'disabled' && record.status !== 'archived' && (
                <SensitiveAction
                  buttonText="停用"
                  title={`停用策略 · ${record.name}`}
                  description="停用后导出链路不再应用该水印；不物理删除，历史版本保留。"
                  size="small"
                  onConfirm={async (reason) => {
                    await filesOpsApi.disableWatermark(record.policy_id, reason)
                    message.success('已停用')
                    await load()
                  }}
                />
              )}
              {record.status !== 'archived' && (
                <SensitiveAction
                  buttonText="归档"
                  title={`归档策略 · ${record.name}`}
                  description="归档后策略只读、不可恢复；历史版本保留。"
                  danger
                  size="small"
                  onConfirm={async (reason) => {
                    await filesOpsApi.archiveWatermark(record.policy_id, reason)
                    message.success('已归档')
                    await load()
                  }}
                />
              )}
            </>
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>输出文件水印配置</h2>
          <p className="cq-ops-page-desc">
            水印策略版本化（草稿 → 发布 → 回滚生成新版本）、内容模板变量、样式 schema、预览与审计；水印必须由后端导出/下载链路真实应用，前端只配置与预览，不做 DOM 假水印。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor()}>
              新建水印策略
            </Button>
          ) : (
            <Tag>只读角色：不能修改水印策略</Tag>
          )}
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </div>
      </div>

      {meta && (
        <Alert
          type={meta.watermark_available ? 'info' : 'warning'}
          showIcon
          message={meta.watermark_available ? '水印细则已确认：发布后后端导出链路真实应用' : '水印细则未确认：仅提供配置结构/未开通，不硬编码水印规则'}
          description={`${meta.watermark_note}${meta.watermark_available ? '' : ' 当前不支持的字段/变量由后端 schema 下发，前端不写死。'}`}
          style={{ marginBottom: 16 }}
        />
      )}

      <Card>
        <Space style={{ marginBottom: 12 }} wrap>
          <Select
            allowClear
            placeholder="策略状态"
            style={{ width: 150 }}
            value={statusFilter}
            onChange={(value) => setStatusFilter(value)}
            options={['draft', 'active', 'disabled', 'archived'].map((value) => ({
              value, label: STATUS_LABEL[value] || value,
            }))}
          />
          <Input.Search
            allowClear
            placeholder="策略名称"
            style={{ width: 240 }}
            onSearch={(value) => setKeyword(value)}
            onChange={(event) => {
              if (!event.target.value) setKeyword('')
            }}
          />
        </Space>
        {error ? (
          <ErrorState title="水印策略加载失败" message={errorMessage(error)} onRetry={() => void load()} />
        ) : (
          <Table<WatermarkPolicy>
            rowKey="policy_id"
            size="middle"
            loading={loading}
            columns={columns}
            dataSource={items}
            scroll={{ x: 1360 }}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="尚未配置水印策略；细则未确认前仅保存配置结构，发布将返回未开通。"
                />
              ),
            }}
          />
        )}
      </Card>

      <Modal
        open={editorOpen}
        title={editing ? `编辑水印策略 · ${editing.name}` : '新建水印策略'}
        onCancel={() => setEditorOpen(false)}
        onOk={() => void savePolicy()}
        confirmLoading={saving}
        width={760}
        destroyOnHidden
      >
        {editorError && (
          <Alert type="error" showIcon message={editorError} style={{ marginBottom: 12 }} />
        )}
        <Form form={form} layout="vertical">
          <Form.Item label="策略名称" name="name" rules={[{ required: true, message: '请输入策略名称' }]}>
            <Input maxLength={100} />
          </Form.Item>
          <Space size={16} wrap>
            <Form.Item label="生效范围" name="scope_type" rules={[{ required: true }]}>
              <Select
                style={{ width: 160 }}
                options={(meta?.scope_types || ['global', 'scenario', 'client', 'file_type']).map((value) => ({
                  value, label: value,
                }))}
              />
            </Form.Item>
            <Form.Item label="优先级（小在前）" name="priority" rules={[{ required: true }]}>
              <InputNumber min={1} max={1000} />
            </Form.Item>
          </Space>
          {scopeTypeWatch === 'scenario' && (
            <Form.Item label="场景标识（后端枚举待确认，按需填写）" name="scenario">
              <Input maxLength={64} placeholder="例如：export" />
            </Form.Item>
          )}
          <Form.Item label={`适用客户端（空=全部；可选 ${(meta?.client_types || []).join('/')}）`} name="client_types">
            <Select
              mode="multiple"
              allowClear
              options={(meta?.client_types || []).map((value) => ({
                value,
                label: value === 'web' ? 'Web' : value === 'miniapp' ? '小程序' : value,
              }))}
            />
          </Form.Item>
          <Form.Item
            label={`支持的文件类型（后端已确认：${(meta?.supported_file_types || []).join(', ') || '待确认（暂不可选）'}）`}
            name="file_types"
          >
            <Select
              mode="multiple"
              allowClear
              disabled={!(meta?.supported_file_types || []).length}
              options={(meta?.supported_file_types || []).map((value) => ({
                value, label: value,
              }))}
            />
          </Form.Item>
          <Form.Item label="水印内容模板（使用 {{变量}} 占位符）" name="content_template" rules={[{ required: true, message: '请输入水印内容模板' }]}>
            <Input.TextArea rows={3} maxLength={500} />
          </Form.Item>
          {(meta?.variables || []).length > 0 && (
            <div className="cq-ops-inline-muted" style={{ marginBottom: 12 }}>
              可用变量（由后端下发）：
              {(meta?.variables || []).map((item) => (
                <Tag key={item.key} style={{ marginLeft: 4 }}>{`{{${item.key}}}`} {item.label}</Tag>
              ))}
            </div>
          )}
          {(meta?.style_schema && Object.keys(meta.style_schema).length > 0) ? (
            <Space size={16} wrap>
              {Object.entries(meta.style_schema).map(([key, spec]) => {
                const label = String(spec.label || key)
                if (spec.type === 'boolean') {
                  return (
                    <Form.Item key={key} label={label} name={`style_${key}`} valuePropName="checked">
                      <Select
                        allowClear
                        style={{ width: 140 }}
                        options={[
                          { value: true, label: '是' },
                          { value: false, label: '否' },
                        ]}
                      />
                    </Form.Item>
                  )
                }
                if (spec.type === 'enum') {
                  return (
                    <Form.Item key={key} label={label} name={`style_${key}`}>
                      <Select
                        allowClear
                        style={{ width: 140 }}
                        options={((spec.values as string[]) || []).map((value) => ({ value, label: value }))}
                      />
                    </Form.Item>
                  )
                }
                return (
                  <Form.Item key={key} label={label} name={`style_${key}`}>
                    <InputNumber min={spec.min as number} max={spec.max as number} />
                  </Form.Item>
                )
              })}
            </Space>
          ) : (
            <Alert
              type="info"
              showIcon
              message="样式 schema 待确认"
              description="水印细则未确认时后端不下发样式字段，前端不写死样式项；可先保存范围/模板结构。"
              style={{ marginBottom: 12 }}
            />
          )}
          <Form.Item label="版本说明（可选）" name="note">
            <Input maxLength={500} />
          </Form.Item>
          <Form.Item label="操作原因（必填，记入审计）" name="reason" rules={[{ required: true, message: '请填写操作原因' }]}>
            <Input maxLength={200} />
          </Form.Item>
        </Form>
        {editing && (
          <Button onClick={() => void openPreview(editing)}>按当前表单内容调用后端预览</Button>
        )}
      </Modal>

      <Modal
        open={previewOpen}
        title="水印预览（后端生成）"
        footer={null}
        onCancel={() => setPreviewOpen(false)}
        destroyOnHidden
      >
        {preview ? (
          <div className="cq-ops-stack">
            <Alert type={preview.available ? 'info' : 'warning'} showIcon
              message={preview.available ? '预览效果，实际以导出文件为准' : '预览不可用'}
              description={preview.available ? preview.note : `${preview.note}（${preview.reason || ''}）`} />
            {preview.available && (
              <>
                <pre className="cq-ops-test-output">{preview.preview_text}</pre>
                {preview.sample_context && (
                  <Typography.Text type="secondary">
                    示例上下文（脱敏）：{Object.entries(preview.sample_context).map(([k, v]) => `${k}=${v}`).join(' / ')}
                  </Typography.Text>
                )}
              </>
            )}
          </div>
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无预览" />
        )}
      </Modal>

      <Modal
        open={versionsOpen}
        title={versionsPolicy ? `历史版本 · ${versionsPolicy.name}` : '历史版本'}
        footer={null}
        width={820}
        onCancel={() => setVersionsOpen(false)}
        destroyOnHidden
      >
        <Table<WatermarkVersion>
          rowKey="version_id"
          size="small"
          pagination={{ pageSize: 8, hideOnSinglePage: true }}
          dataSource={versions}
          columns={[
            { title: '版本', dataIndex: 'version_no', width: 70, render: (v: number) => `v${v}` },
            {
              title: '状态',
              dataIndex: 'status',
              width: 100,
              render: (value: string) => VERSION_STATUS_LABEL[value] || value,
            },
            { title: '内容模板', dataIndex: 'content_template', ellipsis: true },
            { title: '发布人', dataIndex: 'published_by', width: 110 },
            { title: '发布时间', dataIndex: 'published_at', width: 160, render: (v?: string) => formatDateTime(v) },
            {
              title: '操作',
              key: 'actions',
              width: 110,
              render: (_, record) => {
                if (!canPublish || record.status !== 'archived') return '—'
                return (
                  <SensitiveAction
                    buttonText="回滚"
                    title={`回滚到 v${record.version_no}`}
                    description="回滚将复制该历史版本生成新版本并生效（历史版本不可覆盖），需二次验证与原因。"
                    size="small"
                    onConfirm={async (reason) => {
                      if (!versionsPolicy) return
                      await filesOpsApi.rollbackWatermark(versionsPolicy.policy_id, record.version_id, reason)
                      message.success('已回滚并生成新版本')
                      await load()
                      const result = await filesOpsApi.listVersions(versionsPolicy.policy_id)
                      setVersions(result.items ?? [])
                    }}
                  />
                )
              },
            },
          ]}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无历史版本" /> }}
        />
      </Modal>
    </div>
  )
}
