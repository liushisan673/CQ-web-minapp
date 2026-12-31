import type { ReactNode } from 'react'
import {
  AccountBookOutlined,
  ApiOutlined,
  BookOutlined,
  AuditOutlined,
  BarChartOutlined,
  BranchesOutlined,
  CalculatorOutlined,
  CloudServerOutlined,
  ControlOutlined,
  CreditCardOutlined,
  DashboardOutlined,
  DiffOutlined,
  FileOutlined,
  FileSearchOutlined,
  FileTextOutlined,
  FolderOutlined,
  GiftOutlined,
  IdcardOutlined,
  LineChartOutlined,
  MailOutlined,
  MessageOutlined,
  NotificationOutlined,
  PayCircleOutlined,
  PictureOutlined,
  ProfileOutlined,
  RobotOutlined,
  RollbackOutlined,
  SafetyCertificateOutlined,
  SafetyOutlined,
  SettingOutlined,
  SnippetsOutlined,
  SolutionOutlined,
  TagsOutlined,
  UserOutlined,
  WechatOutlined,
} from '@ant-design/icons'

export type Phase = 'O0' | 'O1' | 'O2' | 'O3' | 'O4' | 'O5' | 'O6' | 'O7' | 'O8' | 'O9'

export type MenuGroupKey =
  | 'overview'
  | 'users'
  | 'billing-catalog'
  | 'billing-trade'
  | 'billing-account'
  | 'billing-analytics'
  | 'agents'
  | 'knowledge'
  | 'models'
  | 'content'
  | 'files'
  | 'audit'

/** 运营后台一级展示模块（按展示顺序；仅分组，不代表具体功能全集）。计费模块按业务链路拆为四组。 */
export const MENU_GROUPS: Array<{ key: MenuGroupKey; label: string }> = [
  { key: 'overview', label: '可视化面板' },
  { key: 'users', label: '用户管理' },
  { key: 'billing-catalog', label: '商品与定价' },
  { key: 'billing-trade', label: '交易与支付' },
  { key: 'billing-account', label: '用户账户' },
  { key: 'billing-analytics', label: '经营分析' },
  { key: 'agents', label: '智能体管理' },
  { key: 'knowledge', label: '知识场景' },
  { key: 'models', label: '模型管理' },
  { key: 'content', label: '内容运营' },
  { key: 'files', label: '文件管理' },
  { key: 'audit', label: '操作审计' },
]

export type ModuleInfo = {
  /** 页面职责摘要 */
  summary: string
  /** 规划核心能力 */
  features: string[]
  /** 依赖的规划接口（后端未就绪前页面显示未开通） */
  apiDeps: string[]
  /** 依赖的迁移/后端包 */
  migrationDeps: string[]
}

export type RouteMeta = {
  path: string
  key: string
  title: string
  kind:
    | 'dashboard'
    | 'settings'
    | 'module'
    | 'agents'
    | 'agent-detail'
    | 'audit'
    | 'ops-accounts'
    | 'announcements'
    | 'notifications'
    | 'end-config'
    | 'privacy'
    | 'background-jobs'
    | 'models'
    | 'billing-packages'
    | 'billing-package-detail'
    | 'billing-reports'
    | 'billing-rules'
    | 'billing-pricing'
    | 'billing-channels'
    | 'billing-simulator'
    | 'billing-accounts'
    | 'billing-account-detail'
    | 'billing-audit'
    | 'billing-orders'
    | 'billing-order-detail'
    | 'billing-refunds'
    | 'billing-refund-detail'
    | 'billing-dead-letters'
    | 'billing-reconciliation'
    | 'billing-reconciliation-detail'
    | 'users'
    | 'user-detail'
    | 'feedback'
    | 'minor-mode'
    | 'knowledge-overview'
    | 'knowledge-scenes'
    | 'knowledge-scene-detail'
    | 'route-policies'
    | 'mcp-profiles'
    | 'wechat-channels'
    | 'files-overview'
    | 'files-watermark'
    | 'files-policies'
  phase: Phase
  group?: MenuGroupKey
  menu?: boolean
  /** 同组菜单排序（小在前；未设置按定义顺序） */
  order?: number
  /** 详情页命中时侧栏高亮的菜单 key */
  menuKey?: string
  icon?: ReactNode
  permission?: string[]
  breadcrumb?: string[]
  module?: ModuleInfo
}

