import { useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Col,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Modal,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { api } from '../api'
import type {
  Employee,
  ExternalSkillRecord,
  GovernanceDashboard,
  GovernanceEvalCase,
  GovernanceEvalDataset,
  GovernanceEvalRun,
  GovernanceReview,
  GovernanceTrace,
} from '../types'

const TARGET_TYPE_LABELS: Record<string, string> = {
  employee: '员工对话问答',
  skill: '技能/工作流回归',
  workflow: '技能/工作流回归',
  rag: '知识库检索（RAG）',
}

const JUDGE_MODE_OPTIONS = [
  { label: '必须包含关键词（推荐，规则判定）', value: 'contains' },
  { label: '不能包含禁用词（规则判定）', value: 'not_contains' },
  { label: '与期望答案完全一致（规则判定）', value: 'equals' },
  { label: '匹配正则表达式（规则判定）', value: 'regex' },
  { label: '至少输出若干字（规则判定）', value: 'min_len' },
  { label: '知识库引用评测（RAG：看召回与引用）', value: 'rag' },
  { label: '自定义 JSON 规则（高级）', value: 'custom' },
]

const STATUS_COLORS: Record<string, string> = {
  completed: 'green',
  interrupted: 'orange',
  failed: 'red',
  cancelled: 'default',
  running: 'blue',
  pending: 'orange',
  submitted: 'green',
  rejected: 'red',
  expired: 'default',
  discovered: 'blue',
  verified: 'cyan',
  approved: 'green',
  installed: 'green',
  installed_disabled: 'purple',
  passed: 'green',
}

function statusTag(status: string) {
  return <Tag color={STATUS_COLORS[status] || 'default'}>{status}</Tag>
}

function formatTime(value?: string) {
  if (!value) return '—'
  return value.replace('T', ' ').slice(0, 19)
}

export default function GovernancePage({ canManage = true }: { canManage?: boolean }) {
  const { message, modal } = App.useApp()
  const [activeTab, setActiveTab] = useState('observability')
  const [employees, setEmployees] = useState<Employee[]>([])

  // 可观测
  const [dashboard, setDashboard] = useState<GovernanceDashboard | null>(null)
  const [traces, setTraces] = useState<GovernanceTrace[]>([])
  const [traceLoading, setTraceLoading] = useState(false)
  const [traceModalOpen, setTraceModalOpen] = useState(false)
  const [activeTrace, setActiveTrace] = useState<GovernanceTrace | null>(null)

  // 审核队列
  const [reviews, setReviews] = useState<GovernanceReview[]>([])
  const [reviewFilter, setReviewFilter] = useState<string>('pending')
  const [reviewLoading, setReviewLoading] = useState(false)
  const [reviewModalOpen, setReviewModalOpen] = useState(false)
  const [activeReview, setActiveReview] = useState<GovernanceReview | null>(null)
  const [reviewAnswers, setReviewAnswers] = useState<Record<string, { selected: string[]; custom: string }>>({})
  const [reviewComment, setReviewComment] = useState('')
  const [rejectReason, setRejectReason] = useState('')
  const [rejectTarget, setRejectTarget] = useState<GovernanceReview | null>(null)
  const [reviewSubmitting, setReviewSubmitting] = useState(false)

  // 评测
  const [datasets, setDatasets] = useState<GovernanceEvalDataset[]>([])
  const [activeDatasetId, setActiveDatasetId] = useState<string>('')
  const [datasetCases, setDatasetCases] = useState<GovernanceEvalCase[]>([])
  const [datasetRuns, setDatasetRuns] = useState<GovernanceEvalRun[]>([])
  const [datasetModalOpen, setDatasetModalOpen] = useState(false)
  const [caseModalOpen, setCaseModalOpen] = useState(false)
  const [evalRunning, setEvalRunning] = useState(false)
  const [exampleLoading, setExampleLoading] = useState(false)
  const [runModalOpen, setRunModalOpen] = useState(false)
  const [activeRun, setActiveRun] = useState<GovernanceEvalRun | null>(null)
  const [datasetForm] = Form.useForm()
  const [caseForm] = Form.useForm()
  const targetType = Form.useWatch('target_type', datasetForm)
  const judgeMode = Form.useWatch('judge_mode', caseForm)

  // 外部技能源
  const [externalProvider, setExternalProvider] = useState('skillhub')
  const [externalQuery, setExternalQuery] = useState('')
  const [externalRecords, setExternalRecords] = useState<ExternalSkillRecord[]>([])
  const [externalLoading, setExternalLoading] = useState(false)
  const [syncTarget, setSyncTarget] = useState<ExternalSkillRecord | null>(null)
  const [syncEmployeeId, setSyncEmployeeId] = useState<string>('')
  const [externalRejectTarget, setExternalRejectTarget] = useState<ExternalSkillRecord | null>(null)
  const [externalRejectReason, setExternalRejectReason] = useState('')

  async function loadDashboard() {
    setTraceLoading(true)
    try {
      const [dash, list] = await Promise.all([
        api.governanceDashboard(7),
        api.governanceTraces({ limit: 50 }),
      ])
      setDashboard(dash.dashboard)
      setTraces(list.items)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTraceLoading(false)
    }
  }

  async function loadReviews() {
    setReviewLoading(true)
    try {
      const data = await api.governanceReviews({
        status: reviewFilter || undefined,
        limit: 100,
      })
      setReviews(data.items)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setReviewLoading(false)
    }
  }

  async function loadDatasets() {
    try {
      const data = await api.evalDatasets()
      setDatasets(data.items)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function loadDatasetDetail(datasetId: string) {
    if (!datasetId) {
      setDatasetCases([])
      setDatasetRuns([])
      return
    }
    try {
      const detail = await api.evalDatasetDetail(datasetId)
      setDatasetCases(detail.cases)
      setDatasetRuns(detail.runs)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function loadExternal(status?: string) {
    setExternalLoading(true)
    try {
      const data = await api.externalSkills({ status, limit: 100 })
      setExternalRecords(data.items)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setExternalLoading(false)
    }
  }

  useEffect(() => {
    if (!canManage) return
    void loadDashboard()
    void loadReviews()
    void loadDatasets()
    void loadExternal()
    void api.employees().then((data) => setEmployees(data.items)).catch(() => undefined)
  }, [canManage])

  useEffect(() => {
    if (activeTab === 'reviews') void loadReviews()
    if (activeTab === 'evaluation') {
      void loadDatasets()
      if (activeDatasetId) void loadDatasetDetail(activeDatasetId)
    }
    if (activeTab === 'external') void loadExternal()
  }, [activeTab, reviewFilter])

  useEffect(() => {
    if (activeDatasetId) void loadDatasetDetail(activeDatasetId)
  }, [activeDatasetId])

  if (!canManage) {
    return (
      <div className="cq-page">
        <h2 className="cq-page-title">治理中心</h2>
        <Alert type="info" showIcon message="需要管理员权限才能查看治理中心。" />
      </div>
    )
  }

  async function openTrace(traceId: string) {
    try {
      const data = await api.governanceTraceDetail(traceId)
      setActiveTrace(data.trace)
      setTraceModalOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function exportTraceOtel(traceId: string) {
    try {
      const payload = await api.governanceTraceOtel(traceId)
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `trace-${traceId}.otel.json`
      anchor.click()
      URL.revokeObjectURL(url)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function openReviewSubmit(review: GovernanceReview) {
    setActiveReview(review)
    const initial: Record<string, { selected: string[]; custom: string }> = {}
    ;(review.items || []).forEach((item) => {
      initial[item.id] = { selected: [], custom: '' }
    })
    setReviewAnswers(initial)
    setReviewComment('')
    setReviewModalOpen(true)
  }

  async function submitReview() {
    if (!activeReview) return
    const items = activeReview.items || []
    const first = items.length ? reviewAnswers[items[0].id] : { selected: [], custom: '' }
    const selected = first?.selected || []
    const custom = first?.custom || ''
    if (!selected.length && !custom.trim() && !(reviewComment || '').trim()) {
      message.warning('请选择选项或填写内容')
      return
    }
    setReviewSubmitting(true)
    try {
      await api.submitReview(activeReview.id, {
        selected,
        custom_text: custom,
        comment: reviewComment,
        answers: items.map((item) => ({
          selected: reviewAnswers[item.id]?.selected || [],
          custom_text: reviewAnswers[item.id]?.custom || '',
        })),
      })
      message.success('审核已提交')
      setReviewModalOpen(false)
      await Promise.all([loadReviews(), loadExternal(), loadDashboard()])
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setReviewSubmitting(false)
    }
  }

  async function confirmReject() {
    if (!rejectTarget) return
    if (!rejectReason.trim()) {
      message.warning('请填写拒绝原因')
      return
    }
    setReviewSubmitting(true)
    try {
      await api.rejectReview(rejectTarget.id, { comment: rejectReason.trim() })
      message.success('已拒绝')
      setRejectTarget(null)
      setRejectReason('')
      await Promise.all([loadReviews(), loadExternal(), loadDashboard()])
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setReviewSubmitting(false)
    }
  }

  async function expireReviews() {
    try {
      const data = await api.expireReviews()
      message.success(`已关闭 ${data.expired} 条超时审核`)
      await loadReviews()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function createDataset() {
    try {
      const values = await datasetForm.validateFields()
      const targetId = values.target_type === 'rag' ? (values.target_id || '').trim() : ''
      if (values.target_type === 'rag' && !targetId) {
        message.warning('知识库检索评测需要填写员工 ID（可在员工管理页查看）')
        return
      }
      await api.createEvalDataset({
        name: values.name,
        description: values.description || '',
        target_type: values.target_type,
        target_id: targetId,
        gate_min_pass_rate: Number(values.gate_min_percent ?? 0) / 100,
      })
      message.success('评测集已创建，下一步：添加样本后点「运行评测」')
      setDatasetModalOpen(false)
      datasetForm.resetFields()
      await loadDatasets()
    } catch (error) {
      if ((error as { errorFields?: unknown }).errorFields) return
      message.error((error as Error).message)
    }
  }

  async function createExampleDataset() {
    setExampleLoading(true)
    try {
      const created = await api.createEvalDataset({
        name: '示例评测集（可直接运行）',
        description: '内置 2 条示例样本，用于演示规则判定与基线对比',
        target_type: 'employee',
        gate_min_pass_rate: 0.5,
      })
      const datasetId = created.dataset.id
      await api.addEvalCase(datasetId, {
        name: '自我介绍',
        input: '请用一句话介绍你自己。',
        expected: '任意完整的一句话回答',
        rubric: { min_len: 1 },
        source: '示例',
      })
      await api.addEvalCase(datasetId, {
        name: '输出 JSON 标记',
        input: '请只输出 JSON：{"ok": true}',
        expected: 'ok',
        rubric: { must_include: ['ok'] },
        source: '示例',
      })
      message.success('示例评测集已创建，可直接点「运行评测」')
      await loadDatasets()
      setActiveDatasetId(datasetId)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setExampleLoading(false)
    }
  }

  async function addCase() {
    if (!activeDatasetId) return
    try {
      const values = await caseForm.validateFields()
      const expected = String(values.expected || '').trim()
      let rubric: Record<string, unknown> = {}
      const mode = values.judge_mode || 'contains'
      if (mode === 'contains') {
        const words = String(values.must_include || '')
          .split(/[\n,，、;；]+/)
          .map((item) => item.trim())
          .filter(Boolean)
        if (!words.length && expected) words.push(expected)
        if (!words.length) {
          message.warning('请填写至少一个必须包含的关键词')
          return
        }
        rubric = { must_include: words }
      } else if (mode === 'not_contains') {
        const words = String(values.must_not_include || '')
          .split(/[\n,，、;；]+/)
          .map((item) => item.trim())
          .filter(Boolean)
        if (!words.length) {
          message.warning('请填写至少一个不能出现的词')
          return
        }
        rubric = { must_not_include: words }
      } else if (mode === 'equals') {
        const target = String(values.equals_text ?? expected).trim()
        if (!target) {
          message.warning('请填写期望答案或目标文本')
          return
        }
        rubric = { equals: target }
      } else if (mode === 'regex') {
        if (!String(values.regex || '').trim()) {
          message.warning('请填写正则表达式')
          return
        }
        rubric = { regex: String(values.regex).trim() }
      } else if (mode === 'min_len') {
        rubric = { min_len: Number(values.min_len || 1) }
      } else if (mode === 'rag') {
        const expectedSource = String(values.expected_source || expected).trim()
        if (!expectedSource) {
          message.warning('请填写期望命中的知识库文档/来源文件名')
          return
        }
        rubric = {
          type: 'rag',
          expected_source: expectedSource,
          k: Number(values.top_k || 5),
        }
      } else {
        if (!String(values.rubric_json || '').trim()) {
          message.warning('请填写自定义 JSON 规则')
          return
        }
        try {
          rubric = JSON.parse(values.rubric_json)
        } catch {
          message.warning('自定义规则需要是合法 JSON')
          return
        }
      }
      await api.addEvalCase(activeDatasetId, {
        name: values.name || '',
        input: values.input,
        expected,
        rubric,
        source: values.source || '',
      })
      message.success('样本已添加')
      setCaseModalOpen(false)
      caseForm.resetFields()
      await loadDatasetDetail(activeDatasetId)
    } catch (error) {
      if ((error as { errorFields?: unknown }).errorFields) return
      message.error((error as Error).message)
    }
  }

  async function runEvaluation() {
    if (!activeDatasetId) return
    setEvalRunning(true)
    try {
      const data = await api.runEvaluation(activeDatasetId, {})
      message.success(`评测完成：通过率 ${(data.run.pass_rate * 100).toFixed(1)}%`)
      await loadDatasetDetail(activeDatasetId)
      if (data.run.id) {
        const detail = await api.evalRunDetail(data.run.id)
        setActiveRun(detail.run)
        setRunModalOpen(true)
      }
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setEvalRunning(false)
    }
  }

  async function openRun(runId: string) {
    try {
      const detail = await api.evalRunDetail(runId)
      setActiveRun(detail.run)
      setRunModalOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function discover(trending: boolean) {
    setExternalLoading(true)
    try {
      const data = await api.discoverExternalSkills({
        provider: externalProvider,
        query: externalQuery.trim(),
        trending,
        limit: 10,
      })
      message.success(`发现 ${data.total} 个外部技能`)
      await loadExternal()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setExternalLoading(false)
    }
  }

  async function confirmSync() {
    if (!syncTarget) return
    if (!syncEmployeeId) {
      message.warning('请选择目标员工')
      return
    }
    setExternalLoading(true)
    try {
      const data = await api.syncExternalSkill(syncTarget.id, { employee_id: syncEmployeeId })
      if (data.external.status === 'verified') {
        message.success('校验通过，已生成审核任务，请到审核队列审批')
      } else {
        message.warning('校验未通过：已标记为 rejected，请查看扫描结果')
      }
      setSyncTarget(null)
      await Promise.all([loadExternal(), loadReviews()])
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setExternalLoading(false)
    }
  }

  async function installExternal(record: ExternalSkillRecord) {
    const employeeId = record.installed_employee_id || syncEmployeeId
    if (!employeeId) {
      message.warning('请先在「引入」时选择目标员工，或使用该记录的安装入口')
      return
    }
    setExternalLoading(true)
    try {
      const data = await api.installExternalSkill(record.id, { employee_id: employeeId })
      message.success(`已安装到员工，技能 id：${data.skill.id}（默认禁用）`)
      await loadExternal()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setExternalLoading(false)
    }
  }

  async function confirmExternalReject() {
    if (!externalRejectTarget) return
    if (!externalRejectReason.trim()) {
      message.warning('请填写驳回原因')
      return
    }
    try {
      await api.rejectExternalSkill(externalRejectTarget.id, { reason: externalRejectReason.trim() })
      message.success('已驳回')
      setExternalRejectTarget(null)
      setExternalRejectReason('')
      await Promise.all([loadExternal(), loadReviews()])
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  const traceColumns: TableColumnsType<GovernanceTrace> = [
    { title: '开始时间', dataIndex: 'started_at', width: 170, render: formatTime },
    { title: '员工', dataIndex: 'employee_id', width: 140 },
    { title: '会话', dataIndex: 'session_id', width: 130, ellipsis: true },
    { title: '渠道', dataIndex: 'channel', width: 90 },
    { title: '状态', dataIndex: 'status', width: 110, render: statusTag },
    {
      title: 'Token',
      key: 'tokens',
      width: 140,
      render: (_, record) => `${record.tokens_in} / ${record.tokens_out}`,
    },
    { title: '耗时 span', key: 'spans', width: 110, render: (_, record) => record.spans?.length ?? '—' },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_, record) => (
        <Space>
          <Button size="small" onClick={() => void openTrace(record.id)}>查看链路</Button>
        </Space>
      ),
    },
  ]

  const reviewColumns: TableColumnsType<GovernanceReview> = [
    {
      title: '标题',
      dataIndex: 'title',
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Typography.Text strong>{record.title || record.question}</Typography.Text>
          <Typography.Text type="secondary">{record.question}</Typography.Text>
        </Space>
      ),
    },
    { title: '类型', dataIndex: 'kind', width: 130, render: (value) => <Tag>{value}</Tag> },
    { title: '状态', dataIndex: 'status', width: 100, render: statusTag },
    { title: '创建时间', dataIndex: 'created_at', width: 170, render: formatTime },
    { title: '审核人', dataIndex: 'reviewer_id', width: 110, render: (value) => value || '—' },
    {
      title: '操作',
      key: 'actions',
      width: 200,
      render: (_, record) =>
        record.status === 'pending' ? (
          <Space>
            <Button size="small" type="primary" onClick={() => openReviewSubmit(record)}>通过/提交</Button>
            <Button
              size="small"
              danger
              onClick={() => {
                setRejectTarget(record)
                setRejectReason('')
              }}
            >
              拒绝
            </Button>
          </Space>
        ) : (
          <Typography.Text type="secondary">{record.comment || '已处理'}</Typography.Text>
        ),
    },
  ]

  const externalColumns: TableColumnsType<ExternalSkillRecord> = [
    {
      title: '技能',
      dataIndex: 'name',
      render: (_, record) => (
        <Space direction="vertical" size={2}>
          <Typography.Text strong>{record.name || record.external_id}</Typography.Text>
          <Typography.Text type="secondary">{record.description || record.external_id}</Typography.Text>
        </Space>
      ),
    },
    { title: '来源', dataIndex: 'provider', width: 110, render: (value) => <Tag>{value}</Tag> },
    { title: '版本', dataIndex: 'version', width: 90 },
    { title: '许可证', dataIndex: 'license', width: 90, render: (value) => value || '—' },
    { title: '状态', dataIndex: 'status', width: 110, render: statusTag },
    {
      title: '扫描结果',
      key: 'scan',
      width: 180,
      render: (_, record) => {
        const scan = record.scan_result || {}
        if (record.status === 'rejected') {
          return <Typography.Text type="danger">{String((scan.reasons || [])[0] || '未通过校验')}</Typography.Text>
        }
        if (scan.ok) {
          return (
            <Space size={4} wrap>
              <Tag color="green">通过</Tag>
              {scan.has_code ? <Tag color="orange">含脚本</Tag> : null}
            </Space>
          )
        }
        return '—'
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 230,
      render: (_, record) => (
        <Space wrap>
          {record.status === 'discovered' && (
            <Button size="small" type="primary" onClick={() => { setSyncTarget(record); setSyncEmployeeId(record.installed_employee_id || '') }}>
              引入校验
            </Button>
          )}
          {record.status === 'verified' && (
            <Typography.Text type="secondary">待审核</Typography.Text>
          )}
          {record.status === 'approved' && (
            <Button size="small" type="primary" onClick={() => void installExternal(record)}>
              安装
            </Button>
          )}
          {record.status === 'installed' && (
            <Tag color="purple">已安装（禁用）</Tag>
          )}
          {['discovered', 'verified', 'approved'].includes(record.status) && (
            <Button
              size="small"
              danger
              onClick={() => { setExternalRejectTarget(record); setExternalRejectReason('') }}
            >
              驳回
            </Button>
          )}
        </Space>
      ),
    },
  ]

  const datasetColumns: TableColumnsType<GovernanceEvalDataset> = [
    { title: '评测集', dataIndex: 'name' },
    { title: '类型', dataIndex: 'target_type', width: 140, render: (value) => <Tag>{TARGET_TYPE_LABELS[value] || value}</Tag> },
    { title: '门禁通过率', dataIndex: 'gate_min_pass_rate', width: 120, render: (value) => `${(Number(value || 0) * 100).toFixed(0)}%` },
    { title: '创建时间', dataIndex: 'created_at', width: 170, render: formatTime },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_, record) => (
        <Space>
          <Button size="small" type="link" onClick={() => setActiveDatasetId(record.id)}>
            进入详情
          </Button>
          <Button
            size="small"
            danger
            onClick={() => {
              modal.confirm({
                title: '删除评测集',
                content: `确定删除「${record.name}」及其样本/运行记录？`,
                onOk: async () => {
                  await api.deleteEvalDataset(record.id)
                  message.success('已删除')
                  if (activeDatasetId === record.id) setActiveDatasetId('')
                  await loadDatasets()
                },
              })
            }}
          >
            删除
          </Button>
        </Space>
      ),
    },
  ]

  const caseColumns: TableColumnsType<GovernanceEvalCase> = [
    { title: '样本', dataIndex: 'name' },
    { title: '输入', dataIndex: 'input', ellipsis: true },
    { title: '期望', dataIndex: 'expected', ellipsis: true },
    {
      title: '评分规则',
      dataIndex: 'rubric',
      width: 220,
      render: (value: Record<string, unknown>) => (
        <Typography.Text code>{JSON.stringify(value || {})}</Typography.Text>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 90,
      render: (_, record) => (
        <Button
          size="small"
          danger
          onClick={async () => {
            await api.deleteEvalCase(record.dataset_id, record.id)
            await loadDatasetDetail(activeDatasetId)
          }}
        >
          删除
        </Button>
      ),
    },
  ]

  const runColumns: TableColumnsType<GovernanceEvalRun> = [
    { title: '运行时间', dataIndex: 'created_at', width: 170, render: formatTime },
    { title: '通过率', dataIndex: 'pass_rate', width: 100, render: (value) => `${(Number(value) * 100).toFixed(1)}%` },
    { title: '平均分', dataIndex: 'avg_score', width: 90, render: (value) => Number(value || 0).toFixed(2) },
    { title: '平均延迟', dataIndex: 'avg_latency_ms', width: 100, render: (value) => `${value} ms` },
    {
      title: '门禁',
      dataIndex: 'gate_passed',
      width: 110,
      render: (value, record) => (
        <Tag color={value ? 'green' : 'red'}>{value ? '通过' : '未通过'}</Tag>
      ),
    },
    {
      title: '基线 diff',
      key: 'diff',
      width: 130,
      render: (_, record) => {
        const delta = record.summary?.baseline_diff?.pass_rate_delta
        if (delta === undefined) return '—'
        const num = Number(delta)
        return <Tag color={num < 0 ? 'red' : 'green'}>{num >= 0 ? '+' : ''}{(num * 100).toFixed(1)}%</Tag>
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      render: (_, record) => (
        <Button size="small" onClick={() => void openRun(record.id)}>查看报告</Button>
      ),
    },
  ]

  const totalTokens = dashboard?.tokens.total ?? 0
  const activeDataset = datasets.find((item) => item.id === activeDatasetId) || null

  return (
    <div className="cq-page">
      <h2 className="cq-page-title">治理中心</h2>
      <p className="cq-page-desc">
        运行链路可观测、人工审核队列、评测回归与外部技能源接入。
      </p>
      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: 'observability',
            label: '运行可观测',
            children: (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                {dashboard && (
                  <Row gutter={[12, 12]}>
                    <Col span={4}><Card size="small"><Statistic title="运行数" value={dashboard.runs.total} /></Card></Col>
                    <Col span={4}><Card size="small"><Statistic title="成功率" value={dashboard.runs.success_rate * 100} suffix="%" precision={1} /></Card></Col>
                    <Col span={4}><Card size="small"><Statistic title="Token 总量" value={totalTokens} /></Card></Col>
                    <Col span={4}><Card size="small"><Statistic title="P95 延迟" value={dashboard.latency_ms.p95} suffix="ms" /></Card></Col>
                    <Col span={4}><Card size="small"><Statistic title="工具失败率" value={dashboard.tools.failure_rate * 100} suffix="%" precision={1} /></Card></Col>
                    <Col span={4}><Card size="small"><Statistic title="待审核" value={dashboard.reviews.pending} /></Card></Col>
                  </Row>
                )}
                {dashboard && dashboard.tools.top.length > 0 && (
                  <Card size="small" title="工具调用 Top">
                    <Space wrap>
                      {dashboard.tools.top.map((tool) => (
                        <Tag key={tool.name} color={tool.failed > 0 ? 'red' : 'blue'}>
                          {tool.name} · {tool.calls} 次 / 失败 {tool.failed} / 均 {tool.avg_ms}ms
                        </Tag>
                      ))}
                    </Space>
                  </Card>
                )}
                <Card
                  size="small"
                  title="运行链路"
                  extra={<Button size="small" onClick={() => void loadDashboard()} loading={traceLoading}>刷新</Button>}
                >
                  <Table<GovernanceTrace>
                    size="small"
                    rowKey="id"
                    loading={traceLoading}
                    columns={traceColumns}
                    dataSource={traces}
                    pagination={{ pageSize: 10 }}
                  />
                </Card>
              </Space>
            ),
          },
          {
            key: 'reviews',
            label: '审核队列',
            children: (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Space wrap>
                  <Select
                    value={reviewFilter}
                    onChange={setReviewFilter}
                    style={{ width: 150 }}
                    options={[
                      { label: '待审核', value: 'pending' },
                      { label: '已提交', value: 'submitted' },
                      { label: '已拒绝', value: 'rejected' },
                      { label: '已超时', value: 'expired' },
                      { label: '全部', value: '' },
                    ]}
                  />
                  <Button onClick={() => void loadReviews()} loading={reviewLoading}>刷新</Button>
                  <Button onClick={() => void expireReviews()}>关闭超时任务</Button>
                </Space>
                <Table<GovernanceReview>
                  size="small"
                  rowKey="id"
                  loading={reviewLoading}
                  columns={reviewColumns}
                  dataSource={reviews}
                  pagination={{ pageSize: 10 }}
                />
              </Space>
            ),
          },
          {
            key: 'evaluation',
            label: '评测中心',
            children: activeDatasetId ? (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Space wrap>
                  <Button
                    onClick={() => {
                      setActiveDatasetId('')
                      void loadDatasets()
                    }}
                  >
                    ← 返回评测集列表
                  </Button>
                </Space>
                <Card
                  size="small"
                  title={activeDataset?.name || '评测集详情'}
                  extra={
                    <Space>
                      <Button
                        size="small"
                        onClick={() => {
                          caseForm.resetFields()
                          caseForm.setFieldsValue({ judge_mode: 'contains', top_k: 5, min_len: 1 })
                          setCaseModalOpen(true)
                        }}
                      >
                        添加样本
                      </Button>
                      <Button size="small" type="primary" loading={evalRunning} onClick={() => void runEvaluation()}>
                        运行评测
                      </Button>
                    </Space>
                  }
                >
                  <Space direction="vertical" size={6} style={{ width: '100%' }}>
                    <Space wrap>
                      <Tag color="blue">{TARGET_TYPE_LABELS[activeDataset?.target_type || ''] || activeDataset?.target_type}</Tag>
                      <Tag>门禁最低通过率：{((activeDataset?.gate_min_pass_rate || 0) * 100).toFixed(0)}%</Tag>
                      <Typography.Text type="secondary">
                        {activeDataset?.description || '暂无说明'}
                      </Typography.Text>
                    </Space>
                    {activeDataset?.target_type === 'rag' && activeDataset?.target_id && (
                      <Typography.Text type="secondary">
                        检索员工知识库：{activeDataset.target_id}
                      </Typography.Text>
                    )}
                  </Space>
                </Card>
                <Card size="small" title={`样本（${datasetCases.length}）`}>
                  <Table<GovernanceEvalCase>
                    size="small"
                    rowKey="id"
                    columns={caseColumns}
                    dataSource={datasetCases}
                    pagination={{ pageSize: 8 }}
                  />
                </Card>
                <Card size="small" title={`运行记录（${datasetRuns.length}）`}>
                  <Table<GovernanceEvalRun>
                    size="small"
                    rowKey="id"
                    columns={runColumns}
                    dataSource={datasetRuns}
                    pagination={{ pageSize: 8 }}
                  />
                </Card>
              </Space>
            ) : (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Alert
                  type="info"
                  showIcon
                  message="三步使用：① 新建评测集（或一键创建示例）② 进入详情添加样本（输入 + 判定方式）③ 点「运行评测」看报告。"
                  description="运行评测会用「模型管理」里当前默认模型逐条回答样本输入，可能耗时并消耗 token；没配置默认模型时样本会记为 error。第一次使用建议先点「创建示例评测集」直接体验报告与基线对比。"
                />
                <Card
                  size="small"
                  title="评测集"
                  extra={
                    <Space>
                      <Button size="small" loading={exampleLoading} onClick={() => void createExampleDataset()}>
                        创建示例评测集
                      </Button>
                      <Button
                        size="small"
                        type="primary"
                        onClick={() => {
                          datasetForm.resetFields()
                          datasetForm.setFieldsValue({ target_type: 'employee', gate_min_percent: 0 })
                          setDatasetModalOpen(true)
                        }}
                      >
                        新建评测集
                      </Button>
                    </Space>
                  }
                >
                  <Table<GovernanceEvalDataset>
                    size="small"
                    rowKey="id"
                    columns={datasetColumns}
                    dataSource={datasets}
                    pagination={false}
                  />
                </Card>
              </Space>
            ),
          },
          {
            key: 'external',
            label: '外部技能源',
            children: (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Alert
                  type="info"
                  showIcon
                  message="外部技能默认不可信：下载后先做路径/大小/静态扫描校验，再由管理员在审核队列通过，安装后默认禁用。"
                />
                <Space wrap>
                  <Select
                    value={externalProvider}
                    onChange={setExternalProvider}
                    style={{ width: 150 }}
                    options={[
                      { label: 'SkillHub', value: 'skillhub' },
                      { label: 'skills.sh', value: 'skills_sh' },
                    ]}
                  />
                  <Input
                    placeholder="搜索技能关键词"
                    value={externalQuery}
                    onChange={(event) => setExternalQuery(event.target.value)}
                    onPressEnter={() => void discover(false)}
                    style={{ width: 240 }}
                  />
                  <Button type="primary" loading={externalLoading} onClick={() => void discover(false)}>
                    搜索
                  </Button>
                  <Button loading={externalLoading} onClick={() => void discover(true)}>
                    热门
                  </Button>
                  <Button onClick={() => void loadExternal()} loading={externalLoading}>刷新已接入</Button>
                </Space>
                <Table<ExternalSkillRecord>
                  size="small"
                  rowKey="id"
                  loading={externalLoading}
                  columns={externalColumns}
                  dataSource={externalRecords}
                  pagination={{ pageSize: 10 }}
                />
              </Space>
            ),
          },
        ]}
      />

      {/* 运行链路详情 */}
      <Modal
        open={traceModalOpen}
        onCancel={() => setTraceModalOpen(false)}
        title="运行链路详情"
        width={900}
        footer={
          <Space>
            {activeTrace && (
              <Button onClick={() => void exportTraceOtel(activeTrace.id)}>导出 OTel JSON</Button>
            )}
            <Button onClick={() => setTraceModalOpen(false)}>关闭</Button>
          </Space>
        }
      >
        {activeTrace && (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="Trace ID">{activeTrace.id}</Descriptions.Item>
              <Descriptions.Item label="状态">{statusTag(activeTrace.status)}</Descriptions.Item>
              <Descriptions.Item label="员工">{activeTrace.employee_id || '—'}</Descriptions.Item>
              <Descriptions.Item label="会话">{activeTrace.session_id || '—'}</Descriptions.Item>
              <Descriptions.Item label="开始">{formatTime(activeTrace.started_at)}</Descriptions.Item>
              <Descriptions.Item label="结束">{formatTime(activeTrace.ended_at)}</Descriptions.Item>
              <Descriptions.Item label="Token">{activeTrace.tokens_in} / {activeTrace.tokens_out}</Descriptions.Item>
              <Descriptions.Item label="成本">{activeTrace.cost}</Descriptions.Item>
            </Descriptions>
            <Table
              size="small"
              rowKey="id"
              pagination={false}
              dataSource={activeTrace.spans || []}
              columns={[
                { title: '类型', dataIndex: 'kind', width: 80, render: (value) => <Tag>{value}</Tag> },
                { title: '名称', dataIndex: 'name' },
                { title: '状态', dataIndex: 'status', width: 100, render: statusTag },
                { title: '耗时', dataIndex: 'duration_ms', width: 90, render: (value) => `${value} ms` },
                { title: 'Token', key: 'tokens', width: 110, render: (_, record: any) => `${record.tokens_in}/${record.tokens_out}` },
                { title: '错误', dataIndex: 'error', ellipsis: true },
              ]}
            />
          </Space>
        )}
      </Modal>

      {/* 审核提交 */}
      <Modal
        open={reviewModalOpen}
        onCancel={() => setReviewModalOpen(false)}
        title={activeReview?.title || '人工审核'}
        onOk={() => void submitReview()}
        confirmLoading={reviewSubmitting}
        okText="提交"
      >
        {activeReview && (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Typography.Paragraph type="secondary">{activeReview.question}</Typography.Paragraph>
            {(activeReview.items || []).map((item) => (
              <Card key={item.id} size="small" title={item.question}>
                <Checkbox.Group
                  value={reviewAnswers[item.id]?.selected || []}
                  onChange={(values) => {
                    const selected = values.map(String)
                    const next = Array.isArray(selected) ? selected : [String(selected)]
                    setReviewAnswers((prev) => ({
                      ...prev,
                      [item.id]: {
                        selected: item.multiple ? next : next.slice(-1),
                        custom: prev[item.id]?.custom || '',
                      },
                    }))
                  }}
                  options={(item.options || []).map((option) => ({ label: option.label, value: option.value }))}
                />
                {item.allow_other && (
                  <Input
                    placeholder="其他补充内容（可选）"
                    value={reviewAnswers[item.id]?.custom || ''}
                    onChange={(event) => setReviewAnswers((prev) => ({
                      ...prev,
                      [item.id]: {
                        selected: prev[item.id]?.selected || [],
                        custom: event.target.value,
                      },
                    }))}
                    style={{ marginTop: 8 }}
                  />
                )}
              </Card>
            ))}
            <Input.TextArea
              rows={2}
              placeholder="审核意见（可选）"
              value={reviewComment}
              onChange={(event) => setReviewComment(event.target.value)}
            />
          </Space>
        )}
      </Modal>

      {/* 拒绝审核 */}
      <Modal
        open={Boolean(rejectTarget)}
        onCancel={() => setRejectTarget(null)}
        title="拒绝审核"
        onOk={() => void confirmReject()}
        confirmLoading={reviewSubmitting}
        okButtonProps={{ danger: true }}
      >
        <Typography.Paragraph type="secondary">
          {rejectTarget?.title || rejectTarget?.question}
        </Typography.Paragraph>
        <Input.TextArea
          rows={3}
          placeholder="请填写拒绝原因（必填）"
          value={rejectReason}
          onChange={(event) => setRejectReason(event.target.value)}
        />
      </Modal>

      {/* 新建评测集 */}
      <Modal
        open={datasetModalOpen}
        onCancel={() => setDatasetModalOpen(false)}
        title="新建评测集"
        onOk={() => void createDataset()}
        okText="创建"
      >
        <Form form={datasetForm} layout="vertical" initialValues={{ target_type: 'employee', gate_min_percent: 0 }}>
          <Form.Item name="name" label="评测集名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input maxLength={120} placeholder="如：合同问答回归集 / 客服话术评测" />
          </Form.Item>
          <Form.Item name="description" label="说明（可选）">
            <Input.TextArea rows={2} placeholder="记录这批评测集测什么、来源是什么" />
          </Form.Item>
          <Form.Item
            name="target_type"
            label="评测类型"
            extra="员工对话与技能回归都是「给一个问题 → 看模型回答是否符合规则」；知识库检索会额外计算召回与引用命中。"
          >
            <Select
              options={[
                { label: '员工对话问答（模型直接作答）', value: 'employee' },
                { label: '技能 / 工作流回归（模型作答后按规则判定）', value: 'skill' },
                { label: '知识库检索 RAG（计算 recall@k / 引用准确率）', value: 'rag' },
              ]}
            />
          </Form.Item>
          {targetType === 'rag' && (
            <Form.Item
              name="target_id"
              label="检索哪个员工的知识库（员工 ID）"
              extra="填写员工 ID，可在「员工管理」列表查看；本次评测会检索该员工的知识库。"
              rules={[{ required: true, message: '请填写员工 ID' }]}
            >
              <Input placeholder="如 contract-reviewer" />
            </Form.Item>
          )}
          <Form.Item
            name="gate_min_percent"
            label="门禁最低通过率（%）"
            extra="通过率低于该值时报告标红（门禁未通过）；填 0 表示不设通过率门禁，仅记录结果。"
          >
            <InputNumber min={0} max={100} step={5} addonAfter="%" style={{ width: '100%' }} />
          </Form.Item>
        </Form>
      </Modal>

      {/* 添加样本 */}
      <Modal
        open={caseModalOpen}
        onCancel={() => setCaseModalOpen(false)}
        title="添加评测样本"
        onOk={() => void addCase()}
        okText="添加"
        width={680}
      >
        <Form form={caseForm} layout="vertical" initialValues={{ judge_mode: 'contains', top_k: 5, min_len: 1 }}>
          <Form.Item name="name" label="样本名称（可选）">
            <Input placeholder="可空，默认取输入前 40 字" />
          </Form.Item>
          <Form.Item name="input" label="输入问题" rules={[{ required: true, message: '请输入要测的问题' }]}>
            <Input.TextArea rows={3} placeholder="会原样发给当前默认模型，例如：合同预付款比例超过 50% 有什么风险？" />
          </Form.Item>
          <Form.Item
            name="expected"
            label="期望答案 / 期望命中的来源（可选）"
            extra="仅用于对照展示；具体怎么判分由下面的「判定方式」决定。"
          >
            <Input placeholder="如：应提到预付款比例过高、缺少里程碑绑定等风险" />
          </Form.Item>
          <Form.Item name="judge_mode" label="判定方式">
            <Select options={JUDGE_MODE_OPTIONS} />
          </Form.Item>
          {judgeMode === 'contains' && (
            <Form.Item
              name="must_include"
              label="必须包含的关键词"
              extra="每行或逗号分隔一个词；输出必须全部包含才算通过。留空则默认用上面的期望答案。"
            >
              <Input.TextArea rows={2} placeholder="例如：预付款比例&#10;风险" />
            </Form.Item>
          )}
          {judgeMode === 'not_contains' && (
            <Form.Item
              name="must_not_include"
              label="不能出现的词"
              extra="每行或逗号分隔一个词；出现任意一个即判失败。"
            >
              <Input.TextArea rows={2} placeholder="例如：无法回答&#10;抱歉" />
            </Form.Item>
          )}
          {judgeMode === 'equals' && (
            <Form.Item
              name="equals_text"
              label="要求完全一致的文本"
              extra="模型输出去掉首尾空白后必须与该文本完全相同。留空则用期望答案。"
            >
              <Input />
            </Form.Item>
          )}
          {judgeMode === 'regex' && (
            <Form.Item name="regex" label="正则表达式" extra="模型输出能匹配该正则即通过。">
              <Input placeholder="例如：风险等级[:：]\\s*高" />
            </Form.Item>
          )}
          {judgeMode === 'min_len' && (
            <Form.Item name="min_len" label="最少输出字数" extra="输出去掉首尾空白后长度不低于该值。">
              <InputNumber min={1} max={100000} style={{ width: '100%' }} />
            </Form.Item>
          )}
          {judgeMode === 'rag' && (
            <>
              <Form.Item
                name="expected_source"
                label="期望命中的知识库来源（文档名/文件名）"
                extra="检索前 K 条里出现该来源算召回成功；模型回答里出现该来源算引用准确。留空则用上面的期望答案。"
              >
                <Input placeholder="如：付款条款说明.md" />
              </Form.Item>
              <Form.Item name="top_k" label="召回条数 K" extra="默认取前 5 条计算 recall@K。">
                <InputNumber min={1} max={50} style={{ width: '100%' }} />
              </Form.Item>
            </>
          )}
          {judgeMode === 'custom' && (
            <Form.Item
              name="rubric_json"
              label="自定义 JSON 规则（高级）"
              extra='可用字段：must_include / must_not_include / equals / regex / min_len；RAG：{"type":"rag","expected_source":"doc.md","k":5}'
            >
              <Input.TextArea rows={4} placeholder='{"must_include":["通过"],"must_not_include":["失败"]}' />
            </Form.Item>
          )}
          <Form.Item name="source" label="样本来源（可选）">
            <Input placeholder="如：线上失败案例 / 人工标注 / 客户验收" />
          </Form.Item>
        </Form>
      </Modal>

      {/* 评测报告 */}
      <Modal
        open={runModalOpen}
        onCancel={() => setRunModalOpen(false)}
        title="评测报告"
        width={980}
        footer={<Button onClick={() => setRunModalOpen(false)}>关闭</Button>}
      >
        {activeRun && (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Alert
              type={activeRun.gate_passed ? 'success' : 'error'}
              showIcon
              message={activeRun.gate_passed ? '门禁通过' : `门禁未通过：${activeRun.gate_reason || '未知原因'}`}
            />
            <Descriptions size="small" bordered column={3}>
              <Descriptions.Item label="通过率">{(activeRun.pass_rate * 100).toFixed(1)}%（{activeRun.passed}/{activeRun.total}）</Descriptions.Item>
              <Descriptions.Item label="平均分">{Number(activeRun.avg_score || 0).toFixed(2)}</Descriptions.Item>
              <Descriptions.Item label="平均延迟">{activeRun.avg_latency_ms} ms</Descriptions.Item>
              <Descriptions.Item label="模型">{activeRun.model || '—'}</Descriptions.Item>
              <Descriptions.Item label="提示词版本">{activeRun.prompt_version || '—'}</Descriptions.Item>
              <Descriptions.Item label="知识库版本">{activeRun.kb_version || '—'}</Descriptions.Item>
            </Descriptions>
            {activeRun.summary?.baseline_diff && (
              <Card size="small" title="与基线对比">
                <Space wrap>
                  <Tag color={activeRun.summary.baseline_diff.pass_rate_delta >= 0 ? 'green' : 'red'}>
                    通过率 {activeRun.summary.baseline_diff.pass_rate_delta >= 0 ? '+' : ''}
                    {(activeRun.summary.baseline_diff.pass_rate_delta * 100).toFixed(1)}%
                  </Tag>
                  <Tag>平均分 {activeRun.summary.baseline_diff.avg_score_delta >= 0 ? '+' : ''}{activeRun.summary.baseline_diff.avg_score_delta}</Tag>
                  <Tag>延迟 {activeRun.summary.baseline_diff.avg_latency_ms_delta >= 0 ? '+' : ''}{activeRun.summary.baseline_diff.avg_latency_ms_delta}ms</Tag>
                </Space>
                {activeRun.summary.baseline_diff.regressions?.length > 0 && (
                  <div style={{ marginTop: 8 }}>
                    <Typography.Text type="danger">回归用例：{activeRun.summary.baseline_diff.regressions.join('、')}</Typography.Text>
                  </div>
                )}
                {activeRun.summary.baseline_diff.improvements?.length > 0 && (
                  <div style={{ marginTop: 4 }}>
                    <Typography.Text type="success">改善用例：{activeRun.summary.baseline_diff.improvements.join('、')}</Typography.Text>
                  </div>
                )}
              </Card>
            )}
            {activeRun.summary?.metrics && Object.keys(activeRun.summary.metrics).length > 0 && (
              <Card size="small" title="检索指标">
                <Space wrap>
                  {Object.entries(activeRun.summary.metrics).map(([key, value]) => (
                    <Tag key={key} color="blue">{key}: {Number(value).toFixed(3)}</Tag>
                  ))}
                </Space>
              </Card>
            )}
            <Table
              size="small"
              rowKey="id"
              pagination={{ pageSize: 8 }}
              dataSource={activeRun.results || []}
              columns={[
                { title: '样本', dataIndex: 'case_name' },
                { title: '状态', dataIndex: 'status', width: 90, render: statusTag },
                { title: '得分', dataIndex: 'score', width: 80 },
                { title: '延迟', dataIndex: 'latency_ms', width: 90, render: (value: number) => `${value} ms` },
                { title: '输出摘要', dataIndex: 'output', ellipsis: true },
                {
                  title: '指标',
                  dataIndex: 'metrics',
                  width: 160,
                  render: (metrics: Record<string, number>) =>
                    metrics && Object.keys(metrics).length
                      ? Object.entries(metrics).map(([key, value]) => <Tag key={key}>{key}: {value}</Tag>)
                      : '—',
                },
              ]}
            />
          </Space>
        )}
      </Modal>

      {/* 外部技能引入 */}
      <Modal
        open={Boolean(syncTarget)}
        onCancel={() => setSyncTarget(null)}
        title={`引入外部技能：${syncTarget?.name || syncTarget?.external_id || ''}`}
        onOk={() => void confirmSync()}
        confirmLoading={externalLoading}
        okText="下载并校验"
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="将下载技能包并做路径/大小/静态扫描校验；校验通过后自动生成审核任务，不影响现有员工技能。"
          />
          <Select
            placeholder="选择目标员工"
            value={syncEmployeeId || undefined}
            onChange={setSyncEmployeeId}
            style={{ width: '100%' }}
            options={employees.map((item) => ({
              label: `${item.name}（${item.employee_id}）`,
              value: item.employee_id,
            }))}
          />
        </Space>
      </Modal>

      {/* 外部技能驳回 */}
      <Modal
        open={Boolean(externalRejectTarget)}
        onCancel={() => setExternalRejectTarget(null)}
        title="驳回外部技能"
        onOk={() => void confirmExternalReject()}
        okButtonProps={{ danger: true }}
      >
        <Input.TextArea
          rows={3}
          placeholder="请填写驳回原因"
          value={externalRejectReason}
          onChange={(event) => setExternalRejectReason(event.target.value)}
        />
      </Modal>
    </div>
  )
}
