/**
 * M3 · 个人私有工作区接口封装（/api/consumer/*，与网页版 P2 对齐）。
 *
 * 边界（M3 红线）：
 * - 仅封装工作区/文件/回收站/输出文件版本回退接口；
 *   不封装 /changes*、/hunks/*、/revisions*、/files/versions/diff、/timeline、
 *   成员/转让/团队/license 等任何审查或管理接口；
 * - 删除一律走回收站（两阶段删除），不调用旧同步物理 DELETE；
 * - 上传走 wx.uploadFile（name=file + formData.path），下载带授权头，
 *   不把 Token 拼进 URL、不落日志。
 */
import { request, getStoredAccessToken } from '../utils/request';
import { ENV_CONFIG } from '../config/env';
import type { ProjectInfo, ProjectSession } from './chat';

export interface WorkspaceFile {
  id: string;
  path: string;
  size: number;
  sha256?: string;
  content_type?: string;
  created_at?: string;
  updated_at?: string;
  file_id?: string;
  revision_no?: number;
}

export interface FileVersionInfo {
  id?: string;
  version_id?: string;
  path: string;
  size: number;
  created_at?: string;
  file_id?: string;
  revision_no?: number;
  deleted?: boolean;
  is_current?: boolean;
  source?: string;
  summary?: string;
}

export interface TrashEntryInfo {
  id: string;
  entry_type: 'project' | 'session' | 'file' | string;
  ref_id: string;
  project_id: string;
  title: string;
  deleted_at: string;
  purge_at: string;
  remaining_seconds: number;
}

// ------------------------------------------------------------------ 项目

export function workspaceProjects(includeArchived = false): Promise<{ items: ProjectInfo[]; total?: number }> {
  const query = includeArchived ? '?include_archived=1' : '';
  return request<{ items: ProjectInfo[]; total?: number }>(`/api/consumer/projects${query}`);
}

export function workspaceProject(projectId: string): Promise<{ project: ProjectInfo }> {
  return request<{ project: ProjectInfo }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}`,
  );
}

export function createWorkspaceProject(name: string, description = ''): Promise<{ project: ProjectInfo }> {
  return request<{ project: ProjectInfo }>('/api/consumer/projects', {
    method: 'POST',
    data: { name, description },
  });
}

export function updateWorkspaceProject(
  projectId: string,
  body: { name?: string; description?: string; status?: string },
): Promise<{ project: ProjectInfo }> {
  return request<{ project: ProjectInfo }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}`,
    { method: 'PATCH', data: body },
  );
}

/** 两阶段删除：成功返回回收站摘要；409 返回阻塞清单/默认项目不可删（code 见 payload）。 */
export function deleteWorkspaceProject(projectId: string): Promise<{
  detail?: string;
  recycle_entry_id?: string;
  job_id?: string;
  purge_at?: string;
  retention_days?: number;
}> {
  return request(`/api/consumer/projects/${encodeURIComponent(projectId)}`, {
    method: 'DELETE',
  });
}

// ------------------------------------------------------------------ 会话

export function workspaceSessions(projectId: string): Promise<{ items: ProjectSession[] }> {
  return request<{ items: ProjectSession[] }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`,
  );
}

/** 会话入回收站（两阶段删除）。 */
export function deleteWorkspaceSession(sessionId: string): Promise<{ detail?: string; purge_at?: string }> {
  return request(`/api/consumer/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}

// ------------------------------------------------------------------ 文件

export function workspaceFiles(projectId: string): Promise<{ items: WorkspaceFile[] }> {
  return request<{ items: WorkspaceFile[] }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/files`,
  );
}

export function deleteWorkspaceFile(
  projectId: string,
  target: { path?: string; file_id?: string },
): Promise<{ detail?: string; purge_at?: string }> {
  const params: string[] = [];
  if (target.file_id) params.push(`file_id=${encodeURIComponent(target.file_id)}`);
  if (target.path) params.push(`path=${encodeURIComponent(target.path)}`);
  const query = params.length ? `?${params.join('&')}` : '';
  return request(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/files${query}`,
    { method: 'DELETE' },
  );
}

