/** 运营端接口类型（按运营端规划 §8 建议契约先行定义；后端落地后按实际契约为准）。 */

export type OpsAuthUser = {
  account_id?: string
  username: string
  display_name?: string
  role_names?: string[]
  role_label?: string
  permissions?: string[]
  must_change_password?: boolean
  department_name?: string
  status?: string
}

export type OpsAuthMeResponse = {
  auth_enabled?: boolean
  authenticated?: boolean
  user?: OpsAuthUser | null
  system?: SystemStatus
}

export type OpsLoginResponse = {
  detail?: string
  user?: OpsAuthUser
  must_change_password?: boolean
}

export type OpsSessionInfo = {
  session_id: string
  ip?: string
  user_agent?: string
  created_at?: string
  last_seen_at?: string
  expires_at?: string
}

export type ReauthResponse = {
  token?: string
  reauth_token?: string
  expires_in?: number
}

export type SystemModuleKey =
  | 'agent_ops'
  | 'routing'
  | 'mcp'
  | 'channel'
  | 'analytics'
  | 'end_config'
  | 'announcements'
  | 'notifications'
  | 'users'
  | 'privacy'
  | 'feedback'
  | 'compliance'
  | 'billing'
  | 'reports'
  | 'audit'
  | 'ops_accounts'

export type SystemModuleState = boolean | {
  available?: boolean
  reason?: string
}

export type SystemStatus = {
  billing_mode?: string
  modules?: Partial<Record<SystemModuleKey, SystemModuleState>>
  version?: string
  migration_version?: string
  health?: Record<string, unknown>
  detail?: string
}

export type PermissionCatalogItem = {
  code: string
  name?: string
  description?: string
  group?: string
  dangerous?: boolean
}

export type PermissionCatalogGroup = {
  key: string
  label: string
  items?: PermissionCatalogItem[]
}

export type PermissionCatalogResponse = {
  items?: PermissionCatalogItem[]
  groups?: PermissionCatalogGroup[]
}

export type DashboardOverview = Record<string, unknown>
