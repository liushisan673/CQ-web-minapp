import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Empty, Form, Input, Modal, Select, Space, Table, Tabs, Tag, message,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { contentOpsApi, type PrivacyConsent, type PrivacyDocument } from '../../api/contentOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime, maskIdentifier } from '../../utils/format'

const DOC_TYPES = [
  { value: 'privacy_policy', label: '隐私政策' },
  { value: 'user_agreement', label: '用户服务协议' },
  { value: 'third_party_services', label: '第三方服务说明' },
  { value: 'personal_info_collection_list', label: '个人信息收集清单' },
  { value: 'device_info_notice', label: '设备信息采集告知' },
]

function docTypeLabel(value: string): string {
  return DOC_TYPES.find((item) => item.value === value)?.label ?? value
}

export default function PrivacyPage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.privacy.manage')
  const [docs, setDocs] = useState<PrivacyDocument[]>([])
  const [consents, setConsents] = useState<PrivacyConsent[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editor, setEditor] = useState<{ mode: 'create' | 'edit'; record?: PrivacyDocument } | null>(null)
  const [editorCanEdit, setEditorCanEdit] = useState(true)
  const [form] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const [editorError, setEditorError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [docRes, consentRes] = await Promise.all([
        contentOpsApi.listPrivacyDocuments(),
        contentOpsApi.listPrivacyConsents(),
      ])
      setDocs(docRes.items ?? [])
      setConsents(consentRes.items ?? [])
    } catch (err) {
      setError(errorMessage(err, '隐私协议加载失败'))
      setDocs([])
      setConsents([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  function openEditor(mode: 'create' | 'edit', record?: PrivacyDocument) {
    setEditor({ mode, record })
    setEditorCanEdit(mode === 'create' || record?.status === 'draft')
    setEditorError(null)
    form.resetFields()
    if (record) {
      form.setFieldsValue({
        doc_type: record.doc_type, version: record.version, title: record.title,
        content: record.content, content_format: record.content_format,
        effective_at: record.effective_at, change_summary: record.change_summary,
      })
    } else {
      form.setFieldsValue({
        doc_type: 'privacy_policy', version: '', title: '', content: '',
        content_format: 'markdown', change_summary: '',
      })
    }
  }

  async function handleSave() {
    if (!editor) return
    let values: Record<string, unknown>
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    setEditorError(null)
    try {
      if (editor.mode === 'create') {
        await contentOpsApi.createPrivacyDocument({
          doc_type: String(values.doc_type),
          version: String(values.version).trim(),
          title: String(values.title).trim(),
          content: String(values.content ?? ''),
          content_format: String(values.content_format ?? 'markdown'),
          change_summary: String(values.change_summary ?? ''),
        })
        message.success('协议草稿已创建')
      } else if (editor.record) {
        await contentOpsApi.updatePrivacyDocument(editor.record.doc_id, {
          title: String(values.title).trim(),
          content: String(values.content ?? ''),
          content_format: String(values.content_format ?? 'markdown'),
          change_summary: String(values.change_summary ?? ''),
        })
        message.success('协议草稿已保存')
      }
      setEditor(null)
      await load()
    } catch (err) {
      setEditorError(errorMessage(err, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const docColumns: ColumnsType<PrivacyDocument> = [
    { title: '文档类型', dataIndex: 'doc_type', width: 150, render: (v: string) => docTypeLabel(v) },
    {
      title: '版本 / 标题',
      key: 'title',
      width: 220,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Space size={6}><Tag color="blue">v{record.version}</Tag><strong>{record.title}</strong></Space>
          {record.change_summary && <div className="cq-ops-inline-muted">{record.change_summary}</div>}
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (v: string) => (
        <Tag color={v === 'published' ? 'success' : v === 'draft' ? 'default' : 'warning'}>
          {v === 'published' ? '当前生效' : v === 'draft' ? '草稿' : '已归档'}
        </Tag>
      ),
    },
    {
      title: '生效时间 / 发布人',
      key: 'meta',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <div className="cq-ops-inline-muted">{formatDateTime(record.effective_at)}</div>
          <div className="cq-ops-inline-muted">{record.published_by || record.created_by || '—'}</div>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 240,
      render: (_, record) => {
        if (!canManage) return <span className="cq-ops-inline-muted">只读</span>
        const draft = record.status === 'draft'
        return (
          <div className="cq-ops-table-actions">
            <Button size="small" onClick={() => openEditor('edit', record)}>{draft ? '编辑草稿' : '查看内容'}</Button>
            {draft && (
              <>
                <SensitiveAction
                  buttonText="发布"
                  title="发布协议版本"
                  description="发布后对消费端生效，独立版本不覆盖历史；请确认文案已通过产品/法务复核。"
                  onConfirm={async (reason) => {
                    await contentOpsApi.publishPrivacyDocument(record.doc_id, { reason })
                    message.success('协议版本已发布')
                    await load()
                  }}
                />
                <SensitiveAction
                  buttonText="删除草稿"
                  title="删除协议草稿"
                  description="仅草稿可删除，已发布/历史版本不可覆盖或删除。"
                  danger
                  onConfirm={async () => {
                    await contentOpsApi.deletePrivacyDocument(record.doc_id)
                    message.success('草稿已删除')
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

  const consentColumns: ColumnsType<PrivacyConsent> = [
    { title: '脱敏用户', dataIndex: 'user_id', width: 160, render: (v: string) => maskIdentifier(v) },
    { title: '文档类型', dataIndex: 'doc_type', width: 150, render: (v: string) => docTypeLabel(v) },
    { title: '版本', dataIndex: 'doc_version', width: 90 },
    { title: '客户端', dataIndex: 'client_type', width: 100 },
    { title: '接受时间', dataIndex: 'accepted_at', width: 180, render: (v: string) => formatDateTime(v) },
    { title: '动作', dataIndex: 'action', width: 90 },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>隐私与协议</h2>
          <p className="cq-ops-page-desc">
            隐私政策/用户服务协议/第三方服务说明/个人信息收集清单/设备信息采集告知独立版本管理，不覆盖历史；
            用户接受记录只读只增，不代用户接受/修改/删除，不出现「彻底删除/全链路清除」不实表述。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage && <Button type="primary" onClick={() => openEditor('create')}>新建协议草稿</Button>}
          <Button onClick={() => void load()} loading={loading}>刷新</Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <Tabs
        items={[
          {
            key: 'docs',
            label: '协议版本',
            children: (
              <Table
                rowKey="doc_id"
                columns={docColumns}
                dataSource={docs}
                loading={loading}
                locale={{ emptyText: <Empty description="暂无协议版本（来自真实接口）" /> }}
                pagination={{ pageSize: 20 }}
              />
            ),
          },
          {
            key: 'consents',
            label: '用户接受记录',
            children: (
              <Table
                rowKey="consent_id"
                columns={consentColumns}
                dataSource={consents}
                loading={loading}
                locale={{ emptyText: <Empty description="暂无接受记录" /> }}
                pagination={{ pageSize: 20 }}
              />
            ),
          },
        ]}
      />

      <Modal
        open={editor !== null}
        title={editor?.mode === 'create' ? '新建协议草稿' : editorCanEdit ? '编辑协议草稿' : '协议版本内容（已发布/归档只读）'}
        okText={editor?.mode === 'create' ? '创建草稿' : '保存草稿'}
        cancelText="取消"
        confirmLoading={saving}
        okButtonProps={{ disabled: !editorCanEdit }}
        onCancel={() => setEditor(null)}
        onOk={() => void handleSave()}
        destroyOnHidden
        width={760}
      >
        <div className="cq-ops-stack">
          {editorError && <Alert type="error" showIcon title={editorError} />}
          <Form form={form} layout="vertical">
            <div className="cq-ops-form-grid">
              <Form.Item name="doc_type" label="文档类型" rules={[{ required: true }]}>
                <Select disabled={!editorCanEdit} options={DOC_TYPES} />
              </Form.Item>
              <Form.Item name="version" label="版本号" rules={[{ required: true, message: '请输入版本号' }]}>
                <Input disabled={!editorCanEdit} maxLength={64} placeholder="如 2026-12-29" />
              </Form.Item>
            </div>
            <Form.Item name="title" label="标题" rules={[{ required: true }]}>
              <Input disabled={!editorCanEdit} maxLength={200} />
            </Form.Item>
            <Form.Item name="content_format" label="内容格式">
              <Select disabled={!editorCanEdit}
                options={[{ value: 'markdown', label: 'Markdown' }, { value: 'plain', label: '纯文本' }]} />
            </Form.Item>
            <Form.Item name="content" label="正文（安全渲染，禁止未净化 HTML）">
              <Input.TextArea rows={10} maxLength={50000} disabled={!editorCanEdit} />
            </Form.Item>
            <Form.Item name="change_summary" label="变更摘要">
              <Input disabled={!editorCanEdit} maxLength={500} />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  )
}