export const ROUTES: RouteMeta[] = [
  // O0 工程基础
  {
    path: '/',
    key: 'dashboard',
    title: '可视化总览',
    kind: 'dashboard',
    phase: 'O1',
    group: 'overview',
    menu: true,
    order: 1,
    icon: <DashboardOutlined />,
    permission: ['ops.analytics.read'],
    breadcrumb: ['可视化面板', '可视化总览'],
  },
  {
    path: '/settings',
    key: 'settings',
    title: '个人与系统',
    kind: 'settings',
    phase: 'O0',
    menu: false,
    icon: <SettingOutlined />,
    breadcrumb: ['个人与系统'],
  },

  // O1 经营分析（与可视化面板合并渲染，保留 /analytics 路径兼容）
  {
    path: '/analytics',
    key: 'analytics',
    title: '经营分析',
    kind: 'dashboard',
    phase: 'O1',
    group: 'overview',
    menu: false,
    order: 2,
    icon: <LineChartOutlined />,
    permission: ['ops.analytics.read'],
    breadcrumb: ['可视化面板', '经营分析'],
    module: {
      summary: '按 95 §1 口径展示平台整体经营指标，指标须标明口径、数据来源、统计周期、更新方式与权限。',
      features: [
        '注册总数与新增趋势、DAU/WAU/MAU、留存率',
        '平均有效使用时长（有效活跃事件口径，不采用登录减退出）与会话数量/频率',
        '积分充值/消费总量、充值/退款金额（依赖计费，未就绪显示「依赖计费/未开通」）',
        '消费分布、活跃与消费画像、Web/小程序渠道分布、设备型号-OS-版本分布',
        '空数据不画假曲线、提供数据表兜底；导出受 ops.analytics.export 权限并留审计',
      ],
      apiDeps: [
        'GET /api/ops/analytics/overview|trends|retention|activity|conversion|credits|cost|distribution|devices',
        'POST /api/ops/analytics/export',
      ],
      migrationDeps: ['080 日聚合表与活动事件索引（已就绪）', 'B5-2/B5-3 计费数据'],
    },
  },

  // O1 内部智能体运营、路由策略与平台 MCP
  {
    path: '/agents',
    key: 'agents',
    title: '内部智能体',
    kind: 'agents',
    phase: 'O4',
    group: 'agents',
    menu: true,
    order: 1,
    icon: <RobotOutlined />,
    permission: ['ops.agent.read'],
    breadcrumb: ['智能体管理', '内部智能体'],
    module: {
      summary: '内部能力运营：维护内部智能体的上架/安全状态、版本绑定与路由可见性元数据；不构成消费端选择入口。',
      features: [
        '聚合 employee + ops_agent_profile + 分类标签 + 当前绑定版本',
        '上架/暂停/恢复/下架（原因必填、重复操作幂等）',
        'listing_status 与 safety_status 双状态展示；紧急停用独立权限且不自动上架',
        '发布独立 agent_version 并绑定，历史版本只读归档',
      ],
      apiDeps: [
        'GET /api/ops/agents、/api/ops/agents/{employee_id}、/revisions',
        'PATCH /api/ops/agents/{employee_id}',
        'POST /api/ops/agents/{employee_id}/list|pause|resume|delist',
        'POST /api/ops/agents/{employee_id}/versions',
        'POST /api/ops/agents/{employee_id}/emergency-suspend|emergency-resume',
      ],
      migrationDeps: ['B3-2 ops_agent_* 表', 'B8-1 路由策略表', 'B2 agent_version/快照/Run 绑定'],
    },
  },
  {
    path: '/agents/categories',
    key: 'agent-categories',
    title: '分类与标签',
    kind: 'module',
    phase: 'O4',
    group: 'agents',
    menu: false,
    icon: <TagsOutlined />,
    permission: ['ops.agent.read'],
    breadcrumb: ['智能体管理', '分类与标签'],
    module: {
      summary: '内部治理分类/标签字典维护，仅用于内部运营与自动路由；消费端不读取、不展示。',
      features: [
        '分类列表/新建/编辑/排序/启停/备注（有引用禁删，可停用）',
        '标签列表/新建/编辑/删除（有引用禁删）',
        '引用计数展示；消费端不请求分类/标签接口',
      ],
      apiDeps: [
        'GET/POST/PATCH/DELETE /api/ops/agent-categories',
        'GET/POST/PATCH/DELETE /api/ops/agent-tags',
      ],
      migrationDeps: ['B3-2 ops_agent_category / ops_agent_tag / ops_agent_profile_tag'],
    },
  },
  {
    path: '/agents/:employeeId',
    key: 'agent-detail',
    title: '内部智能体详情',
    kind: 'agent-detail',
    phase: 'O4',
    group: 'agents',
    menuKey: 'agents',
    permission: ['ops.agent.read'],
    breadcrumb: ['智能体管理', '内部智能体', '详情'],
    module: {
      summary: '内部智能体运营配置与操作记录；只读 employee 白名单字段，不展示员工 config、official 提示词、skills 正文、密钥与快照。',
      features: [
        '内部展示与路由可见性元数据（适用端、分类标签、摘要、开场白/示例问题）',
        '版本区：当前绑定版本、发布新版本、切换上架版本、历史版本只读',
        '状态区：上架状态与安全状态双状态、紧急停用/解除',
        '操作记录（revisions，敏感字段仅显示已更新）',
      ],
      apiDeps: [
        'GET /api/ops/agents/{employee_id}、/revisions',
        'PATCH /api/ops/agents/{employee_id}',
        'POST /api/ops/agents/{employee_id}/versions',
      ],
      migrationDeps: ['B3-2 ops_agent_profile / ops_agent_profile_revision', 'B2 agent_version'],
    },
  },
  {
    path: '/routing',
    key: 'routing',
    title: '路由策略',
    kind: 'route-policies',
    phase: 'O4',
    group: 'agents',
    menu: false,
    icon: <BranchesOutlined />,
    permission: ['ops.routing.read'],
    breadcrumb: ['智能体管理', '路由策略'],
    module: {
      summary: '配置内部路由策略（条件白名单枚举、优先级、目标、启停、版本与审计），供后端自动路由使用，不向消费端暴露。',
      features: [
        '策略列表/编辑/启停/版本与操作记录',
        '匹配条件仅后端白名单枚举，不提供任意脚本/表达式',
        '目标仅限已存在可用的内部智能体/工作流/团队',
        '未上架/暂停/下架/紧急停用/未授权的智能体永不被选中',
      ],
      apiDeps: [
        'GET/POST /api/ops/route-policies',
        'PATCH/DELETE /api/ops/route-policies/{policy_id}',
        'GET /api/ops/route-policies/{policy_id}/revisions',
      ],
      migrationDeps: ['B8-1 agent_route_policy / agent_route_catalog / agent_route_decision'],
    },
  },
  {
    path: '/mcp',
    key: 'mcp',
    title: '能力配置',
    kind: 'mcp-profiles',
    phase: 'O4',
    group: 'agents',
    menu: true,
    order: 2,
    icon: <ApiOutlined />,
    permission: ['ops.mcp.read'],
    breadcrumb: ['智能体管理', '能力配置'],
    module: {
      summary: '能力配置（平台 MCP）：给智能体接入外部工具/服务的平台侧配置，含端点/认证/工具白名单、测试、发布/暂停/下架与紧急停用；凭证密文存储、只写不回显，不查看用户个人 MCP 凭证。',
      features: [
        '平台 MCP 列表/新建/编辑（传输类型、端点引用、认证方式、适用端、工具白名单）',
        '连通性测试（服务端执行、中性结果）、发布/暂停/恢复/下架',
        '紧急停用/解除（独立权限 + 原因 + 二次确认 + reauth + 审计）',
        '修订记录；凭证提交后不回填、不缓存明文',
      ],
      apiDeps: [
        'GET/POST/PATCH/DELETE /api/ops/mcp/profiles',
        'POST /api/ops/mcp/profiles/{profile_id}/test|publish|pause|resume|delist',
        'POST /api/ops/mcp/profiles/{profile_id}/emergency-suspend|emergency-resume',
      ],
      migrationDeps: ['B8-2 ops_mcp_profile（复用 mcp_connector 密文）', 'B7 安全基线'],
    },
  },

  // O2 端配置、公告、通知与微信 AI 渠道
  {
    path: '/end-config',
    key: 'end-config',
    title: '端配置',
    kind: 'end-config',
    phase: 'O7',
    group: 'content',
    menu: true,
    order: 3,
    icon: <ControlOutlined />,
    permission: ['ops.endconfig.read'],
    breadcrumb: ['内容运营', '端配置'],
    module: {
      summary: '网页版/小程序端配置：端开关、维护模式、入口显隐、快捷入口与提示语；草稿 → 预览 → 发布 → 历史版本/回滚。',
      features: [
        'web / miniapp 端切换与当前发布版本摘要',
        '草稿保存（版本号防覆盖）、放弃草稿、预览抽屉（不含智能体推荐/广场）',
        '发布前全量校验、差异摘要、原因与 reauth、幂等与审计',
        '历史版本不可覆盖、回滚生成新版本',
      ],
      apiDeps: [
        'GET /api/ops/end-config/{client}',
        'PUT/DELETE /api/ops/end-config/{client}/draft',
        'POST /api/ops/end-config/{client}/publish|rollback',
        'GET /api/ops/end-config/{client}/versions',
      ],
      migrationDeps: ['B3-2 ops_end_config / ops_end_config_version'],
    },
  },
  {
    path: '/announcements',
    key: 'announcements',
    title: '公告管理',
    kind: 'announcements',
    phase: 'O7',
    group: 'content',
    menu: true,
    order: 1,
    icon: <NotificationOutlined />,
    permission: ['ops.announcement.read'],
    breadcrumb: ['内容运营', '公告管理'],
    module: {
      summary: '平台公告（announcement）全生命周期管理，与个人通知分离；展示中禁改正文/标题/级别。',
      features: [
        '列表/筛选/新建/编辑（受限 Markdown/纯文本，不允许未净化 HTML）',
        '立即发布/排期/下线；展示中仅可改结束时间或下线',
        '内容修改走「复制为新草稿」（新 ID 重新未读，记录来源）',
        '下线/过期不计未读；软删/归档仅草稿/下线/过期可用',
      ],
      apiDeps: [
        'GET/POST /api/ops/announcements',
        'GET/PATCH/DELETE /api/ops/announcements/{id}',
        'POST /api/ops/announcements/{id}/publish|offline|copy',
      ],
      migrationDeps: ['B4 ops_announcement', 'notification_read_state'],
    },
  },
  {
    path: '/notifications',
    key: 'notifications',
    title: '通知管理',
    kind: 'notifications',
    phase: 'O7',
    group: 'content',
    menu: true,
    order: 4,
    icon: <MailOutlined />,
    permission: ['ops.notification.read'],
    breadcrumb: ['内容运营', '通知管理'],
    module: {
      summary: '个人通知（notification）创建、发送对象与范围、发送状态与统计、防重复发送；不代用户修改已读状态。',
      features: [
        '批次列表/详情/发送状态统计（脱敏；不导出完整 PII 清单）',
        '目标范围仅全体用户 / 指定 user_id / 后端枚举基础筛选；服务端解析并固化目标',
        'Idempotency-Key + dedupe_key 防重；失败重试仅重试 failed',
        '不代改已读状态；不导出完整用户清单；不做站外推送',
      ],
      apiDeps: [
        'GET/POST /api/ops/notifications',
        'GET /api/ops/notifications/{id}、/deliveries',
        'POST /api/ops/notifications/{id}/send',
      ],
      migrationDeps: ['B4 notification_batch / notification_delivery / notification / notification_read_state'],
    },
  },
  {
    path: '/wechat-channels',
    key: 'wechat-channels',
    title: '微信渠道',
    kind: 'wechat-channels',
    phase: 'O7',
    group: 'content',
    menu: true,
    order: 5,
    icon: <WechatOutlined />,
    permission: ['ops.channel.read'],
    breadcrumb: ['内容运营', '微信渠道'],
    module: {
      summary: '微信 AI 渠道配置（首版公众号）：凭证密文只写不回显、回调状态摘要、测试/启停；与微信登录、微信支付严格分离。',
      features: [
        '渠道列表/新建/编辑（AppID、回调地址、密文凭证字段）',
        '凭证只写不回显：已配置仅显示「已配置 · 更新时间 · 操作人」',
        '连通性/回调测试、启用/停用（确认 + 原因 + 审计）',
        '回调状态摘要仅聚合/状态类信息，不展示/不导出用户消息正文',
      ],
      apiDeps: [
        'GET/POST/PATCH/DELETE /api/ops/wechat-channels',
        'POST /api/ops/wechat-channels/{channel_id}/test|enable|disable',
        'GET /api/ops/wechat-channels/{channel_id}/status-summary',
      ],
      migrationDeps: ['B8-3 wechat_channel_config', 'B7 安全基线'],
    },
  },

  // O3 计费运营·定价、规则、套餐、支付渠道
  {
    path: '/billing/pricing',
    key: 'billing-pricing',
    title: '定价管理',
    kind: 'billing-pricing',
    phase: 'O3',
    group: 'billing-catalog',
    menu: true,
    order: 2,
    icon: <PayCircleOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['商品与定价', '定价管理'],
    module: {
      summary: '价格版本（基础兑换比例/舍入）、模型倍率/成本、资源定价的草稿/发布/归档（测试版运营接口）：草稿不影响生效版本，发布后立即用于计费与计费模拟器；同一时间仅一个生效版本。',
      features: [
        '价格版本：新建草稿/编辑草稿/发布（旧生效版本自动归档）/归档/复制为新草稿（含模型倍率与资源定价）',
        '模型倍率：按版本配置输入/输出/缓存读/缓存写/推理倍率与成本 micro；模型名候选来自模型配置与既有倍率（可自由输入）',
        '资源定价：按版本配置 resource_key 单次单价（0 价仅计量）',
        '仅草稿版本可编辑；写操作需原因 + 一次性 reauth + 幂等 + 计费审计',
      ],
      apiDeps: [
        'GET/POST /api/billing/ops/pricing-versions',
        'GET/PATCH /api/billing/ops/pricing-versions/{id}',
        'POST /api/billing/ops/pricing-versions/{id}/publish|archive|copy',
        'PUT/DELETE /api/billing/ops/pricing-versions/{id}/models|resources',
        'GET /api/billing/ops/model-options',
      ],
      migrationDeps: ['B5-1 pricing_version / model_pricing / resource_pricing（migration 077）'],
    },
  },
  {
    path: '/billing/rules',
    key: 'billing-rules',
    title: '计费规则',
    kind: 'billing-rules',
    phase: 'O3',
    group: 'billing-catalog',
    menu: true,
    order: 3,
    icon: <FileTextOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['商品与定价', '计费规则'],
    module: {
      summary: '分组中文表单配置计费规则（注册赠送、签到、预授权/结算/估算参数等）；计费模式（off/shadow/enforce）可在本页切换（权限+原因+reauth+审计，部署可用 CQ_BILLING_MODE_LOCK=1 锁定为环境变量只读）。',
      features: [
        '分组中文表单，规则键与可用键以后端 GET 返回为准（未知键也如实展示可配置）',
        '计费模式切换：GET/PUT /api/billing/ops/mode，优先级 环境变量锁定 > 运营端设置（DB）> 环境变量 CQ_BILLING_MODE > 默认 off',
        '保存即生效（upsert）+ 原因 + 一次性 reauth + 幂等 + billing_audit_log',
        '规则与套餐参数不写死业务数值；未配置时对应用户端显示「暂未开通」',
      ],
      apiDeps: [
        'GET /api/billing/ops/rules',
        'PUT /api/billing/ops/rules/{rule_key}',
        'GET /api/billing/ops/mode',
        'PUT /api/billing/ops/mode',
      ],
      migrationDeps: ['B5-1 billing_rule / billing_audit_log'],
    },
  },
  {
    path: '/billing/packages',
    key: 'billing-packages',
    title: '会员套餐',
    kind: 'billing-packages',
    phase: 'O3',
    group: 'billing-catalog',
    menu: true,
    order: 1,
    icon: <GiftOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['商品与定价', '会员套餐'],
    module: {
      summary: '会员套餐（档位/价格/周期/兑换积分/会员周期/限购/上下架/适用端）版本化运营；手动续费、不自动续费；订单保存套餐快照。',
      features: [
        '套餐草稿新建/编辑、发布上架、下架、复制新版本（已发布版本不可改价）',
        '改价生成新版本，不影响已支付订单（订单保存下单时套餐快照）',
        '注册赠送、每日签到等规则在「计费规则」页面配置，不写死数值',
        '不提供自动续费入口、不设免费月度额度/单项付费体系',
      ],
      apiDeps: [
        'GET/POST /api/billing/ops/packages',
        'GET/PATCH /api/billing/ops/packages/{id}',
        'POST /api/billing/ops/packages/{id}/publish|unpublish|new-version',
      ],
      migrationDeps: ['B5-3 billing_package（migration 079）', 'B5-1 billing_rule'],
    },
  },
  {
    path: '/billing/packages/:packageId',
    key: 'billing-package-detail',
    title: '套餐详情',
    kind: 'billing-package-detail',
    phase: 'O3',
    group: 'billing-catalog',
    menuKey: 'billing-packages',
    permission: ['billing.read'],
    breadcrumb: ['商品与定价', '会员套餐', '套餐详情'],
  },
  {
    path: '/billing/payment-channels',
    key: 'billing-payment-channels',
    title: '支付渠道',
    kind: 'billing-channels',
    phase: 'O3',
    group: 'billing-trade',
    menu: true,
    order: 4,
    icon: <CreditCardOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '支付渠道'],
    module: {
      summary: '平台支付渠道配置（schema 驱动、密钥只写不回显、启停/测试/变更记录）；与微信登录/微信 AI 渠道配置独立。',
      features: [
        '字段 schema 由后端下发；密钥类字段只写不回显（掩码/已配置状态）',
        '启用/禁用/测试（按后端能力），未开通资质渠道显示不可用',
        '变更记录与审计；密钥不进入 DOM/日志/localStorage/URL',
        '与微信登录 provider、微信 AI 渠道分离',
      ],
      apiDeps: [
        'GET /api/billing/ops/payment-channels',
        'PUT /api/billing/ops/payment-channels/{channel}',
        'POST /api/billing/ops/payment-channels/{channel}/enable|disable|test',
      ],
      migrationDeps: ['B5-3 billing_payment_channel', 'B7 安全基线'],
    },
  },
  {
    path: '/billing/simulator',
    key: 'billing-simulator',
    title: '计费模拟器',
    kind: 'billing-simulator',
    phase: 'O3',
    group: 'billing-catalog',
    menu: true,
    order: 5,
    icon: <CalculatorOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['商品与定价', '计费模拟器'],
    module: {
      summary: 'dry-run 计费试算：展示结果、公式与价格版本；不写账务、不产生流水、不预扣、不改余额。',
      features: [
        '输入模型/Token/缓存/推理桶/资源项/计费模式等参数（以后端契约为准）',
        '结果与公式/价格版本展示，前端不自行计算金额与积分',
        '显著「不写账务 / 不产生流水」横幅',
        '无结果/错误态不伪造结果',
      ],
      apiDeps: ['POST /api/billing/ops/simulate'],
      migrationDeps: ['B5-1 定价/规则数据'],
    },
  },

  // O4 计费运营·账户、订单、退款与对账
  {
    path: '/billing/accounts',
    key: 'billing-accounts',
    title: '账户管理',
    kind: 'billing-accounts',
    phase: 'O3',
    group: 'billing-account',
    menu: true,
    order: 6,
    icon: <AccountBookOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['用户账户', '账户管理'],
    module: {
      summary: '个人计费账户/积分账户查询与后台发放/扣除/补偿入口；资金操作只生成批次与流水，不直改余额。',
      features: [
        '账户列表/搜索（脱敏 user_id/手机号）、状态与余额摘要',
        '发放/扣除/补偿统一 AdjustCreditModal（影响预览/余额校验/幂等/审计）',
        '扣除不超过可用积分；流水/批次 append-only 只读',
        '冻结/关闭状态只读展示原因与时间',
      ],
      apiDeps: [
        'GET /api/billing/ops/accounts',
        'GET /api/billing/ops/accounts/{account_id}',
        'POST /api/billing/ops/accounts/{account_id}/grant|adjust',
      ],
      migrationDeps: ['B5-1 billing_account / credit_wallet / credit_lot / credit_transaction'],
    },
  },
  {
    path: '/billing/accounts/:accountId',
    key: 'billing-account-detail',
    title: '账户详情',
    kind: 'billing-account-detail',
    phase: 'O3',
    group: 'billing-account',
    menuKey: 'billing-accounts',
    permission: ['billing.read'],
    breadcrumb: ['用户账户', '账户管理', '账户详情'],
    module: {
      summary: '账户详情：余额/批次/流水/预扣与任务账单/关联订单；资金操作仍只通过 AdjustCreditModal 生成流水与批次。',
      features: [
        '账户/钱包摘要（可用/冻结/累计充值/消费/退款/补偿/状态）',
        '积分批次（有效期/剩余/冻结/状态）与流水（append-only 只读）',
        '预扣/任务账单与关联订单只读入口',
        '发放/扣除/补偿统一弹窗，失败可同幂等键重试',
      ],
      apiDeps: [
        'GET /api/billing/ops/accounts/{account_id}（一次返回账户/钱包/批次/流水/预扣）',
        'POST /api/billing/ops/accounts/{account_id}/grant|adjust',
      ],
      migrationDeps: ['B5-1 账户/批次/流水/预扣/结算表', 'B5-2 计量/明细'],
    },
  },
  {
    path: '/billing/audit',
    key: 'billing-audit',
    title: '计费审计',
    kind: 'billing-audit',
    phase: 'O3',
    group: 'billing-account',
    menu: true,
    order: 2,
    icon: <AuditOutlined />,
    permission: ['billing.audit.read'],
    breadcrumb: ['用户账户', '计费审计'],
  },
  {
    path: '/billing/orders',
    key: 'billing-orders',
    title: '订单与支付',
    kind: 'billing-orders',
    phase: 'O3',
    group: 'billing-trade',
    menu: true,
    order: 7,
    icon: <ProfileOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '订单与支付'],
    module: {
      summary: '订单与支付异常排查、查单、幂等重放履约与关闭未支付订单；支付成功与积分到账分开展示。',
      features: [
        '订单列表/筛选（订单号/脱敏用户/状态/渠道/时间/异常标记）',
        '详情：状态机步骤条、套餐条款快照、支付交易、回调摘要（脱敏）、履约 outbox、退款记录',
        '支付成功 ≠ 积分到账，不将 paid 显示为 fulfilled',
        '查单/重放履约/关单需权限 + 原因 + 确认 + reauth + 幂等 + 审计',
      ],
      apiDeps: [
        'GET /api/billing/ops/orders、/api/billing/ops/orders/{order_id}',
        'POST /api/billing/ops/orders/{order_id}/query-channel|replay-fulfillment|close',
      ],
      migrationDeps: ['B5-3 commerce_order / payment_transaction / payment_callback_log / billing_outbox'],
    },
  },
  {
    path: '/billing/orders/:orderId',
    key: 'billing-order-detail',
    title: '订单详情',
    kind: 'billing-order-detail',
    phase: 'O3',
    group: 'billing-trade',
    menuKey: 'billing-orders',
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '订单与支付', '订单详情'],
    module: {
      summary: '订单详情：状态机、支付交易、回调摘要（脱敏）、履约 Outbox、退款记录与异常处置。',
      features: [
        '状态机步骤条（支付成功与积分到账分开展示）',
        '套餐快照摘要、支付交易记录、回调摘要（脱敏）',
        '查询渠道、幂等重放履约、关闭未支付订单（权限/确认/原因/reauth/审计）',
        '操作结果按真实状态刷新，不伪造成功',
      ],
      apiDeps: [
        'GET /api/billing/ops/orders/{order_id}',
        'GET /api/billing/ops/payments/{id}',
        'POST /api/billing/ops/orders/{order_id}/query-channel|replay-fulfillment|close',
      ],
      migrationDeps: ['B5-3 commerce_order / payment_transaction / payment_callback_log'],
    },
  },
  {
    path: '/billing/refunds',
    key: 'billing-refunds',
    title: '退款管理',
    kind: 'billing-refunds',
    phase: 'O3',
    group: 'billing-trade',
    menu: true,
    order: 8,
    icon: <RollbackOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '退款管理'],
    module: {
      summary: '退款审核与双轴执行跟踪：人民币退款（payment_refund_status）与积分回收（credit_reclaim_status）独立展示与跟踪。',
      features: [
        '退款列表/筛选（退款单号/订单/脱敏用户/双轴状态/时间）',
        '审核抽屉：通过/驳回（原因 + 二次确认 + reauth + 幂等 + 审计）',
        '支付退款成功后触发积分回收；已消费默认不自动退、已过期回收 0、不产生负余额',
        '失败可重试（按后端能力）；补偿独立入口走 AdjustCreditModal',
      ],
      apiDeps: [
        'GET /api/billing/ops/refunds、/api/billing/ops/refunds/{id}',
        'POST /api/billing/ops/refunds/{id}/approve|reject|retry',
      ],
      migrationDeps: ['B5-3 refund_order（双轴字段）/ billing_outbox'],
    },
  },
  {
    path: '/billing/refunds/:refundId',
    key: 'billing-refund-detail',
    title: '退款详情',
    kind: 'billing-refund-detail',
    phase: 'O3',
    group: 'billing-trade',
    menuKey: 'billing-refunds',
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '退款管理', '退款详情'],
  },
  {
    path: '/billing/dead-letters',
    key: 'billing-dead-letters',
    title: '死信任务',
    kind: 'billing-dead-letters',
    phase: 'O3',
    group: 'billing-trade',
    menuKey: 'billing-refunds',
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '退款管理', '死信任务'],
  },
  {
    path: '/billing/reconciliation',
    key: 'billing-reconciliation',
    title: '对账管理',
    kind: 'billing-reconciliation',
    phase: 'O3',
    group: 'billing-trade',
    menu: true,
    order: 9,
    icon: <DiffOutlined />,
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '对账管理'],
    module: {
      summary: '对账批次导入 → 核对 → 差异处置 → 关闭；差异不自动改账，人工调整/补偿走合规路径并审计。',
      features: [
        '批次列表/新建/导入预览（格式未确认前不启用导入）',
        '核对执行/结果查看、差异表（支付退款/积分回收维度）',
        '差异处置抽屉（人工调整/补偿走合规路径 + 原因 + 审计）',
        '关闭批次与全链路留痕',
      ],
      apiDeps: [
        'GET/POST /api/billing/ops/reconciliation',
        'GET /api/billing/ops/reconciliation/{reconciliation_id}',
        'POST /api/billing/ops/reconciliation/{reconciliation_id}/run|close',
        'GET /api/billing/ops/reconciliation/{reconciliation_id}/diffs',
        'POST /api/billing/ops/reconciliation/diffs/{diff_id}/resolve',
        'POST /api/billing/ops/reconciliation/import（格式未确认，当前 501 不开放）',
      ],
      migrationDeps: ['B5-3 payment_reconciliation'],
    },
  },
  {
    path: '/billing/reconciliation/:reconciliationId',
    key: 'billing-reconciliation-detail',
    title: '对账批次详情',
    kind: 'billing-reconciliation-detail',
    phase: 'O3',
    group: 'billing-trade',
    menuKey: 'billing-reconciliation',
    permission: ['billing.read'],
    breadcrumb: ['交易与支付', '对账管理', '批次详情'],
  },
  {
    path: '/billing/reports',
    key: 'billing-reports',
    title: '经营分析',
    kind: 'billing-reports',
    phase: 'O3',
    group: 'billing-analytics',
    menu: true,
    order: 10,
    icon: <BarChartOutlined />,
    permission: ['billing.report.read'],
    breadcrumb: ['经营分析', '经营报表'],
    module: {
      summary: '计费报表后端接口尚未实现，本页面保持未开通骨架（不展示假数据/假趋势图）；账务、订单、退款与对账事实可通过已接入的账户/订单/退款/对账页面查询。',
      features: [
        '指标卡（充值实收/积分发放消费/退款/供应商成本/毛利/异常/Shortfall）：待报表接口实现',
        '趋势/成本占比/套餐排行/异常摘要：待报表接口实现（空数据不画假图）',
        '消费与账单查询与只读追溯链、CSV 导出：待报表接口实现',
      ],
      apiDeps: [
        '规划接口（未实现）：GET /api/billing/ops/reports/summary|trends|cost-breakdown|package-ranking|usage|exceptions',
        'POST /api/billing/ops/reports/export（未实现）',
        '现状：账务/订单/退款/对账事实已由对应 O3 页面接入',
      ],
      migrationDeps: ['B5-1/B5-2/B5-3 计费与成本数据已建表；报表接口与聚合待后续实现'],
    },
  },

  // O6 用户运营中心、隐私协议、反馈、合规、审计与运营账号
  {
    path: '/users',
    key: 'users',
    title: '用户列表',
    kind: 'users',
    phase: 'O2',
    group: 'users',
    menu: true,
    order: 1,
    icon: <UserOutlined />,
    permission: ['ops.user.read'],
    breadcrumb: ['用户管理', '用户列表'],
    module: {
      summary: '消费用户运营中心：脱敏展示用户列表与状态管理；普通运营不访问私人会话、个人文件与 Core 执行数据。',
      features: [
        '列表列：UUID、手机号默认脱敏（完整需 ops.user.pii.read + 审计）、微信字段分列、注册/上次登录、状态、可用/冻结积分、累计充值/消费、使用时长',
        '筛选项与排序由服务端白名单控制',
        '封禁/解封/强制下线/注销处理/删除及消费端数据清理（权限 + 影响预览 + 二次确认 + 原因 + 必要时 reauth + 幂等 + 审计）',
        '删除与清理走 cleanup_job:consumer_erase，只清消费端数据，不触达 Core，不承诺全链路彻底删除',
      ],
      apiDeps: [
        'GET /api/ops/users',
        'POST /api/ops/users/{user_id}/disable|enable|force-logout|deletion/process|erase-consumer-data',
      ],
      migrationDeps: ['080 日聚合/幂等表', 'B1 消费账号字段口径', 'B9 user_device / 聚合读模型', 'B3-1 运营身份/审计'],
    },
  },
  {
    path: '/users/:userId',
    key: 'user-detail',
    title: '用户详情',
    kind: 'user-detail',
    phase: 'O2',
    group: 'users',
    menuKey: 'users',
    permission: ['ops.user.read'],
    breadcrumb: ['用户管理', '用户详情'],
    module: {
      summary: '用户详情分区：基本账号、登录与设备（脱敏）、使用画像（聚合）、积分账户（只读）、功能使用统计与账号安全管理。',
      features: [
        '基本账号与隐私协议接受记录（需 ops.privacy.read）',
        '登录与设备信息（device_key_hash 不展示、IP 脱敏）',
        '使用画像与功能统计（不含会话正文与文件内容）',
        '封禁/解封/强制下线/注销处理/删除清理操作与操作记录',
      ],
      apiDeps: [
        'GET /api/ops/users/{user_id}',
        'GET /api/ops/users/{user_id}/devices|stats|credit-summary|login-records|audit',
      ],
      migrationDeps: ['080 日聚合/幂等表', 'B1、B9、B3-1、B5-1（积分只读）'],
    },
  },
  {
    path: '/feedback',
    key: 'feedback',
    title: '用户反馈',
    kind: 'feedback',
    phase: 'O2',
    group: 'users',
    menu: true,
    order: 2,
    icon: <MessageOutlined />,
    permission: ['ops.feedback.read'],
    breadcrumb: ['用户管理', '用户反馈'],
    module: {
      summary: '用户反馈列表/详情/状态流转/处理备注/并发领取冲突提示/积分补偿联动。',
      features: [
        '列表与筛选（状态/分类/客户端/时间）、详情与处理记录',
        '状态流转（待处理/处理中/已解决/已驳回）与版本乐观锁冲突提示',
        '补偿联动统一走 AdjustCreditModal（B5-1 grant/adjust），不直改余额',
        'B5-1 未就绪时隐藏补偿入口并说明，不伪造补偿成功',
      ],
      apiDeps: [
        'GET /api/ops/feedback、/api/ops/feedback/{id}',
        'PATCH /api/ops/feedback/{id}',
      ],
      migrationDeps: ['081 ops_feedback', 'B5-1 账户调整'],
    },
  },
  {
    path: '/privacy',
    key: 'privacy',
    title: '隐私与协议',
    kind: 'privacy',
    phase: 'O7',
    group: 'content',
    menu: true,
    order: 2,
    icon: <SafetyCertificateOutlined />,
    permission: ['ops.privacy.read'],
    breadcrumb: ['内容运营', '隐私与协议'],
    module: {
      summary: '隐私政策/用户服务协议/第三方服务说明/个人信息收集清单版本管理（独立版本不覆盖历史）与用户接受记录查询。',
      features: [
        '文档列表/草稿编辑/预览/发布（独立版本 doc_type+version 唯一、生效时间、原因+确认+reauth+幂等+审计）',
        '历史版本只读与对比；仅草稿可改/删',
        '用户接受记录（版本 + 时间）脱敏只读查询，只增不删',
        '禁止未净化 HTML 与“彻底删除/全链路清除”不实表述',
      ],
      apiDeps: [
        'GET/POST /api/ops/privacy-documents',
        'GET/PATCH/DELETE /api/ops/privacy-documents/{doc_id}',
        'POST /api/ops/privacy-documents/{doc_id}/publish',
        'GET /api/ops/privacy-consents',
      ],
      migrationDeps: ['B9-1 privacy_document / privacy_consent_record'],
    },
  },
  {
    path: '/compliance',
    key: 'compliance',
    title: '内容与合规',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: true,
    order: 6,
    icon: <SolutionOutlined />,
    permission: ['ops.compliance.read'],
    breadcrumb: ['内容运营', '内容与合规'],
    module: {
      summary: '内容与合规（第一版范围收敛）：后端合规能力就绪后展示脱敏风险队列/处置留痕；特殊访问第一版不开放。',
      features: [
        '脱敏风险队列/待审列表/处置留痕（后端就绪后）',
        '未就绪显示不可用说明，不造队列、不显示假数据',
        '特殊访问（客服排障/合规调查）第一版不开放，仅预留 ops.private_access.* 且不授予任何角色',
        '不提供私人会话/文件/Core 数据检索入口，不导出完整 PII',
      ],
      apiDeps: [
        'GET /api/ops/compliance/cases',
        'PATCH /api/ops/compliance/cases/{id}',
      ],
      migrationDeps: ['B6 ops_review_case（可选）', 'B7 安全基线'],
    },
  },
  {
    path: '/audit',
    key: 'audit',
    title: '审计中心',
    kind: 'audit',
    phase: 'O9',
    group: 'audit',
    menu: true,
    order: 1,
    icon: <AuditOutlined />,
    permission: ['ops.audit.read', 'billing.audit.read'],
    breadcrumb: ['操作审计', '审计中心'],
    module: {
      summary: '审计中心三页签：运营操作审计（ops_audit_log）/ 计费审计（billing_audit_log）/ 登录记录；记录只读不可改删。',
      features: [
        '按操作人/动作/对象/时间/结果筛选；字段级可读 diff（敏感字段仅「已更新/已配置」）',
        '计费审计复用 O5 页签；登录记录含运营登录与权限内消费登录记录（脱敏）',
        '对象跳转受权限控制；导出可选（权限 + CSV 注入防护 + 留审计）',
        '记录 append-only，不提供删除/还原入口',
      ],
      apiDeps: [
        'GET /api/ops/audit、/api/ops/audit/{id}',
        'GET /api/billing/ops/audit、/api/billing/ops/audit/{id}',
        'GET /api/ops/auth/login-attempts',
      ],
      migrationDeps: ['B3-1 ops_audit_log / ops_login_attempt', 'B5-1 billing_audit_log'],
    },
  },
  {
    path: '/background-jobs',
    key: 'background-jobs',
    title: '后台任务治理',
    kind: 'background-jobs',
    phase: 'O9',
    group: 'audit',
    menu: true,
    order: 3,
    icon: <ControlOutlined />,
    permission: ['ops.job.read'],
    breadcrumb: ['操作审计', '后台任务治理'],
    module: {
      summary: 'B7-2 统一后台任务事实源：租约/重试/死信/恢复扫描/状态事件审计。',
      features: [
        '按状态与任务类型筛选，查看任务状态事件（append-only）',
        '死信人工重放、过期租约恢复扫描（权限 + 原因 + reauth + 审计）',
      ],
      apiDeps: ['GET /api/ops/background-jobs', 'POST /api/ops/background-jobs/{id}/replay|recover'],
      migrationDeps: ['B7-2 background_job / background_job_event（migration 076）'],
    },
  },
  {
    path: '/ops-accounts',
    key: 'ops-accounts',
    title: '运营账号与角色',
    kind: 'ops-accounts',
    phase: 'O9',
    group: 'audit',
    menu: true,
    order: 2,
    icon: <IdcardOutlined />,
    permission: ['ops.account.manage', 'ops.role.manage'],
    breadcrumb: ['操作审计', '运营账号与角色'],
    module: {
      summary: '运营账号与角色管理：账号列表/新建（一次性初始密码）/角色分配/重置密码/停用启用/强制下线；角色与权限矩阵。',
      features: [
        '账号列表/新建/修改显示名与角色/重置密码（一次性展示）/停用启用/强制下线',
        '不可停用最后一个超管（后端强制）；初始密码仅显示一次、首登强制改密',
        '角色列表/自定义角色/权限矩阵来自 GET /api/ops/permissions；内置角色只读、有引用禁删',
        '权限变更即时生效（后端强制）；全部敏感操作确认/原因/reauth/幂等/审计',
      ],
      apiDeps: [
        'GET/POST /api/ops/accounts、PATCH /api/ops/accounts/{id}',
        'POST /api/ops/accounts/{id}/reset-password|disable|enable',
        'DELETE /api/ops/accounts/{id}/sessions',
        'GET/POST /api/ops/roles、PATCH/DELETE /api/ops/roles/{id}',
        'GET /api/ops/permissions',
      ],
      migrationDeps: ['B3-1 ops_account / ops_role / ops_session / ops_audit_log'],
    },
  },

  // O2 未成年人模式配置
  {
    path: '/minor-mode',
    key: 'minor-mode',
    title: '未成年人模式',
    kind: 'minor-mode',
    phase: 'O2',
    group: 'users',
    menu: true,
    order: 3,
    icon: <SafetyOutlined />,
    permission: ['ops.minor_mode.read', 'ops.minor_mode.manage'],
    breadcrumb: ['用户管理', '未成年人模式'],
    module: {
      summary: '未成年人模式受限功能配置：受限功能模块/内容范围/使用时长/充值付费限制（规则 P-01 待确认，当前仅可配置结构/未开通说明）。',
      features: [
        '受限功能模块开关与内容/使用时长/充值付费限制配置（不写死规则）',
        '版本化发布、差异摘要、原因/二次确认/必要时 reauth/审计',
        '账号级限制在 Web/小程序一致执行且运营端不可绕过；Web 无切换入口',
        'P-01 确认前只呈现可配置结构/未开通态，不硬编码规则',
      ],
      apiDeps: [
        'GET/PATCH /api/ops/minor-mode/policy',
        'POST /api/ops/minor-mode/publish',
        'GET /api/ops/minor-mode/versions',
      ],
      migrationDeps: ['081 minor_mode_policy / minor_mode_policy_version（P-01 前仅结构占位）'],
    },
  },
  // O5 知识场景总览（统一查看知识资产与智能体知识来源）
  {
    path: '/knowledge',
    key: 'knowledge',
    title: '知识场景',
    kind: 'knowledge-overview',
    phase: 'O5',
    group: 'knowledge',
    menu: true,
    order: 1,
    icon: <BookOutlined />,
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景'],
    module: {
      summary: '全平台唯一固定的“智能体场景”，按智能体名称归组展示其现有知识空间与场景包附带文件；不创建多个场景、不伪造资产指标。',
      features: [
        '智能体清单、每个智能体的知识目录与文件列表、加工状态、文档详情和下载',
        '创建/删除目录、上传 UTF-8 Markdown/TXT、文件移动/删除、索引重建',
        '检索状态读取与连通性测试；当前底层检索配置由既有服务全局共享',
        '写操作经运营权限校验并记录审计；不修改 Core/Kernel 共享层',
      ],
      apiDeps: [
        'GET /api/ops/knowledge/agents',
        'GET /api/ops/agents/{employee_id}/knowledge/documents|folders',
        'POST/DELETE /api/ops/agents/{employee_id}/knowledge/folders',
        'POST /api/ops/agents/{employee_id}/knowledge/upload|rebuild',
        'GET /api/ops/agents/{employee_id}/knowledge/documents/{doc_id}',
        'POST /api/ops/agents/{employee_id}/knowledge/documents/{doc_id}/move',
        'DELETE /api/ops/agents/{employee_id}/knowledge/documents/{doc_id}',
        'GET/PUT /api/ops/agents/{employee_id}/knowledge/retrieval',
        'POST /api/ops/agents/{employee_id}/knowledge/retrieval/test',
      ],
      migrationDeps: ['复用既有 employee-scoped KnowledgeStore', 'O5 元数据迁移 094–096', 'B7 安全基线'],
    },
  },
  // O5 知识场景管理（通用知识场景工作空间）
  {
    path: '/knowledge/scenes',
    key: 'knowledge-scenes',
    title: '知识场景管理',
    kind: 'knowledge-scenes',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    order: 2,
    icon: <BookOutlined />,
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景', '场景管理'],
    module: {
      summary: '通用知识场景管理平台：场景是逻辑容器，内部可创建多个知识库；O5 独立领域表与旧员工知识库隔离，共享解析/切片/嵌入/向量/FTS/RRF 引擎。',
      features: [
        '场景列表/搜索/状态筛选/创建/编辑/启停/归档',
        '场景详情工作空间：概览、知识库、资产库、标准知识、教材目录、加工任务、检索测试、智能体关联、场景设置、质量与审计',
        '统一资产基础：目录树可视化、自定义目录、资产状态/审核/来源/关联',
        '标准知识：5 类标准、绑定/上传文档、适用范围与生效时间、审核发布归档与版本化',
        '教材目录树与章节物化：metadata 自动归类、人工调整、章节树查询与重建',
        '文档质量治理：可配置规则、background_job 质检任务、问题清单与处置复核留痕',
        '独立知识库、文档版本、KnowledgeStorage、五权限与敏感操作二次验证',
      ],
      apiDeps: [
        'GET/POST /api/ops/knowledge/scenes',
        'GET/PATCH /api/ops/knowledge/scenes/{scene_id}',
        'POST /api/ops/knowledge/scenes/{scene_id}/activate|disable|archive',
        'GET/POST /api/ops/knowledge/scenes/{scene_id}/standards、POST /actions',
        'GET /api/ops/knowledge/scenes/{scene_id}/textbooks/tree、/{document_id}/chapters',
        'GET/PUT /api/ops/knowledge/quality/config、场景 /quality/checks|summary|issues',
      ],
      migrationDeps: ['082 O5 独立知识场景领域表', '085 统一资产与目录', '086 标准/章节/质量治理', 'KnowledgeStorage', 'background_job 统一任务'],
    },
  },
  {
    path: '/knowledge/:sceneId',
    key: 'knowledge-scene',
    title: '知识场景工作空间',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '场景工作空间'],
  },
  {
    path: '/knowledge/:sceneId/overview',
    key: 'knowledge-scene-overview',
    title: '场景概览',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '场景概览'],
  },
  {
    path: '/knowledge/:sceneId/bases',
    key: 'knowledge-scene-bases',
    title: '场景知识库',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '知识库'],
  },
  {
    path: '/knowledge/:sceneId/assets',
    key: 'knowledge-scene-assets',
    title: '场景资产库',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '资产库'],
  },
  {
    path: '/knowledge/:sceneId/standards',
    key: 'knowledge-scene-standards',
    title: '场景标准知识',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '标准知识'],
  },
  {
    path: '/knowledge/:sceneId/textbooks',
    key: 'knowledge-scene-textbooks',
    title: '场景教材目录',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '教材目录'],
  },
  {
    path: '/knowledge/:sceneId/images',
    key: 'knowledge-scene-images',
    title: '场景图片素材',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '图片素材'],
  },
  {
    path: '/knowledge/:sceneId/exams',
    key: 'knowledge-scene-exams',
    title: '场景试题试卷',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '试题试卷'],
  },
  {
    path: '/knowledge/:sceneId/graph',
    key: 'knowledge-scene-graph',
    title: '场景知识图谱',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '知识图谱'],
  },
  {
    path: '/knowledge/:sceneId/bases/:baseId',
    key: 'knowledge-scene-base-detail',
    title: '知识库文档',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '知识库文档'],
  },
  {
    path: '/knowledge/:sceneId/jobs',
    key: 'knowledge-scene-jobs',
    title: '场景加工任务',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '加工任务'],
  },
  {
    path: '/knowledge/:sceneId/retrieval-test',
    key: 'knowledge-scene-retrieval-test',
    title: '场景检索测试',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '检索测试'],
  },
  {
    path: '/knowledge/:sceneId/agents',
    key: 'knowledge-scene-agents',
    title: '场景智能体关联',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '智能体关联'],
  },
  {
    path: '/knowledge/:sceneId/settings',
    key: 'knowledge-scene-settings',
    title: '场景设置',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '场景设置'],
  },
  {
    path: '/knowledge/:sceneId/quality',
    key: 'knowledge-scene-quality',
    title: '场景质量与审计',
    kind: 'knowledge-scene-detail',
    phase: 'O5',
    group: 'knowledge',
    menu: false,
    menuKey: 'knowledge',
    permission: ['ops.knowledge.read'],
    breadcrumb: ['知识场景管理', '质量与审计'],
  },
  // O6 模型管理
  {
    path: '/models',
    key: 'models',
    title: '模型与供应商',
    kind: 'models',
    phase: 'O6',
    group: 'models',
    menu: true,
    order: 1,
    icon: <CloudServerOutlined />,
    permission: ['ops.model.read'],
    breadcrumb: ['模型管理', '模型与供应商'],
    module: {
      summary: '模型供应商/模型清单/默认模型/测试/发现刷新/模板配置；复用既有模型配置领域逻辑，凭证 API Key 只写不回显。',
      features: [
        '供应商列表/新建/编辑/停用（凭证仅「已配置」状态/更新时间/操作人，不回显明文）',
        '模型清单/启停/默认模型切换/连通性测试/模型发现刷新（差异确认，失败保留原状态）',
        '被运行/路由/价格版本引用的模型或供应商不可误删（引用保护）',
        '写操作确认/原因/必要时 reauth/幂等/审计；与 O3 模型倍率读取口径一致',
      ],
      apiDeps: [
        'GET/POST /api/ops/models/providers',
        'GET/PATCH/DELETE /api/ops/models/providers/{provider_id}',
        'POST /api/ops/models/providers/{provider_id}/test|discover|refresh|credentials',
        'GET /api/ops/models、PATCH /api/ops/models/{provider_id}/{model}、POST .../default',
      ],
      migrationDeps: ['复用既有 llm_provider/模型配置表与凭证密文能力', 'B7 安全基线'],
    },
  },
  // O7 内容运营 - 教育内容配置
  {
    path: '/education/questions',
    key: 'edu-questions',
    title: '题库管理',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: false,
    order: 2,
    icon: <FileTextOutlined />,
    permission: ['ops.education.read'],
    breadcrumb: ['知识库管理', '题库管理'],
    module: {
      summary: '题库管理：题干/答案/解析/知识点/题型/难度/来源/版权/查重状态/上下架/版本；仅内部运营，不查看用户私人文稿。',
      features: [
        '列表/筛选/详情/新建/编辑/导入导出/复制新版本/上下架归档/版本历史',
        '学段/学科/年级/教材版本/章节/知识点等字段以后端教育内容专项冻结为准',
        '权限/版本/引用保护/审计；无 mock、无写死字段与范围',
      ],
      apiDeps: [
        'GET/POST /api/ops/education/questions',
        'GET/PATCH/DELETE /api/ops/education/questions/{id}',
        'POST /api/ops/education/questions/import、GET /api/ops/education/questions/export',
      ],
      migrationDeps: ['教育内容域后端/专项迁移（待冻结）', 'B7 安全基线'],
    },
  },
  {
    path: '/education/images',
    key: 'edu-images',
    title: '图库与素材',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: false,
    order: 3,
    icon: <PictureOutlined />,
    permission: ['ops.education.read'],
    breadcrumb: ['知识库管理', '图库与素材'],
    module: {
      summary: '图库与素材库：素材类型/来源/授权/版权/标签/状态/版本；不展示未授权素材，文件经存储适配。',
      features: [
        '素材列表/筛选/上传导入/元数据编辑/上下架/停用/版本记录',
        '来源/版权/授权字段校验；图元与版权口径待 P-03 确认',
        '不执行未净化 HTML/脚本；素材仅公共内容运营使用',
      ],
      apiDeps: [
        'GET/POST /api/ops/education/assets',
        'GET/PATCH/DELETE /api/ops/education/assets/{id}',
        'POST /api/ops/education/assets/upload|import',
      ],
      migrationDeps: ['教育内容域后端/专项迁移（待冻结）', '既有存储适配/对象存储', 'B7 安全基线'],
    },
  },
  {
    path: '/education/textbooks',
    key: 'edu-textbooks',
    title: '教材版本与课标',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: false,
    order: 4,
    icon: <BookOutlined />,
    permission: ['ops.education.read'],
    breadcrumb: ['知识库管理', '教材版本与课标'],
    module: {
      summary: '教材版本与课标知识库：按学段（初中/高中）→课标/规划知识→年级→科目组织，维护教材版本/章节/知识点树与版本化。',
      features: [
        '学段/学科/年级/教材版本/章节单元/知识点树维护与版本化（草稿/发布/归档/对比）',
        '课标/规划性知识文档管理（公共知识库，与 O5 底层知识库关联；个人数据不进入公共库）',
        '首批学科/年级/教材版本范围由运营配置（P-04 待确认，不写死）',
      ],
      apiDeps: [
        'GET/POST /api/ops/education/textbooks、PATCH/DELETE /textbooks/{id}',
        'GET/POST /api/ops/education/curriculum、POST /curriculum/{id}/publish',
        'GET /api/ops/education/taxonomy/tree',
      ],
      migrationDeps: ['教育内容域后端/专项迁移（待冻结）', '复用 O5 知识库/向量检索能力'],
    },
  },
  {
    path: '/education/templates',
    key: 'edu-templates',
    title: '教育模板与提示词',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: false,
    order: 5,
    icon: <SnippetsOutlined />,
    permission: ['ops.education.read'],
    breadcrumb: ['知识库管理', '教育模板与提示词'],
    module: {
      summary: '模板与提示词配置：组题/讲义等业务模板与业务提示词版本化、发布/回滚、审计；与底层员工/技能/模型配置边界分离。',
      features: [
        '业务模板/提示词列表/编辑/差异对比/版本化/发布回滚/审计',
        '不复制 console 底层页面、不展示密钥/模型配置；敏感提示词按权限展示',
        '模板内容不写死，发布/回滚走确认/原因/必要时 reauth/幂等/审计',
      ],
      apiDeps: [
        'GET/POST /api/ops/education/templates',
        'GET/PATCH /api/ops/education/templates/{id}',
        'POST /api/ops/education/templates/{id}/publish|rollback',
      ],
      migrationDeps: ['教育内容域后端/专项迁移（待冻结）', 'B7 安全基线'],
    },
  },
  {
    path: '/education/review',
    key: 'edu-review',
    title: '内容抽检与质量看板',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: false,
    order: 6,
    icon: <AuditOutlined />,
    permission: ['ops.education.read', 'ops.education.review'],
    breadcrumb: ['知识库管理', '内容抽检与质量看板'],
    module: {
      summary: '内容抽检任务/记录/处置与质量/成本看板；内容质量验收标准当前开发阶段暂放（C-08），口径配置化不写死阈值。',
      features: [
        '抽检任务/记录/问题类型/处置/复核留痕（抽样规则与字段待专项确认）',
        '质量看板（抽检数量/通过情况/问题分布，空数据不画假图）',
        '成本看板依赖计费成本数据，未就绪显示「依赖计费/未开通」',
      ],
      apiDeps: [
        'GET/POST /api/ops/education/reviews',
        'PATCH /api/ops/education/reviews/{id}',
        'GET /api/ops/education/quality/summary、/metrics/cost',
      ],
      migrationDeps: ['教育内容域后端/专项迁移（待冻结）', 'B5-1/B5-2 成本数据'],
    },
  },
  {
    path: '/education/config',
    key: 'edu-config',
    title: '内容与外部能力配置',
    kind: 'module',
    phase: 'O7',
    group: 'content',
    menu: false,
    order: 7,
    icon: <SettingOutlined />,
    permission: ['ops.education.read', 'ops.education.config'],
    breadcrumb: ['知识库管理', '内容与外部能力配置'],
    module: {
      summary: '内容运营配置：首批学科/年级/教材版本范围、外部 AI 能力与供应商（OCR/生图/素材检索/查重等）、版权/图元规则；全部配置化不写死，密钥只写不回显。',
      features: [
        '首批学科/年级/教材版本范围启停（P-04 待确认）',
        '外部 AI 能力/供应商配置（启停/适配器/参数/密钥密文只写不回显，P-05 待确认）',
        '版权/来源标注与图元规范开关（P-03 待确认）；配置版本化/确认/原因/审计',
        '不提供绕过未成年人模式限制的内容配置',
      ],
      apiDeps: [
        'GET/PATCH /api/ops/education/config',
        'GET/POST /api/ops/education/external-capabilities',
        'PATCH /api/ops/education/external-capabilities/{id}',
        'POST /api/ops/education/config/publish',
      ],
      migrationDeps: ['教育内容域后端/专项迁移（待冻结）', 'B7 安全基线'],
    },
  },
  // O8 文件管理
  {
    path: '/files',
    key: 'files',
    title: '文件概览',
    kind: 'files-overview',
    phase: 'O8',
    group: 'files',
    menu: true,
    order: 1,
    icon: <FolderOutlined />,
    permission: ['ops.file.read'],
    breadcrumb: ['文件管理', '文件概览'],
    module: {
      summary: '文件管理概览：存储用量/文件类型/导出任务成功率/水印命中统计（聚合脱敏）；不展示或下载用户私人文件正文。',
      features: [
        '文件/存储用量/导出任务/水印命中统计（按后端能力，聚合脱敏）',
        '空数据不画假图、不填假 0；不提供私人文件正文浏览/下载',
        '未就绪显示模块未开通说明',
      ],
      apiDeps: [
        'GET /api/ops/files/storage-overview',
        'GET /api/ops/files/export-tasks、GET /export-tasks/{task_id}',
      ],
      migrationDeps: ['复用既有文件/导出任务/存储适配能力', 'B7 安全基线'],
    },
  },
  {
    path: '/files/watermark',
    key: 'files-watermark',
    title: '水印配置',
    kind: 'files-watermark',
    phase: 'O8',
    group: 'files',
    menu: true,
    order: 2,
    icon: <FileSearchOutlined />,
    permission: ['ops.file.read'],
    breadcrumb: ['文件管理', '输出文件水印配置'],
    module: {
      summary: '输出文件水印灵活配置：生效范围（全局/场景/端/文件类型/优先级）、内容模板变量与脱敏、样式、预览、版本化发布/回滚与审计；水印须由后端输出链路真实应用。',
      features: [
        '水印策略列表/新建/编辑/复制/停用/历史版本（草稿→发布→回滚，历史不可覆盖）',
        '内容模板变量（用户显示名/手机号脱敏/用户 ID/时间/平台名/自定义文本等，变量由后端返回）',
        '样式（透明度/位置/字号/旋转/平铺/间距等，schema 由后端下发，不写死）',
        '预览调用后端/示例参数；发布/回滚确认、原因、必要时 reauth、幂等、审计',
        '水印支持文件类型/渲染引擎/失败降级等待确认；前端 DOM 覆盖不计为有效水印',
      ],
      apiDeps: [
        'GET/POST /api/ops/files/watermark-policies',
        'GET/PATCH/DELETE /api/ops/files/watermark-policies/{policy_id}',
        'POST /api/ops/files/watermark-policies/{policy_id}/preview|publish|rollback',
        'GET /api/ops/files/watermark-policies/{policy_id}/versions',
      ],
      migrationDeps: ['建议 ops_file_watermark_policy / ops_file_watermark_version', '既有文件服务/StorageAdapter/水印渲染能力', 'B7'],
    },
  },
  {
    path: '/files/policies',
    key: 'files-policies',
    title: '文件策略',
    kind: 'files-policies',
    phase: 'O8',
    group: 'files',
    menu: true,
    order: 3,
    icon: <FileOutlined />,
    permission: ['ops.file.read'],
    breadcrumb: ['文件管理', '文件策略与导出任务'],
    module: {
      summary: '文件策略与导出任务：上传大小/类型限制、保留/清理周期、导出文件有效期/缓存策略、导出任务元数据/失败摘要；配置化不写死。',
      features: [
        '文件策略配置（schema 由后端下发：大小/类型/保留/清理/缓存有效期等，配置化）',
        '导出任务列表/详情/失败摘要/重试（仅元数据，不提供私人文件下载）',
        '写操作确认/原因/必要时 reauth/幂等/审计；不直接删除用户文件正文、不改 Core/审计/财务',
      ],
      apiDeps: [
        'GET/PUT /api/ops/files/policies',
        'GET /api/ops/files/export-tasks、GET /export-tasks/{task_id}、POST /export-tasks/{task_id}/retry',
      ],
      migrationDeps: ['建议 ops_file_policy（配置化）', '复用既有文件/导出任务数据', 'B7 安全基线'],
    },
  },
]

