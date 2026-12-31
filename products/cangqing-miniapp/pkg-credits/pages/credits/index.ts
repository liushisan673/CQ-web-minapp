/** 积分中心（M5）：概览 / 消费明细 / 订单 / 退款；数据全部来自消费端 /api/billing/*。 */
import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatCredits, formatDateTime, getErrorMessage } from '../../../utils/format';
import {
  cancelBillingRefund,
  getBillingAccount,
  getBillingLots,
  listBillingOrders,
  listBillingRefunds,
  getBillingTransactions,
  getBillingUsage,
  type BillingAccountResponse,
  type BillingOrder,
  type BillingRefund,
  type BillingTransaction,
  type BillingUsageEvent,
} from '../../../api/billing';
import {
  AXIS_STATUS_MAP,
  LOT_SOURCE_MAP,
  ORDER_STATUS_MAP,
  REFUND_STATUS_MAP,
  USAGE_EVENT_MAP,
  mapLabel,
} from '../../../utils/billing-labels';

interface LotView {
  lotId: string;
  sourceLabel: string;
  granted: string;
  remaining: string;
  frozen: string;
  expiresLabel: string;
  status: string;
}

interface UsageView {
  id: string;
  timeLabel: string;
  typeLabel: string;
  model: string;
  tokenLabel: string;
  amountLabel: string;
  chargeableLabel: string;
  contextId: string;
}

interface TxView {
  id: string;
  timeLabel: string;
  typeLabel: string;
  amountLabel: string;
  afterLabel: string;
  reason: string;
}

interface OrderView {
  id: string;
  outTradeNo: string;
  packageName: string;
  amountLabel: string;
  statusLabel: string;
  statusTone: string;
  timeLabel: string;
}

interface RefundView {
  id: string;
  refundNo: string;
  orderId: string;
  amountLabel: string;
  statusLabel: string;
  payAxisLabel: string;
  creditAxisLabel: string;
  reason: string;
  progress: string;
  timeLabel: string;
  canCancel: boolean;
}

