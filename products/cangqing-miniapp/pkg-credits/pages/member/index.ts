/** 会员页面（M5）：会员状态 + 运营配置的会员套餐（手动续费、不自动续费）+ 签到入口。 */
import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatCredits, formatCents, formatDateTime, getErrorMessage } from '../../../utils/format';
import { getBillingMember, type BillingPackage } from '../../../api/billing';

interface MemberPackageView {
  packageId: string;
  name: string;
  typeLabel: string;
  priceLabel: string;
  creditsLabel: string;
  validityLabel: string;
  memberLabel: string;
  description: string;
  limitLabel: string;
}

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    unavailable: false,
    unavailableText: '',
    isMember: false,
    expiresLabel: '',
    packageCode: '',
    subscriptions: [] as Array<Record<string, string>>,
    packages: [] as MemberPackageView[],
    buyingId: '',
  },

  onLoad() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.load();
  },

  onShow() {
    const themeClass = getThemeClass(getThemeMode());
    if (this.data.buyingId) {
      this.setData({ themeClass, buyingId: '' });
    } else {
      this.setData({ themeClass });
    }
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
      const res = await getBillingMember();
      if (!res.enabled) {
        this.setData({
          loading: false, unavailable: true,
          unavailableText: res.detail || '会员功能暂未开通',
        });
        return;
      }
      const packages: MemberPackageView[] = (res.packages || [])
        .filter((pkg: BillingPackage) => pkg.type === 'member')
        .map((pkg: BillingPackage) => ({
          packageId: pkg.package_id,
          name: pkg.name,
          typeLabel: '会员套餐',
          priceLabel: formatCents(pkg.price_cents, pkg.currency),
          creditsLabel: pkg.credits_micro > 0 ? `兑换 ${formatCredits(pkg.credits_micro)} 积分` : '兑换积分以套餐为准',
          validityLabel: pkg.validity_days > 0 ? `积分有效期 ${pkg.validity_days} 天` : '积分长期有效',
          memberLabel: pkg.member_days > 0 ? `会员 ${pkg.member_days} 天` : '',
          description: pkg.description || '',
          limitLabel: pkg.purchase_limit > 0
            ? `${pkg.purchase_limit_window_days} 天内限购 ${pkg.purchase_limit} 次`
            : '',
        }));
      const subscriptions = (res.subscriptions || []).slice(0, 5).map((sub) => ({
        code: String(sub.package_code || sub.package_id || '—'),
        period: `会员 ${String(sub.period_days || 0)} 天`,
        expires: formatDateTime(String(sub.expires_at || '')),
        status: String(sub.status || '—'),
      }));
      this.setData({
        loading: false,
        isMember: Boolean(res.is_member),
        expiresLabel: res.expires_at ? formatDateTime(res.expires_at) : '',
        packageCode: String(res.package_code || ''),
        subscriptions,
        packages,
      });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '会员信息加载失败') });
    }
  },

  handleBuy(event: WechatMiniprogram.CustomEvent) {
    const packageId = String((event.detail && event.detail.packageId) || '');
    if (!packageId || this.data.buyingId) return;
    this.setData({ buyingId: packageId });
    wx.navigateTo({
      url: `${PAGES.CREDITS_RECHARGE}?auto_package_id=${encodeURIComponent(packageId)}`,
      fail: () => {
        this.setData({ buyingId: '' });
      },
    });
  },

  goCheckin() {
    wx.navigateTo({ url: PAGES.CREDITS_CHECKIN });
  },

  goCredits() {
    wx.navigateTo({ url: PAGES.CREDITS });
  },
});
