import { request } from './client'
import type {
  DashboardOverview,
  PermissionCatalogResponse,
  SystemStatus,
} from './types'

/** 运营端系统状态、工作台概览与权限目录（规划 `/api/ops/*`）。 */
export const systemApi = {
  status: (signal?: AbortSignal) =>
    request<SystemStatus>('/api/ops/system/status', { signal }),

  dashboardOverview: (signal?: AbortSignal) =>
    request<DashboardOverview>('/api/ops/dashboard/overview', { signal }),

  permissions: (signal?: AbortSignal) =>
    request<PermissionCatalogResponse>('/api/ops/permissions', { signal }),
}
