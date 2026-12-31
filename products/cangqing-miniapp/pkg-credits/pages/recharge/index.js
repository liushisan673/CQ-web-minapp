"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/** 充值页（M5）：套餐来自后端配置；下单 → 支付 → 到账状态轮询；支付成功≠积分到账。 */
const constants_1 = require("../../../config/constants");
const env_1 = require("../../../config/env");
const theme_1 = require("../../../utils/theme");
const nav_1 = require("../../../utils/nav");
const format_1 = require("../../../utils/format");
const billing_1 = require("../../../api/billing");
const request_1 = require("../../../utils/request");
const EMPTY_SHEET = {
    open: false, stage: 'pending', title: '', message: '', orderId: '',
    orderNo: '', amountLabel: '', callbackPayload: null,
};
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        unavailable: false,
        unavailableText: '',
        packages: [],
        channel: 'wechat_miniapp',
        channelOptions: env_1.ENV_CONFIG.envVersion === 'develop'
            ? [
                { value: 'wechat_miniapp', label: '微信支付' },
                { value: 'mock', label: '测试替身（仅测试环境）' },
            ]
            : [
                { value: 'wechat_miniapp', label: '微信支付' },
            ],
        buyingId: '',
        sheet: EMPTY_SHEET,
        sheetOpen: false,
    },
    onLoad(options) {
        const autoPackageId = String((options && options.auto_package_id) || '');
        this._autoPackageId = autoPackageId;
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    onHide() {
        this.stopPolling();
    },
    onUnload() {
        this.stopPolling();
    },
    stopPolling() {
        const self = this;
        if (self._pollTimer) {
            clearInterval(self._pollTimer);
            self._pollTimer = undefined;
        }
    },
    async load() {
        this.setData({ loading: true, error: '', unavailable: false });
        try {
            const res = await (0, billing_1.getBillingPackages)('miniapp');
            if (!res.enabled) {
                this.setData({
                    loading: false, unavailable: true,
                    unavailableText: '当前暂未开通在线充值',
                    packages: [],
                });
                return;
            }
            const packages = (res.items || []).map((pkg) => ({
                packageId: pkg.package_id,
                name: pkg.name,
                typeLabel: pkg.type === 'member' ? '会员套餐' : '积分套餐',
                priceLabel: (0, format_1.formatCents)(pkg.price_cents, pkg.currency),
                creditsLabel: pkg.credits_micro > 0 ? `到账 ${(0, format_1.formatCredits)(pkg.credits_micro)} 积分` : '含会员权益',
                validityLabel: pkg.validity_days > 0 ? `积分有效期 ${pkg.validity_days} 天` : '积分长期有效',
                memberLabel: pkg.member_days > 0 ? `会员 ${pkg.member_days} 天` : '',
                description: pkg.description || '',
                limitLabel: pkg.purchase_limit > 0
                    ? `${pkg.purchase_limit_window_days} 天内限购 ${pkg.purchase_limit} 次`
                    : '',
            }));
            this.setData({ loading: false, packages });
            const self = this;
            const autoId = self._autoPackageId || '';
            if (autoId) {
                self._autoPackageId = '';
                const target = packages.find((p) => p.packageId === autoId);
                if (target) {
                    void this.buyPackage(target.packageId, target.name, this.data.channel);
                }
            }
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '套餐加载失败') });
        }
    },
    handleRetry() {
        void this.load();
    },
    handleChannelTap() {
        const options = this.data.channelOptions;
        wx.showActionSheet({
            itemList: options.map((o) => o.label),
            success: (res) => {
                const picked = options[res.tapIndex];
                if (picked) {
                    this.setData({ channel: picked.value });
                }
            },
        });
    },
    channelLabel() {
        const picked = this.data.channelOptions.find((o) => o.value === this.data.channel);
        return picked ? picked.label : this.data.channel;
    },
    async handleBuy(event) {
        const packageId = String((event.detail && event.detail.packageId) || '');
        if (!packageId || this.data.buyingId)
            return;
        const pkg = this.data.packages.find((p) => p.packageId === packageId);
        const name = pkg ? pkg.name : '套餐';
        await this.buyPackage(packageId, name, this.data.channel);
    },
    async buyPackage(packageId, name, channel) {
        this.setData({
            buyingId: packageId,
            sheet: {
                ...EMPTY_SHEET, open: true, stage: 'pending', title: name,
                message: '正在创建订单并发起支付…',
            },
            sheetOpen: true,
        });
        let orderId = '';
        let orderNo = '';
        let amountLabel = '';
        try {
            const created = await (0, billing_1.createBillingOrder)(packageId, 'miniapp', channel);
            if (!created.order) {
                throw new Error(created.detail || '创建订单失败');
            }
            orderId = created.order.order_id;
            orderNo = created.order.out_trade_no;
            amountLabel = (0, format_1.formatCents)(created.order.amount_cents, created.order.currency);
        }
        catch (error) {
            this.setData({
                buyingId: '',
                sheet: {
                    ...EMPTY_SHEET, open: true, stage: 'error', title: name,
                    message: (0, format_1.getErrorMessage)(error, '创建订单失败'),
                },
            });
            return;
        }
        try {
            const pay = await (0, billing_1.payBillingOrder)(orderId, channel);
            const params = pay.pay_params || {};
            const callbackPayload = params.mock_callback_payload || null;
            if (pay.channel === 'mock' && callbackPayload) {
                this.setData({
                    buyingId: '',
                    sheet: {
                        open: true, stage: 'mock_ready', title: name,
                        message: '当前为测试替身支付：点击「模拟支付成功」发送测试回调，验证回调幂等与积分到账。',
                        orderId, orderNo, amountLabel, callbackPayload,
                    },
                });
                return;
            }
            const wxParams = params;
            if (wxParams.timeStamp && wxParams.nonceStr && wxParams.package && wxParams.paySign) {
                this.setData({
                    buyingId: '',
                    sheet: {
                        open: true, stage: 'pending', title: name,
                        message: '正在调起微信支付…',
                        orderId, orderNo, amountLabel, callbackPayload: null,
                    },
                });
                this.invokeRequestPayment(orderId, name, orderNo, amountLabel, wxParams);
                return;
            }
            this.setData({
                buyingId: '',
                sheet: {
                    open: true, stage: 'pending', title: name,
                    message: '支付参数未就绪（支付渠道暂未开通或资质未就绪），订单保持待支付，可稍后在订单详情查看。',
                    orderId, orderNo, amountLabel, callbackPayload: null,
                },
            });
        }
        catch (error) {
            const msg = error instanceof request_1.ApiError && error.code === 'channel_unavailable'
                ? '支付渠道暂未开通（真实支付资质未就绪）；可切换为「测试替身（仅测试环境）」验证流程，订单保持待支付。'
                : (0, format_1.getErrorMessage)(error, '发起支付失败');
            this.setData({
                buyingId: '',
                sheet: {
                    open: true, stage: 'error', title: name, message: msg,
                    orderId, orderNo, amountLabel, callbackPayload: null,
                },
            });
        }
    },
    invokeRequestPayment(orderId, name, orderNo, amountLabel, params) {
        wx.requestPayment({
            timeStamp: String(params.timeStamp || ''),
            nonceStr: String(params.nonceStr || ''),
            package: String(params.package || ''),
            signType: String(params.signType || 'RSA'),
            paySign: String(params.paySign || ''),
            success: () => {
                // 支付回调仅表示前端调起结束，不直接信任；进入状态轮询以服务端订单/支付状态为准
                this.setData({
                    sheet: {
                        open: true, stage: 'polling', title: name,
                        message: '支付已提交，正在确认支付与积分到账状态…',
                        orderId, orderNo, amountLabel, callbackPayload: null,
                    },
                });
                this.startPolling(orderId, name, orderNo, amountLabel);
            },
            fail: () => {
                this.setData({
                    sheet: {
                        open: true, stage: 'pending', title: name,
                        message: '支付未完成或已取消，订单保持待支付，可在订单列表继续支付。',
                        orderId, orderNo, amountLabel, callbackPayload: null,
                    },
                });
            },
        });
    },
    startPolling(orderId, name, orderNo, amountLabel) {
        this.stopPolling();
        const self = this;
        self._pollCount = 0;
        self._pollTimer = setInterval(() => {
            self._pollCount = (self._pollCount || 0) + 1;
            void this.refreshOrder(orderId, name, orderNo, amountLabel, true);
            if ((self._pollCount || 0) >= 10) {
                this.stopPolling();
                if (this.data.sheet.stage === 'polling') {
                    this.setData({
                        sheet: {
                            ...this.data.sheet,
                            stage: 'pending',
                            message: '暂未确认到账，请稍后点击「刷新状态」或前往订单详情查看（不显示假成功）。',
                        },
                    });
                }
            }
        }, 2000);
    },
    async refreshOrder(orderId, name, orderNo, amountLabel, silent) {
        try {
            const detail = await (0, billing_1.getBillingOrder)(orderId);
            const status = detail.order.status;
            if (status === 'fulfilled') {
                this.stopPolling();
                this.setData({
                    sheet: {
                        open: true, stage: 'fulfilled', title: name,
                        message: '已到账：积分已发放到你的账户。',
                        orderId, orderNo, amountLabel, callbackPayload: null,
                    },
                });
                return status;
            }
            if (status === 'paid') {
                this.setData({
                    sheet: {
                        ...this.data.sheet,
                        stage: 'paid_wait',
                        message: '支付成功，积分到账中，请稍候刷新。',
                    },
                });
                return status;
            }
            if (!silent) {
                this.setData({
                    sheet: {
                        ...this.data.sheet,
                        stage: 'pending',
                        message: status === 'closed'
                            ? '订单已关闭。'
                            : '订单仍为待支付状态。',
                    },
                });
            }
            return status;
        }
        catch (error) {
            if (!silent) {
                wx.showToast({ title: (0, format_1.getErrorMessage)(error, '刷新状态失败'), icon: 'none' });
            }
            return '';
        }
    },
    async handleMockPay() {
        const sheet = this.data.sheet;
        if (!sheet.callbackPayload || !sheet.orderId)
            return;
        try {
            const res = await (0, billing_1.sendMockBillingCallback)(sheet.callbackPayload);
            if (res.duplicate) {
                wx.showToast({ title: '回调已处理（幂等）', icon: 'none' });
            }
            await this.refreshOrder(sheet.orderId, sheet.title, sheet.orderNo, sheet.amountLabel, false);
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '测试替身回调失败'), icon: 'none' });
        }
    },
    async handleRefreshSheet() {
        const sheet = this.data.sheet;
        if (!sheet.orderId)
            return;
        await this.refreshOrder(sheet.orderId, sheet.title, sheet.orderNo, sheet.amountLabel, false);
    },
    async handleCancelOrder() {
        const sheet = this.data.sheet;
        if (!sheet.orderId)
            return;
        try {
            await (0, billing_1.cancelBillingOrder)(sheet.orderId);
            wx.showToast({ title: '订单已关闭', icon: 'none' });
            await this.refreshOrder(sheet.orderId, sheet.title, sheet.orderNo, sheet.amountLabel, false);
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '关闭订单失败'), icon: 'none' });
        }
    },
    closeSheet() {
        this.stopPolling();
        this.setData({ sheet: EMPTY_SHEET, sheetOpen: false });
    },
    goOrders() {
        this.closeSheet();
        if ((0, nav_1.getPreviousRoute)() === constants_1.PAGES.CREDITS) {
            const pages = getCurrentPages();
            const prev = pages.length > 1
                ? pages[pages.length - 2]
                : null;
            if (prev && typeof prev.openTab === 'function') {
                prev.openTab('orders');
            }
            wx.navigateBack();
            return;
        }
        wx.redirectTo({ url: `${constants_1.PAGES.CREDITS}?tab=orders` });
    },
    noop() { },
});