/** 上传文件（wx.uploadFile；单文件 ≤10MB 为 UI 提示，实际以服务端限制为准）。 */
export function uploadWorkspaceFile(
  projectId: string,
  filePath: string,
  path: string,
): Promise<{ detail?: string; file?: WorkspaceFile }> {
  const baseUrl = ENV_CONFIG.apiBaseUrl.replace(/\/$/, '');
  const url = `${baseUrl}/api/consumer/projects/${encodeURIComponent(projectId)}/files`;
  const header: Record<string, string> = {};
  const token = getStoredAccessToken();
  if (token) {
    header.Authorization = `Bearer ${token}`;
  }
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url,
      filePath,
      name: 'file',
      formData: { path },
      header,
      success: (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          try {
            resolve(JSON.parse(res.data) as { detail?: string; file?: WorkspaceFile });
          } catch {
            resolve({});
          }
          return;
        }
        let message = `上传失败（${res.statusCode}）`;
        try {
          const body = JSON.parse(res.data) as { detail?: string };
          if (body && typeof body.detail === 'string' && body.detail.trim()) {
            message = body.detail.trim();
          }
        } catch {
          // 保留默认错误文案
        }
        reject(new Error(message));
      },
      fail: () => reject(new Error('上传失败，请检查网络后重试')),
    });
  });
}

/** 文本读取（≤200KB，超限由服务端 400）。 */
export function workspaceFileText(
  projectId: string,
  path: string,
): Promise<{ path: string; text: string; size: number }> {
  return request(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/files/text?path=${encodeURIComponent(path)}`,
  );
}

// ------------------------------------------- 输出文件历史版本与回退（唯一例外）

export function outputFileVersions(
  projectId: string,
  fileId: string,
): Promise<{ items?: FileVersionInfo[] }> {
  return request<{ items?: FileVersionInfo[] }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/files/versions?file_id=${encodeURIComponent(fileId)}&include_deleted=0&include_legacy=0`,
  );
}

/** 回退输出文件到历史版本（仅输出文件；后端强校验，403 表示非输出文件）。 */
export function rollbackOutputFile(
  projectId: string,
  fileId: string,
  versionId: string,
): Promise<Record<string, unknown>> {
  return request(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/files/rollback`,
    { method: 'POST', data: { file_id: fileId, version_id: versionId, confirm: true } },
  );
}

// ------------------------------------------------------------------ 回收站

export function workspaceTrash(): Promise<{ items: TrashEntryInfo[]; retention_days?: number }> {
  return request('/api/consumer/trash');
}

export function restoreTrashEntry(entryId: string): Promise<{ detail?: string }> {
  return request(`/api/consumer/trash/${encodeURIComponent(entryId)}/restore`, {
    method: 'POST',
    data: {},
  });
}

// --------------------------------------------------------- 下载（带授权头）

export function downloadWorkspaceFile(projectId: string, path: string): Promise<string> {
  const baseUrl = ENV_CONFIG.apiBaseUrl.replace(/\/$/, '');
  const url = `${baseUrl}/api/consumer/projects/${encodeURIComponent(projectId)}/file?path=${encodeURIComponent(path)}`;
  const header: Record<string, string> = {};
  const token = getStoredAccessToken();
  if (token) {
    header.Authorization = `Bearer ${token}`;
  }
  return new Promise((resolve, reject) => {
    wx.downloadFile({
      url,
      header,
      success: (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300 && res.tempFilePath) {
          resolve(res.tempFilePath);
          return;
        }
        reject(new Error(`下载失败（${res.statusCode}）`));
      },
      fail: () => reject(new Error('下载失败，请检查网络后重试')),
    });
  });
}

export function downloadProjectZip(projectId: string): Promise<string> {
  const baseUrl = ENV_CONFIG.apiBaseUrl.replace(/\/$/, '');
  const url = `${baseUrl}/api/consumer/projects/${encodeURIComponent(projectId)}/download`;
  const header: Record<string, string> = {};
  const token = getStoredAccessToken();
  if (token) {
    header.Authorization = `Bearer ${token}`;
  }
  return new Promise((resolve, reject) => {
    wx.downloadFile({
      url,
      header,
      success: (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300 && res.tempFilePath) {
          resolve(res.tempFilePath);
          return;
        }
        reject(new Error(`打包下载失败（${res.statusCode}）`));
      },
      fail: () => reject(new Error('打包下载失败，请检查网络后重试')),
    });
  });
}
