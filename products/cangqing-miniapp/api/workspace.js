"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.workspaceProjects = workspaceProjects;
exports.workspaceProject = workspaceProject;
exports.createWorkspaceProject = createWorkspaceProject;
exports.updateWorkspaceProject = updateWorkspaceProject;
exports.deleteWorkspaceProject = deleteWorkspaceProject;
exports.workspaceSessions = workspaceSessions;
exports.deleteWorkspaceSession = deleteWorkspaceSession;
exports.workspaceFiles = workspaceFiles;
exports.deleteWorkspaceFile = deleteWorkspaceFile;
exports.uploadWorkspaceFile = uploadWorkspaceFile;
exports.workspaceFileText = workspaceFileText;
exports.outputFileVersions = outputFileVersions;
exports.rollbackOutputFile = rollbackOutputFile;
exports.workspaceTrash = workspaceTrash;
exports.restoreTrashEntry = restoreTrashEntry;
exports.downloadWorkspaceFile = downloadWorkspaceFile;
exports.downloadProjectZip = downloadProjectZip;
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
const request_1 = require("../utils/request");
const env_1 = require("../config/env");
// ------------------------------------------------------------------ 项目
function workspaceProjects(includeArchived = false) {
    const query = includeArchived ? '?include_archived=1' : '';
    return (0, request_1.request)(`/api/consumer/projects${query}`);
}
function workspaceProject(projectId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}`);
}
function createWorkspaceProject(name, description = '') {
    return (0, request_1.request)('/api/consumer/projects', {
        method: 'POST',
        data: { name, description },
    });
}
function updateWorkspaceProject(projectId, body) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}`, { method: 'PATCH', data: body });
}
/** 两阶段删除：成功返回回收站摘要；409 返回阻塞清单/默认项目不可删（code 见 payload）。 */
function deleteWorkspaceProject(projectId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}`, {
        method: 'DELETE',
    });
}
// ------------------------------------------------------------------ 会话
function workspaceSessions(projectId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`);
}
/** 会话入回收站（两阶段删除）。 */
function deleteWorkspaceSession(sessionId) {
    return (0, request_1.request)(`/api/consumer/sessions/${encodeURIComponent(sessionId)}`, {
        method: 'DELETE',
    });
}
// ------------------------------------------------------------------ 文件
function workspaceFiles(projectId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/files`);
}
function deleteWorkspaceFile(projectId, target) {
    const params = [];
    if (target.file_id)
        params.push(`file_id=${encodeURIComponent(target.file_id)}`);
    if (target.path)
        params.push(`path=${encodeURIComponent(target.path)}`);
    const query = params.length ? `?${params.join('&')}` : '';
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/files${query}`, { method: 'DELETE' });
}
/** 上传文件（wx.uploadFile；单文件 ≤10MB 为 UI 提示，实际以服务端限制为准）。 */
function uploadWorkspaceFile(projectId, filePath, path) {
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl.replace(/\/$/, '');
    const url = `${baseUrl}/api/consumer/projects/${encodeURIComponent(projectId)}/files`;
    const header = {};
    const token = (0, request_1.getStoredAccessToken)();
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
                        resolve(JSON.parse(res.data));
                    }
                    catch {
                        resolve({});
                    }
                    return;
                }
                let message = `上传失败（${res.statusCode}）`;
                try {
                    const body = JSON.parse(res.data);
                    if (body && typeof body.detail === 'string' && body.detail.trim()) {
                        message = body.detail.trim();
                    }
                }
                catch {
                    // 保留默认错误文案
                }
                reject(new Error(message));
            },
            fail: () => reject(new Error('上传失败，请检查网络后重试')),
        });
    });
}
/** 文本读取（≤200KB，超限由服务端 400）。 */
function workspaceFileText(projectId, path) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/files/text?path=${encodeURIComponent(path)}`);
}
// ------------------------------------------- 输出文件历史版本与回退（唯一例外）
function outputFileVersions(projectId, fileId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/files/versions?file_id=${encodeURIComponent(fileId)}&include_deleted=0&include_legacy=0`);
}
/** 回退输出文件到历史版本（仅输出文件；后端强校验，403 表示非输出文件）。 */
function rollbackOutputFile(projectId, fileId, versionId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/files/rollback`, { method: 'POST', data: { file_id: fileId, version_id: versionId, confirm: true } });
}
// ------------------------------------------------------------------ 回收站
function workspaceTrash() {
    return (0, request_1.request)('/api/consumer/trash');
}
function restoreTrashEntry(entryId) {
    return (0, request_1.request)(`/api/consumer/trash/${encodeURIComponent(entryId)}/restore`, {
        method: 'POST',
        data: {},
    });
}
// --------------------------------------------------------- 下载（带授权头）
function downloadWorkspaceFile(projectId, path) {
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl.replace(/\/$/, '');
    const url = `${baseUrl}/api/consumer/projects/${encodeURIComponent(projectId)}/file?path=${encodeURIComponent(path)}`;
    const header = {};
    const token = (0, request_1.getStoredAccessToken)();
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
function downloadProjectZip(projectId) {
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl.replace(/\/$/, '');
    const url = `${baseUrl}/api/consumer/projects/${encodeURIComponent(projectId)}/download`;
    const header = {};
    const token = (0, request_1.getStoredAccessToken)();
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
