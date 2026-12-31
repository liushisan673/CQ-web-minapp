import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { getPreviousRoute, goBackOr } from '../../../utils/nav';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import { workspaceTrash, restoreTrashEntry, type TrashEntryInfo } from '../../../api/workspace';

const TYPE_LABELS: Record<string, string> = {
  project: '项目',
  session: '对话',
  file: '文件',
};

function remainingLabel(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '即将清理';
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  if (days > 0) return `${days} 天 ${hours} 小时`;
  return `${hours} 小时 ${Math.floor((seconds % 3600) / 60)} 分钟`;
}

interface TrashView {
  id: string;
  entryType: string;
  typeLabel: string;
  refId: string;
  projectId: string;
  title: string;
  deletedLabel: string;
  remaining: string;
}

/** 回收站（M3，对齐网页版 P2）：保留期内可恢复到原位置；到期由后端清理消费端数据。 */
Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    items: [] as TrashView[],
    retentionLabel: '',
    restoring: '',
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.loadTrash();
  },

  async loadTrash() {
    const silent = this.data.items.length > 0;
    if (!silent) {
      this.setData({ loading: true, error: '' });
    }
    try {
      const result = await workspaceTrash();
      const items = (result.items || []).map<TrashView>((entry: TrashEntryInfo) => ({
        id: entry.id,
        entryType: entry.entry_type,
        typeLabel: TYPE_LABELS[entry.entry_type] || entry.entry_type,
        refId: entry.ref_id,
        projectId: entry.project_id || '',
        title: entry.title || '(未命名)',
        deletedLabel: formatDateTime(entry.deleted_at || ''),
        remaining: remainingLabel(Number(entry.remaining_seconds) || 0),
      }));
      const retention = Number(result.retention_days) || 0;
      this.setData({
        items,
        retentionLabel: retention > 0 ? `当前保留期 ${retention} 天（服务端配置）` : '',
        loading: false,
        error: '',
      });
    } catch (error) {
      if (silent) return;
      this.setData({ loading: false, error: getErrorMessage(error, '回收站加载失败') });
    }
  },

  handleRetry() {
    void this.loadTrash();
  },

  handleRestore(event: WechatMiniprogram.TouchEvent) {
    const entryId = String(event.currentTarget.dataset.id || '');
    const item = this.data.items.find((entry) => entry.id === entryId);
    if (!item) return;
    wx.showModal({
      title: `恢复${item.typeLabel}？`,
      content: `将恢复「${item.title}」到原位置；如原位置已有同名内容将提示无法恢复。`,
      confirmText: '恢复',
      success: (res) => {
        if (!res.confirm) return;
        void this.doRestore(entryId);
      },
    });
  },

  async doRestore(entryId: string) {
    this.setData({ restoring: entryId });
    try {
      await restoreTrashEntry(entryId);
      wx.showToast({ title: '已恢复到原位置', icon: 'success' });
      void this.loadTrash();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '恢复失败'), icon: 'none' });
    } finally {
      this.setData({ restoring: '' });
    }
  },

  handleGoProjects() {
    if (getPreviousRoute() === PAGES.SPACE_PROJECTS) {
      wx.navigateBack();
      return;
    }
    wx.redirectTo({ url: PAGES.SPACE_PROJECTS });
  },

  handleBack() {
    goBackOr(PAGES.MINE);
  },
});
