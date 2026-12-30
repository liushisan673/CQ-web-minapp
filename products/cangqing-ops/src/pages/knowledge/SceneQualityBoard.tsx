import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlayCircleOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  knowledgeApi,
  type KnowledgeSceneDocumentSummary,
  type QualityConfig,
  type QualityIssue,
  type QualityIssueDetail,
  type QualityRun,
  type QualitySummary,
} from '../../api/knowledge'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import { formatDateTime } from '../../utils/format'

const ISSUE_TYPE_LABEL: Record<string, string> = {
  empty_chunk: '空切片',
  chapter_missing: '章节缺失',
  chapter_attribution_low: '章节归属过低',
  parse_warning: '解析告警',
  ocr_unavailable: 'OCR 不可用',
  ocr_low_confidence: 'OCR 低置信',
  page_locator_missing: '页码/定位缺失',
  parse_failed: '解析未完成',
}

const ISSUE_STATUS_LABEL: Record<string, string> = {
  open: '待处理',
  in_progress: '处置中',
  resolved: '已解决',
  verified: '已复核',
  ignored: '已忽略',
}

const SEVERITY_LABEL: Record<string, string> = {
  low: '低', medium: '中', high: '高',
}

const RUN_STATUS_LABEL: Record<string, string> = {
  queued: '排队中', running: '执行中', succeeded: '已完成', failed: '失败',
}

type RuleFieldMeta = {
  key: string
  label: string
  kind: 'int' | 'float' | 'patterns'
  min?: number
  max?: number
  step?: number
}

type RuleMeta = {
  key: string
  label: string
  description: string
  fields: RuleFieldMeta[]
}

const RULE_META: RuleMeta[] = [
  {
    key: 'empty_chunk', label: '空切片', description: '切片内容长度小于阈值的切片数量超过 0 时报告问题。',
    fields: [{ key: 'min_chunk_chars', label: '最小切片字符数', kind: 'int', min: 0, max: 10000 }],
  },
  {
    key: 'chapter_missing', label: '章节缺失', description: '物化章节数低于阈值时报告问题。',
    fields: [{ key: 'min_chapters', label: '最少章节数', kind: 'int', min: 0, max: 1000 }],
  },
  {
    key: 'chapter_attribution_low', label: '章节归属比例过低', description: '带章节路径的切片占比低于阈值时报告问题。',
    fields: [{ key: 'min_attribution_ratio', label: '最低归属比例（0-1）', kind: 'float', min: 0, max: 1, step: 0.05 }],
  },
  {
    key: 'parse_warning', label: '解析告警', description: '解析 warnings 中存在未被忽略的告警时报告问题。',
    fields: [{ key: 'ignore_patterns', label: '忽略告警前缀/名称', kind: 'patterns' }],
  },
  {
    key: 'ocr_unavailable', label: 'OCR 不可用', description: '解析告警包含 OCR 不可用/失败时报告问题。',
    fields: [],
  },
  {
    key: 'ocr_low_confidence', label: 'OCR 低置信', description: '低置信块占比超过阈值时报告问题（需结构化解析产物含置信度）。',
    fields: [
      { key: 'min_confidence', label: '置信度下限（0-1）', kind: 'float', min: 0, max: 1, step: 0.05 },
      { key: 'max_low_confidence_ratio', label: '低置信块占比上限（0-1）', kind: 'float', min: 0, max: 1, step: 0.05 },
      { key: 'min_blocks', label: '最少置信块数', kind: 'int', min: 0, max: 100000 },
    ],
  },
  {
    key: 'page_locator_missing', label: '页码/定位缺失', description: '带页码或定位信息的切片占比低于阈值时报告问题。',
    fields: [{ key: 'min_ratio', label: '最低定位比例（0-1）', kind: 'float', min: 0, max: 1, step: 0.05 }],
  },
  {
    key: 'parse_failed', label: '解析未完成/失败', description: '文档或当前版本未处于可检索完成状态时报告问题。',
    fields: [],
  },
]

