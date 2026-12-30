import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { UploadFile } from 'antd/es/upload/interface'
import { PlusOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  opsAgentsApi,
  type OpsAgentDetail,
  type OpsAgentProfile,
  type OpsSkill,
  type OpsSkillGeneration,
  type OpsSkillMarketItem,
  type OpsSkillRevision,
  type OpsSkillTestRun,
} from '../../api/opsAgents'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'
import {
  AGENT_STATUS_MAP,
  SKILL_EXECUTION_TYPE_MAP,
  SKILL_SCOPE_MAP,
  statusLabel,
} from '../../utils/statusMaps'

type SkillFormValues = {
  name: string
  description?: string
  execution_type: 'instruction' | 'code'
  instruction: string
  execution_code?: string
}

type SkillTestFormValues = {
  input?: string
}

function asText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value == null) return ''
  return JSON.stringify(value, null, 2)
}

function agentStatusTag(status: string) {
  if (status === 'active') return <Tag color="green">{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
  if (status === 'suspended') return <Tag color="orange">{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
  return <Tag>{statusLabel(AGENT_STATUS_MAP, status)}</Tag>
}

function testStatusLabel(status?: string) {
  if (!status) return '未知'
  if (status === 'success') return '成功'
  if (status === 'failed') return '失败'
  return status
}

export default function AgentDetailPage({ employeeId }: { employeeId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.agent.manage')
  const canEmergency = hasPerm('ops.agent.emergency_manage')

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [detail, setDetail] = useState<OpsAgentDetail | null>(null)
  const [profile, setProfile] = useState<OpsAgentProfile | null>(null)
  const [skills, setSkills] = useState<OpsSkill[]>([])
  const [activeTab, setActiveTab] = useState('prompt')

  const [metaOpen, setMetaOpen] = useState(false)
  const [metaSaving, setMetaSaving] = useState(false)
  const [metaSummary, setMetaSummary] = useState('')
  const [metaClients, setMetaClients] = useState<string[]>(['web', 'miniapp', 'wechat_channel'])
  const [metaJson, setMetaJson] = useState('{}')
  const [metaReason, setMetaReason] = useState('')
  const [publishOpen, setPublishOpen] = useState(false)
  const [publishListing, setPublishListing] = useState('listed')
  const [publishReason, setPublishReason] = useState('')
  const [publishSaving, setPublishSaving] = useState(false)

  const [marketOpen, setMarketOpen] = useState(false)
  const [marketLoading, setMarketLoading] = useState(false)
  const [marketItems, setMarketItems] = useState<OpsSkillMarketItem[]>([])

  const [genOpen, setGenOpen] = useState(false)
  const [genLoading, setGenLoading] = useState(false)
  const [genSource, setGenSource] = useState('')
  const [generations, setGenerations] = useState<OpsSkillGeneration[]>([])

  const [depsOpen, setDepsOpen] = useState(false)
  const [depsSkill, setDepsSkill] = useState<OpsSkill | null>(null)
  const [depsText, setDepsText] = useState('')
  const [depsReason, setDepsReason] = useState('')

  const [overridesOpen, setOverridesOpen] = useState(false)
  const [overridesSkill, setOverridesSkill] = useState<OpsSkill | null>(null)
  const [overridesList, setOverridesList] = useState<Record<string, unknown>[]>([])
  const [overrideUserId, setOverrideUserId] = useState('')
  const [overrideInstruction, setOverrideInstruction] = useState('')
  const [overrideEnabled, setOverrideEnabled] = useState(true)
  const [overrideReason, setOverrideReason] = useState('')

  const [testRunsOpen, setTestRunsOpen] = useState(false)
  const [testRunsSkill, setTestRunsSkill] = useState<OpsSkill | null>(null)
  const [testRuns, setTestRuns] = useState<OpsSkillTestRun[]>([])

  const [capabilityDraft, setCapabilityDraft] = useState('')
  const [promptDraft, setPromptDraft] = useState('')
  const [onboardingDraft, setOnboardingDraft] = useState('')
  const [capabilitySaving, setCapabilitySaving] = useState(false)
  const [promptSaving, setPromptSaving] = useState(false)
  const [statusSaving, setStatusSaving] = useState(false)

  const [skillOpen, setSkillOpen] = useState(false)
  const [editingSkill, setEditingSkill] = useState<OpsSkill | null>(null)
  const [skillSaving, setSkillSaving] = useState(false)
  const [executionType, setExecutionType] = useState<'instruction' | 'code'>('instruction')
  const [skillForm] = Form.useForm<SkillFormValues>()

  const [importOpen, setImportOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [skillFileList, setSkillFileList] = useState<UploadFile[]>([])

  const [testOpen, setTestOpen] = useState(false)
  const [testSkill, setTestSkill] = useState<OpsSkill | null>(null)
  const [testLoading, setTestLoading] = useState(false)
  const [testResult, setTestResult] = useState<OpsSkillTestRun | null>(null)
  const [testForm] = Form.useForm<SkillTestFormValues>()

  const [historyOpen, setHistoryOpen] = useState(false)
  const [historySkill, setHistorySkill] = useState<OpsSkill | null>(null)
  const [historyLoading, setHistoryLoading] = useState(false)
  const [revisions, setRevisions] = useState<OpsSkillRevision[]>([])

  const applyDetail = useCallback((next: OpsAgentDetail) => {
    setDetail(next)
    setCapabilityDraft(next.employee?.capability || '')
    setPromptDraft(asText(next.official?.['persona.system_prompt']))
    setOnboardingDraft(asText(next.official?.['knowledge.onboarding']))
  }, [])

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true)
      setError(null)
      try {
        const [detailResult, skillResult, profileResult] = await Promise.all([
          opsAgentsApi.detail(employeeId, signal),
          opsAgentsApi.listSkills(employeeId, signal),
          opsAgentsApi.profile(employeeId, signal).catch(() => null),
        ])
        applyDetail(detailResult)
        setSkills(skillResult.items ?? [])
        if (profileResult) setProfile(profileResult)
      } catch (err) {
        if (signal?.aborted) return
        setError(err)
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [applyDetail, employeeId],
  )

  const reloadSkills = useCallback(async () => {
    const result = await opsAgentsApi.listSkills(employeeId)
    setSkills(result.items ?? [])
  }, [employeeId])

  const reloadDetail = useCallback(async () => {
    const result = await opsAgentsApi.detail(employeeId)
    applyDetail(result)
  }, [applyDetail, employeeId])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  useEffect(() => {
    if (!skillOpen) return
    if (editingSkill) {
      setExecutionType(
        editingSkill.execution_type === 'code' ? 'code' : 'instruction',
      )
      skillForm.setFieldsValue({
        name: editingSkill.name,
        description: editingSkill.description || '',
        execution_type:
          editingSkill.execution_type === 'code' ? 'code' : 'instruction',
        instruction: editingSkill.instruction || '',
        execution_code: editingSkill.execution_code || '',
      })
    } else {
      setExecutionType('instruction')
      skillForm.setFieldsValue({
        name: '',
        description: '',
        execution_type: 'instruction',
        instruction: '',
        execution_code: '',
      })
    }
  }, [editingSkill, skillForm, skillOpen])

  async function handleSaveCapability() {
    setCapabilitySaving(true)
    try {
      const result = await opsAgentsApi.updateCapability(employeeId, capabilityDraft.trim())
      if (result.employee) {
        setDetail((prev) => (prev ? { ...prev, employee: result.employee } : prev))
      }
      message.success('能力卡已保存')
    } catch (err) {
      message.error(errorMessage(err, '保存能力卡失败'))
    } finally {
      setCapabilitySaving(false)
    }
  }

  async function handleSavePrompt() {
    if (!promptDraft.trim()) {
      message.warning('系统提示词不能为空')
      return
    }
    setPromptSaving(true)
    try {
      await opsAgentsApi.updatePrompt(employeeId, {
        system_prompt: promptDraft,
        onboarding: onboardingDraft,
      })
      await reloadDetail()
      message.success('提示词已保存，下一轮对话生效')
    } catch (err) {
      message.error(errorMessage(err, '保存提示词失败'))
    } finally {
      setPromptSaving(false)
    }
  }

  async function handleToggleStatus() {
    if (!detail || !canManage) return
    const target = detail.employee.status === 'active' ? 'offboarded' : 'active'
    setStatusSaving(true)
    try {
      const result = await opsAgentsApi.updateStatus(employeeId, target)
      if (result.employee) {
        setDetail((prev) => (prev ? { ...prev, employee: result.employee } : prev))
      }
      message.success(target === 'active' ? '智能体已上岗' : '智能体已下岗')
    } catch (err) {
      message.error(errorMessage(err, '更新智能体状态失败'))
    } finally {
      setStatusSaving(false)
    }
  }

  function openCreateSkill() {
    setEditingSkill(null)
    setSkillOpen(true)
  }

  function openEditSkill(skill: OpsSkill) {
    setEditingSkill(skill)
    setSkillOpen(true)
  }

  async function handleSaveSkill(values: SkillFormValues) {
    setSkillSaving(true)
    try {
      const payload = {
        name: values.name.trim(),
        description: values.description?.trim() || '',
        instruction: values.instruction,
        execution_type: values.execution_type || 'instruction',
        execution_code: values.execution_code || '',
      }
      if (editingSkill) {
        await opsAgentsApi.updateSkill(employeeId, editingSkill.id, payload)
        message.success('技能已更新')
      } else {
        await opsAgentsApi.createSkill(employeeId, payload)
        message.success('技能已创建')
      }
      setSkillOpen(false)
      await reloadSkills()
    } catch (err) {
      message.error(errorMessage(err, '保存技能失败'))
    } finally {
      setSkillSaving(false)
    }
  }

  async function handleDeleteSkill(skill: OpsSkill) {
    try {
      await opsAgentsApi.deleteSkill(employeeId, skill.id)
      message.success('技能已删除')
      await reloadSkills()
    } catch (err) {
      message.error(errorMessage(err, '删除技能失败'))
      throw err
    }
  }

  async function handleToggleSkill(skill: OpsSkill) {
    try {
      if (skill.enabled) await opsAgentsApi.disableSkill(employeeId, skill.id)
      else await opsAgentsApi.enableSkill(employeeId, skill.id)
      message.success(skill.enabled ? '技能已停用' : '技能已启用')
      await reloadSkills()
    } catch (err) {
      message.error(errorMessage(err, '更新技能状态失败'))
    }
  }

  async function handleImportSkills() {
    const rawFile = skillFileList[0]?.originFileObj as File | undefined
    if (!rawFile) {
      message.warning('请选择技能文件（.md 或 .zip）')
      return
    }
    setImporting(true)
    try {
      const result = await opsAgentsApi.importSkills(employeeId, rawFile)
      const created = result.created?.length ?? 0
      const skipped = result.skipped?.length ?? 0
      const errors = result.errors?.length ?? 0
      if (created > 0) {
        message.success(`技能导入完成：新增 ${created} 个，跳过 ${skipped} 个，失败 ${errors} 个`)
      } else if (errors > 0) {
        message.warning(`技能导入未新增：跳过 ${skipped} 个，失败 ${errors} 个`)
      } else {
        message.info(`技能导入完成：跳过 ${skipped} 个（同名技能已存在）`)
      }
      setImportOpen(false)
      setSkillFileList([])
      await reloadSkills()
    } catch (err) {
      message.error(errorMessage(err, '技能导入失败'))
    } finally {
      setImporting(false)
    }
  }

  function openTest(skill: OpsSkill) {
    setTestSkill(skill)
    setTestResult(null)
    setTestOpen(true)
  }

  async function handleTest(values: SkillTestFormValues) {
    if (!testSkill) return
    setTestLoading(true)
    try {
      const result = await opsAgentsApi.testSkill(
        employeeId,
        testSkill.id,
        values.input || '',
      )
      setTestResult(result.run)
    } catch (err) {
      message.error(errorMessage(err, '技能测试失败'))
    } finally {
      setTestLoading(false)
    }
  }

  async function openHistory(skill: OpsSkill) {
    setHistorySkill(skill)
    setRevisions([])
    setHistoryOpen(true)
    setHistoryLoading(true)
    try {
      const result = await opsAgentsApi.revisions(employeeId, skill.id)
      setRevisions(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载技能历史失败'))
    } finally {
      setHistoryLoading(false)
    }
  }

  async function handleRollback(revision: OpsSkillRevision) {
    if (!historySkill) return
    try {
      await opsAgentsApi.rollbackSkill(employeeId, historySkill.id, revision.id)
      message.success(`已回滚到版本 v${revision.version ?? revision.id}`)
      await reloadSkills()
      const result = await opsAgentsApi.revisions(employeeId, historySkill.id)
      setRevisions(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '回滚技能失败'))
      throw err
    }
  }

  const reloadProfile = useCallback(async () => {
    try {
      const result = await opsAgentsApi.profile(employeeId)
      setProfile(result)
    } catch {
      /* 只读治理信息加载失败不阻断详情页 */
    }
  }, [employeeId])

  function openMetaEditor() {
    const current = profile
    setMetaSummary(current?.summary || '')
    setMetaClients(current?.visible_clients?.length ? current.visible_clients : ['web', 'miniapp', 'wechat_channel'])
    setMetaJson(JSON.stringify(current?.route_visibility_meta || {}, null, 2))
    setMetaReason('')
    setMetaOpen(true)
  }

  async function handleSaveMeta() {
    const reason = metaReason.trim()
    if (!reason) {
      message.warning('请填写操作原因')
      return
    }
    let meta: Record<string, unknown>
    try {
      meta = JSON.parse(metaJson || '{}') as Record<string, unknown>
    } catch {
      message.error('路由可见性元数据须为合法 JSON 对象')
      return
    }
    if (!meta || typeof meta !== 'object' || Array.isArray(meta)) {
      message.error('路由可见性元数据须为 JSON 对象')
      return
    }
    setMetaSaving(true)
    try {
      await opsAgentsApi.updateProfile(
        employeeId,
        { summary: metaSummary, visible_clients: metaClients, route_visibility_meta: meta },
        reason,
      )
      message.success('运营元数据已保存')
      setMetaOpen(false)
      await reloadProfile()
    } catch (err) {
      message.error(errorMessage(err, '保存运营元数据失败'))
    } finally {
      setMetaSaving(false)
    }
  }

  async function handlePublishVersion() {
    const reason = publishReason.trim()
    if (!reason) {
      message.warning('请填写操作原因')
      return
    }
    setPublishSaving(true)
    try {
      const result = await opsAgentsApi.publishVersion(employeeId, publishListing, reason)
      message.success(`已发布独立版本 v${result.version_no ?? ''}（快照不含密钥）`)
      setPublishOpen(false)
      await reloadProfile()
    } catch (err) {
      message.error(errorMessage(err, '发布版本失败'))
    } finally {
      setPublishSaving(false)
    }
  }

  async function openMarket() {
    setMarketOpen(true)
    setMarketLoading(true)
    try {
      const result = await opsAgentsApi.skillMarket()
      setMarketItems(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载技能市场失败'))
      setMarketItems([])
    } finally {
      setMarketLoading(false)
    }
  }

  async function openGenerations() {
    setGenOpen(true)
    setGenLoading(true)
    try {
      const result = await opsAgentsApi.generations(employeeId)
      setGenerations(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载技能生成记录失败'))
      setGenerations([])
    } finally {
      setGenLoading(false)
    }
  }

  async function handleGenerateSkill() {
    const source = genSource.trim()
    if (!source) {
      message.warning('请输入用于生成技能的说明文本')
      return
    }
    setGenLoading(true)
    try {
      await opsAgentsApi.generateSkill(employeeId, source, '运营端生成技能草稿')
      message.success('已提交生成，待审批')
      setGenSource('')
      const result = await opsAgentsApi.generations(employeeId)
      setGenerations(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '生成技能失败'))
    } finally {
      setGenLoading(false)
    }
  }

  async function openDependencies(skill: OpsSkill) {
    setDepsSkill(skill)
    setDepsOpen(true)
    setDepsText('')
    setDepsReason('')
    try {
      const result = await opsAgentsApi.skillDependencies(employeeId, skill.id)
      const names = (result.items || [])
        .map((item) => String(item.depends_on ?? item.name ?? item.skill_id ?? ''))
        .filter(Boolean)
      setDepsText(names.join('\n'))
    } catch (err) {
      message.error(errorMessage(err, '加载技能依赖失败'))
    }
  }

  async function saveDependencies() {
    if (!depsSkill) return
    const reason = depsReason.trim()
    if (!reason) {
      message.warning('请填写操作原因')
      return
    }
    const dependsOn = depsText.split(/[\n,，]/).map((item) => item.trim()).filter(Boolean)
    try {
      await opsAgentsApi.updateSkillDependencies(employeeId, depsSkill.id, dependsOn, reason)
      message.success('技能依赖已保存')
      setDepsOpen(false)
    } catch (err) {
      message.error(errorMessage(err, '保存技能依赖失败'))
    }
  }

  async function openOverrides(skill: OpsSkill) {
    setOverridesSkill(skill)
    setOverridesOpen(true)
    setOverrideUserId('')
    setOverrideInstruction('')
    setOverrideEnabled(true)
    setOverrideReason('')
    try {
      const result = await opsAgentsApi.skillOverrides(employeeId, skill.id)
      setOverridesList(result.items || [])
    } catch (err) {
      message.error(errorMessage(err, '加载用户覆盖失败'))
      setOverridesList([])
    }
  }

  async function saveOverride() {
    if (!overridesSkill) return
    const reason = overrideReason.trim()
    if (!overrideUserId.trim()) {
      message.warning('请输入用户 ID')
      return
    }
    if (!reason) {
      message.warning('请填写操作原因')
      return
    }
    try {
      await opsAgentsApi.updateSkillOverride(
        employeeId,
        overridesSkill.id,
        {
          user_id: overrideUserId.trim(),
          enabled: overrideEnabled,
          instruction: overrideInstruction.trim() || null,
        },
        reason,
      )
      message.success('用户覆盖已保存')
      const result = await opsAgentsApi.skillOverrides(employeeId, overridesSkill.id)
      setOverridesList(result.items || [])
    } catch (err) {
      message.error(errorMessage(err, '保存用户覆盖失败'))
    }
  }

  async function openTestRuns(skill: OpsSkill) {
    setTestRunsSkill(skill)
    setTestRunsOpen(true)
    setTestRuns([])
    try {
      const result = await opsAgentsApi.testRuns(employeeId, skill.id)
      setTestRuns(result.items ?? [])
    } catch (err) {
      message.error(errorMessage(err, '加载测试历史失败'))
    }
  }

  if (loading && !detail) {
    return (
      <div className="cq-ops-page">
        <Card loading />
      </div>
    )
  }

  if (error && !detail) {
    return (
      <div className="cq-ops-page">
        <div>
          <Button type="link" onClick={() => navigate('/agents')}>
            ← 返回智能体列表
          </Button>
        </div>
        <ErrorState
          title="智能体详情加载失败"
          message={errorMessage(error)}
          onRetry={() => void load()}
        />
      </div>
    )
  }

  if (!detail) return null

  const employee = detail.employee
  const displayName = employee.display_name || employee.name || employee.employee_id

  const skillColumns: ColumnsType<OpsSkill> = [
    {
      title: '技能',
      key: 'name',
      render: (_, skill) => (
        <div className="cq-ops-stack">
          <div>
            <strong>{skill.name}</strong>{' '}
            {skill.scope && (
              <Tag>{statusLabel(SKILL_SCOPE_MAP, skill.scope)}</Tag>
            )}
          </div>
          {skill.description && (
            <span className="cq-ops-inline-muted">{skill.description}</span>
          )}
        </div>
      ),
    },
    {
      title: '类型',
      key: 'execution_type',
      width: 150,
      render: (_, skill) => (
        <Tag color={skill.execution_type === 'code' ? 'purple' : 'blue'}>
          {statusLabel(SKILL_EXECUTION_TYPE_MAP, skill.execution_type || 'instruction')}
        </Tag>
      ),
    },
    {
      title: '状态',
      key: 'enabled',
      width: 90,
      render: (_, skill) =>
        skill.enabled ? <Tag color="green">已启用</Tag> : <Tag>已停用</Tag>,
    },
    {
      title: '版本',
      key: 'version',
      width: 70,
      render: (_, skill) => (skill.version ? `v${skill.version}` : '—'),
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
      width: canManage ? 320 : 120,
      fixed: 'right',
      render: (_, skill) => (
        <div className="cq-ops-row">
          {canManage && (
            <>
              <Button type="link" size="small" onClick={() => openEditSkill(skill)}>
                编辑
              </Button>
              <Popconfirm
                title={skill.enabled ? '确认停用该技能？' : '确认启用该技能？'}
                onConfirm={() => handleToggleSkill(skill)}
              >
                <Button type="link" size="small">
                  {skill.enabled ? '停用' : '启用'}
                </Button>
              </Popconfirm>
            </>
          )}
          <Button type="link" size="small" onClick={() => openTest(skill)}>
            测试
          </Button>
          <Button type="link" size="small" onClick={() => void openTestRuns(skill)}>
            测试历史
          </Button>
          {canManage && (
            <>
              <Button type="link" size="small" onClick={() => void openDependencies(skill)}>
                依赖
              </Button>
              <Button type="link" size="small" onClick={() => void openOverrides(skill)}>
                覆盖
              </Button>
            </>
          )}
          <Button type="link" size="small" onClick={() => void openHistory(skill)}>
            历史
          </Button>
          {canManage && (
            <Popconfirm
              title="确认删除该技能？"
              description="删除后不可恢复，历史版本记录仍保留。"
              okButtonProps={{ danger: true }}
              onConfirm={() => handleDeleteSkill(skill)}
            >
              <Button type="link" size="small" danger>
                删除
              </Button>
            </Popconfirm>
          )}
        </div>
      ),
    },
  ]

  const revisionColumns: ColumnsType<OpsSkillRevision> = [
    {
      title: '版本',
      key: 'version',
      width: 80,
      render: (_, item) => (item.version ? `v${item.version}` : item.id),
    },
    { title: '名称', dataIndex: 'name', key: 'name' },
    {
      title: '修改人',
      dataIndex: 'created_by',
      key: 'created_by',
      width: 120,
      render: (value?: string) => value || '—',
    },
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 180,
      render: (value?: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 90,
      render: (_, item) =>
        canManage ? (
          <Popconfirm
            title={`确认回滚到 v${item.version ?? item.id}？`}
            description="回滚会恢复到该历史版本内容并生成新版本号。"
            onConfirm={() => handleRollback(item)}
          >
            <Button type="link" size="small">
              回滚
            </Button>
          </Popconfirm>
        ) : (
          '—'
        ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div>
        <Button type="link" onClick={() => navigate('/agents')}>
          ← 返回智能体列表
        </Button>
      </div>

      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>{displayName}</h2>
          <div className="cq-ops-status-bar">
            {agentStatusTag(employee.status)}
            <span className="cq-ops-inline-muted">员工 ID：{employee.employee_id}</span>
            {employee.pack_id && (
              <span className="cq-ops-inline-muted">
                场景包：{employee.pack_id}
                {employee.pack_version ? `@${employee.pack_version}` : ''}
              </span>
            )}
          </div>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
          {canManage && (
            <Popconfirm
              title={
                employee.status === 'active'
                  ? '确认让该智能体下岗？'
                  : '确认让该智能体上岗？'
              }
              description={
                employee.status === 'active'
                  ? '下岗后不再参与新会话与新任务。'
                  : '上岗后重新参与路由与新会话。'
              }
              onConfirm={() => handleToggleStatus()}
            >
              <Button danger={employee.status === 'active'} loading={statusSaving}>
                {employee.status === 'active' ? '下岗' : '上岗'}
              </Button>
            </Popconfirm>
          )}
        </div>
      </div>

      {!canManage && (
        <Alert
          type="info"
          showIcon
          title="当前账号仅有只读权限"
          description="修改提示词、能力卡、上下岗与技能配置需要 ops.agent.manage 权限。"
        />
      )}

      <Card>
        <Descriptions
          size="small"
          column={2}
          items={[
            { key: 'employee_id', label: '员工 ID', children: employee.employee_id },
            { key: 'name', label: '名称', children: employee.name || '—' },
            {
              key: 'pack',
              label: '场景包',
              children: employee.pack_id
                ? `${employee.pack_id}${employee.pack_version ? `@${employee.pack_version}` : ''}`
                : '—',
            },
            { key: 'industry', label: '行业', children: employee.industry || '—' },
            {
              key: 'status',
              label: '状态',
              children: agentStatusTag(employee.status),
            },
            {
              key: 'updated_at',
              label: '更新时间',
              children: formatDateTime(employee.updated_at),
            },
          ]}
        />
      </Card>

      <Card
        title="治理与版本绑定（T-10）"
        extra={
          <div className="cq-ops-row">
            {canManage && (
              <Button size="small" onClick={() => void openMetaEditor()}>
                编辑运营元数据
              </Button>
            )}
            {canManage && (
              <Button size="small" onClick={() => { setPublishListing('listed'); setPublishReason(''); setPublishOpen(true) }}>
                发布独立版本
              </Button>
            )}
            {canEmergency && profile?.safety_status !== 'emergency_suspended' && (
              <SensitiveAction
                buttonText="紧急停用"
                title={`紧急停用 · ${displayName}`}
                description="最高优先级安全停用：取消活跃 Run、禁止新 Run/resume；普通配置不可覆盖；需独立权限、二次验证与原因。"
                impact="立即阻断该智能体的执行与路由选择；解除后不自动上架。"
                danger
                size="small"
                onConfirm={async (reason) => {
                  await opsAgentsApi.emergencySuspend(employeeId, reason)
                  message.success('已紧急停用')
                  await Promise.all([reloadProfile(), reloadDetail()])
                }}
              />
            )}
            {canEmergency && profile?.safety_status === 'emergency_suspended' && (
              <SensitiveAction
                buttonText="解除紧急停用"
                title={`解除紧急停用 · ${displayName}`}
                description="解除后安全状态恢复 normal，但不会自动上架（listing_status 保持暂停/原非发布状态）。"
                impact="解除后仍需运营人员单独发布版本/上架。"
                size="small"
                onConfirm={async (reason) => {
                  await opsAgentsApi.emergencyResume(employeeId, reason)
                  message.success('已解除紧急停用（未自动上架）')
                  await Promise.all([reloadProfile(), reloadDetail()])
                }}
              />
            )}
          </div>
        }
      >
        <Descriptions
          size="small"
          column={2}
          items={[
            { key: 'listing_status', label: '上架状态', children: profile?.listing_status || 'draft' },
            {
              key: 'safety_status',
              label: '安全状态',
              children:
                profile?.safety_status === 'emergency_suspended'
                  ? <Tag color="red">紧急停用</Tag>
                  : <Tag color="green">{profile?.safety_status || 'normal'}</Tag>,
            },
            {
              key: 'active_version',
              label: '当前发布版本',
              children: profile?.active_version_id ? profile.active_version_id : '尚未发布独立版本',
            },
            {
              key: 'visible_clients',
              label: '适用端',
              children: (profile?.visible_clients || ['web', 'miniapp', 'wechat_channel']).join(', '),
            },
            { key: 'summary', label: '内部摘要', children: profile?.summary || '—' },
            {
              key: 'published_at',
              label: '发布/更新时间',
              children: formatDateTime(profile?.updated_at || profile?.published_at || ''),
            },
            ...(profile?.suspended_reason
              ? [{ key: 'suspended_reason', label: '停用原因', children: profile.suspended_reason, span: 2 }]
              : []),
          ]}
        />
      </Card>

      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: 'prompt',
            label: '提示词与能力',
            children: (
              <div className="cq-ops-page">
                <Card title="能力卡">
                  <p className="cq-ops-form-hint">
                    主智能体据此判断何时委派该智能体；修改后下一轮 roster 即时生效。
                  </p>
                  <Input.TextArea
                    rows={3}
                    maxLength={2000}
                    showCount
                    disabled={!canManage}
                    value={capabilityDraft}
                    onChange={(event) => setCapabilityDraft(event.target.value)}
                    placeholder="描述该智能体擅长的任务与适用场景"
                  />
                  <div className="cq-ops-row" style={{ marginTop: 'var(--cq-space-3)' }}>
                    <Button
                      type="primary"
                      loading={capabilitySaving}
                      disabled={!canManage}
                      onClick={() => void handleSaveCapability()}
                    >
                      保存能力卡
                    </Button>
                  </div>
                </Card>

                <Card title="运行时提示词（official 区）">
                  <div className="cq-ops-stack">
                    <div>
                      <div className="cq-ops-muted">系统提示词</div>
                      <Input.TextArea
                        rows={12}
                        maxLength={20000}
                        showCount
                        disabled={!canManage}
                        value={promptDraft}
                        onChange={(event) => setPromptDraft(event.target.value)}
                        placeholder="定义该智能体的角色、输出要求与边界"
                      />
                    </div>
                    <div>
                      <div className="cq-ops-muted">上岗知识</div>
                      <Input.TextArea
                        rows={6}
                        maxLength={50000}
                        showCount
                        disabled={!canManage}
                        value={onboardingDraft}
                        onChange={(event) => setOnboardingDraft(event.target.value)}
                        placeholder="补充上岗说明或业务背景知识"
                      />
                    </div>
                    <div className="cq-ops-row">
                      <Button
                        type="primary"
                        loading={promptSaving}
                        disabled={!canManage}
                        onClick={() => void handleSavePrompt()}
                      >
                        保存提示词
                      </Button>
                      <span className="cq-ops-inline-muted">保存后下一轮对话生效</span>
                    </div>
                  </div>
                </Card>
              </div>
            ),
          },
          {
            key: 'skills',
            label: `技能配置（${skills.length}）`,
            children: (
              <Card
                title="技能列表"
                extra={
                  <div className="cq-ops-row">
                    <Button size="small" icon={<ReloadOutlined />} onClick={() => void reloadSkills()}>
                      刷新
                    </Button>
                    {canManage && (
                      <>
                        <Button size="small" icon={<PlusOutlined />} onClick={openCreateSkill}>
                          新增技能
                        </Button>
                        <Button
                          size="small"
                          icon={<UploadOutlined />}
                          onClick={() => {
                            setSkillFileList([])
                            setImportOpen(true)
                          }}
                        >
                          导入技能
                        </Button>
                        <Button size="small" onClick={() => void openMarket()}>
                          技能市场
                        </Button>
                        <Button size="small" onClick={() => void openGenerations()}>
                          AI 生成
                        </Button>
                      </>
                    )}
                  </div>
                }
              >
                <Table<OpsSkill>
                  rowKey="id"
                  size="middle"
                  loading={loading}
                  columns={skillColumns}
                  dataSource={skills}
                  scroll={{ x: 900 }}
                  pagination={false}
                  locale={{
                    emptyText: canManage
                      ? '暂无技能，可点击「新增技能」或「导入技能」'
                      : '暂无技能',
                  }}
                />
              </Card>
            ),
          },
        ]}
      />

      <Modal
        open={skillOpen}
        title={editingSkill ? `编辑技能 · ${editingSkill.name}` : '新增技能'}
        okText="保存"
        cancelText="取消"
        confirmLoading={skillSaving}
        onCancel={() => {
          if (!skillSaving) setSkillOpen(false)
        }}
        onOk={() => skillForm.submit()}
        destroyOnHidden
        width={680}
      >
        <Form<SkillFormValues>
          form={skillForm}
          layout="vertical"
          requiredMark={false}
          onFinish={(values) => void handleSaveSkill(values)}
        >
          <Form.Item label="技能名称" name="name" rules={[{ required: true, message: '请输入技能名称' }]}>
            <Input maxLength={80} placeholder="如 学科组题规范" />
          </Form.Item>
          <Form.Item label="技能描述" name="description">
            <Input placeholder="简要说明技能用途" />
          </Form.Item>
          <Form.Item label="执行类型" name="execution_type">
            <Select
              options={[
                { value: 'instruction', label: '指令型（走模型提示词）' },
                { value: 'code', label: '代码型（L2 沙箱执行）' },
              ]}
              onChange={(value) => setExecutionType(value === 'code' ? 'code' : 'instruction')}
            />
          </Form.Item>
          <Form.Item
            label="技能指令 / 使用说明"
            name="instruction"
            rules={[{ required: true, message: '请输入技能指令' }]}
          >
            <Input.TextArea rows={10} placeholder="描述技能的执行规则、输入输出要求与示例" />
          </Form.Item>
          {executionType === 'code' && (
            <Form.Item
              label="执行代码（代码型技能）"
              name="execution_code"
              rules={[{ required: true, message: '请输入执行代码' }]}
            >
              <Input.TextArea rows={8} placeholder="填写在沙箱中执行的代码" />
            </Form.Item>
          )}
        </Form>
      </Modal>

      <Modal
        open={importOpen}
        title="导入技能"
        okText="导入"
        cancelText="取消"
        confirmLoading={importing}
        onCancel={() => {
          if (!importing) setImportOpen(false)
        }}
        onOk={() => void handleImportSkills()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <p className="cq-ops-form-hint">
            支持 `.md` 说明型技能或 `.zip` 技能包（含 SKILL.md / 运行时目录）；单文件不超过 10MB。
          </p>
          <Upload
            accept=".md,.zip"
            maxCount={1}
            fileList={skillFileList}
            beforeUpload={() => false}
            onChange={({ fileList: next }) => setSkillFileList(next)}
          >
            <Button icon={<UploadOutlined />}>选择技能文件</Button>
          </Upload>
        </div>
      </Modal>

      <Modal
        open={testOpen}
        title={testSkill ? `测试技能 · ${testSkill.name}` : '测试技能'}
        footer={null}
        onCancel={() => {
          if (!testLoading) setTestOpen(false)
        }}
        destroyOnHidden
        width={640}
      >
        <Form<SkillTestFormValues> form={testForm} layout="vertical" onFinish={(values) => void handleTest(values)}>
          <Form.Item label="测试输入" name="input">
            <Input.TextArea rows={4} placeholder="输入测试内容；留空则使用默认测试提示" />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={testLoading}>
              运行测试
            </Button>
          </Form.Item>
        </Form>
        {testResult && (
          <div className="cq-ops-stack">
            <Alert
              type={testResult.status === 'success' ? 'success' : 'error'}
              showIcon
              title={`测试结果：${testStatusLabel(testResult.status)}`}
              description={
                testResult.duration_ms !== undefined
                  ? `耗时 ${testResult.duration_ms} ms`
                  : undefined
              }
            />
            <pre className="cq-ops-test-output">
              {testResult.error || testResult.output || '（无输出）'}
            </pre>
          </div>
        )}
      </Modal>

      <Modal
        open={historyOpen}
        title={historySkill ? `技能历史 · ${historySkill.name}` : '技能历史'}
        footer={null}
        onCancel={() => setHistoryOpen(false)}
        destroyOnHidden
        width={760}
      >
        <Table<OpsSkillRevision>
          rowKey="id"
          size="small"
          loading={historyLoading}
          columns={revisionColumns}
          dataSource={revisions}
          pagination={false}
          locale={{ emptyText: '暂无历史版本' }}
        />
      </Modal>

      <Modal
        open={metaOpen}
        title="编辑运营元数据"
        okText="保存"
        cancelText="取消"
        confirmLoading={metaSaving}
        onCancel={() => setMetaOpen(false)}
        onOk={() => void handleSaveMeta()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <div>
            <div className="cq-ops-muted">内部摘要（不对消费端展示）</div>
            <Input.TextArea rows={2} maxLength={500} value={metaSummary} onChange={(e) => setMetaSummary(e.target.value)} />
          </div>
          <div>
            <div className="cq-ops-muted">适用端</div>
            <Select
              mode="multiple"
              style={{ width: '100%' }}
              value={metaClients}
              onChange={(value) => setMetaClients(value as string[])}
              options={[
                { value: 'web', label: 'Web' },
                { value: 'miniapp', label: '小程序' },
                { value: 'wechat_channel', label: '微信 AI 渠道' },
              ]}
            />
          </div>
          <div>
            <div className="cq-ops-muted">路由可见性元数据（内部白名单字段 JSON：tier/capabilities/route_enabled/notes/keywords）</div>
            <Input.TextArea rows={5} className="cq-ops-code-input" value={metaJson} onChange={(e) => setMetaJson(e.target.value)} />
          </div>
          <div>
            <div className="cq-ops-muted">操作原因（必填）</div>
            <Input maxLength={200} value={metaReason} onChange={(e) => setMetaReason(e.target.value)} />
          </div>
        </div>
      </Modal>

      <Modal
        open={publishOpen}
        title="发布独立版本（快照完整、无密钥；不合并版本行）"
        okText="发布"
        cancelText="取消"
        confirmLoading={publishSaving}
        onCancel={() => setPublishOpen(false)}
        onOk={() => void handlePublishVersion()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <p className="cq-ops-form-hint">
            发布将生成新的 agent_version 与脱敏快照（密钥/凭证字段被剔除），新会话绑定当前 active 版本，历史会话不自动切换。
          </p>
          <div>
            <div className="cq-ops-muted">发布后的上架状态</div>
            <Select
              style={{ width: '100%' }}
              value={publishListing}
              onChange={setPublishListing}
              options={[
                { value: 'listed', label: 'listed（上架，可被自动路由选中）' },
                { value: 'draft', label: 'draft（草稿，不被路由选中）' },
                { value: 'delisted', label: 'delisted（下架，不被路由选中）' },
              ]}
            />
          </div>
          <div>
            <div className="cq-ops-muted">操作原因（必填）</div>
            <Input maxLength={200} value={publishReason} onChange={(e) => setPublishReason(e.target.value)} />
          </div>
        </div>
      </Modal>

      <Modal
        open={marketOpen}
        title="技能市场"
        footer={null}
        width={820}
        onCancel={() => setMarketOpen(false)}
        destroyOnHidden
      >
        <Table<OpsSkillMarketItem>
          rowKey={(item) => String(item.market_id || item.id || item.name || Math.random())}
          size="small"
          loading={marketLoading}
          pagination={{ pageSize: 8, hideOnSinglePage: true }}
          dataSource={marketItems}
          columns={[
            { title: '名称', dataIndex: 'name', width: 180 },
            { title: '分类', dataIndex: 'category', width: 100 },
            { title: '描述', dataIndex: 'description' },
            { title: '状态', dataIndex: 'status', width: 90 },
            {
              title: '操作',
              key: 'actions',
              width: 120,
              render: (_, item) => {
                const marketId = String(item.market_id || item.id || '')
                if (!canManage || !marketId) return '—'
                return (
                  <SensitiveAction
                    buttonText="安装"
                    title={`安装市场技能 · ${String(item.name || marketId)}`}
                    description="将市场技能安装到当前内部智能体；安装后可按技能配置进一步启停/编辑。"
                    size="small"
                    onConfirm={async (reason) => {
                      await opsAgentsApi.installMarketSkill(employeeId, marketId, reason)
                      message.success('已安装市场技能')
                      await reloadSkills()
                    }}
                  />
                )
              },
            },
          ]}
          locale={{ emptyText: '技能市场暂无技能' }}
        />
      </Modal>

      <Modal
        open={genOpen}
        title="技能 AI 生成"
        footer={null}
        width={820}
        onCancel={() => setGenOpen(false)}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <div>
            <div className="cq-ops-muted">生成说明（提交后生成草稿待审批）</div>
            <Input.TextArea rows={4} value={genSource} onChange={(e) => setGenSource(e.target.value)} placeholder="说明技能用途、输入输出与边界" />
          </div>
          <div className="cq-ops-row">
            <Button type="primary" loading={genLoading} onClick={() => void handleGenerateSkill()}>
              生成技能草稿
            </Button>
            <Button onClick={() => void openGenerations()}>刷新生成记录</Button>
          </div>
          <Table<OpsSkillGeneration>
            rowKey={(item) => String(item.id || item.generation_id || item.created_at || Math.random())}
            size="small"
            loading={genLoading}
            pagination={{ pageSize: 6, hideOnSinglePage: true }}
            dataSource={generations}
            columns={[
              { title: '名称', dataIndex: 'name', width: 180 },
              { title: '状态', dataIndex: 'status', width: 100 },
              {
                title: '生成说明',
                dataIndex: 'source_text',
                ellipsis: true,
              },
              {
                title: '操作',
                key: 'actions',
                width: 170,
                render: (_, item) => {
                  const generationId = String(item.id || item.generation_id || '')
                  if (!canManage || !generationId) return '—'
                  return (
                    <div className="cq-ops-row">
                      <SensitiveAction
                        buttonText="通过"
                        title={`通过技能生成 · ${String(item.name || generationId)}`}
                        description="审批通过后生成正式技能并纳入技能列表。"
                        size="small"
                        onConfirm={async (reason) => {
                          await opsAgentsApi.approveGeneration(employeeId, generationId, reason)
                          message.success('已通过')
                          await Promise.all([reloadSkills(), openGenerations()])
                        }}
                      />
                      <SensitiveAction
                        buttonText="拒绝"
                        title="拒绝技能生成"
                        description="拒绝后该生成草稿不会创建技能。"
                        danger
                        size="small"
                        onConfirm={async (reason) => {
                          await opsAgentsApi.rejectGeneration(employeeId, generationId, reason)
                          message.success('已拒绝')
                          await openGenerations()
                        }}
                      />
                    </div>
                  )
                },
              },
            ]}
            locale={{ emptyText: '暂无生成记录' }}
          />
        </div>
      </Modal>

      <Modal
        open={depsOpen}
        title={depsSkill ? `技能依赖 · ${depsSkill.name}` : '技能依赖'}
        okText="保存"
        cancelText="取消"
        onCancel={() => setDepsOpen(false)}
        onOk={() => void saveDependencies()}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <div>
            <div className="cq-ops-muted">依赖技能（每行一个名称或 ID）</div>
            <Input.TextArea rows={5} value={depsText} onChange={(e) => setDepsText(e.target.value)} />
          </div>
          <div>
            <div className="cq-ops-muted">操作原因（必填）</div>
            <Input maxLength={200} value={depsReason} onChange={(e) => setDepsReason(e.target.value)} />
          </div>
        </div>
      </Modal>

      <Modal
        open={overridesOpen}
        title={overridesSkill ? `用户覆盖 · ${overridesSkill.name}` : '用户覆盖'}
        footer={null}
        width={760}
        onCancel={() => setOverridesOpen(false)}
        destroyOnHidden
      >
        <div className="cq-ops-stack">
          <Table<Record<string, unknown>>
            rowKey={(item) => `${String(item.user_id || '')}-${String(item.enabled ?? '')}-${String(item.instruction ?? '')}`}
            size="small"
            pagination={{ pageSize: 5, hideOnSinglePage: true }}
            dataSource={overridesList}
            columns={[
              { title: '用户 ID', dataIndex: 'user_id', width: 150 },
              { title: '启用', dataIndex: 'enabled', width: 80, render: (value: unknown) => (value === false ? '停用' : '启用') },
              { title: '覆盖指令', dataIndex: 'instruction', ellipsis: true },
            ]}
            locale={{ emptyText: '暂无用户覆盖' }}
          />
          {canManage && (
            <>
              <div>
                <div className="cq-ops-muted">用户 ID</div>
                <Input value={overrideUserId} onChange={(e) => setOverrideUserId(e.target.value)} />
              </div>
              <div>
                <div className="cq-ops-muted">启用状态</div>
                <Select
                  style={{ width: '100%' }}
                  value={overrideEnabled}
                  onChange={(value) => setOverrideEnabled(Boolean(value))}
                  options={[
                    { value: true, label: '启用' },
                    { value: false, label: '停用' },
                  ]}
                />
              </div>
              <div>
                <div className="cq-ops-muted">覆盖指令（可空）</div>
                <Input.TextArea rows={3} value={overrideInstruction} onChange={(e) => setOverrideInstruction(e.target.value)} />
              </div>
              <div>
                <div className="cq-ops-muted">操作原因（必填）</div>
                <Input maxLength={200} value={overrideReason} onChange={(e) => setOverrideReason(e.target.value)} />
              </div>
              <div className="cq-ops-row">
                <Button type="primary" onClick={() => void saveOverride()}>
                  保存用户覆盖
                </Button>
              </div>
            </>
          )}
        </div>
      </Modal>

      <Modal
        open={testRunsOpen}
        title={testRunsSkill ? `测试历史 · ${testRunsSkill.name}` : '测试历史'}
        footer={null}
        width={760}
        onCancel={() => setTestRunsOpen(false)}
        destroyOnHidden
      >
        <Table<OpsSkillTestRun>
          rowKey={(item) => String(item.id || item.created_at || Math.random())}
          size="small"
          pagination={{ pageSize: 6, hideOnSinglePage: true }}
          dataSource={testRuns}
          columns={[
            { title: '状态', dataIndex: 'status', width: 90, render: (value?: string) => testStatusLabel(value) },
            { title: '输入', dataIndex: 'input', ellipsis: true },
            { title: '输出/错误', key: 'result', ellipsis: true, render: (_, item) => item.error || item.output || '—' },
            { title: '耗时(ms)', dataIndex: 'duration_ms', width: 100 },
            { title: '时间', dataIndex: 'created_at', width: 170, render: (value?: string) => formatDateTime(value) },
          ]}
          locale={{ emptyText: '暂无测试历史' }}
        />
      </Modal>
    </div>
  )
}
