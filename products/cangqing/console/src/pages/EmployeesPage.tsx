import { useEffect, useState } from 'react'
import { Markdown } from '@cangqing/ui-core'
import {
  CheckCircleOutlined,
  ExperimentOutlined,
  EyeOutlined,
  HistoryOutlined,
  PlusOutlined,
  ReloadOutlined,
  StopOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import {
  Alert,
  App,
  Button,
  Card,
  Collapse,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
  Upload,
} from 'antd'
import type { TableColumnsType } from 'antd'
import type { UploadFile } from 'antd/es/upload/interface'
import dayjs from 'dayjs'
import { api } from '../api'
import type { Employee, EmployeeDetail, MarketSkill, Skill, SkillDependency, SkillGeneration, SkillRevision, SkillRunLog, SkillTestRun, SkillUserOverride } from '../types'

function statusTag(status: Employee['status']) {
  if (status === 'active') return <Tag color="green">已上岗</Tag>
  if (status === 'offboarded') return <Tag>已下岗</Tag>
  return <Tag color="orange">已暂停</Tag>
}

function formatTime(value?: string) {
  if (!value) return '—'
  const parsed = dayjs(value)
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm:ss') : value
}

function limitReasonText(value?: string) {
  if (value === 'timeout') return '执行超时'
  if (value === 'oom') return '内存超限'
  if (value === 'cpu') return 'CPU 超限'
  if (value === 'network_denied') return '网络受限'
  return value || ''
}

/** 运行记录里展示当次执行的资源限制与是否真正生效。 */
function limitSummary(row: SkillRunLog) {
  const limits = row.limits || {}
  const parts: string[] = []
  if (limits.memory_mb) parts.push(`内存 ${limits.memory_mb}MB`)
  if (limits.cpu_seconds) parts.push(`CPU ${limits.cpu_seconds}s`)
  if (limits.cpus) parts.push(`CPU 配额 ${limits.cpus}`)
  if (limits.processes) parts.push(`进程 ${limits.processes}`)
  if (limits.network) parts.push(limits.network === 'none' ? '无网络' : `网络${limits.network === 'deny' ? '禁止' : '允许'}`)
  if (limits.enforced === false) parts.push('限制未生效')
  return parts.length > 0 ? parts.join(' · ') : '未记录'
}

/** official 区可能存字符串或结构化内容，编辑框统一转成文本。 */
function asText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value == null) return ''
  return JSON.stringify(value, null, 2)
}

