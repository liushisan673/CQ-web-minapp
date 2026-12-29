"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/** 定时任务只读页（M6）：对齐网页版只读列表/运行记录，写操作未放行不展示写入口。 */
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const schedules_1 = require("../../../api/schedules");
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        items: [],
        runsOpen: false,
        runsTitle: '',
        runsLoading: false,
        runsError: '',
        runs: [],
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    async load() {
        this.setData({ loading: true, error: '' });
        try {
            const result = await (0, schedules_1.listSchedules)();
            const items = (result.items || []).map((item) => ({
                id: item.id,
                name: item.name || '未命名任务',
                cronLabel: item.cron_text || item.cron || '—',
                projectLabel: item.project_name || item.project_id || '—',
                nextLabel: (0, format_1.formatDateTime)(item.next_run_at || ''),
                lastLabel: (0, format_1.formatDateTime)(item.last_run_at || ''),
                statusLabel: !item.enabled
                    ? '已停用'
                    : (item.last_status === 'running' ? '运行中' : '已启用'),
                statusTone: item.enabled ? 'is-success' : 'is-muted',
            }));
            this.setData({ items, loading: false });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '定时任务加载失败') });
        }
    },
    handleRetry() {
        void this.load();
    },
    async openRuns(event) {
        const id = String(event.currentTarget.dataset.id || '');
        const title = String(event.currentTarget.dataset.name || '定时任务');
        if (!id)
            return;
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
    async loadRuns(id) {
        this.setData({ runsLoading: true, runsError: '', runs: [] });
        try {
            const result = await (0, schedules_1.listScheduleRuns)(id);
            const runs = (result.items || []).map((run) => ({
                id: run.id,
                status: run.status || '—',
                startedLabel: (0, format_1.formatDateTime)(run.started_at || ''),
                finishedLabel: (0, format_1.formatDateTime)(run.finished_at || ''),
                error: String(run.error || ''),
            }));
            this.setData({ runs, runsLoading: false });
        }
        catch (error) {
            this.setData({
                runsLoading: false,
                runsError: (0, format_1.getErrorMessage)(error, '运行记录加载失败'),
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
