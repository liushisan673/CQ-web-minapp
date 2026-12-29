import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import { outputFileVersions, rollbackOutputFile, type FileVersionInfo } from '../../../api/workspace';

interface VersionView {
  versionId: string;
  revisionNo: number | string;
  timeLabel: string;
  sizeLabel: number;
  isCurrent: boolean;
  deleted: boolean;
}

/** 输出文件历史版本（M3 唯一例外能力）：仅输出文件可回退，不做 Diff/标签/删除版本。 */
Page({
  data: {
    themeClass: '',
    projectId: '',
    fileId: '',
    path: '',
    loading: true,
    error: '',
    versions: [] as VersionView[],
    rollingBack: '',
  },

  onLoad(query: Record<string, string>) {
    this.setData({
      themeClass: getThemeClass(getThemeMode()),
      projectId: String(query.project_id || ''),
      fileId: String(query.file_id || ''),
      path: decodeURIComponent(String(query.path || '')),
    });
    void this.loadVersions();
  },

  async loadVersions() {
    const { projectId, fileId } = this.data;
    if (!projectId || !fileId) {
      this.setData({ loading: false, error: '缺少文件标识' });
      return;
    }
    this.setData({ loading: true, error: '' });
    try {
      const result = await outputFileVersions(projectId, fileId);
      const versions = (result.items || []).map<VersionView>((item: FileVersionInfo) => ({
        versionId: String(item.version_id || item.id || ''),
        revisionNo: item.revision_no ?? '—',
        timeLabel: formatDateTime(item.created_at || ''),
        sizeLabel: Number(item.size) || 0,
        isCurrent: Boolean(item.is_current),
        deleted: Boolean(item.deleted),
      }));
      this.setData({ versions, loading: false });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '版本列表加载失败') });
    }
  },

  handleRetry() {
    void this.loadVersions();
  },

  handleRollback(event: WechatMiniprogram.TouchEvent) {
    const versionId = String(event.currentTarget.dataset.versionId || '');
    if (!versionId) return;
    wx.showModal({
      title: '回退到此版本？',
      content: '将把当前文件回退到所选版本；当前内容会另存为新版本。仅智能体生成的输出文件支持回退。',
      confirmText: '回退',
      confirmColor: '#2c61b6',
      success: (res) => {
        if (!res.confirm) return;
        void this.doRollback(versionId);
      },
    });
  },

  async doRollback(versionId: string) {
    const { projectId, fileId } = this.data;
    this.setData({ rollingBack: versionId });
    try {
      await rollbackOutputFile(projectId, fileId, versionId);
      wx.showToast({ title: '已回退', icon: 'success' });
      void this.loadVersions();
    } catch (error) {
      const message = getErrorMessage(error, '回退失败');
      wx.showToast({
        title: message.indexOf('输出文件') >= 0 ? '仅智能体生成的输出文件支持回退' : message,
        icon: 'none',
      });
    } finally {
      this.setData({ rollingBack: '' });
    }
  },

  handleBack() {
    const pages = getCurrentPages();
    if (pages.length > 1) {
      wx.navigateBack();
      return;
    }
    wx.reLaunch({ url: '/pages/home/index' });
  },
});
