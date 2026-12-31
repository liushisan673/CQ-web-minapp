import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { goBackOr } from '../../../utils/nav';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import {
  workspaceProjects,
  createWorkspaceProject,
  updateWorkspaceProject,
  deleteWorkspaceProject,
} from '../../../api/workspace';
import type { ProjectInfo } from '../../../api/chat';

interface ProjectView {
  id: string;
  name: string;
  description: string;
  status: string;
  isDefault: boolean;
  fileCount: number;
  sessionCount: number;
  timeLabel: string;
}

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    includeArchived: false,
    items: [] as ProjectView[],
    actionProject: null as ProjectView | null,
    renameOpen: false,
    renameValue: '',
    renameSaving: false,
    createOpen: false,
    createName: '',
    createDesc: '',
    createSaving: false,
    deleting: false,
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.loadProjects();
  },

  async loadProjects(forceLoading = false) {
    const silent = !forceLoading && this.data.items.length > 0;
    if (!silent) {
      this.setData({ loading: true, error: '' });
    }
    try {
      const result = await workspaceProjects(this.data.includeArchived);
      const items = (result.items || []).map<ProjectView>((project: ProjectInfo) => ({
        id: project.id,
        name: project.name || '未命名项目',
        description: project.description || '',
        status: project.status || 'active',
        isDefault: Boolean((project as unknown as { is_default?: boolean }).is_default),
        fileCount: Number((project as unknown as { file_count?: number }).file_count || 0),
        sessionCount: Number((project as unknown as { session_count?: number }).session_count || 0),
        timeLabel: formatDateTime(project.updated_at || ''),
      }));
      this.setData({ items, loading: false, error: '' });
    } catch (error) {
      if (silent) return;
      this.setData({ loading: false, error: getErrorMessage(error, '工作区加载失败') });
    }
  },

  handleRetry() {
    void this.loadProjects();
  },

  toggleArchived() {
    this.setData({ includeArchived: !this.data.includeArchived });
    void this.loadProjects(true);
  },

  handleCreate() {
    this.setData({ createOpen: true, createName: '', createDesc: '' });
  },

  onCreateName(event: WechatMiniprogram.Input) {
    this.setData({ createName: event.detail.value });
  },

  onCreateDesc(event: WechatMiniprogram.Input) {
    this.setData({ createDesc: event.detail.value });
  },

  onCreateCancel() {
    this.setData({ createOpen: false });
  },

  async onCreateConfirm() {
    const name = this.data.createName.trim();
    if (!name) {
      wx.showToast({ title: '项目名称不能为空', icon: 'none' });
      return;
    }
    this.setData({ createSaving: true });
    try {
      await createWorkspaceProject(name, this.data.createDesc.trim());
      this.setData({ createOpen: false, createSaving: false });
      wx.showToast({ title: '已创建', icon: 'success' });
      void this.loadProjects();
    } catch (error) {
      this.setData({ createSaving: false });
      wx.showToast({ title: getErrorMessage(error, '创建失败'), icon: 'none' });
    }
  },

  handleOpen(event: WechatMiniprogram.TouchEvent) {
    const projectId = String(event.currentTarget.dataset.id || '');
    if (!projectId) return;
    wx.navigateTo({
      url: `${PAGES.SPACE_PROJECT}?project_id=${encodeURIComponent(projectId)}`,
    });
  },

  handleActions(event: WechatMiniprogram.TouchEvent) {
    const id = String(event.currentTarget.dataset.id || '');
    const project = this.data.items.find((item) => item.id === id);
    if (!project) return;
    const options = ['重命名', project.status === 'archived' ? '恢复项目' : '归档项目'];
    if (!project.isDefault) {
      options.push('删除（移入回收站）');
    }
    wx.showActionSheet({
      itemList: options,
      success: (res) => {
        const chosen = res.tapIndex;
        if (chosen === 0) {
          this.setData({ renameOpen: true, renameValue: project.name, actionProject: project });
        } else if (chosen === 1) {
          void this.toggleArchive(project);
        } else if (chosen === 2) {
          this.confirmDelete(project);
        }
      },
    });
  },

  async toggleArchive(project: ProjectView) {
    const next = project.status === 'archived' ? 'active' : 'archived';
    try {
      await updateWorkspaceProject(project.id, { status: next });
      wx.showToast({ title: next === 'archived' ? '已归档' : '已恢复', icon: 'success' });
      void this.loadProjects();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '操作失败'), icon: 'none' });
    }
  },

  confirmDelete(project: ProjectView) {
    wx.showModal({
      title: '删除项目？',
      content: '项目将移入回收站，保留期内可恢复；到期后系统清理消费端数据，Core 执行记录按现有机制保留。',
      confirmText: '移入回收站',
      confirmColor: '#d4380d',
      success: (res) => {
        if (!res.confirm) return;
        void this.doDelete(project);
      },
    });
  },

  async doDelete(project: ProjectView) {
    this.setData({ deleting: true });
    try {
      await deleteWorkspaceProject(project.id);
      this.setData({ deleting: false });
      wx.showToast({ title: '已移入回收站', icon: 'success' });
      void this.loadProjects();
    } catch (error) {
      this.setData({ deleting: false });
      wx.showToast({ title: getErrorMessage(error, '删除失败'), icon: 'none' });
    }
  },

  onRenameInput(event: WechatMiniprogram.Input) {
    this.setData({ renameValue: event.detail.value });
  },

  onRenameCancel() {
    this.setData({ renameOpen: false, actionProject: null });
  },

  async onRenameConfirm() {
    const project = this.data.actionProject;
    const name = this.data.renameValue.trim();
    if (!project || !name) {
      wx.showToast({ title: '项目名称不能为空', icon: 'none' });
      return;
    }
    this.setData({ renameSaving: true });
    try {
      await updateWorkspaceProject(project.id, { name });
      this.setData({ renameOpen: false, renameSaving: false, actionProject: null });
      wx.showToast({ title: '已重命名', icon: 'success' });
      void this.loadProjects();
    } catch (error) {
      this.setData({ renameSaving: false });
      wx.showToast({ title: getErrorMessage(error, '重命名失败'), icon: 'none' });
    }
  },

  handleGoTrash() {
    wx.navigateTo({ url: PAGES.SPACE_TRASH });
  },

  handleBack() {
    goBackOr(PAGES.MINE);
  },
});
