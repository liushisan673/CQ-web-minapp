/** 定时任务只读页（M6）：对齐网页版只读列表/运行记录，写操作未放行不展示写入口。 */
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import {
  listScheduleRuns,
  listSchedules,
  type ScheduleItem,
  type ScheduleRun,
} from '../../../api/schedules';

interface ScheduleView {
  id: string;
  name: string;
  cronLabel: string;
  projectLabel: string;
  nextLabel: string;
  lastLabel: string;
  statusLabel: string;
  statusTone: string;
}

interface ScheduleRunView {
  id: string;
  status: string;
  startedLabel: string;
  finishedLabel: string;
  error: string;
}

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    items: [] as ScheduleView[],
    runsOpen: false,
    runsTitle: '',
    runsLoading: false,
    runsError: '',
    runs: [] as ScheduleRunView[],
  },

  onLoad() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.load();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  async load() {
    this.setData({ loading: true, error: '' });
    try {
      const result = await listSchedules();
      const items: ScheduleView[] = (result.items || []).map((item: ScheduleItem) => ({
        id: item.id,
        name: item.name || '未命名任务',
        cronLabel: item.cron_text || item.cron || '—',
        projectLabel: item.project_name || item.project_id || '—',
        nextLabel: formatDateTime(item.next_run_at || ''),
        lastLabel: formatDateTime(item.last_run_at || ''),
        statusLabel: !item.enabled
          ? '已停用'
          : (item.last_status === 'running' ? '运行中' : '已启用'),
        statusTone: item.enabled ? 'is-success' : 'is-muted',
      }));
      this.setData({ items, loading: false });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '定时任务加载失败') });
    }
  },

  handleRetry() {
    void this.load();
  },

  async openRuns(event: WechatMiniprogram.TouchEvent) {
    const id = String(event.currentTarget.dataset.id || '');
    const title = String(event.currentTarget.dataset.name || '定时任务');
    if (!id) return;
    this._runsId = id;
    this.setData({
      runsOpen: true,
      runsTitle: title,
      runsLoading: true,
      runsError: '',
      runs: [],
    });
    await this.loadRuns(id);
  },

  retryRuns() {
    if (this._runsId) {
      void this.loadRuns(this._runsId);
    }
  },

  async loadRuns(id: string) {
    this.setData({ runsLoading: true, runsError: '', runs: [] });
    try {
      const result = await listScheduleRuns(id);
      const runs: ScheduleRunView[] = (result.items || []).map((run: ScheduleRun) => ({
        id: run.id,
        status: run.status || '—',
        startedLabel: formatDateTime(run.started_at || ''),
        finishedLabel: formatDateTime(run.finished_at || ''),
        error: String(run.error || ''),
      }));
      this.setData({ runs, runsLoading: false });
    } catch (error) {
      this.setData({
        runsLoading: false,
        runsError: getErrorMessage(error, '运行记录加载失败'),
      });
    }
  },

  closeRuns() {
    this.setData({ runsOpen: false });
  },

  noop() {
    // 阻止点击面板关闭
  },

  _runsId: '',
});
