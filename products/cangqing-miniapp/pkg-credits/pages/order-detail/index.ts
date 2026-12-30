/** 订单详情（M5）：快照/支付/到账状态分开展示；继续支付、关闭订单、申请退款与退款双轴进度。 */
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatCredits, formatCents, formatDateTime, getErrorMessage } from '../../../utils/format';
import {
  cancelBillingOrder,
  cancelBillingRefund,
  createBillingRefund,
  getBillingOrder,
  payBillingOrder,
  sendMockBillingCallback,
  type BillingOrder,
  type BillingRefund,
} from '../../../api/billing';
import { ApiError } from '../../../utils/request';
import { AXIS_STATUS_MAP, ORDER_STATUS_MAP, REFUND_STATUS_MAP, mapLabel } from '../../../utils/billing-labels';

interface PaymentView {
  transactionId: string;
  channel: string;
  amountLabel: string;
  status: string;
}

interface RefundView {
  id: string;
  refundNo: string;
  amountLabel: string;
  statusLabel: string;
  payAxis: string;
  creditAxis: string;
  reason: string;
  progress: string;
  canCancel: boolean;
}

Page({
  data: {
    themeClass: '',
    orderId: '',
    loading: true,
    error: '',
    order: {} as BillingOrder,
    packageName: '',
    snapshotLabel: '',
    amountLabel: '',
    statusLabel: '',
    statusTone: '',
    createdLabel: '',
    paidLabel: '',
    fulfilledLabel: '',
    closedLabel: '',
    payments: [] as PaymentView[],
    refunds: [] as RefundView[],
    canPay: false,
    canCancel: false,
    canRefund: false,
    paying: false,
    refundOpen: false,
    refundReason: '',
    refundSubmitting: false,
    refundError: '',
    refundTip: '',
    callbackPayload: null as Record<string, unknown> | null,
  },

  onLoad(options: Record<string, string | undefined>) {
    const orderId = String((options && options.order_id) || '');
    this.setData({
      themeClass: getThemeClass(getThemeMode()),
      orderId,
    });
    if (!orderId) {
      this.setData({ loading: false, error: '缺少订单标识' });
      return;
    }
    void this.load();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  handleRetry() {
    void this.load();
  },

  async load() {
    this.setData({ loading: true, error: '' });
    try {
      const detail = await getBillingOrder(this.data.orderId);
      const order = detail.order;
      const snapshot = order.package_snapshot || {};
      const snapshotLabel = [
        snapshot.credits_micro ? `积分 ${formatCredits(Number(snapshot.credits_micro))}` : '',
        snapshot.member_days ? `会员 ${snapshot.member_days} 天` : '',
        snapshot.validity_days ? `积分有效期 ${snapshot.validity_days} 天` : '',
      ].filter(Boolean).join(' · ');
      const status = order.status;
      const tone = status === 'fulfilled' ? 'is-success'
        : (status === 'paid' || status === 'partially_refunded') ? 'is-warning'
          : '';
      const payments: PaymentView[] = (detail.payments || []).map((p) => ({
        transactionId: String(p.transaction_id || ''),
        channel: String(p.channel || '—'),
        amountLabel: formatCents(Number(p.amount_cents || 0)),
        status: mapLabel({ created: '已创建', pending: '待支付', success: '支付成功', failed: '支付失败', closed: '已关闭' }, String(p.status || ''), String(p.status || '—')),
      }));
      const refunds: RefundView[] = (detail.refunds || []).map((r: BillingRefund) => ({
        id: r.refund_id,
        refundNo: r.refund_no,
        amountLabel: formatCents(r.amount_cents),
        statusLabel: mapLabel(REFUND_STATUS_MAP, r.status, r.status),
        payAxis: mapLabel(AXIS_STATUS_MAP, r.payment_refund_status, r.payment_refund_status),
        creditAxis: `${mapLabel(AXIS_STATUS_MAP, r.credit_reclaim_status, r.credit_reclaim_status)}（回收 ${formatCredits(r.credit_reclaim_actual_micro)} / 预期 ${formatCredits(r.credit_reclaim_expected_micro)}）`,
        reason: r.reason || '—',
        progress: [
          r.review_reason ? `审核原因：${r.review_reason}` : '',
          r.close_reason ? `关闭原因：${r.close_reason}` : '',
          r.channel_error_message && r.status !== 'completed' ? `支付退款：${r.channel_error_message}` : '',
          r.credit_reclaim_error && r.credit_reclaim_status !== 'succeeded' ? `积分回收：${r.credit_reclaim_error}` : '',
          r.expires_at && ['pending_review', 'approved'].indexOf(r.status) >= 0 ? `有效期至：${formatDateTime(r.expires_at)}` : '',
        ].filter(Boolean).join('；') || '—',
        canCancel: Boolean(r.can_cancel),
      }));
      this.setData({
        loading: false,
        order,
        packageName: String(snapshot.name || order.package_id || '—'),
        snapshotLabel,
        amountLabel: formatCents(order.amount_cents, order.currency),
        statusLabel: mapLabel(ORDER_STATUS_MAP, status, status),
        statusTone: tone,
        createdLabel: formatDateTime(order.created_at),
        paidLabel: order.paid_at ? formatDateTime(order.paid_at) : '—',
        fulfilledLabel: order.fulfilled_at ? formatDateTime(order.fulfilled_at) : '—',
        closedLabel: order.closed_at ? formatDateTime(order.closed_at) : '—',
        payments,
        refunds,
        canPay: status === 'created' || status === 'pending_payment',
        canCancel: status === 'created' || status === 'pending_payment',
        canRefund: status === 'paid' || status === 'fulfilled' || status === 'partially_refunded',
      });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '订单详情加载失败') });
    }
  },

  async handleContinuePay() {
    if (this.data.paying) return;
    this.setData({ paying: true });
    try {
      const pay = await payBillingOrder(this.data.orderId, this.data.order.channel || '');
      const params = pay.pay_params || {};
      const callbackPayload = (params.mock_callback_payload as Record<string, unknown>) || null;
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
      const wxParams = params as { timeStamp?: string; nonceStr?: string; package?: string; signType?: string; paySign?: string };
      if (wxParams.timeStamp && wxParams.nonceStr && wxParams.package && wxParams.paySign) {
        wx.requestPayment({
          timeStamp: String(wxParams.timeStamp),
          nonceStr: String(wxParams.nonceStr),
          package: String(wxParams.package),
          signType: (String(wxParams.signType || 'RSA') as 'RSA' | 'MD5' | 'HMAC-SHA256'),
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
    } catch (error) {
      this.setData({ paying: false });
      const msg = error instanceof ApiError && error.code === 'channel_unavailable'
        ? '支付渠道暂未开通（真实支付资质未就绪）'
        : getErrorMessage(error, '发起支付失败');
      wx.showToast({ title: msg, icon: 'none' });
    }
  },

  async handleMockPay() {
    const payload = this.data.callbackPayload;
    if (!payload) return;
    try {
      await sendMockBillingCallback(payload);
      wx.showToast({ title: '测试回调已处理', icon: 'none' });
      await this.load();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '测试回调失败'), icon: 'none' });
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
      await cancelBillingOrder(this.data.orderId);
      wx.showToast({ title: '订单已关闭', icon: 'none' });
      await this.load();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '关闭订单失败'), icon: 'none' });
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

  noop() {},

  onRefundReasonInput(event: WechatMiniprogram.Input) {
    this.setData({ refundReason: event.detail.value || '' });
  },

  handleCancelRefund(event: WechatMiniprogram.TouchEvent) {
    const refundId = String(event.currentTarget.dataset.id || '');
    if (!refundId) return;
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

  async cancelRefund(refundId: string) {
    try {
      await cancelBillingRefund(refundId, '用户取消退款申请');
      wx.showToast({ title: '退款申请已取消', icon: 'none' });
      await this.load();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '取消退款申请失败'), icon: 'none' });
    }
  },

  async submitRefund() {
    if (this.data.refundSubmitting) return;
    const reason = String(this.data.refundReason || '').trim();
    if (!reason) {
      this.setData({ refundError: '请填写退款原因' });
      return;
    }
    this.setData({ refundSubmitting: true, refundError: '', refundTip: '' });
    try {
      const res = await createBillingRefund(this.data.orderId, reason);
      if (res.status === 'created') {
        this.setData({
          refundSubmitting: false,
          refundTip: `退款申请已提交；后端按未消费基础积分计算可退 ¥${(((res.max_refundable_cents || this.data.order.amount_cents || 0) / 100)).toFixed(2)}，套餐剩余基础积分已冻结，待运营审核；${res.estimate_note || '通过后一般 5 个工作日内原路退回'}`,
        });
        await this.load();
      } else if (res.status === 'duplicate') {
        this.setData({ refundSubmitting: false, refundTip: '该退款申请已提交（幂等重复），请勿重复提交' });
      } else {
        this.setData({ refundSubmitting: false, refundTip: res.detail || res.status });
      }
    } catch (error) {
      let message = getErrorMessage(error, '退款申请失败');
      if (error instanceof ApiError) {
        const payload = error.payload as { max_refundable_cents?: number } | undefined;
        if (payload && payload.max_refundable_cents !== undefined) {
          message += `（可退金额 ¥${(Number(payload.max_refundable_cents) / 100).toFixed(2)}）`;
        }
      }
      this.setData({ refundSubmitting: false, refundError: message });
    }
  },
});
