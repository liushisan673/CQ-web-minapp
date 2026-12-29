/** 消息中心（M6）：站内公告与个人通知分开展示，已读状态与网页端共用。 */
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import {
  getAnnouncement,
  getNotification,
  getUnreadCount,
  listAnnouncements,
  listNotifications,
  readAllAnnouncements,
  readAllNotifications,
  readAnnouncement,
  readNotification,
  type AnnouncementItem,
  type NotificationItem,
} from '../../../api/notifications';

type MessageTab = 'announcements' | 'notifications';

interface AnnouncementView extends AnnouncementItem {
  timeLabel: string;
  levelLabel: string;
  levelClass: string;
}

interface NotificationView extends NotificationItem {
  timeLabel: string;
  levelLabel: string;
  levelClass: string;
}

const PAGE_SIZE = 20;

function levelInfo(level: string): { label: string; className: string } {
  if (level === 'warning') return { label: '重要', className: 'is-warning' };
  if (level === 'notice') return { label: '通知', className: 'is-notice' };
  return { label: '公告', className: 'is-info' };
}

Page({
  data: {
    themeClass: '',
    tab: 'announcements' as MessageTab,
    tabs: [
      { key: 'announcements', label: '公告', unread: 0 },
      { key: 'notifications', label: '通知', unread: 0 },
    ],
    totalUnread: 0,
    announcements: [] as AnnouncementView[],
    notifications: [] as NotificationView[],
    annPage: 1,
    annHasMore: false,
    notifPage: 1,
    notifHasMore: false,
    loading: true,
    loadingMore: false,
    refreshing: false,
    error: '',
    busy: false,
    detailOpen: false,
    detailType: '',
    detailId: '',
    detailTitle: '',
    detailBody: '',
    detailMeta: '',
    detailLevelLabel: '',
    detailLevelClass: 'is-info',
    detailRead: true,
  },

  onLoad() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.load();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.refreshUnread();
  },

  applyTheme() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  async refreshUnread() {
    try {
      const counts = await getUnreadCount('miniapp');
      const annUnread = Number(counts.announcements_unread || 0);
      const notifUnread = Number(counts.notifications_unread || 0);
      this.setData({
        totalUnread: Number(counts.total_unread || 0),
        tabs: [
          { key: 'announcements', label: '公告', unread: annUnread },
          { key: 'notifications', label: '通知', unread: notifUnread },
        ],
      });
    } catch (error) {
      // 未读数刷新失败不阻断已有列表展示
    }
  },

  async load(refreshing = false) {
    this.setData({ loading: !refreshing, refreshing, error: '' });
    try {
      await Promise.all([this.refreshUnread(), this.loadFirstPage()]);
    } catch (error) {
      this.setData({ error: getErrorMessage(error, '消息加载失败，请重试') });
    } finally {
      this.setData({ loading: false, refreshing: false });
    }
  },

  async loadFirstPage() {
    if (this.data.tab === 'announcements') {
      const result = await listAnnouncements(1, PAGE_SIZE, 'miniapp');
      const items: AnnouncementView[] = (result.items || []).map((item) => {
        const level = levelInfo(item.level);
        return {
          ...item,
          timeLabel: formatDateTime(item.published_at || item.start_at || ''),
          levelLabel: level.label,
          levelClass: level.className,
        };
      });
      this.setData({
        announcements: items,
        annPage: 1,
        annHasMore: items.length < Number(result.total || items.length),
      });
    } else {
      const result = await listNotifications('all', 1, PAGE_SIZE);
      const items: NotificationView[] = (result.items || []).map((item) => {
        const level = levelInfo(item.level);
        return {
          ...item,
          timeLabel: formatDateTime(item.created_at || ''),
          levelLabel: level.label,
          levelClass: level.className,
        };
      });
      this.setData({
        notifications: items,
        notifPage: 1,
        notifHasMore: items.length < Number(result.total || items.length),
      });
    }
  },

  async loadMore() {
    if (this.data.loading || this.data.loadingMore || this.data.error) {
      return;
    }
    if (this.data.tab === 'announcements') {
      if (!this.data.annHasMore) return;
      const nextPage = this.data.annPage + 1;
      this.setData({ loadingMore: true });
      try {
        const result = await listAnnouncements(nextPage, PAGE_SIZE, 'miniapp');
        const items: AnnouncementView[] = (result.items || []).map((item) => {
          const level = levelInfo(item.level);
          return {
            ...item,
            timeLabel: formatDateTime(item.published_at || item.start_at || ''),
            levelLabel: level.label,
            levelClass: level.className,
          };
        });
        const merged = this.data.announcements.concat(items);
        this.setData({
          announcements: merged,
          annPage: nextPage,
          annHasMore: merged.length < Number(result.total || merged.length),
        });
      } catch (error) {
        wx.showToast({ title: getErrorMessage(error, '加载更多失败'), icon: 'none' });
      } finally {
        this.setData({ loadingMore: false });
      }
    } else {
      if (!this.data.notifHasMore) return;
      const nextPage = this.data.notifPage + 1;
      this.setData({ loadingMore: true });
      try {
        const result = await listNotifications('all', nextPage, PAGE_SIZE);
        const items: NotificationView[] = (result.items || []).map((item) => {
          const level = levelInfo(item.level);
          return {
            ...item,
            timeLabel: formatDateTime(item.created_at || ''),
            levelLabel: level.label,
            levelClass: level.className,
          };
        });
        const merged = this.data.notifications.concat(items);
        this.setData({
          notifications: merged,
          notifPage: nextPage,
          notifHasMore: merged.length < Number(result.total || merged.length),
        });
      } catch (error) {
        wx.showToast({ title: getErrorMessage(error, '加载更多失败'), icon: 'none' });
      } finally {
        this.setData({ loadingMore: false });
      }
    }
  },

  switchTab(event: WechatMiniprogram.TouchEvent) {
    const tab = String(event.currentTarget.dataset.tab || '') as MessageTab;
    if (tab !== 'announcements' && tab !== 'notifications') return;
    if (tab === this.data.tab) return;
    this.setData({ tab, error: '' });
    void this.loadFirstPage().catch((error) => {
      this.setData({ error: getErrorMessage(error, '消息加载失败，请重试') });
    });
  },

  handleRefresh() {
    void this.load(true);
  },

  handleRetry() {
    void this.load();
  },

  async openDetail(event: WechatMiniprogram.TouchEvent) {
    const id = String(event.currentTarget.dataset.id || '');
    const type = String(event.currentTarget.dataset.type || '') as MessageTab;
    if (!id || !type || this.data.busy) return;
    this.setData({ busy: true });
    try {
      const item = type === 'announcements'
        ? await getAnnouncement(id, 'miniapp')
        : await getNotification(id);
      const level = levelInfo(item.level);
      this.setData({
        detailOpen: true,
        detailType: type,
        detailId: id,
        detailTitle: String(item.title || '').trim() || '消息详情',
        detailBody: String(item.body || ''),
        detailMeta: formatDateTime(
          type === 'announcements'
            ? ((item as AnnouncementItem).published_at || '')
            : ((item as NotificationItem).created_at || ''),
        ),
        detailLevelLabel: level.label,
        detailLevelClass: level.className,
        detailRead: Boolean(item.is_read),
      });
      if (!item.is_read) {
        await this.markOneRead(type, id);
      }
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '消息详情加载失败'), icon: 'none' });
    } finally {
      this.setData({ busy: false });
    }
  },

  async markOneRead(type: MessageTab, id: string) {
    try {
      if (type === 'announcements') {
        await readAnnouncement(id, 'miniapp');
        this.setData({
          announcements: this.data.announcements.map((item) =>
            item.announcement_id === id ? { ...item, is_read: true } : item),
        });
      } else {
        await readNotification(id);
        this.setData({
          notifications: this.data.notifications.map((item) =>
            item.notification_id === id ? { ...item, is_read: true } : item),
        });
      }
      this.setData({ detailRead: true });
      await this.refreshUnread();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '已读状态同步失败'), icon: 'none' });
    }
  },

  markAllRead() {
    if (this.data.busy) return;
    const type = this.data.tab;
    const label = type === 'announcements' ? '公告' : '通知';
    wx.showModal({
      title: `全部标为已读？`,
      content: `将当前账号的全部${label}标为已读，已读状态与网页端同步。`,
      confirmText: '全部已读',
      success: (res) => {
        if (!res.confirm) return;
        void (async () => {
          this.setData({ busy: true });
          try {
            if (type === 'announcements') {
              await readAllAnnouncements('miniapp');
            } else {
              await readAllNotifications();
            }
            await this.loadFirstPage();
            await this.refreshUnread();
            wx.showToast({ title: '已全部标为已读', icon: 'success' });
          } catch (error) {
            wx.showToast({ title: getErrorMessage(error, '操作失败，请重试'), icon: 'none' });
          } finally {
            this.setData({ busy: false });
          }
        })();
      },
    });
  },

  closeDetail() {
    this.setData({ detailOpen: false });
  },

  noop() {
    // 阻止点击详情面板关闭
  },
});
