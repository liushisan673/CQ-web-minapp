import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import { listProjects, listProjectSessions } from '../../../api/chat';

interface SessionView {
  sessionId: string;
  projectId: string;
  projectName: string;
  title: string;
  timeLabel: string;
}

const CHAT_PAGE = '/pkg-chat/pages/chat/index';

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    items: [] as SessionView[],
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.loadSessions();
  },

  async loadSessions() {
    const silent = this.data.items.length > 0;
    if (!silent) {
      this.setData({ loading: true, error: '' });
    }
    try {
      const projects = (await listProjects(false)).items || [];
      const active = projects.filter((item) => item.status !== 'archived');
      const groups = await Promise.all(
        active.map(async (project) => {
          try {
            const sessions = (await listProjectSessions(project.id)).items || [];
            return sessions.map<SessionView>((session) => ({
              sessionId: session.session_id,
              projectId: project.id,
              projectName: project.name || '',
              title: String(session.title || '').trim() || '未命名对话',
              timeLabel: formatDateTime(session.updated_at || ''),
            }));
          } catch (error) {
            return [] as SessionView[];
          }
        }),
      );
      const items = groups.reduce<SessionView[]>((list, group) => list.concat(group), []);
      items.sort((a, b) => String(b.timeLabel).localeCompare(String(a.timeLabel)));
      this.setData({ items, loading: false, error: '' });
    } catch (error) {
      if (silent) return;
      this.setData({ loading: false, error: getErrorMessage(error, '历史对话加载失败') });
    }
  },

  handleRetry() {
    void this.loadSessions();
  },

  handleTap(event: WechatMiniprogram.TouchEvent) {
    const sessionId = String(event.currentTarget.dataset.sessionId || '');
    const projectId = String(event.currentTarget.dataset.projectId || '');
    if (!sessionId) {
      return;
    }
    wx.navigateTo({
      url: `${CHAT_PAGE}?session_id=${encodeURIComponent(sessionId)}&project_id=${encodeURIComponent(projectId)}`,
    });
  },

  handleGoHome() {
    wx.reLaunch({ url: PAGES.HOME });
  },

  handleBack() {
    const pages = getCurrentPages();
    if (pages.length > 1) {
      wx.navigateBack();
      return;
    }
    wx.reLaunch({ url: PAGES.HOME });
  },
});
