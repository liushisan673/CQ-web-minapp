"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/** 订单详情（M5）：快照/支付/到账状态分开展示；继续支付、关闭订单、申请退款与退款双轴进度。 */
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const billing_1 = require("../../../api/billing");
const request_1 = require("../../../utils/request");
const billing_labels_1 = require("../../../utils/billing-labels");
Page({
    data: {
        themeClass: '',
        orderId: '',
        loading: true,
        error: '',
        order: {},
        packageName: '',
        snapshotLabel: '',
        amountLabel: '',
        statusLabel: '',
        statusTone: '',
        createdLabel: '',
        paidLabel: '',
        fulfilledLabel: '',
        closedLabel: '',
        payments: [],
        refunds: [],
        canPay: false,
        canCancel: false,
        canRefund: false,
        paying: false,
        refundOpen: false,
        refundReason: '',
        refundSubmitting: false,
        refundError: '',
        refundTip: '',
        callbackPayload: null,
    },
    onLoad(options) {
        const orderId = String((options && options.order_id) || '');
        this.setData({
            themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()),
            orderId,
        });
        if (!orderId) {
            this.setData({ loading: false, error: '缺少订单标识' });
            return;
        }
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    handleRetry() {
        void this.load();
    },
    async load() {
        this.setData({ loading: true, error: '' });
        try {
            const detail = await (0, billing_1.getBillingOrder)(this.data.orderId);
            const order = detail.order;
            const snapshot = order.package_snapshot || {};
            const snapshotLabel = [
                snapshot.credits_micro ? `积分 ${(0, format_1.formatCredits)(Number(snapshot.credits_micro))}` : '',
                snapshot.member_days ? `会员 ${snapshot.member_days} 天` : '',
                snapshot.validity_days ? `积分有效期 ${snapshot.validity_days} 天` : '',
            ].filter(Boolean).join(' · ');
            const status = order.status;
            const tone = status === 'fulfilled' ? 'is-success'
                : (status === 'paid' || status === 'partially_refunded') ? 'is-warning'
                    : '';
            const payments = (detail.payments || []).map((p) => ({
                transactionId: String(p.transaction_id || ''),
                channel: String(p.channel || '—'),
                amountLabel: (0, format_1.formatCents)(Number(p.amount_cents || 0)),
                status: (0, billing_labels_1.mapLabel)({ created: '已创建', pending: '待支付', success: '支付成功', failed: '支付失败', closed: '已关闭' }, String(p.status || ''), String(p.status || '—')),
            }));
            const refunds = (detail.refunds || []).map((r) => ({
                id: r.refund_id,
                refundNo: r.refund_no,
                amountLabel: (0, format_1.formatCents)(r.amount_cents),
                statusLabel: (0, billing_labels_1.mapLabel)(billing_labels_1.REFUND_STATUS_MAP, r.status, r.status),
                payAxis: (0, billing_labels_1.mapLabel)(billing_labels_1.AXIS_STATUS_MAP, r.payment_refund_status, r.payment_refund_status),
                creditAxis: `${(0, billing_labels_1.mapLabel)(billing_labels_1.AXIS_STATUS_MAP, r.credit_reclaim_status, r.credit_reclaim_status)}（回收 ${(0, format_1.formatCredits)(r.credit_reclaim_actual_micro)} / 预期 ${(0, format_1.formatCredits)(r.credit_reclaim_expected_micro)}）`,
                reason: r.reason || '—',
                progress: [
                    r.review_reason ? `审核原因：${r.review_reason}` : '',
                    r.close_reason ? `关闭原因：${r.close_reason}` : '',
                    r.channel_error_message && r.status !== 'completed' ? `支付退款：${r.channel_error_message}` : '',
                    r.credit_reclaim_error && r.credit_reclaim_status !== 'succeeded' ? `积分回收：${r.credit_reclaim_error}` : '',
                    r.expires_at && ['pending_review', 'approved'].indexOf(r.status) >= 0 ? `有效期至：${(0, format_1.formatDateTime)(r.expires_at)}` : '',
                ].filter(Boolean).join('；') || '—',
                canCancel: Boolean(r.can_cancel),
            }));
            this.setData({
                loading: false,
                order,
                packageName: String(snapshot.name || order.package_id || '—'),
                snapshotLabel,
                amountLabel: (0, format_1.formatCents)(order.amount_cents, order.currency),
                statusLabel: (0, billing_labels_1.mapLabel)(billing_labels_1.ORDER_STATUS_MAP, status, status),
                statusTone: tone,
                createdLabel: (0, format_1.formatDateTime)(order.created_at),
                paidLabel: order.paid_at ? (0, format_1.formatDateTime)(order.paid_at) : '—',
                fulfilledLabel: order.fulfilled_at ? (0, format_1.formatDateTime)(order.fulfilled_at) : '—',
                closedLabel: order.closed_at ? (0, format_1.formatDateTime)(order.closed_at) : '—',
                payments,
                refunds,
                canPay: status === 'created' || status === 'pending_payment',
                canCancel: status === 'created' || status === 'pending_payment',
                canRefund: status === 'paid' || status === 'fulfilled' || status === 'partially_refunded',
            });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '订单详情加载失败') });
        }
    },
    async handleContinuePay() {
        if (this.data.paying)
            return;
        this.setData({ paying: true });
        try {
            const pay = await (0, billing_1.payBillingOrder)(this.data.orderId, this.data.order.channel || '');
            const params = pay.pay_params || {};
            const callbackPayload = params.mock_callback_payload || null;
            if (pay.channel === 'mock' && callbackPayload) {
                this.setData({ paying: false, callbackPayload });
                wx.showModal({
                    title: '测试替身支付',
                    content: '这是测试替身订单：确认发送模拟支付回调（验证回调幂等与积分到账）？',
                    confirmText: '模拟支付',
                    success: (res) => {
                        if (res.confirm) {
                            void this.handleMockPay();
                        }
                    },
                });
                return;
            }
            const wxParams = params;
            if (wxParams.timeStamp && wxParams.nonceStr && wxParams.package && wxParams.paySign) {
                wx.requestPayment({
                    timeStamp: String(wxParams.timeStamp),
                    nonceStr: String(wxParams.nonceStr),
                    package: String(wxParams.package),
                    signType: String(wxParams.signType || 'RSA'),
                    paySign: String(wxParams.paySign),
                    success: () => {
                        // 调起成功仅刷新真实订单状态，不直接展示到账
                        void this.load();
                    },
                    fail: () => {
                        wx.showToast({ title: '支付未完成，订单保持待支付', icon: 'none' });
                    },
                    complete: () => this.setData({ paying: false }),
                });
                return;
            }
            this.setData({ paying: false });
            wx.showToast({ title: '支付渠道暂未开通（真实支付资质未就绪）', icon: 'none' });
        }
        catch (error) {
            this.setData({ paying: false });
            const msg = error instanceof request_1.ApiError && error.code === 'channel_unavailable'
                ? '支付渠道暂未开通（真实支付资质未就绪）'
                : (0, format_1.getErrorMessage)(error, '发起支付失败');
            wx.showToast({ title: msg, icon: 'none' });
        }
    },
    async handleMockPay() {
        const payload = this.data.callbackPayload;
        if (!payload)
            return;
        try {
            await (0, billing_1.sendMockBillingCallback)(payload);
            wx.showToast({ title: '测试回调已处理', icon: 'none' });
            await this.load();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '测试回调失败'), icon: 'none' });
        }
    },
    handleCancel() {
        wx.showModal({
            title: '关闭订单',
            content: '仅未支付订单可关闭，关闭后不可再支付。',
            confirmText: '确认关闭',
            success: (res) => {
                if (res.confirm) {
                    void this.cancelOrder();
                }
            },
        });
    },
    async cancelOrder() {
        try {
            await (0, billing_1.cancelBillingOrder)(this.data.orderId);
            wx.showToast({ title: '订单已关闭', icon: 'none' });
            await this.load();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '关闭订单失败'), icon: 'none' });
        }
    },
    openRefund() {
        this.setData({
            refundOpen: true, refundReason: '',
            refundError: '', refundTip: '',
        });
    },
    closeRefund() {
        this.setData({ refundOpen: false });
    },
    noop() { },
    onRefundReasonInput(event) {
        this.setData({ refundReason: event.detail.value || '' });
    },
    handleCancelRefund(event) {
        const refundId = String(event.currentTarget.dataset.id || '');
        if (!refundId)
            return;
        wx.showModal({
            title: '取消退款申请',
            content: '仅支付渠道尚未受理前允许取消；取消后解除该套餐剩余基础积分冻结并关闭申请。',
            confirmText: '确认取消',
            success: (res) => {
                if (res.confirm) {
                    void this.cancelRefund(refundId);
                }
            },
        });
    },
    async cancelRefund(refundId) {
        try {
            await (0, billing_1.cancelBillingRefund)(refundId, '用户取消退款申请');
            wx.showToast({ title: '退款申请已取消', icon: 'none' });
            await this.load();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '取消退款申请失败'), icon: 'none' });
        }
    },
    async submitRefund() {
        if (this.data.refundSubmitting)
            return;
        const reason = String(this.data.refundReason || '').trim();
        if (!reason) {
            this.setData({ refundError: '请填写退款原因' });
            return;
        }
        this.setData({ refundSubmitting: true, refundError: '', refundTip: '' });
        try {
            const res = await (0, billing_1.createBillingRefund)(this.data.orderId, reason);
            if (res.status === 'created') {
                this.setData({
                    refundSubmitting: false,
                    refundTip: `退款申请已提交；后端按未消费基础积分计算可退 ¥${(((res.max_refundable_cents || this.data.order.amount_cents || 0) / 100)).toFixed(2)}，套餐剩余基础积分已冻结，待运营审核；${res.estimate_note || '通过后一般 5 个工作日内原路退回'}`,
                });
                await this.load();
            }
            else if (res.status === 'duplicate') {
                this.setData({ refundSubmitting: false, refundTip: '该退款申请已提交（幂等重复），请勿重复提交' });
            }
            else {
                this.setData({ refundSubmitting: false, refundTip: res.detail || res.status });
            }
        }
        catch (error) {
            let message = (0, format_1.getErrorMessage)(error, '退款申请失败');
            if (error instanceof request_1.ApiError) {
                const payload = error.payload;
                if (payload && payload.max_refundable_cents !== undefined) {
                    message += `（可退金额 ¥${(Number(payload.max_refundable_cents) / 100).toFixed(2)}）`;
                }
            }
            this.setData({ refundSubmitting: false, refundError: message });
        }
    },
});