export type RouteMatch = {
  route: RouteMeta
  params: Record<string, string>
}

function normalizePath(path: string): string {
  if (!path || path === '/') return '/'
  const withoutQuery = path.split('?')[0]
  return withoutQuery.length > 1 && withoutQuery.endsWith('/')
    ? withoutQuery.slice(0, -1)
    : withoutQuery
}

function matchPattern(pattern: string, path: string): Record<string, string> | null {
  const patternSegments = normalizePath(pattern).split('/').filter(Boolean)
  const pathSegments = normalizePath(path).split('/').filter(Boolean)
  if (patternSegments.length !== pathSegments.length) return null
  const params: Record<string, string> = {}
  for (let i = 0; i < patternSegments.length; i += 1) {
    const segment = patternSegments[i]
    const actual = pathSegments[i]
    if (segment.startsWith(':')) {
      params[segment.slice(1)] = decodeURIComponent(actual)
      continue
    }
    if (segment !== actual) return null
  }
  return params
}

const SORTED_ROUTES = [...ROUTES].sort((a, b) => {
  const aParams = a.path.split('/').filter((segment) => segment.startsWith(':')).length
  const bParams = b.path.split('/').filter((segment) => segment.startsWith(':')).length
  if (aParams !== bParams) return aParams - bParams
  return b.path.length - a.path.length
})

export function matchRoute(path: string): RouteMatch | null {
  for (const route of SORTED_ROUTES) {
    const params = matchPattern(route.path, path)
    if (params) return { route, params }
  }
  return null
}

export function findRouteByKey(key: string): RouteMeta | undefined {
  return ROUTES.find((route) => route.key === key)
}
