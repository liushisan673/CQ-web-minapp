import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Checkbox, DatePicker, Empty, Form, Input, Modal, Select, Space,
  Table, Tag, Tooltip, message,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { contentOpsApi, type Announcement, type AnnouncementInput } from '../../api/contentOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime } from '../../utils/format'
import { ANNOUNCEMENT_LEVEL_MAP, ANNOUNCEMENT_STATUS_MAP, statusLabel } from '../../utils/statusMaps'

type EditorState = {
  mode: 'create' | 'edit' | 'end_at'
  record?: Announcement
}

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  scheduled: 'processing',
  published: 'success',
  offline: 'default',
  expired: 'default',
  archived: 'default',
}

function toInput(record: Announcement): AnnouncementInput {
  return {
    title: record.title,
    body: record.body,
    content_format: record.content_format,
    level: record.level,
    clients: record.clients,
    target_scope: record.target_scope,
    target_grades: record.target_grades,
    popup_enabled: record.popup_enabled,
    pinned: record.pinned,
    start_at: record.start_at,
    end_at: record.end_at,
  }
}

export default function AnnouncementsPage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.announcement.manage')
  const [items, setItems] = useState<Announcement[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [editorReason, setEditorReason] = useState('')
  const [editorError, setEditorError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await contentOpsApi.listAnnouncements({ status: statusFilter, page, page_size: pageSize })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '公告列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [statusFilter, page, pageSize])

  useEffect(() => { void load() }, [load])

  function openEditor(mode: EditorState['mode'], record?: Announcement) {
    setEditor({ mode, record })
    setEditorReason('')
    setEditorError(null)
    form.resetFields()
    if (record) {
      if (mode === 'end_at') {
        form.setFieldsValue({ end_at: record.end_at ? new Date(record.end_at) : undefined })
      } else {
        form.setFieldsValue({
          ...toInput(record),
          start_at: record.start_at ? new Date(record.start_at) : undefined,
          end_at: record.end_at ? new Date(record.end_at) : undefined,
        })
      }
    } else {
      form.setFieldsValue({
        title: '', body: '', content_format: 'markdown', level: 'info',
        clients: ['web', 'miniapp'], target_scope: 'all', target_grades: [],
        popup_enabled: false, pinned: false,
      })
    }
  }

  async function handleEditorOk() {
    if (!editor) return
    const reason = editorReason.trim()
    if (!reason) {
      setEditorError('请填写操作原因（将记入审计）')
      return
    }
    let values: Record<string, unknown>
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    setEditorError(null)
    try {
      const normalizeDate = (v: unknown): string | null =>
        v instanceof Date ? v.toISOString() : (typeof v === 'string' && v ? v : null)
      if (editor.mode === 'create') {
        await contentOpsApi.createAnnouncement({
          title: String(values.title ?? '').trim(),
          body: String(values.body ?? ''),
          content_format: values.content_format as AnnouncementInput['content_format'],
          level: values.level as AnnouncementInput['level'],
          clients: values.clients as AnnouncementInput['clients'],
          target_scope: values.target_scope as AnnouncementInput['target_scope'],
          target_grades: values.target_grades as string[],
          popup_enabled: Boolean(values.popup_enabled),
          pinned: Boolean(values.pinned),
          start_at: normalizeDate(values.start_at),
          end_at: normalizeDate(values.end_at),
        }, reason)
        message.success('公告草稿已创建')
      } else if (editor.mode === 'edit' && editor.record) {
        await contentOpsApi.updateAnnouncement(editor.record.announcement_id, {
          title: String(values.title ?? '').trim(),
          body: String(values.body ?? ''),
          content_format: values.content_format as AnnouncementInput['content_format'],
          level: values.level as AnnouncementInput['level'],
          clients: values.clients as AnnouncementInput['clients'],
          target_scope: values.target_scope as AnnouncementInput['target_scope'],
          target_grades: values.target_grades as string[],
          popup_enabled: Boolean(values.popup_enabled),
          pinned: Boolean(values.pinned),
          start_at: normalizeDate(values.start_at),
          end_at: normalizeDate(values.end_at),
        }, reason)
        message.success('公告草稿已保存')
      } else if (editor.mode === 'end_at' && editor.record) {
        await contentOpsApi.updateAnnouncement(
          editor.record.announcement_id,
          { end_at: normalizeDate(values.end_at) },
          reason,
        )
        message.success('结束时间已更新')
      }
      setEditor(null)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const columns: ColumnsType<Announcement> = [
    {
      title: '标题 / 摘要',
      key: 'title',
      width: 280,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Space size={6}>
            <strong>{record.title}</strong>
            {record.pinned && <Tag color="purple">置顶</Tag>}
            {record.popup_enabled && <Tag color="orange">首页弹窗</Tag>}
          </Space>
          <div className="cq-ops-inline-muted">{record.body.slice(0, 90) || '（无正文）'}</div>
          {record.copied_from_announcement_id && (
            <div className="cq-ops-inline-muted">复制自新草稿 · 原 ID 已下线/归档</div>
          )}
        </div>
      ),
    },
    {
      title: '级别',
      dataIndex: 'level',
      width: 80,
      render: (value: string) => <Tag>{statusLabel(ANNOUNCEMENT_LEVEL_MAP, value)}</Tag>,
    },
    {
      title: '展示端',
      dataIndex: 'clients',
      width: 120,
      render: (clients: string[]) => clients?.join(' / ') || '—',
    },
    {
      title: '展示时间',
      key: 'window',
      width: 220,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <div className="cq-ops-inline-muted">开始：{formatDateTime(record.start_at)}</div>
          <div className="cq-ops-inline-muted">结束：{formatDateTime(record.end_at)}</div>
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (value: string) => <Tag color={STATUS_COLOR[value]}>{statusLabel(ANNOUNCEMENT_STATUS_MAP, value)}</Tag>,
    },
    {
      title: '发布人 / 更新时间',
      key: 'meta',
      width: 170,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <div className="cq-ops-inline-muted">{record.created_by || '—'}</div>
          <div className="cq-ops-inline-muted">{formatDateTime(record.updated_at)}</div>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 260,
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        const locked = record.status === 'published' || record.status === 'scheduled'
        return (
          <div className="cq-ops-table-actions">
            {locked ? (
              <>
                <Tooltip title="展示中/排期中禁改正文，仅可调整结束时间">
                  <Button size="small" onClick={() => openEditor('end_at', record)}>改结束时间</Button>
                </Tooltip>
                <SensitiveAction
                  buttonText="复制为新草稿"
                  title="复制为新草稿"
                  description="将生成新公告 ID 并重新计算未读，原公告保持不变。"
                  impact="新草稿需重新发布才会展示。"
                  onConfirm={async (reason) => {
                    await contentOpsApi.copyAnnouncement(record.announcement_id, reason)
                    message.success('已复制为新草稿')
                    await load()
                  }}
                />
                <SensitiveAction
                  buttonText="下线"
                  title="下线公告"
                  description="下线后消费端不再展示且不计未读，已有已读记录保留。"
                  danger
                  onConfirm={async (reason) => {
                    await contentOpsApi.offlineAnnouncement(record.announcement_id, reason)
                    message.success('公告已下线')
                    await load()
                  }}
                />
              </>
            ) : (
              <>
                <Button size="small" disabled={record.status === 'archived'} onClick={() => openEditor('edit', record)}>
                  编辑
                </Button>
                <SensitiveAction
                  buttonText="发布"
                  title="发布公告"
                  description="发布后进入展示中，展示中不可再修改正文/标题/级别。"
                  impact="展示端用户将按展示端/时间窗口收到公告；小程序弹窗按 popup_enabled 生效。"
                  onConfirm={async (reason) => {
                    await contentOpsApi.publishAnnouncement(record.announcement_id, {}, reason)
                    message.success('公告已发布')
                    await load()
                  }}
                />
                <SensitiveAction
                  buttonText="归档"
                  title="归档公告"
                  description="归档后阅读记录按配置窗口清理，公告行保留不物理删除。"
                  onConfirm={async (reason) => {
                    await contentOpsApi.archiveAnnouncement(record.announcement_id, reason)
                    message.success('公告已归档')
                    await load()
                  }}
                />
                <SensitiveAction
                  buttonText="删除"
                  title="删除公告草稿"
                  description="仅草稿/已下线/已过期/已归档公告可删除。"
                  danger
                  onConfirm={async (reason) => {
                    await contentOpsApi.deleteAnnouncement(record.announcement_id, reason)
                    message.success('公告已删除')
                    await load()
                  }}
                />
              </>
            )}
          </div>
        )
      },
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>公告管理</h2>
          <p className="cq-ops-page-desc">
            平台公告与个人通知分离，公告不复制为每人通知；展示中禁改正文/标题/级别，内容调整走「复制为新草稿」。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage && <Button type="primary" onClick={() => openEditor('create')}>新建公告草稿</Button>}
          <Button onClick={() => void load()} loading={loading}>刷新</Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-muted">状态</span>
          <Select
            allowClear
            placeholder="全部状态"
            value={statusFilter}
            onChange={(value) => { setStatusFilter(value); setPage(1) }}
            options={Object.entries(ANNOUNCEMENT_STATUS_MAP).map(([value, label]) => ({ value, label }))}
          />
        </div>
      </div>

      <Table
        rowKey="announcement_id"
        columns={columns}
        dataSource={items}
        loading={loading}
        locale={{ emptyText: <Empty description="暂无公告数据（来自真实接口）" /> }}
        pagination={{
          current: page, pageSize, total,
          showSizeChanger: true,
          onChange: (nextPage, nextSize) => { setPage(nextPage); setPageSize(nextSize) },
        }}
      />

      {editor && (
        <Modal
          open
          title={editor.mode === 'create' ? '新建公告草稿' : editor.mode === 'end_at' ? '调整展示结束时间' : '编辑公告草稿'}
          okText="保存"
          cancelText="取消"
          confirmLoading={saving}
          onCancel={() => setEditor(null)}
          onOk={() => void handleEditorOk()}
          destroyOnHidden
          width={720}
        >
          <div className="cq-ops-stack">
            {editorError && <Alert type="error" showIcon title={editorError} />}
            <Form form={form} layout="vertical">
              {editor.mode !== 'end_at' && (
                <>
                  <Form.Item name="title" label="标题" rules={[{ required: true, message: '请输入标题' }]}>
                    <Input maxLength={200} />
                  </Form.Item>
                  <Form.Item name="body" label="正文（安全 Markdown / 纯文本，禁止未净化 HTML）">
                    <Input.TextArea rows={6} maxLength={20000} />
                  </Form.Item>
                  <div className="cq-ops-form-grid">
                    <Form.Item name="content_format" label="正文格式">
                      <Select options={[{ value: 'markdown', label: 'Markdown' }, { value: 'plain', label: '纯文本' }]} />
                    </Form.Item>
                    <Form.Item name="level" label="级别">
                      <Select options={Object.entries(ANNOUNCEMENT_LEVEL_MAP).map(([value, label]) => ({ value, label }))} />
                    </Form.Item>
                    <Form.Item name="target_scope" label="目标范围">
                      <Select options={[{ value: 'all', label: '全部用户' }, { value: 'grade', label: '按年级（后端枚举）' }]} />
                    </Form.Item>
                    <Form.Item name="target_grades" label="目标年级（仅按年级时生效）">
                      <Select mode="multiple" allowClear placeholder="由后端年级枚举校验"
                        options={['junior_1', 'junior_2', 'junior_3', 'senior_1', 'senior_2', 'senior_3']
                          .map((value) => ({ value, label: value }))}
                      />
                    </Form.Item>
                  </div>
                  <Form.Item name="clients" label="展示端">
                    <Checkbox.Group options={[{ label: '网页版', value: 'web' }, { label: '微信小程序', value: 'miniapp' }]} />
                  </Form.Item>
                  <Space size={24}>
                    <Form.Item name="popup_enabled" valuePropName="checked" label="小程序首页弹窗">
                      <Checkbox>popup_enabled（仅展示端含 miniapp 生效）</Checkbox>
                    </Form.Item>
                    <Form.Item name="pinned" valuePropName="checked" label="置顶">
                      <Checkbox>置顶展示</Checkbox>
                    </Form.Item>
                  </Space>
                  <div className="cq-ops-form-grid">
                    <Form.Item name="start_at" label="开始展示时间">
                      <DatePicker showTime style={{ width: '100%' }} />
                    </Form.Item>
                  </div>
                </>
              )}
              <Form.Item name="end_at" label="结束展示时间">
                <DatePicker showTime style={{ width: '100%' }} />
              </Form.Item>
            </Form>
            <div>
              <div className="cq-ops-muted">操作原因（必填，将记入审计）</div>
              <Input.TextArea
                rows={2}
                value={editorReason}
                maxLength={500}
                placeholder="请填写原因"
                onChange={(event) => setEditorReason(event.target.value)}
              />
            </div>
          </div>
        </Modal>
      )}
    </div>
  )
}
