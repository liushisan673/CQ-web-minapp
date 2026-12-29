import { useCallback, useEffect, useState } from 'react'
import {
  App,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Table,
  Tag,
  Tooltip,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { UploadFile } from 'antd/es/upload/interface'
import { PlusOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import { opsAgentsApi, type OpsAgent } from '../../api/opsAgents'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'
import { AGENT_STATUS_MAP, statusLabel } from '../../utils/statusMaps'

type CreateFormValues = {
  employee_id: string
  name: string
  industry?: string
  capability?: string
  system_prompt: string
  onboarding?: string
  taboos_text?: string
}

function agentStatusTag(status: string) {
  if (status === 'active') return <Tag color="green">{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
  if (status === 'offboarded') return <Tag>{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
  if (status === 'suspended') return <Tag color="orange">{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
  return <Tag>{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
}

export default function AgentsPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.agent.manage')
  const [items, setItems] = useState<OpsAgent[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [importEmployeeId, setImportEmployeeId] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createForm] = Form.useForm<CreateFormValues>()

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const result = await opsAgentsApi.list(signal)
      setItems(result.items ?? [])
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  useEffect(() => {
    if (createOpen) {
      createForm.setFieldsValue({ industry: '通用' })
    }
  }, [createForm, createOpen])

  function resetImport() {
    setFileList([])
    setImportEmployeeId('')
  }

  async function handleImport() {
    const rawFile = fileList[0]?.originFileObj as File | undefined
    if (!rawFile) {
      message.warning('请先选择场景包文件（.zip / .yaml / .yml / .json）')
      return
    }
    setImporting(true)
    try {
      const result = await opsAgentsApi.importPack(
        rawFile,
        importEmployeeId.trim() || undefined,
      )
      message.success('场景包导入成功')
      setImportOpen(false)
      resetImport()
      const employeeId = result.employee?.employee_id
      if (employeeId) {
        navigate(`/agents/${encodeURIComponent(employeeId)}`)
      } else {
        await load()
      }
    } catch (err) {
      message.error(errorMessage(err, '场景包导入失败'))
    } finally {
      setImporting(false)
    }
  }

  async function handleCreate(values: CreateFormValues) {
    setCreating(true)
    try {
      const result = await opsAgentsApi.create({
        employee_id: values.employee_id.trim(),
        name: values.name.trim(),
        industry: values.industry?.trim() || '通用',
        capability: values.capability?.trim() || '',
        system_prompt: values.system_prompt,
        onboarding: values.onboarding || '',
        taboos: (values.taboos_text || '')
          .split('\n')
          .map((item) => item.trim())
          .filter(Boolean),
      })
      message.success('智能体创建成功')
      setCreateOpen(false)
      createForm.resetFields()
      const employeeId = result.employee?.employee_id
      if (employeeId) navigate(`/agents/${encodeURIComponent(employeeId)}`)
      else await load()
    } catch (err) {
      message.error(errorMessage(err, '智能体创建失败'))
    } finally {
      setCreating(false)
    }
  }

  const columns: ColumnsType<OpsAgent> = [
    {
      title: '智能体',
      key: 'name',
      render: (_, row) => (
        <div className="cq-ops-stack">
          <strong>{row.display_name || row.name}</strong>
          <span className="cq-ops-inline-muted">
            {row.employee_id}
            {row.name && row.display_name && row.display_name !== row.name
              ? ` · ${row.name}`
              : ''}
          </span>
        </div>
      ),
    },
    {
      title: '场景包',
      key: 'pack',
      render: (_, row) =>
        row.pack_id ? (
          <span>
            {row.pack_id}
            {row.pack_version ? `@${row.pack_version}` : ''}
          </span>
        ) : (
          '—'
        ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (value: string) => agentStatusTag(value),
    },
    {
      title: '行业',
      dataIndex: 'industry',
      key: 'industry',
      width: 110,
      render: (value?: string) => value || '—',
    },
    {
      title: '能力卡',
      dataIndex: 'capability',
      key: 'capability',
      ellipsis: true,
      render: (value?: string) =>
        value ? (
          <Tooltip title={value}>
            <span>{value}</span>
          </Tooltip>
        ) : (
          '—'
        ),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 170,
      render: (value?: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, row) => (
        <Button
          type="link"
          size="small"
          onClick={() => navigate(`/agents/${encodeURIComponent(row.employee_id)}`)}
        >
          {canManage ? '配置' : '查看'}
        </Button>
      ),
    },
  ]

  return (
    <div className="cq-ops-page cq-ops-agents-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>内部智能体</h2>
          <p className="cq-ops-page-desc">
            上传场景包或直接新建内部智能体；进入详情后可修改提示词、能力卡并配置技能。内部能力不向消费端下发选择入口。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          {canManage && (
            <>
              <Button
                icon={<PlusOutlined />}
                onClick={() => setCreateOpen(true)}
              >
                新建智能体
              </Button>
              <Button
                type="primary"
                icon={<UploadOutlined />}
                onClick={() => {
                  resetImport()
                  setImportOpen(true)
                }}
              >
                上传场景包
              </Button>
            </>
          )}
        </div>
      </div>

      {error ? (
        <ErrorState
          title="智能体列表加载失败"
          message={errorMessage(error)}
          onRetry={() => void load()}
        />
      ) : (
        <section className="cq-ops-agent-library">
          <div className="cq-ops-agent-library-head">
            <div><strong>智能体库</strong><span>按业务角色浏览与管理内部 AI 能力</span></div>
            <Tag color="blue">{items.length} 个智能体</Tag>
          </div>
          {items.length ? (
            <div className="cq-ops-agent-grid">
              {items.map((agent) => (
                <article className="cq-ops-agent-card" key={agent.employee_id}>
                  <div className="cq-ops-agent-card-top">
                    <div className="cq-ops-agent-symbol">{(agent.display_name || agent.name || 'AI').slice(0, 1)}</div>
                    {agentStatusTag(agent.status)}
                  </div>
                  <div className="cq-ops-agent-card-title">{agent.display_name || agent.name}</div>
                  <div className="cq-ops-agent-card-id">{agent.employee_id}</div>
                  <div className="cq-ops-agent-card-capability">{agent.capability || '尚未填写能力描述'}</div>
                  <div className="cq-ops-agent-card-meta">
                    <span><small>行业</small>{agent.industry || '—'}</span>
                    <span><small>场景包</small>{agent.pack_id ? `${agent.pack_id}${agent.pack_version ? `@${agent.pack_version}` : ''}` : '自建'}</span>
                  </div>
                  <div className="cq-ops-agent-card-foot">
                    <span>更新于 {formatDateTime(agent.updated_at)}</span>
                    <Button type="primary" ghost size="small" onClick={() => navigate(`/agents/${encodeURIComponent(agent.employee_id)}`)}>
                      {canManage ? '管理配置' : '查看详情'}
                    </Button>
                  </div>
                </article>
              ))}
            </div>
          ) : (
            <Card><Empty description={canManage ? '还没有智能体，上传场景包或新建一个智能体开始' : '还没有智能体'} /></Card>
          )}
        </section>
      )}

      <Modal
        open={importOpen}
        title="上传场景包"
        okText="导入"
        cancelText="取消"
        confirmLoading={importing}
        onCancel={() => {
          if (!importing) setImportOpen(false)
        }}
        onOk={() => void handleImport()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <p className="cq-ops-form-hint">
            支持 `.zip` 场景包或 `pack.yaml` / `pack.yml` / `pack.json` 单文件；zip 解压后不超过 50MB。导入后会占用 1 个员工位。
          </p>
          <Upload
            accept=".zip,.yaml,.yml,.json"
            maxCount={1}
            fileList={fileList}
            beforeUpload={() => false}
            onChange={({ fileList: next }) => setFileList(next)}
          >
            <Button icon={<UploadOutlined />}>选择场景包文件</Button>
          </Upload>
          <div>
            <div className="cq-ops-muted">指定员工 ID（可选，不填则使用场景包内 ID）</div>
            <Input
              value={importEmployeeId}
              onChange={(event) => setImportEmployeeId(event.target.value)}
              placeholder="如 teacher-assistant"
            />
          </div>
        </div>
      </Modal>

      <Modal
        open={createOpen}
        title="新建智能体"
        okText="创建"
        cancelText="取消"
        confirmLoading={creating}
        onCancel={() => {
          if (!creating) setCreateOpen(false)
        }}
        onOk={() => createForm.submit()}
        destroyOnHidden
        width={640}
      >
        <Form<CreateFormValues>
          form={createForm}
          layout="vertical"
          requiredMark={false}
          initialValues={{ industry: '通用' }}
          onFinish={(values) => void handleCreate(values)}
        >
          <Form.Item
            label="员工 ID（唯一标识）"
            name="employee_id"
            rules={[
              { required: true, message: '请输入员工 ID' },
              { pattern: /^[a-z][a-z0-9_-]*$/, message: '需以小写字母开头，仅支持小写字母、数字、- 和 _' },
              { max: 64, message: '最多 64 个字符' },
            ]}
          >
            <Input placeholder="如 teacher-assistant" />
          </Form.Item>
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="如 学科组题助手" maxLength={100} />
          </Form.Item>
          <Form.Item label="行业" name="industry">
            <Input placeholder="通用" maxLength={100} />
          </Form.Item>
          <Form.Item label="能力卡（主智能体据此判断何时委派）" name="capability">
            <Input.TextArea rows={2} maxLength={2000} placeholder="描述该智能体擅长的任务与适用场景" />
          </Form.Item>
          <Form.Item
            label="系统提示词"
            name="system_prompt"
            rules={[{ required: true, message: '请输入系统提示词' }]}
          >
            <Input.TextArea rows={8} maxLength={20000} placeholder="定义该智能体的角色、输出要求与边界" />
          </Form.Item>
          <Form.Item label="上岗知识（可选）" name="onboarding">
            <Input.TextArea rows={4} maxLength={50000} placeholder="补充上岗说明或业务背景知识" />
          </Form.Item>
          <Form.Item label="红线（可选，每行一条）" name="taboos_text">
            <Input.TextArea rows={3} placeholder="如：不得编造教材版本" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