function orderTone(status: string): string {
  if (status === 'fulfilled') return 'is-success';
  if (status === 'paid') return 'is-warning';
  if (status === 'refunded' || status === 'partially_refunded') return 'is-warning';
  return '';
}

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    unavailable: false,
    unavailableText: '',
    tabs: [
      { key: 'overview', label: '概览' },
      { key: 'usage', label: '明细' },
      { key: 'orders', label: '订单' },
      { key: 'refunds', label: '退款' },
    ],
    tab: 'overview',
    account: {} as BillingAccountResponse,
    availableLabel: '—',
    frozenLabel: '—',
    balanceLabel: '—',
    topupLabel: '—',
    consumedLabel: '—',
    refundLabel: '—',
    compensationLabel: '—',
    statusLabel: '',
    statusTone: '',
    restricted: false,
    lots: [] as LotView[],
    usage: [] as UsageView[],
    usageTotal: 0,
    usagePage: 1,
    usageLoading: false,
    txs: [] as TxView[],
    txTotal: 0,
    txPage: 1,
    txLoading: false,
    orders: [] as OrderView[],
    ordersTotal: 0,
    ordersPage: 1,
    ordersLoading: false,
    refunds: [] as RefundView[],
    refundsTotal: 0,
    refundsPage: 1,
    refundsLoading: false,
  },

  onLoad(options: Record<string, string>) {
    const tab = String((options && options.tab) || '');
    const tabs = ['overview', 'usage', 'orders', 'refunds'];
    this.setData({
      themeClass: getThemeClass(getThemeMode()),
      ...(tabs.indexOf(tab) >= 0 ? { tab } : {}),
    });
    void this.loadAll();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    if (!this.data.loading) {
      void this.loadAll(true);
    }
  },

  async loadAll(silent = false) {
    if (!silent) {
      this.setData({ loading: true, error: '', unavailable: false });
    }
    try {
      const account = await getBillingAccount();
      if (!account.enabled) {
        this.setData({
          loading: false,
          unavailable: true,
          unavailableText: account.detail || '积分计费当前未开通',
          account,
        });
        return;
      }
      const status = String(account.wallet_status || account.status || '');
      const statusMap: Record<string, [string, string]> = {
        active: ['正常', 'is-success'],
        frozen: ['已冻结', 'is-warning'],
        closed: ['已关闭', 'is-error'],
        disabled: ['已停用', 'is-error'],
      };
      const st = statusMap[status] || [status || '—', ''];
      let lots: LotView[] = [];
      try {
        const lotRes = await getBillingLots(1, 20);
        lots = (lotRes.items || []).map((lot) => ({
          lotId: lot.lot_id,
          sourceLabel: mapLabel(LOT_SOURCE_MAP, lot.source, lot.source),
          granted: formatCredits(lot.granted_micro),
          remaining: formatCredits(lot.remaining_micro),
          frozen: formatCredits(lot.frozen_micro),
          expiresLabel: lot.expires_at ? formatDateTime(lot.expires_at) : '长期有效',
          status: lot.status,
        }));
      } catch (error) {
        lots = [];
      }
      this.setData({
        loading: false,
        account,
        availableLabel: formatCredits(account.available_micro),
        frozenLabel: formatCredits(account.frozen_micro),
        balanceLabel: formatCredits(account.balance_micro),
        topupLabel: formatCredits(account.lifetime_topup_micro),
        consumedLabel: formatCredits(account.lifetime_consumed_micro),
        refundLabel: formatCredits(account.lifetime_refund_micro),
        compensationLabel: formatCredits(account.lifetime_compensation_micro),
        statusLabel: st[0],
        statusTone: st[1],
        restricted: status !== 'active' || String(account.account_status || '') !== 'active',
        lots,
      });
      if (this.data.tab === 'usage') {
        void this.loadUsage(true);
        void this.loadTxs(true);
      } else if (this.data.tab === 'orders') {
        void this.loadOrders(true);
      } else if (this.data.tab === 'refunds') {
        void this.loadRefunds(true);
      }
    } catch (error) {
      if (silent) {
        return;
      }
      this.setData({ loading: false, error: getErrorMessage(error, '积分账户加载失败') });
    }
  },

  handleRetry() {
    void this.loadAll();
  },

  switchTab(event: WechatMiniprogram.TouchEvent) {
    this.openTab(String(event.currentTarget.dataset.tab || 'overview'));
  },

  openTab(tab: string) {
    const tabs = ['overview', 'usage', 'orders', 'refunds'];
    if (tabs.indexOf(tab) < 0) return;
    this.setData({ tab });
    if (tab === 'usage') {
      void this.loadUsage(true);
      void this.loadTxs(true);
    } else if (tab === 'orders') {
      void this.loadOrders(true);
    } else if (tab === 'refunds') {
      void this.loadRefunds(true);
    }
  },

  goPage(event: WechatMiniprogram.TouchEvent) {
    const url = String(event.currentTarget.dataset.url || '');
    if (url) {
      wx.navigateTo({ url });
    }
  },

  async loadUsage(reset: boolean) {
    if (this.data.usageLoading) return;
    const page = reset ? 1 : this.data.usagePage + 1;
    this.setData({ usageLoading: true });
    try {
      const res = await getBillingUsage(page, 20);
      const items: UsageView[] = (res.items || []).map((u: BillingUsageEvent) => ({
        id: u.usage_event_id,
        timeLabel: formatDateTime(u.created_at),
        typeLabel: mapLabel(USAGE_EVENT_MAP, u.event_type, u.event_type),
        model: u.model || '—',
        tokenLabel: `入 ${u.input_tokens} / 出 ${u.output_tokens} / 合计 ${u.total_tokens}`,
        amountLabel: formatCredits(u.amount_micro),
        chargeableLabel: u.chargeable ? '可计费' : '不收费',
        contextId: u.context_id || '',
      }));
      this.setData({
        usage: reset ? items : this.data.usage.concat(items),
        usageTotal: res.enabled ? res.total || 0 : 0,
        usagePage: page,
        usageLoading: false,
      });
    } catch (error) {
      this.setData({ usageLoading: false });
      wx.showToast({ title: getErrorMessage(error, '消费明细加载失败'), icon: 'none' });
    }
  },

  async loadTxs(reset: boolean) {
    if (this.data.txLoading) return;
    const page = reset ? 1 : this.data.txPage + 1;
    this.setData({ txLoading: true });
    try {
      const res = await getBillingTransactions(page, 20);
      const items: TxView[] = (res.items || []).map((t: BillingTransaction) => ({
        id: t.tx_id,
        timeLabel: formatDateTime(t.created_at),
        typeLabel: mapLabel({ GRANT: '发放', DEDUCT: '扣除', RESERVE: '预扣', RELEASE: '释放预扣', SETTLE: '消费结算', REFUND_RECLAIM: '退款回收' }, t.type, t.type),
        amountLabel: formatCredits(t.amount_micro),
        afterLabel: formatCredits(t.balance_after_micro),
        reason: t.reason || '—',
      }));
      this.setData({
        txs: reset ? items : this.data.txs.concat(items),
        txTotal: res.enabled ? res.total || 0 : 0,
        txPage: page,
        txLoading: false,
      });
    } catch (error) {
      this.setData({ txLoading: false });
      wx.showToast({ title: getErrorMessage(error, '积分流水加载失败'), icon: 'none' });
    }
  },

  async loadOrders(reset: boolean) {
    if (this.data.ordersLoading) return;
    const page = reset ? 1 : this.data.ordersPage + 1;
    this.setData({ ordersLoading: true });
    try {
      const res = await listBillingOrders(page, 20);
      const items: OrderView[] = (res.items || []).map((o: BillingOrder) => ({
        id: o.order_id,
        outTradeNo: o.out_trade_no,
        packageName: String(o.package_snapshot?.name || o.package_id || '—'),
        amountLabel: `¥${((o.amount_cents || 0) / 100).toFixed(2)}`,
        statusLabel: mapLabel(ORDER_STATUS_MAP, o.status, o.status),
        statusTone: orderTone(o.status),
        timeLabel: formatDateTime(o.created_at),
      }));
      this.setData({
        orders: reset ? items : this.data.orders.concat(items),
        ordersTotal: res.enabled ? res.total || 0 : 0,
        ordersPage: page,
        ordersLoading: false,
      });
    } catch (error) {
      this.setData({ ordersLoading: false });
      wx.showToast({ title: getErrorMessage(error, '订单加载失败'), icon: 'none' });
    }
  },

  async loadRefunds(reset: boolean) {
    if (this.data.refundsLoading) return;
    const page = reset ? 1 : this.data.refundsPage + 1;
    this.setData({ refundsLoading: true });
    try {
      const res = await listBillingRefunds(page, 20);
      const items: RefundView[] = (res.items || []).map((r: BillingRefund) => ({
        id: r.refund_id,
        refundNo: r.refund_no,
        orderId: r.order_id,
        amountLabel: `¥${((r.amount_cents || 0) / 100).toFixed(2)}`,
        statusLabel: mapLabel(REFUND_STATUS_MAP, r.status, r.status),
        payAxisLabel: mapLabel(AXIS_STATUS_MAP, r.payment_refund_status, r.payment_refund_status),
        creditAxisLabel: `${mapLabel(AXIS_STATUS_MAP, r.credit_reclaim_status, r.credit_reclaim_status)}（回收 ${formatCredits(r.credit_reclaim_actual_micro)} / 预期 ${formatCredits(r.credit_reclaim_expected_micro)}）`,
        reason: r.reason || '—',
        progress: [
          r.review_reason ? `审核原因：${r.review_reason}` : '',
          r.close_reason ? `关闭原因：${r.close_reason}` : '',
          r.channel_error_message && r.status !== 'completed' ? `支付退款：${r.channel_error_message}` : '',
          r.credit_reclaim_error && r.credit_reclaim_status !== 'succeeded' ? `积分回收：${r.credit_reclaim_error}` : '',
          r.expires_at && ['pending_review', 'approved'].indexOf(r.status) >= 0 ? `有效期至：${formatDateTime(r.expires_at)}` : '',
        ].filter(Boolean).join('；') || '—',
        timeLabel: formatDateTime(r.created_at),
        canCancel: Boolean(r.can_cancel),
      }));
      this.setData({
        refunds: reset ? items : this.data.refunds.concat(items),
        refundsTotal: res.enabled ? res.total || 0 : 0,
        refundsPage: page,
        refundsLoading: false,
      });
    } catch (error) {
      this.setData({ refundsLoading: false });
      wx.showToast({ title: getErrorMessage(error, '退款记录加载失败'), icon: 'none' });
    }
  },

  loadMoreUsage() { void this.loadUsage(false); },
  loadMoreTxs() { void this.loadTxs(false); },
  loadMoreOrders() { void this.loadOrders(false); },
  loadMoreRefunds() { void this.loadRefunds(false); },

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
      await this.loadRefunds(true);
      await this.loadOrders(true);
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '取消退款申请失败'), icon: 'none' });
    }
  },

  goRecharge() { wx.navigateTo({ url: PAGES.CREDITS_RECHARGE }); },
  goMember() { wx.navigateTo({ url: PAGES.CREDITS_MEMBER }); },
  goCheckin() { wx.navigateTo({ url: PAGES.CREDITS_CHECKIN }); },

  openOrder(event: WechatMiniprogram.TouchEvent) {
    const id = String(event.currentTarget.dataset.id || '');
    if (id) {
      wx.navigateTo({ url: `${PAGES.CREDITS_ORDER_DETAIL}?order_id=${encodeURIComponent(id)}` });
    }
  },
});