const SEVERITY_OPTIONS = Object.entries(SEVERITY_LABEL).map(([value, label]) => ({ value, label }))

const DISPOSE_ACTIONS_BY_STATUS: Record<string, Array<{ value: string; label: string }>> = {
  open: [
    { value: 'start', label: '开始处置' },
    { value: 'resolve', label: '标记已解决' },
    { value: 'ignore', label: '忽略' },
  ],
  in_progress: [
    { value: 'resolve', label: '标记已解决' },
    { value: 'ignore', label: '忽略' },
  ],
  resolved: [
    { value: 'verify', label: '复核通过' },
    { value: 'reject', label: '复核驳回' },
    { value: 'reopen', label: '重新打开' },
  ],
  verified: [
    { value: 'reject', label: '复核驳回' },
    { value: 'reopen', label: '重新打开' },
  ],
  ignored: [
    { value: 'reopen', label: '重新打开' },
  ],
}

function severityTag(severity: string) {
  const color = severity === 'high' ? 'red' : severity === 'medium' ? 'orange' : 'blue'
  return <Tag color={color}>{SEVERITY_LABEL[severity] ?? severity}</Tag>
}

function issueStatusTag(status: string) {
  const color = status === 'open' ? 'red' : status === 'in_progress' ? 'orange'
    : status === 'resolved' ? 'blue' : status === 'verified' ? 'green' : 'default'
  return <Tag color={color}>{ISSUE_STATUS_LABEL[status] ?? status}</Tag>
}

function runStatusTag(status: string) {
  const color = status === 'succeeded' ? 'green' : status === 'failed' ? 'red'
    : status === 'running' ? 'blue' : 'default'
  return <Tag color={color}>{RUN_STATUS_LABEL[status] ?? status}</Tag>
}

function buildConfigFormValues(config: QualityConfig) {
  const rules: Record<string, unknown> = {}
  for (const meta of RULE_META) {
    const rule = config.rules?.[meta.key] || { enabled: true, severity: 'medium' }
    rules[meta.key] = { ...rule }
  }
  return { enabled: config.enabled, rules }
}