export default function EmployeesPage({
  onChanged,
  canManage = true,
}: {
  onChanged?: () => void
  canManage?: boolean
}) {
  const { message } = App.useApp()
  const [items, setItems] = useState<Employee[]>([])
  const [loading, setLoading] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [employeeIdInput, setEmployeeIdInput] = useState('')
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detail, setDetail] = useState<EmployeeDetail | null>(null)
  const [skills, setSkills] = useState<Skill[]>([])
  const [skillOpen, setSkillOpen] = useState(false)
  const [editingSkill, setEditingSkill] = useState<Skill | null>(null)
  const [skillForm] = Form.useForm()
  const [historyOpen, setHistoryOpen] = useState(false)
  const [historySkill, setHistorySkill] = useState<Skill | null>(null)
  const [revisions, setRevisions] = useState<SkillRevision[]>([])
  const [testOpen, setTestOpen] = useState(false)
  const [testSkill, setTestSkill] = useState<Skill | null>(null)
  const [testInput, setTestInput] = useState('')
  const [testRun, setTestRun] = useState<SkillTestRun | null>(null)
  const [testLoading, setTestLoading] = useState(false)
  const [runsOpen, setRunsOpen] = useState(false)
  const [runsSkill, setRunsSkill] = useState<Skill | null>(null)
  const [skillRuns, setSkillRuns] = useState<SkillRunLog[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [depsInstalling, setDepsInstalling] = useState<string | null>(null)
  const [depOpen, setDepOpen] = useState(false)
  const [depSkill, setDepSkill] = useState<Skill | null>(null)
  const [depIds, setDepIds] = useState<string[]>([])
  const [depLoading, setDepLoading] = useState(false)
  const [overrideOpen, setOverrideOpen] = useState(false)
  const [overrideSkill, setOverrideSkill] = useState<Skill | null>(null)
  const [overrides, setOverrides] = useState<SkillUserOverride[]>([])
  const [overrideUser, setOverrideUser] = useState('')
  const [overrideEnabled, setOverrideEnabled] = useState<'inherit' | 'enable' | 'disable'>('inherit')
  const [overrideInstruction, setOverrideInstruction] = useState('')
  const [marketOpen, setMarketOpen] = useState(false)
  const [marketItems, setMarketItems] = useState<MarketSkill[]>([])
  const [genOpen, setGenOpen] = useState(false)
  const [genText, setGenText] = useState('')
  const [genLoading, setGenLoading] = useState(false)
  const [generation, setGeneration] = useState<SkillGeneration | null>(null)
  const [generations, setGenerations] = useState<SkillGeneration[]>([])
  const [capabilityDraft, setCapabilityDraft] = useState('')
  const [capabilitySaving, setCapabilitySaving] = useState(false)
  const [promptDraft, setPromptDraft] = useState('')
  const [onboardingDraft, setOnboardingDraft] = useState('')
  const [promptSaving, setPromptSaving] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createForm] = Form.useForm()

  async function load() {
    setLoading(true)
    try {
      const result = await api.employees()
      setItems(result.items)
    } catch (error) {
      message.error(`加载员工失败：${(error as Error).message}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  async function openDetail(employeeId: string) {
    setDetailOpen(true)
    setDetailLoading(true)
    setDetail(null)
    try {
      const [detailResult, skillResult] = await Promise.all([
        api.employee(employeeId),
        api.skills(employeeId),
      ])
      setDetail(detailResult)
      setCapabilityDraft(detailResult.employee.capability || '')
      setPromptDraft(asText(detailResult.official['persona.system_prompt']))
      setOnboardingDraft(asText(detailResult.official['knowledge.onboarding']))
      setSkills(skillResult.items)
    } catch (error) {
      message.error(`加载员工详情失败：${(error as Error).message}`)
    } finally {
      setDetailLoading(false)
    }
  }

  async function reloadSkills(employeeId: string) {
    setSkills((await api.skills(employeeId)).items)
  }

  async function saveCapability() {
    if (!detail) return
    setCapabilitySaving(true)
    try {
      const result = await api.updateEmployeeCapability(
        detail.employee.employee_id, capabilityDraft,
      )
      setDetail({ ...detail, employee: result.employee })
      setItems((prev) => prev.map((e) => (
        e.employee_id === result.employee.employee_id ? result.employee : e
      )))
      message.success('能力描述已保存，下一轮对话生效')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setCapabilitySaving(false)
    }
  }

  async function savePrompt() {
    if (!detail) return
    if (!promptDraft.trim()) {
      message.warning('人设提示词不能为空')
      return
    }
    setPromptSaving(true)
    try {
      const result = await api.updateEmployeePrompt(detail.employee.employee_id, {
        system_prompt: promptDraft,
        onboarding: onboardingDraft,
      })
      setDetail({ ...detail, employee: result.employee, official: result.official })
      setItems((prev) => prev.map((e) => (
        e.employee_id === result.employee.employee_id ? result.employee : e
      )))
      message.success('提示词已保存，下一轮对话生效')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setPromptSaving(false)
    }
  }

  function openCreate() {
    createForm.resetFields()
    setCreateOpen(true)
  }

  async function saveCreate() {
    let values: {
      employee_id: string
      name: string
      industry?: string
      capability?: string
      system_prompt: string
      onboarding?: string
      taboos?: string
    }
    try {
      values = await createForm.validateFields()
    } catch {
      return
    }
    setCreating(true)
    try {
      const result = await api.createEmployee({
        employee_id: values.employee_id.trim(),
        name: values.name.trim(),
        industry: values.industry?.trim() || '通用',
        capability: values.capability?.trim() || '',
        system_prompt: values.system_prompt,
        onboarding: values.onboarding || '',
        taboos: (values.taboos || '')
          .split('\n')
          .map((item) => item.trim())
          .filter(Boolean),
      })
      setCreateOpen(false)
      createForm.resetFields()
      message.success(`员工「${result.employee.display_name}」已创建并上岗`)
      await load()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setCreating(false)
    }
  }

  function openSkillEditor(skill?: Skill) {
    setEditingSkill(skill || null)
    skillForm.setFieldsValue(skill ? {
      name: skill.name, description: skill.description, instruction: skill.instruction,
      execution_type: skill.execution_type || 'instruction', execution_code: skill.execution_code || '',
    } : { name: '', description: '', instruction: '', execution_type: 'instruction', execution_code: '' })
    setSkillOpen(true)
  }

  async function saveSkill(values: { name: string; description?: string; instruction: string; execution_type?: string; execution_code?: string }) {
    if (!detail) return
    try {
      if (editingSkill) {
        await api.updateSkill(detail.employee.employee_id, editingSkill.id, values)
      } else {
        await api.createSkill(detail.employee.employee_id, {
          name: values.name, description: values.description || '',
          instruction: values.instruction, scope: 'custom',
          execution_type: values.execution_type || 'instruction',
          execution_code: values.execution_code || '',
        })
      }
      setSkillOpen(false)
      await reloadSkills(detail.employee.employee_id)
      message.success('技能已保存')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function toggleSkill(skill: Skill, enabled: boolean) {
    if (!detail) return
    try {
      await api.setSkillEnabled(detail.employee.employee_id, skill.id, enabled)
      await reloadSkills(detail.employee.employee_id)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function removeSkill(skill: Skill) {
    if (!detail) return
    try {
      await api.deleteSkill(detail.employee.employee_id, skill.id)
      await reloadSkills(detail.employee.employee_id)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function openHistory(skill: Skill) {
    if (!detail) return
    try {
      setRevisions((await api.skillRevisions(detail.employee.employee_id, skill.id)).items)
      setHistorySkill(skill)
      setHistoryOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function rollbackSkill(revision: SkillRevision) {
    if (!detail || !historySkill) return
    try {
      await api.rollbackSkill(detail.employee.employee_id, historySkill.id, revision.id)
      await reloadSkills(detail.employee.employee_id)
      setHistoryOpen(false)
      message.success('技能已回滚')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  function openSkillTest(skill: Skill) {
    setTestSkill(skill)
    setTestInput('')
    setTestRun(null)
    setTestOpen(true)
  }

  async function runSkillTest() {
    if (!detail || !testSkill) return
    setTestLoading(true)
    try {
      setTestRun((await api.testSkill(detail.employee.employee_id, testSkill.id, testInput)).run)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setTestLoading(false)
    }
  }

  async function installSkillDeps(skill: Skill) {
    if (!detail) return
    setDepsInstalling(skill.id)
    try {
      const result = await api.installSkillDeps(detail.employee.employee_id, skill.id)
      message.success(result.install.reused ? '依赖未变化，已复用现有 venv' : '依赖安装完成')
      await reloadSkills(detail.employee.employee_id)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setDepsInstalling(null)
    }
  }

  async function openSkillRuns(skill: Skill) {
    if (!detail) return
    setRunsSkill(skill)
    setSkillRuns([])
    setRunsOpen(true)
    setRunsLoading(true)
    try {
      setSkillRuns((await api.skillRuns(detail.employee.employee_id, skill.id)).items)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setRunsLoading(false)
    }
  }

  async function openDependencies(skill: Skill) {
    if (!detail) return
    try {
      const result = await api.skillDependencies(detail.employee.employee_id, skill.id)
      setDepSkill(skill)
      setDepIds(result.items.map((item: SkillDependency) => item.skill_id))
      setDepOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function saveDependencies() {
    if (!detail || !depSkill) return
    setDepLoading(true)
    try {
      await api.setSkillDependencies(detail.employee.employee_id, depSkill.id, depIds)
      setDepOpen(false)
      message.success('技能依赖已保存')
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setDepLoading(false)
    }
  }

  async function openOverrides(skill: Skill) {
    if (!detail) return
    try {
      setOverrides((await api.skillOverrides(detail.employee.employee_id, skill.id)).items)
      setOverrideSkill(skill)
      setOverrideUser('')
      setOverrideEnabled('inherit')
      setOverrideInstruction('')
      setOverrideOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function saveOverride() {
    if (!detail || !overrideSkill || !overrideUser.trim()) return
    try {
      await api.setSkillOverride(detail.employee.employee_id, overrideSkill.id, {
        user_id: overrideUser.trim(),
        enabled: overrideEnabled === 'inherit' ? null : overrideEnabled === 'enable',
        instruction: overrideInstruction.trim() || null,
      })
      setOverrides((await api.skillOverrides(detail.employee.employee_id, overrideSkill.id)).items)
      setOverrideUser('')
      setOverrideInstruction('')
      message.success('用户覆盖已保存')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function openMarket() {
    try {
      setMarketItems((await api.skillMarket()).items)
      setMarketOpen(true)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function publishSkill(skill: Skill) {
    if (!detail) return
    try {
      await api.publishSkill(detail.employee.employee_id, skill.id)
      message.success('技能已上架到市场')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function installMarket(item: MarketSkill) {
    if (!detail) return
    try {
      await api.installSkill(detail.employee.employee_id, item.id)
      await reloadSkills(detail.employee.employee_id)
      setMarketOpen(false)
      message.success('技能已安装')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function verifyMarket(item: MarketSkill) {
    try {
      const result = await api.verifySkillMarket(item.id)
      setMarketItems((await api.skillMarket()).items)
      message.success(`校验：${result.sandbox_status}`)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function approveMarket(item: MarketSkill) {
    try {
      await api.approveSkillMarket(item.id)
      setMarketItems((await api.skillMarket()).items)
      message.success('技能已审核通过')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function refreshGenerations(employeeId: string, preferredId?: string) {
    const items = (await api.skillGenerations(employeeId)).items
    setGenerations(items)
    const selected = items.find((item) => item.id === preferredId)
      || items.find((item) => item.status === 'draft')
      || items[0]
      || null
    setGeneration(selected)
    if (selected) setGenText(selected.source_text || '')
    return items
  }

  async function openGenerate() {
    setGenText('')
    setGeneration(null)
    setGenerations([])
    setGenOpen(true)
    if (!detail) return
    try {
      await refreshGenerations(detail.employee.employee_id)
    } catch (error) {
      message.error(`加载生成记录失败：${(error as Error).message}`)
    }
  }

  async function generateSkill() {
    if (!detail || !genText.trim()) return
    setGenLoading(true)
    try {
      const created = (await api.generateSkill(detail.employee.employee_id, genText)).generation
      await refreshGenerations(detail.employee.employee_id, created.id)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setGenLoading(false)
    }
  }

  async function approveGeneration() {
    if (!detail || !generation) return
    try {
      await api.approveSkillGeneration(detail.employee.employee_id, generation.id)
      await reloadSkills(detail.employee.employee_id)
      await refreshGenerations(detail.employee.employee_id)
      message.success('已生成自定义技能')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function rejectGeneration() {
    if (!detail || !generation) return
    try {
      await api.rejectSkillGeneration(detail.employee.employee_id, generation.id)
      await refreshGenerations(detail.employee.employee_id)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function importSkillFile(file: File) {
    if (!detail) return
    try {
      const result = await api.importSkills(detail.employee.employee_id, file)
      await reloadSkills(detail.employee.employee_id)
      message.success(`已导入 ${result.created.length} 个技能${result.skipped.length ? `，跳过 ${result.skipped.length} 个` : ''}`)
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function installOfficeSkill() {
    if (!detail) return
    try {
      await api.installSkillsOffice(detail.employee.employee_id)
      await reloadSkills(detail.employee.employee_id)
      message.success('办公文件技能已安装')
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function toggleStatus(employee: Employee) {
    const next = employee.status === 'active' ? 'offboarded' : 'active'
    try {
      await api.setEmployeeStatus(employee.employee_id, next)
      message.success(next === 'active' ? '员工已上岗' : '员工已下岗')
      await load()
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  async function importDemo() {
    setImporting(true)
    try {
      const result = await api.importDemo()
      message.success(`演示员工已导入：${result.employee.display_name}`)
      setImportOpen(false)
      await load()
      onChanged?.()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setImporting(false)
    }
  }

  async function submitImport() {
    const file = fileList[0]?.originFileObj as File | undefined
    if (!file) {
      message.warning('请选择场景包文件（推荐 zip）')
      return
    }
    setImporting(true)
    try {
      const result = await api.importPack(file, employeeIdInput)
      message.success(`场景包已导入，员工已上岗：${result.employee.display_name}`)
      setImportOpen(false)
      setFileList([])
      setEmployeeIdInput('')
      await load()
      onChanged?.()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setImporting(false)
    }
  }

  const columns: TableColumnsType<Employee> = [
    {
      title: '员工',
      dataIndex: 'display_name',
      key: 'display_name',
      render: (_, record) => (
        <div>
          <div style={{ fontWeight: 600 }}>{record.display_name}</div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {record.employee_id}
          </Typography.Text>
        </div>
      ),
    },
    {
      title: '场景包',
      dataIndex: 'pack_id',
      key: 'pack_id',
      render: (_, record) => (
        <Space size={4} wrap>
          <Tag>{record.pack_id}</Tag>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            v{record.pack_version}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '行业',
      dataIndex: 'industry',
      key: 'industry',
      width: 100,
      render: (value: string | null) => (value ? <Tag color="geekblue">{value}</Tag> : '—'),
    },
    {
      title: '适用版本',
      dataIndex: 'tiers',
      key: 'tiers',
      width: 130,
      render: (tiers: string[]) => (
        <Space size={4} wrap>
          {tiers.map((tier) => (
            <Tag key={tier}>{({ agent: '数字员工版', matrix: '矩阵协同版', platform: '企业平台' } as Record<string, string>)[tier] || tier}</Tag>
          ))}
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (value: Employee['status']) => statusTag(value),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 180,
      render: (value?: string) => formatTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 210,
      render: (_, record) => (
        <Space size={4}>
          <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => void openDetail(record.employee_id)}>
            详情
          </Button>
          {canManage && (
            <Popconfirm
              title={record.status === 'active' ? '确认让该员工下岗？' : '确认让该员工上岗？'}
              description={
                record.status === 'active'
                  ? '下岗后员工暂停接待，历史记录会保留。'
                  : '上岗后员工恢复接待。'
              }
              onConfirm={() => void toggleStatus(record)}
            >
              <Button
                type="link"
                size="small"
                danger={record.status === 'active'}
                icon={record.status === 'active' ? <StopOutlined /> : <CheckCircleOutlined />}
              >
                {record.status === 'active' ? '下岗' : '上岗'}
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <h2 className="cq-page-title">员工管理</h2>
      <p className="cq-page-desc">
        导入场景包后，员工会获得岗位设定、知识和技能，可以直接开始接待客户。
      </p>
      <Card>
        <div className="cq-toolbar">
          <div className="cq-toolbar-left">
            {canManage ? (
              <>
                <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
                  新建智能体
                </Button>
                <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>
                  导入场景包
                </Button>
                <Button icon={<ExperimentOutlined />} loading={importing} onClick={() => void importDemo()}>
                  导入内置演示包
                </Button>
              </>
            ) : (
              <Tag>只读角色：不能新建/导入员工或上下岗</Tag>
            )}
          </div>
          <div className="cq-toolbar-right">
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
              刷新
            </Button>
          </div>
        </div>

        <Table
          rowKey="employee_id"
          loading={loading}
          columns={columns}
          dataSource={items}
          pagination={{ pageSize: 10, showTotal: (total) => `共 ${total} 位员工` }}
          locale={{
            emptyText: (
              <Empty
                description="还没有员工，先导入一个场景包"
                image={Empty.PRESENTED_IMAGE_SIMPLE}
              >
                {canManage ? (
                  <Space>
                    <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
                      新建智能体
                    </Button>
                    <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>
                      导入场景包
                    </Button>
                    <Button icon={<ExperimentOutlined />} onClick={() => void importDemo()}>
                      导入演示包
                    </Button>
                  </Space>
                ) : (
                  <Typography.Text type="secondary">只读角色不能新建/导入员工</Typography.Text>
                )}
              </Empty>
            ),
          }}
        />
      </Card>

      <Modal
        title="新建智能体"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void saveCreate()}
        confirmLoading={creating}
        okText="创建并上岗"
        cancelText="取消"
        width={720}
        destroyOnHidden
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="轻量创建"
          description="保存后会生成一份最小场景包并立即上岗；后续可在详情里继续编辑提示词、技能和知识，或改为导入完整场景包。"
        />
        <Form form={createForm} layout="vertical" preserve={false}>
          <Space style={{ display: 'flex' }} align="start">
            <Form.Item
              name="employee_id"
              label="员工 ID"
              rules={[
                { required: true, message: '请输入员工 ID' },
                {
                  pattern: /^[a-z][a-z0-9_-]*$/,
                  message: '以小写字母开头，只能包含小写字母、数字、- 和 _',
                },
              ]}
              style={{ width: 260 }}
            >
              <Input placeholder="如 contract-reviewer" disabled={creating} />
            </Form.Item>
            <Form.Item
              name="name"
              label="员工名称"
              rules={[{ required: true, message: '请输入员工名称' }]}
              style={{ width: 400 }}
            >
              <Input placeholder="如 合同审查专员" disabled={creating} />
            </Form.Item>
          </Space>
          <Form.Item name="industry" label="行业" initialValue="通用">
            <Input placeholder="如 法律、教育、制造" disabled={creating} />
          </Form.Item>
          <Form.Item name="capability" label="能力描述（主智能体据此决定何时委派）">
            <Input.TextArea rows={2} placeholder="一句话说明这位员工能做什么、何时该找它" disabled={creating} />
          </Form.Item>
          <Form.Item
            name="system_prompt"
            label="人设提示词"
            rules={[{ required: true, message: '请输入人设提示词' }]}
          >
            <Input.TextArea
              rows={7}
              placeholder="描述岗位职责、工作方法、输出格式和禁止事项"
              disabled={creating}
            />
          </Form.Item>
          <Form.Item name="onboarding" label="上岗知识（可选）">
            <Input.TextArea rows={4} placeholder="业务背景、术语、流程等补充信息" disabled={creating} />
          </Form.Item>
          <Form.Item name="taboos" label="红线（可选，每行一条）">
            <Input.TextArea rows={3} placeholder="如：不得承诺未授权的折扣" disabled={creating} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="导入场景包"
        open={importOpen}
        onCancel={() => setImportOpen(false)}
        onOk={() => void submitImport()}
        confirmLoading={importing}
        okText="导入并上岗"
        cancelText="取消"
        width={640}
        destroyOnHidden
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="建议导入完整场景包（zip）"
          description="里面应包含岗位说明、知识和技能文件，导入后员工即可上岗。"
        />
        <Upload.Dragger
          accept=".zip,.yaml,.yml,.json"
          maxCount={1}
          fileList={fileList}
          beforeUpload={() => false}
          onChange={({ fileList: next }) => setFileList(next)}
        >
          <p className="ant-upload-drag-icon">
            <UploadOutlined />
          </p>
          <p className="ant-upload-text">点击或拖拽场景包到此处</p>
          <p className="ant-upload-hint">支持完整场景包（zip），或岗位定义文件</p>
        </Upload.Dragger>
        <div style={{ marginTop: 16 }}>
          <Typography.Text type="secondary">员工标识（可选，默认使用场景包标识）</Typography.Text>
          <Input
            style={{ marginTop: 6 }}
            placeholder="如 contract-reviewer"
            value={employeeIdInput}
            onChange={(event) => setEmployeeIdInput(event.target.value)}
          />
        </div>
      </Modal>

      <Drawer
        title={detail ? `员工详情 · ${detail.employee.display_name}` : '员工详情'}
        width={720}
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        loading={detailLoading}
      >
        {detail && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                { key: 'id', label: '员工 ID', children: detail.employee.employee_id },
                { key: 'status', label: '状态', children: statusTag(detail.employee.status) },
                { key: 'pack', label: '场景包', children: detail.employee.pack_id },
                { key: 'version', label: '版本', children: `v${detail.employee.pack_version}` },
                { key: 'industry', label: '行业', children: detail.employee.industry ?? '—' },
                {
                  key: 'tiers',
                  label: '适用版本',
                  children: detail.employee.tiers.map((tier) => ({ agent: '数字员工版', matrix: '矩阵协同版', platform: '企业平台' } as Record<string, string>)[tier] || tier).join(' / ') || '—',
                },
                { key: 'created', label: '创建时间', children: formatTime(detail.employee.created_at) },
                { key: 'updated', label: '更新时间', children: formatTime(detail.employee.updated_at) },
              ]}
            />
            <div className="cq-capability-card">
              <div className="cq-skill-head">
                <Typography.Title level={5}>能力描述（Agent Card）</Typography.Title>
                {canManage && (
                  <Button
                    size="small"
                    type="primary"
                    loading={capabilitySaving}
                    onClick={() => void saveCapability()}
                  >
                    保存能力描述
                  </Button>
                )}
              </div>
              <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
                主智能体据此判断何时把专项任务委派给该员工。定义一次，所有项目自动继承；
                项目预置团队里的单独覆盖优先于这里。留空时使用技能摘要。
              </Typography.Paragraph>
              <Input.TextArea
                rows={3}
                maxLength={2000}
                showCount
                disabled={!canManage}
                value={capabilityDraft}
                onChange={(e) => setCapabilityDraft(e.target.value)}
                placeholder="例：各类中考真题/模拟题分析、考点归纳与命题趋势；按蓝图组卷、公式排版与 Word 成稿"
              />
            </div>
            <div className="cq-capability-card">
              <div className="cq-skill-head">
                <Typography.Title level={5}>人设提示词</Typography.Title>
                {canManage && (
                  <Button
                    size="small"
                    type="primary"
                    loading={promptSaving}
                    onClick={() => void savePrompt()}
                  >
                    保存提示词
                  </Button>
                )}
              </div>
              <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
                这是员工每轮对话实际使用的 official 提示词，保存后下一轮立即生效。
                重新导入场景包会覆盖此处内容；需要长期保留的改动请同步回场景包。
              </Typography.Paragraph>
              <Input.TextArea
                rows={8}
                maxLength={20000}
                showCount
                disabled={!canManage}
                value={promptDraft}
                onChange={(e) => setPromptDraft(e.target.value)}
                placeholder="岗位职责、工作方法、输出格式、禁止事项等"
              />
              <Typography.Title level={5} style={{ marginTop: 16 }}>上岗知识</Typography.Title>
              <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
                业务背景、术语和流程，会随提示词一起注入员工上下文。
              </Typography.Paragraph>
              <Input.TextArea
                rows={5}
                maxLength={50000}
                disabled={!canManage}
                value={onboardingDraft}
                onChange={(e) => setOnboardingDraft(e.target.value)}
                placeholder="可留空"
              />
            </div>
            <div>
              <div className="cq-skill-head">
                <Typography.Title level={5}>Skills</Typography.Title>
                {canManage && (
                  <Space>
                    <Upload
                      accept=".md,.zip"
                      showUploadList={false}
                      beforeUpload={(file) => {
                        void importSkillFile(file as File)
                        return false
                      }}
                    >
                      <Button size="small">导入技能</Button>
                    </Upload>
                    <Button size="small" onClick={() => void installOfficeSkill()}>办公技能</Button>
                    <Button size="small" onClick={() => void openMarket()}>技能市场</Button>
                    <Button size="small" onClick={openGenerate}>自动生成</Button>
                    <Button size="small" type="primary" icon={<PlusOutlined />} onClick={() => openSkillEditor()}>
                      新增技能
                    </Button>
                  </Space>
                )}
              </div>
              <div className="cq-skill-list">
                {skills.map((skill) => (
                  <div className="cq-skill-row" key={skill.id}>
                    <div className="cq-skill-main">
                      <strong>{skill.name}</strong>
                      <span>
                        {skill.scope} · v{skill.version} · {skill.token_estimate} token
                        {skill.source.startsWith('pack:') ? ' · 来自场景包' : ''}
                        {skill.execution_type === 'code' && (
                          <>
                            {' · '}
                            <Tag
                              color={
                                skill.install_status === 'installed' ? 'green'
                                  : skill.install_status === 'failed' ? 'red' : 'orange'
                              }
                            >
                              {skill.install_status === 'installed' ? '依赖已装'
                                : skill.install_status === 'failed' ? '依赖失败' : '待装依赖'}
                            </Tag>
                          </>
                        )}
                      </span>
                      <p>{skill.description || '无说明'}</p>
                    </div>
                    <Space>
                      <Switch
                        size="small"
                        checked={skill.enabled}
                        disabled={!canManage}
                        onChange={(checked) => void toggleSkill(skill, checked)}
                      />
                      <Button size="small" type="link" onClick={() => openSkillEditor(skill)}>
                        编辑
                      </Button>
                      <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => void openHistory(skill)}>
                        历史
                      </Button>
                      <Button size="small" type="link" icon={<ExperimentOutlined />} onClick={() => openSkillTest(skill)}>
                        测试
                      </Button>
                      {skill.execution_type === 'code' && (
                        <Button
                          size="small"
                          type="link"
                          loading={depsInstalling === skill.id}
                          onClick={() => void installSkillDeps(skill)}
                        >
                          安装依赖
                        </Button>
                      )}
                      {skill.execution_type === 'code' && (
                        <Button size="small" type="link" onClick={() => void openSkillRuns(skill)}>
                          运行记录
                        </Button>
                      )}
                      <Button size="small" type="link" onClick={() => void openDependencies(skill)}>
                        依赖
                      </Button>
                      <Button size="small" type="link" onClick={() => void openOverrides(skill)}>
                        用户覆盖
                      </Button>
                      <Button size="small" type="link" onClick={() => void publishSkill(skill)}>
                        上架
                      </Button>
                      {canManage && (
                        <Popconfirm title="删除这个技能？" onConfirm={() => void removeSkill(skill)}>
                          <Button size="small" type="link" danger>删除</Button>
                        </Popconfirm>
                      )}
                    </Space>
                  </div>
                ))}
                {skills.length === 0 && (
                  <Typography.Text type="secondary">还没有技能；导入场景包或新增自定义技能。</Typography.Text>
                )}
              </div>
            </div>

            <div>
              <Typography.Title level={5}>员工配置（由场景包生成）</Typography.Title>
              <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
                升级场景包会更新岗位设定，员工自己积累的内容不受影响。
              </Typography.Paragraph>
              <Collapse
                items={detail.official_keys.map((key) => ({
                  key,
                  label: key,
                  children: <pre className="cq-json">{JSON.stringify(detail.official[key], null, 2)}</pre>,
                }))}
              />
            </div>
            <div>
              <Typography.Title level={5}>场景包原文（只读）</Typography.Title>
              <Collapse
                items={[
                  {
                    key: 'pack',
                    label: `${detail.employee.pack_id}@${detail.employee.pack_version}`,
                    children: <pre className="cq-json">{JSON.stringify(detail.pack, null, 2)}</pre>,
                  },
                  {
                    key: 'graph',
                    label: '图定义 graph_def',
                    children: (
                      <pre className="cq-json">{JSON.stringify(detail.graph_def, null, 2)}</pre>
                    ),
                  },
                ]}
              />
            </div>
          </Space>
        )}
      </Drawer>

      <Modal
        title={editingSkill ? '编辑技能' : '新增技能'}
        open={skillOpen}
        onCancel={() => setSkillOpen(false)}
        onOk={() => skillForm.submit()}
        okText="保存"
        cancelText="取消"
        width={720}
        destroyOnHidden
      >
        <Form form={skillForm} layout="vertical" onFinish={(values) => void saveSkill(values)}>
          <Form.Item name="name" label="技能名" rules={[{ required: true, message: '请输入技能名' }]}>
            <Input placeholder="如：合同付款条款审查" />
          </Form.Item>
          <Form.Item name="description" label="说明">
            <Input placeholder="一句话说明" />
          </Form.Item>
          <Form.Item name="instruction" label="技能说明（Markdown）" rules={[{ required: true, message: '请输入技能说明' }]}>
            <Input.TextArea rows={10} />
          </Form.Item>
          <Form.Item name="execution_type" label="执行类型">
            <Select options={[
              { value: 'instruction', label: '指令型（走模型提示词）' },
              { value: 'code', label: '代码型（L2 Docker 沙箱）' },
            ]} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.execution_type !== next.execution_type}>
            {({ getFieldValue }) => getFieldValue('execution_type') === 'code' && (
              <Form.Item name="execution_code" label="Python 代码（仅沙箱执行）">
                <Input.TextArea rows={8} placeholder="print('hello')" />
              </Form.Item>
            )}
          </Form.Item>
          <div className="cq-skill-preview">
            <div className="cq-skill-preview-title">预览</div>
            <Markdown>
              {Form.useWatch('instruction', skillForm) || ''}
            </Markdown>
          </div>
        </Form>
      </Modal>

      <Modal
        title={`技能历史 · ${historySkill?.name || ''}`}
        open={historyOpen}
        onCancel={() => setHistoryOpen(false)}
        footer={null}
        width={720}
        destroyOnHidden
      >
        <div className="cq-skill-history">
          {revisions.map((revision) => (
            <div className="cq-skill-history-row" key={revision.id}>
              <div>
                <strong>v{revision.version} · {revision.name}</strong>
                <span>{revision.created_at ? dayjs(revision.created_at).format('YYYY-MM-DD HH:mm') : ''}</span>
              </div>
              <Button size="small" onClick={() => void rollbackSkill(revision)}>回滚到此版</Button>
            </div>
          ))}
          {revisions.length === 0 && <Typography.Text type="secondary">还没有历史版本</Typography.Text>}
        </div>
      </Modal>

      <Modal
        title={`技能测试 · ${testSkill?.name || ''}`}
        open={testOpen}
        onCancel={() => setTestOpen(false)}
        width={640}
        footer={<Button type="primary" loading={testLoading} onClick={() => void runSkillTest()}>运行测试</Button>}
        destroyOnHidden
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="L1 沙箱"
            description="说明型技能仅调用模型；代码型技能在无网络、只读根文件系统的沙箱中运行，测试输入通过标准输入传入。"
          />
          <Input.TextArea
            rows={4}
            value={testInput}
            onChange={(event) => setTestInput(event.target.value)}
            placeholder="输入测试样例"
          />
          {testRun && (
            <div className="cq-skill-test-result">
              <div>
                <Tag color={testRun.status === 'completed' ? 'green' : 'red'}>{testRun.status}</Tag>
                <span>{testRun.duration_ms} ms</span>
              </div>
              <pre>{testRun.output || testRun.error || '无输出'}</pre>
            </div>
          )}
        </Space>
      </Modal>

      <Modal
        title={`运行记录 · ${runsSkill?.name || ''}`}
        open={runsOpen}
        onCancel={() => setRunsOpen(false)}
        footer={null}
        width={760}
        destroyOnHidden
      >
        <Table<SkillRunLog>
          size="small"
          rowKey="id"
          loading={runsLoading}
          dataSource={skillRuns}
          pagination={false}
          locale={{ emptyText: '还没有运行记录' }}
          columns={[
            { title: '时间', dataIndex: 'created_at', render: (value: string) => formatTime(value) },
            {
              title: '状态',
              dataIndex: 'status',
              render: (value: string, row: SkillRunLog) => (
                <Space size={4} wrap>
                  <Tag color={value === 'completed' ? 'green' : value === 'timeout' ? 'orange' : 'red'}>
                    {value}
                  </Tag>
                  {row.limit_reason && <Tag color="volcano">{limitReasonText(row.limit_reason)}</Tag>}
                </Space>
              ),
            },
            { title: '耗时', dataIndex: 'duration_ms', render: (value: number) => `${value} ms` },
            { title: '入口', dataIndex: 'entrypoint' },
            {
              title: '环境',
              dataIndex: 'executor',
              render: (value?: string) => (value === 'docker' ? '容器' : value === 'local' ? '本地' : '—'),
            },
            { title: '退出码', dataIndex: 'exit_code', render: (value: number | null) => value ?? '—' },
          ]}
          expandable={{
            expandedRowRender: (row) => (
              <div>
                <Typography.Text type="secondary">
                  限制：{limitSummary(row)}
                </Typography.Text>
                <pre className="cq-skill-run-output">{row.stdout || row.error || '无输出'}</pre>
                {row.stderr && <pre className="cq-skill-run-output">{row.stderr}</pre>}
                {row.output_files.length > 0 && (
                  <Typography.Text type="secondary">
                    产出文件：{row.output_files.map((file) => file.path).join('、')}
                  </Typography.Text>
                )}
              </div>
            ),
          }}
        />
      </Modal>

      <Modal
        title={`技能依赖 · ${depSkill?.name || ''}`}
        open={depOpen}
        onCancel={() => setDepOpen(false)}
        onOk={() => void saveDependencies()}
        confirmLoading={depLoading}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
      >
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          依赖技能会先于当前技能注入提示词；有环的依赖会被拒绝。
        </Typography.Paragraph>
        <Select
          mode="multiple"
          style={{ width: '100%' }}
          value={depIds}
          onChange={setDepIds}
          placeholder="选择依赖技能"
          options={skills
            .filter((item) => item.id !== depSkill?.id)
            .map((item) => ({ value: item.id, label: `${item.name} (${item.scope})` }))}
        />
      </Modal>

      <Modal
        title={`用户覆盖 · ${overrideSkill?.name || ''}`}
        open={overrideOpen}
        onCancel={() => setOverrideOpen(false)}
        footer={<Button type="primary" onClick={() => void saveOverride()}>保存覆盖</Button>}
        width={680}
        destroyOnHidden
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <div className="cq-skill-history">
            {overrides.map((item) => (
              <div className="cq-skill-history-row" key={item.user_id}>
                <div>
                  <strong>{item.user_id}</strong>
                  <span>
                    {item.enabled === null ? '继承' : item.enabled ? '启用' : '禁用'}
                    {item.instruction ? ' · 有自定义说明' : ''}
                  </span>
                </div>
              </div>
            ))}
            {overrides.length === 0 && <Typography.Text type="secondary">还没有用户覆盖</Typography.Text>}
          </div>
          <Input placeholder="用户名" value={overrideUser} onChange={(event) => setOverrideUser(event.target.value)} />
          <Select
            style={{ width: '100%' }}
            value={overrideEnabled}
            onChange={setOverrideEnabled}
            options={[
              { value: 'inherit', label: '继承技能默认' },
              { value: 'enable', label: '启用' },
              { value: 'disable', label: '禁用' },
            ]}
          />
          <Input.TextArea
            rows={3}
            placeholder="自定义说明（可空，留空则用原技能说明）"
            value={overrideInstruction}
            onChange={(event) => setOverrideInstruction(event.target.value)}
          />
        </Space>
      </Modal>

      <Modal
        title="技能市场"
        open={marketOpen}
        onCancel={() => setMarketOpen(false)}
        footer={null}
        width={760}
        destroyOnHidden
      >
        <div className="cq-skill-history">
          {marketItems.map((item) => (
            <div className="cq-skill-history-row" key={item.id}>
              <div>
                <strong>{item.name} · v{item.version}</strong>
                <span>{item.category} · {item.publisher} · {item.description || '无说明'}</span>
                <span>{item.sandbox_status || 'unverified'}{item.scan_result ? ` · ${item.scan_result}` : ''}</span>
                <span>review: {item.review_status || 'pending'} · signature: {item.signature_alg || 'unsigned'}</span>
              </div>
              <Space>
                <Button size="small" onClick={() => void verifyMarket(item)}>校验</Button>
                <Button size="small" onClick={() => void approveMarket(item)}>审核</Button>
                <Button size="small" type="primary" disabled={item.review_status !== 'approved'} onClick={() => void installMarket(item)}>安装</Button>
              </Space>
            </div>
          ))}
          {marketItems.length === 0 && <Typography.Text type="secondary">市场还没有技能</Typography.Text>}
        </div>
      </Modal>

      <Modal
        title="自动生成技能"
        open={genOpen}
        onCancel={() => setGenOpen(false)}
        width={720}
        footer={
          <Space>
            {generation && generation.status === 'draft' && (
              <>
                <Button danger onClick={() => void rejectGeneration()}>拒绝</Button>
                <Button type="primary" onClick={() => void approveGeneration()}>审核通过</Button>
              </>
            )}
            <Button loading={genLoading} onClick={() => void generateSkill()}>生成草稿</Button>
          </Space>
        }
        destroyOnHidden
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <Alert type="info" showIcon message="生成后只是草稿，必须人工审核通过才会成为技能。关闭或刷新后，可从“历史生成记录”恢复待审草稿。" />
          {generations.length > 0 && (
            <Select
              aria-label="历史生成记录"
              style={{ width: '100%' }}
              value={generation?.id}
              placeholder="选择历史生成记录"
              options={generations.map((item) => ({
                value: item.id,
                label: `${item.name || item.id} · ${item.status === 'draft' ? '待审核' : item.status} · ${formatTime(item.created_at)}`,
              }))}
              onChange={(generationId) => {
                const selected = generations.find((item) => item.id === generationId) || null
                setGeneration(selected)
                setGenText(selected?.source_text || '')
              }}
            />
          )}
          <Input.TextArea rows={6} value={genText} onChange={(event) => setGenText(event.target.value)} placeholder="粘贴资料、流程说明或需求" />
          {generation && (
            <div className="cq-skill-test-result">
              <div><Tag color={generation.status === 'draft' ? 'orange' : 'red'}>{generation.status}</Tag></div>
              <pre>{generation.error || `# ${generation.name}\n\n${generation.description}\n\n${generation.instruction}`}</pre>
            </div>
          )}
        </Space>
      </Modal>
    </div>
  )
}
