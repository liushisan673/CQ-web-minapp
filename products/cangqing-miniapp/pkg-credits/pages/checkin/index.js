"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/** 每日签到（M5）：签到状态/签到/记录；奖励由运营配置，重复签到按服务端幂等结果提示。 */
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const billing_1 = require("../../../api/billing");
const request_1 = require("../../../utils/request");
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        unavailable: false,
        unavailableText: '',
        checkinDate: '',
        checkedIn: false,
        rewardLabel: '—',
        isMember: false,
        submitting: false,
        records: [],
        recordsTotal: 0,
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        if (!this.data.loading) {
            void this.load();
        }
    },
    handleRetry() {
        void this.load();
    },
    async load() {
        this.setData({ loading: true, error: '', unavailable: false });
        try {
            const status = await (0, billing_1.getBillingCheckinStatus)();
            if (!status.enabled) {
                this.setData({
                    loading: false,
                    unavailable: true,
                    unavailableText: status.detail || '签到暂未开通（签到奖励尚未由运营配置）',
                });
                return;
            }
            let records = [];
            let recordsTotal = 0;
            try {
                const res = await (0, billing_1.listBillingCheckins)(1, 20);
                records = (res.items || []).map((r) => ({
                    id: r.checkin_id,
                    date: r.checkin_date,
                    reward: (0, format_1.formatCredits)(r.reward_micro),
                    who: r.is_member ? '会员' : '普通用户',
                    timeLabel: (0, format_1.formatDateTime)(r.created_at),
                }));
                recordsTotal = res.enabled ? res.total || 0 : 0;
            }
            catch (error) {
                records = [];
                recordsTotal = 0;
            }
            this.setData({
                loading: false,
                checkinDate: status.checkin_date || '',
                checkedIn: Boolean(status.checked_in),
                rewardLabel: (0, format_1.formatCredits)(status.reward_micro),
                isMember: Boolean(status.is_member),
                records,
                recordsTotal,
            });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '签到状态加载失败') });
        }
    },
    async handleCheckin() {
        if (this.data.submitting)
            return;
        if (this.data.checkedIn) {
            wx.showToast({ title: '今日已签到', icon: 'none' });
            return;
        }
        this.setData({ submitting: true });
        try {
            const res = await (0, billing_1.postBillingCheckin)();
            if (res.status === 'checked_in') {
                wx.showToast({ title: `签到成功，获得 ${(0, format_1.formatCredits)(res.reward_micro)} 积分`, icon: 'none' });
            }
            else if (res.status === 'already_checked_in') {
                wx.showToast({ title: '今日已签到（服务端幂等）', icon: 'none' });
            }
            else {
                wx.showToast({ title: res.detail || '暂未开通', icon: 'none' });
            }
            this.setData({ submitting: false });
            await this.load();
        }
        catch (error) {
            this.setData({ submitting: false });
            const msg = error instanceof request_1.ApiError && error.code === 'checkin_unavailable'
                ? '签到奖励尚未配置，暂未开通'
                : (0, format_1.getErrorMessage)(error, '签到失败，请稍后重试');
            wx.showToast({ title: msg, icon: 'none' });
        }
    },
});