export default function SceneQualityBoard({ sceneId }: { sceneId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.knowledge.manage')

  const [summary, setSummary] = useState<QualitySummary | null>(null)
  const [runs, setRuns] = useState<QualityRun[]>([])
  const [issues, setIssues] = useState<QualityIssue[]>([])
  const [issueTotal, setIssueTotal] = useState(0)
  const [docs, setDocs] = useState<KnowledgeSceneDocumentSummary[]>([])
  const [loading, setLoading] = useState(false)
  const [running, setRunning] = useState(false)
  const [filters, setFilters] = useState({ status: '', issue_type: '', severity: '', q: '' })
  const [qInput, setQInput] = useState('')

  const [configOpen, setConfigOpen] = useState(false)
  const [configForm] = Form.useForm()
  const [savingConfig, setSavingConfig] = useState(false)

  const [issueId, setIssueId] = useState('')
  const [issueDetail, setIssueDetail] = useState<QualityIssueDetail | null>(null)
  const [issueLoading, setIssueLoading] = useState(false)
  const [disposeForm] = Form.useForm()
  const [disposing, setDisposing] = useState(false)

  const docNameMap = useMemo(() => {
    const map: Record<string, string> = {}
    for (const doc of docs) map[doc.id] = doc.file_name
    return map
  }, [docs])

  const loadAll = useCallback(async () => {
    setLoading(true)
    try {
      const [summaryData, runsData, issuesData, docsData] = await Promise.all([
        knowledgeApi.getQualitySummary(sceneId),
        knowledgeApi.listQualityRuns(sceneId, { limit: 10 }),
        knowledgeApi.listQualityIssues(sceneId, {
          status: filters.status || undefined,
          issue_type: filters.issue_type || undefined,
          severity: filters.severity || undefined,
          q: filters.q || undefined,
          limit: 50,
        }),
        knowledgeApi.listSceneDocuments(sceneId, { limit: 200 }),
      ])
      setSummary(summaryData)
      setRuns(runsData.items ?? [])
      setIssues(issuesData.items ?? [])
      setIssueTotal(issuesData.page?.total ?? issuesData.items?.length ?? 0)
      setDocs(docsData.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载质量看板失败'))
    } finally {
      setLoading(false)
    }
  }, [sceneId, filters, message])

  useEffect(() => { void loadAll() }, [loadAll])

  async function runCheck() {
    setRunning(true)
    try {
      await knowledgeApi.createQualityCheck(sceneId)
      message.success('质检任务已创建并进入后台任务队列，完成后刷新即可查看结果')
      await loadAll()
    } catch (err) {
      message.error(errorMessage(err, '发起质检任务失败'))
    } finally {
      setRunning(false)
    }
  }

  function openConfig() {
    const config = summary?.config || { enabled: true, rules: {} }
    configForm.setFieldsValue(buildConfigFormValues(config))
    setConfigOpen(true)
  }

  async function submitConfig() {
    let values
    try { values = await configForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写配置变更原因')
      return
    }
    const rules: Record<string, unknown> = {}
    for (const meta of RULE_META) {
      const rule = values.rules?.[meta.key] || {}
      rules[meta.key] = { ...rule }
    }
    setSavingConfig(true)
    try {
      await knowledgeApi.putQualityConfig({ enabled: Boolean(values.enabled), rules }, reason)
      message.success('质量规则配置已保存')
      setConfigOpen(false)
      await loadAll()
    } catch (err) {
      message.error(errorMessage(err, '保存质量规则配置失败'))
    } finally {
      setSavingConfig(false)
    }
  }

  async function openIssue(id: string) {
    setIssueId(id)
    setIssueLoading(true)
    setIssueDetail(null)
    disposeForm.resetFields()
    try {
      const data = await knowledgeApi.getQualityIssue(sceneId, id)
      setIssueDetail(data)
      const actions = DISPOSE_ACTIONS_BY_STATUS[data.status] || []
      disposeForm.setFieldsValue({ action: actions[0]?.value })
    } catch (err) {
      message.error(errorMessage(err, '加载质量问题详情失败'))
    } finally {
      setIssueLoading(false)
    }
  }

  async function submitDispose() {
    if (!issueDetail) return
    let values
    try { values = await disposeForm.validateFields() } catch { return }
    const reason = String(values.reason || '').trim()
    if (!reason) {
      message.warning('请填写处置原因')
      return
    }
    setDisposing(true)
    try {
      const updated = await knowledgeApi.disposeQualityIssue(
        sceneId, issueDetail.id,
        { action: values.action, note: values.note || '' },
        reason,
      )
      setIssueDetail(updated)
      disposeForm.resetFields()
      const actions = DISPOSE_ACTIONS_BY_STATUS[updated.status] || []
      disposeForm.setFieldsValue({ action: actions[0]?.value })
      message.success('质量问题已处置')
      await loadAll()
    } catch (err) {
      message.error(errorMessage(err, '处置质量问题失败'))
    } finally {
      setDisposing(false)
    }
  }

  const issueColumns: ColumnsType<QualityIssue> = [
    { title: '级别', dataIndex: 'severity', width: 80, render: (v: string) => severityTag(v) },
    {
      title: '问题类型',
      dataIndex: 'issue_type',
      key: 'type',
      width: 130,
      render: (v: string) => ISSUE_TYPE_LABEL[v] ?? v,
    },
    {
      title: '问题描述',
      key: 'title',
      render: (_v, r) => (
        <div className="cq-ops-stack-tight">
          <span>{r.title}</span>
          <span className="cq-ops-muted">{r.detail}</span>
        </div>
      ),
    },
    {
      title: '文档',
      dataIndex: 'document_id',
      key: 'doc',
      width: 220,
      render: (v: string) => docNameMap[v] || v || '—',
    },
    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => issueStatusTag(v) },
    { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      render: (_v, r) => (
        <Button size="small" onClick={() => void openIssue(r.id)}>
          {canManage ? '查看/处置' : '详情'}
        </Button>
      ),
    },
  ]

  const runColumns: ColumnsType<QualityRun> = [
    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => runStatusTag(v) },
    {
      title: '统计',
      key: 'stats',
      render: (_v, r) => {
        const stats = r.stats || {}
        if (!Object.keys(stats).length) return <span className="cq-ops-muted">{r.error_message || '—'}</span>
        return (
          <span className="cq-ops-muted">
            检查 {String(stats.documents_checked ?? 0)} 篇 / 检出 {String(stats.issues_detected ?? 0)} 项 /
            新增 {String(stats.issues_new ?? 0)} / 自动复核解决 {String(stats.issues_auto_resolved ?? 0)}
          </span>
        )
      },
    },
    { title: '触发人', dataIndex: 'triggered_by', width: 130, render: (v: string) => v || '—' },
    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
    { title: '完成时间', dataIndex: 'finished_at', width: 165, render: (v?: string | null) => formatDateTime(v) },
  ]

  const latest = summary?.latest_run
  const latestStats = (latest?.stats || {}) as Record<string, unknown>
  const activeActions = issueDetail ? (DISPOSE_ACTIONS_BY_STATUS[issueDetail.status] || []) : []

  return (
    <div className="cq-ops-stack">
      <Card
        title="文档质量治理"
        extra={
          <Space wrap>
            <Button icon={<ReloadOutlined />} onClick={() => void loadAll()} loading={loading}>刷新</Button>
            <Button icon={<SettingOutlined />} onClick={openConfig}>质量规则配置</Button>
            {canManage && (
              <Button
                type="primary"
                icon={<PlayCircleOutlined />}
                loading={running}
                onClick={() => void runCheck()}
              >
                发起质检
              </Button>
            )}
          </Space>
        }
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 14 }}
          title="质量检查复用统一后台任务（background_job）异步执行"
          description="检查空切片、章节缺失/归属、解析告警、OCR 不可用/低置信、页码定位缺失与解析状态；阈值全部来自可配置规则，不写死。发起后由后台任务调度执行，完成后刷新页面查看结果。"
        />
        <div className="cq-ops-stat-grid">
          <Card size="small">
            <Statistic
              title="最近质检"
              value={latest ? (RUN_STATUS_LABEL[latest.status] ?? latest.status) : '未执行'}
            />
            <span className="cq-ops-muted">{latest ? formatDateTime(latest.created_at) : '尚无质检任务记录'}</span>
          </Card>
          <Card size="small">
            <Statistic
              title="已检查文档"
              value={latest ? Number(latestStats.documents_checked ?? 0) : 0}
              suffix={`/ ${summary?.documents_total ?? 0}`}
            />
            <span className="cq-ops-muted">来自最近一次质检统计</span>
          </Card>
          <Card size="small">
            <Statistic title="待处理问题" value={summary?.issues.active ?? 0} />
            <span className="cq-ops-muted">待处理 + 处置中</span>
          </Card>
          <Card size="small">
            <Statistic title="问题总数" value={summary?.issues.total ?? 0} />
            <span className="cq-ops-muted">含已解决/已复核/已忽略</span>
          </Card>
        </div>
        {!summary?.has_runs && (
          <Alert
            style={{ marginTop: 14 }}
            type="warning"
            showIcon
            title="当前场景尚未执行过质检"
            description="暂无质量指标与问题清单；可先配置质量规则，再点击「发起质检」。"
          />
        )}
      </Card>

      <Card title="质检任务记录" loading={loading && !summary}>
        {runs.length === 0 ? (
          <EmptyState title="暂无质检任务" description="点击上方「发起质检」创建任务，后台任务完成后可在此查看每次检查的统计。" />
        ) : (
          <Table<QualityRun>
            rowKey="id"
            size="small"
            pagination={false}
            dataSource={runs}
            columns={runColumns}
          />
        )}
      </Card>

      <Card title={`问题清单（${issueTotal}）`}>
        <div className="cq-ops-filter-bar" style={{ marginBottom: 14 }}>
          <div className="cq-ops-filter-item">
            <span>关键词</span>
            <Input
              allowClear
              placeholder="问题标题 / 描述"
              value={qInput}
              onChange={(e) => setQInput(e.target.value)}
              onPressEnter={() => setFilters((prev) => ({ ...prev, q: qInput.trim() }))}
              style={{ width: 190 }}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span>状态</span>
            <Select
              allowClear
              placeholder="全部状态"
              value={filters.status || undefined}
              options={Object.entries(ISSUE_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
              onChange={(value) => setFilters((prev) => ({ ...prev, status: value || '' }))}
              style={{ width: 130 }}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span>问题类型</span>
            <Select
              allowClear
              placeholder="全部类型"
              value={filters.issue_type || undefined}
              options={Object.entries(ISSUE_TYPE_LABEL).map(([value, label]) => ({ value, label }))}
              onChange={(value) => setFilters((prev) => ({ ...prev, issue_type: value || '' }))}
              style={{ width: 160 }}
            />
          </div>
          <div className="cq-ops-filter-item">
            <span>级别</span>
            <Select
              allowClear
              placeholder="全部级别"
              value={filters.severity || undefined}
              options={SEVERITY_OPTIONS}
              onChange={(value) => setFilters((prev) => ({ ...prev, severity: value || '' }))}
              style={{ width: 110 }}
            />
          </div>
          <Button onClick={() => setFilters((prev) => ({ ...prev, q: qInput.trim() }))}>搜索</Button>
          <Button
            onClick={() => {
              setQInput('')
              setFilters({ status: '', issue_type: '', severity: '', q: '' })
            }}
          >
            重置
          </Button>
        </div>
        {issues.length === 0 ? (
          <EmptyState
            title={summary?.has_runs ? '暂无符合条件的质量问题' : '尚未执行质检，暂无问题清单'}
            description={summary?.has_runs ? '可调整筛选条件或等待下一次质检。' : '请先发起质检任务。'}
          />
        ) : (
          <Table<QualityIssue>
            rowKey="id"
            size="small"
            loading={loading}
            dataSource={issues}
            columns={issueColumns}
            pagination={{ pageSize: 20, total: issueTotal, showSizeChanger: false }}
          />
        )}
      </Card>

      <Modal
        open={configOpen}
        title="质量规则配置"
        width={760}
        onCancel={() => setConfigOpen(false)}
        onOk={() => void submitConfig()}
        confirmLoading={savingConfig}
        okText="保存配置"
      >
        <Form form={configForm} layout="vertical">
          <Form.Item name="enabled" label="启用质量检查（关闭后质检任务直接跳过）" valuePropName="checked">
            <Switch />
          </Form.Item>
          {RULE_META.map((meta) => (
            <Card key={meta.key} size="small" title={meta.label} style={{ marginBottom: 12 }}>
              <div className="cq-ops-muted" style={{ marginBottom: 10 }}>{meta.description}</div>
              <Space wrap align="start">
                <Form.Item
                  name={['rules', meta.key, 'enabled']}
                  label="启用"
                  valuePropName="checked"
                  style={{ marginBottom: 8 }}
                >
                  <Switch />
                </Form.Item>
                <Form.Item
                  name={['rules', meta.key, 'severity']}
                  label="严重级别"
                  style={{ marginBottom: 8, width: 130 }}
                >
                  <Select options={SEVERITY_OPTIONS} />
                </Form.Item>
                {meta.fields.map((field) => (
                  <Form.Item
                    key={field.key}
                    name={['rules', meta.key, field.key]}
                    label={field.label}
                    style={{ marginBottom: 8, minWidth: field.kind === 'patterns' ? 260 : 170 }}
                  >
                    {field.kind === 'patterns' ? (
                      <Select mode="tags" tokenSeparators={[',', '，']} placeholder="输入后回车添加" />
                    ) : (
                      <Input type="number" min={field.min} max={field.max} step={field.step ?? 1} />
                    )}
                  </Form.Item>
                ))}
              </Space>
            </Card>
          ))}
          <Form.Item
            name="reason"
            label="变更原因（必填，记入操作审计）"
            rules={[{ required: true, message: '请填写变更原因' }]}
          >
            <Input maxLength={500} placeholder="例如：根据本学期教材质检结论调整阈值" />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        open={Boolean(issueId)}
        title={issueDetail ? `质量问题：${issueDetail.title}` : '质量问题详情'}
        width={680}
        onClose={() => { setIssueId(''); setIssueDetail(null) }}
        loading={issueLoading}
      >
        {issueDetail && (
          <div className="cq-ops-stack">
            <Descriptions
              column={2}
              size="small"
              bordered
              items={[
                { key: 'severity', label: '级别', children: severityTag(issueDetail.severity) },
                { key: 'status', label: '状态', children: issueStatusTag(issueDetail.status) },
                { key: 'type', label: '类型', children: ISSUE_TYPE_LABEL[issueDetail.issue_type] ?? issueDetail.issue_type },
                { key: 'rule', label: '规则', children: issueDetail.rule_id || '—' },
                { key: 'doc', label: '文档', span: 2, children: issueDetail.document?.file_name || docNameMap[issueDetail.document_id] || issueDetail.document_id || '—' },
                { key: 'detail', label: '问题描述', span: 2, children: issueDetail.detail },
                { key: 'resolved_by', label: '处理人', children: issueDetail.resolved_by || '—' },
                { key: 'resolved_at', label: '处理时间', children: formatDateTime(issueDetail.resolved_at) },
                { key: 'note', label: '处置说明', span: 2, children: issueDetail.resolution_note || '—' },
              ]}
            />
            <Card size="small" title="证据">
              <pre className="cq-ops-code">{JSON.stringify(issueDetail.evidence ?? {}, null, 2)}</pre>
            </Card>
            {canManage && activeActions.length > 0 && (
              <Card size="small" title="处置 / 复核">
                <Form form={disposeForm} layout="vertical">
                  <Form.Item name="action" label="处置动作" rules={[{ required: true, message: '请选择处置动作' }]}>
                    <Select options={activeActions} />
                  </Form.Item>
                  <Form.Item name="note" label="处置说明">
                    <Input.TextArea rows={2} maxLength={1000} placeholder="处理内容、复核结论等" />
                  </Form.Item>
                  <Form.Item name="reason" label="原因（必填，记入审计）" rules={[{ required: true, message: '请填写处置原因' }]}>
                    <Input maxLength={500} />
                  </Form.Item>
                  <Button type="primary" loading={disposing} onClick={() => void submitDispose()}>
                    提交处置
                  </Button>
                </Form>
              </Card>
            )}
            {!canManage && (
              <Alert type="info" showIcon title="需要 ops.knowledge.manage 权限才能处置/复核质量问题" />
            )}
            <Card size="small" title="处置与复核记录（只增）">
              {issueDetail.reviews.length === 0 ? (
                <Empty description="暂无处置记录" />
              ) : (
                <Space direction="vertical" style={{ width: '100%' }}>
                  {issueDetail.reviews.map((review) => (
                    <div key={review.id} className="cq-ops-provider-card" style={{ padding: 12 }}>
                      <Space wrap>
                        <Tag>{review.action}</Tag>
                        <Tag>{ISSUE_STATUS_LABEL[review.status] ?? review.status}</Tag>
                        <span>{review.reviewer || '系统'}</span>
                        <span className="cq-ops-muted">{formatDateTime(review.created_at)}</span>
                      </Space>
                      <div className="cq-ops-muted" style={{ marginTop: 6 }}>{review.reason || '未填写原因'}</div>
                    </div>
                  ))}
                </Space>
              )}
            </Card>
          </div>
        )}
      </Drawer>
    </div>
  )
}
