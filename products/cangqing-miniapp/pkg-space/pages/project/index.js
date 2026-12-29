"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const workspace_1 = require("../../../api/workspace");
const TEXT_EXTS = new Set([
    'md', 'markdown', 'txt', 'log', 'csv', 'json', 'yaml', 'yml',
    'py', 'ts', 'js', 'html', 'css', 'sql', 'xml', 'svg', 'sh',
]);
const DOC_EXTS = new Set(['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx']);
const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif']);
/** 上传提示为配置化 UI 初值，实际以服务端限制为准（M3 §0）。 */
const UPLOAD_HINT = '单文件不超过 10MB；支持 pdf/txt/doc/docx/ppt/pptx/xls/xlsx/csv 等';
function fileExt(path) {
    const name = path.split('/').pop() || path;
    const index = name.lastIndexOf('.');
    return index > 0 ? name.slice(index + 1).toLowerCase() : '';
}
function sizeLabel(size) {
    const value = Number(size) || 0;
    if (value < 1024)
        return `${value} B`;
    if (value < 1024 * 1024)
        return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / 1024 / 1024).toFixed(1)} MB`;
}
Page({
    data: {
        themeClass: '',
        projectId: '',
        loading: true,
        error: '',
        files: [],
        uploading: false,
    },
    onLoad(query) {
        const projectId = String(query.project_id || '');
        this.setData({ projectId, themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.loadFiles();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    async loadFiles() {
        const { projectId } = this.data;
        if (!projectId)
            return;
        this.setData({ loading: true, error: '' });
        try {
            const result = await (0, workspace_1.workspaceFiles)(projectId);
            const files = (result.items || []).map((file) => ({
                path: file.path,
                fileId: file.file_id || '',
                sizeLabel: sizeLabel(file.size),
                timeLabel: (0, format_1.formatDateTime)(file.updated_at || file.created_at || ''),
                ext: fileExt(file.path),
            }));
            this.setData({ files, loading: false });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '文件列表加载失败') });
        }
    },
    handleRetry() {
        void this.loadFiles();
    },
    handleUpload() {
        const that = this;
        wx.chooseMessageFile({
            count: 5,
            type: 'file',
            success(res) {
                void that.doUpload(res.tempFiles.map((item) => item.path).filter(Boolean));
            },
        });
    },
    async doUpload(filePaths) {
        const { projectId } = this.data;
        if (!projectId || !filePaths.length)
            return;
        this.setData({ uploading: true });
        let failed = 0;
        for (const filePath of filePaths) {
            const name = (filePath.split('/').pop() || 'file').split('?')[0];
            try {
                await (0, workspace_1.uploadWorkspaceFile)(projectId, filePath, name);
            }
            catch (error) {
                failed += 1;
                wx.showToast({ title: (0, format_1.getErrorMessage)(error, '上传失败'), icon: 'none' });
            }
        }
        this.setData({ uploading: false });
        if (failed === 0) {
            wx.showToast({ title: '上传成功', icon: 'success' });
        }
        void this.loadFiles();
    },
    async handlePreview(event) {
        const path = String(event.currentTarget.dataset.path || '');
        const ext = String(event.currentTarget.dataset.ext || '');
        const { projectId } = this.data;
        if (!path || !projectId)
            return;
        if (TEXT_EXTS.has(ext)) {
            wx.navigateTo({
                url: `${constants_1.PAGES.SPACE_FILE_PREVIEW}?project_id=${encodeURIComponent(projectId)}&path=${encodeURIComponent(path)}`,
            });
            return;
        }
        try {
            const tempPath = await (0, workspace_1.downloadWorkspaceFile)(projectId, path);
            if (IMAGE_EXTS.has(ext)) {
                wx.previewImage({ urls: [tempPath] });
                return;
            }
            if (DOC_EXTS.has(ext)) {
                wx.openDocument({ filePath: tempPath, showMenu: true, fail: () => {
                        wx.showToast({ title: '该格式暂不支持在线打开，已下载', icon: 'none' });
                    } });
                return;
            }
            wx.showToast({ title: '该类型暂不支持预览，已下载', icon: 'none' });
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '预览失败'), icon: 'none' });
        }
    },
    async handleDownload(event) {
        const path = String(event.currentTarget.dataset.path || '');
        const { projectId } = this.data;
        if (!path || !projectId)
            return;
        try {
            await (0, workspace_1.downloadWorkspaceFile)(projectId, path);
            wx.showToast({ title: '已下载，可转发查看', icon: 'none' });
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '下载失败'), icon: 'none' });
        }
    },
    handleDelete(event) {
        const path = String(event.currentTarget.dataset.path || '');
        const { projectId } = this.data;
        if (!path || !projectId)
            return;
        wx.showModal({
            title: '删除文件？',
            content: '文件将移入回收站，保留期内可恢复；到期后系统清理消费端数据，Core 执行记录按现有机制保留。',
            confirmText: '移入回收站',
            confirmColor: '#d4380d',
            success: (res) => {
                if (!res.confirm)
                    return;
                void (async () => {
                    try {
                        await (0, workspace_1.deleteWorkspaceFile)(projectId, { path });
                        wx.showToast({ title: '已移入回收站', icon: 'success' });
                        void this.loadFiles();
                    }
                    catch (error) {
                        wx.showToast({ title: (0, format_1.getErrorMessage)(error, '删除失败'), icon: 'none' });
                    }
                })();
            },
        });
    },
    async handleVersions(event) {
        const fileId = String(event.currentTarget.dataset.fileId || '');
        const path = String(event.currentTarget.dataset.path || '');
        const { projectId } = this.data;
        if (!projectId || !fileId) {
            wx.showToast({ title: '该文件暂无版本信息', icon: 'none' });
            return;
        }
        // 仅输出文件可回退；版本页内回退入口受后端强校验（403 提示）
        try {
            await (0, workspace_1.workspaceFileText)(projectId, path).catch(() => null);
        }
        catch {
            // 预检失败不阻断
        }
        wx.navigateTo({
            url: `${constants_1.PAGES.SPACE_FILE_VERSIONS}?project_id=${encodeURIComponent(projectId)}&file_id=${encodeURIComponent(fileId)}&path=${encodeURIComponent(path)}`,
        });
    },
    handleBack() {
        const pages = getCurrentPages();
        if (pages.length > 1) {
            wx.navigateBack();
            return;
        }
        wx.reLaunch({ url: constants_1.PAGES.SPACE_PROJECTS });
    },
});
