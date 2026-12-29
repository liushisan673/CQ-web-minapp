import { PAGES } from '../../config/constants';
import { AuthMode, authStore, loadAuthState, requireLogin } from '../../utils/auth';
import { getUnreadCount } from '../../api/notifications';
import { probeBillingAccess } from '../../utils/billing-access';
import { formatCredits } from '../../utils/format';
import {
  CqThemeMode,
  getThemeClass,
  getThemeLabel,
  getThemeMode,
  listThemeOptions,
  setThemeMode,
} from '../../utils/theme';

interface MineEntry {
  key: string;
  icon: string;
  title: string;
  desc: string;
  status: string;
}

interface MineGroup {
  title: string;
  items: MineEntry[];
}

const MINE_GROUPS: MineGroup[] = [
  {
    title: '学习与模式',
    items: [
      {
        key: 'grade',
        icon: '年',
        title: '年级绑定',
        desc: '绑定后可匹配学习内容与练习难度',
        status: '',
      },
      {
        key: 'minor',
        icon: '护',
        title: '未成年模式',
        desc: '仅小程序提供切换入口，账号级生效',
        status: '暂未开通',
      },
    ],
  },
  {
    title: '会员与积分',
    items: [
      {
        key: 'member',
        icon: '会',
        title: '会员状态',
        desc: '查看会员身份、套餐与签到加成',
        status: '暂未开通',
      },
      {
        key: 'credits',
        icon: '账',
        title: '消费 / 充值记录',
        desc: '积分余额、充值、订单与明细',
        status: '暂未开通',
      },
      {
        key: 'checkin',
        icon: '签',
        title: '每日签到',
        desc: '每日签到获取积分，规则由运营配置',
        status: '暂未开通',
      },
    ],
  },
  {
    title: '内容与工作区',
    items: [
      {
        key: 'workspace',
        icon: '区',
        title: '我的工作区',
        desc: '个人私有项目、文件与回收站',
        status: '',
      },
      {
        key: 'trash',
        icon: '收',
        title: '回收站',
        desc: '已删除项目/对话/文件的保留与恢复',
        status: '',
      },
      {
        key: 'edu',
        icon: '稿',
        title: '文稿 / 组稿',
        desc: '教育文稿与组稿项目管理',
        status: '暂未开通',
      },
      {
        key: 'messages',
        icon: '信',
        title: '消息中心',
        desc: '站内公告与个人通知，与网页端共用已读状态',
        status: '',
      },
      {
        key: 'schedules',
        icon: '时',
        title: '定时任务',
        desc: '只读查看任务列表与运行记录',
        status: '',
      },
    ],
  },
  {
    title: '账号与设置',
    items: [
      {
        key: 'security',
        icon: '安',
        title: '账号与安全',
        desc: '手机号、微信账号绑定与登录设备',
        status: '',
      },
      {
        key: 'privacy',
        icon: '私',
        title: '隐私与协议',
        desc: '当前生效协议、接受记录与设备管理',
        status: '',
      },
      {
        key: 'settings',
        icon: '设',
        title: '通用设置',
        desc: '主题、协议入口、退出登录与关于',
        status: '',
      },
      {
        key: 'about',
        icon: '关',
        title: '关于知题 AI',
        desc: '版本信息与产品说明',
        status: '',
      },
    ],
  },
];

Page({
  data: {
    themeClass: '',
    themeLabel: getThemeLabel(getThemeMode()),
    authLoading: true,
    authMode: 'loading' as AuthMode,
    authError: '',
    userLabel: '',
    userSubLabel: '',
    messagesUnread: 0,
    groups: MINE_GROUPS,
  },

  onLoad() {
    this.applyTheme();
  },

  onShow() {
    this.applyTheme();
    this.refreshAuth(false);
    void this.refreshUnread();
    void this.refreshBilling();
  },

  async refreshBilling() {
    const state = authStore.get();
    if (state.mode !== 'authenticated' && state.mode !== 'dev') {
      return;
    }
    const access = await probeBillingAccess();
    const nextGroups = MINE_GROUPS.map((group) => ({
      ...group,
      items: group.items.map((item) => {
        if (item.key !== 'member' && item.key !== 'credits' && item.key !== 'checkin') {
          return item;
        }
        if (!access.available) {
          return { ...item, status: '暂未开通' };
        }
        if (item.key === 'credits' && access.balance) {
          return {
            ...item,
            status: '',
            desc: `可用积分 ${formatCredits(access.balance.available_micro)} · 充值 / 订单 / 明细`,
          };
        }
        return { ...item, status: '' };
      }),
    }));
    this.setData({ groups: nextGroups });
  },

  async refreshUnread() {
    const state = authStore.get();
    if (state.mode !== 'authenticated' && state.mode !== 'dev') {
      this.setData({ messagesUnread: 0 });
      return;
    }
    try {
      const result = await getUnreadCount('miniapp');
      this.setData({ messagesUnread: Number(result.total_unread || 0) });
    } catch (error) {
      // 未读数不可用时不展示假徽标
      this.setData({ messagesUnread: 0 });
    }
  },

  applyTheme() {
    const mode = getThemeMode();
    this.setData({
      themeClass: getThemeClass(mode),
      themeLabel: getThemeLabel(mode),
    });
  },

  async refreshAuth(force: boolean) {
    const cached = authStore.get();
    if (cached.mode === 'loading') {
      this.setData({ authLoading: true });
    }
    const state = await loadAuthState(force);
    this.setData({
      authLoading: state.mode === 'loading',
      authMode: state.mode,
      authError: state.errorText,
      userLabel: state.userLabel,
      userSubLabel: state.userSubLabel,
    });
    void this.refreshUnread();
  },

  handleRetry() {
    this.refreshAuth(true);
  },

  goPage(url: string) {
    wx.navigateTo({
      url,
      fail: (err) => {
        // 页面栈满/页面未注册时退回 redirectTo，并在仍失败时给出明确提示便于定位
        // eslint-disable-next-line no-console
        console.error('[mine] navigateTo failed', url, err);
        wx.redirectTo({
          url,
          fail: (redirectErr) => {
            // eslint-disable-next-line no-console
            console.error('[mine] redirectTo failed', url, redirectErr);
            wx.showToast({ title: '页面跳转失败，请查看开发者工具 Console', icon: 'none' });
          },
        });
      },
    });
  },

  handleGoLogin() {
    this.goPage(PAGES.LOGIN);
  },

  handleThemeTap() {
    const options = listThemeOptions();
    wx.showActionSheet({
      itemList: options.map((item) => item.label),
      success: (res) => {
        const selected = options[res.tapIndex];
        if (!selected) {
          return;
        }
        setThemeMode(selected.mode as CqThemeMode);
        this.applyTheme();
      },
    });
  },

  async handleEntryTap(event: WechatMiniprogram.TouchEvent) {
    const key = String(event.currentTarget.dataset.key || '');
    if (key === 'about') {
      wx.showModal({
        title: '关于知题 AI',
        content: '知题 AI · 教育行业专用 AI 学习助手\n网页端与小程序共用同一账号、数据与年级绑定。',
        showCancel: false,
        confirmText: '知道了',
      });
      return;
    }
    if (!(await requireLogin(PAGES.MINE))) {
      return;
    }
    if (key === 'workspace') {
      this.goPage(PAGES.SPACE_PROJECTS);
      return;
    }
    if (key === 'trash') {
      this.goPage(PAGES.SPACE_TRASH);
      return;
    }
    if (key === 'grade') {
      this.goPage(PAGES.AUTH_GRADE_BIND);
      return;
    }
    if (key === 'minor') {
      this.goPage(PAGES.MINE_MINOR_MODE);
      return;
    }
    if (key === 'security') {
      this.goPage(PAGES.MINE_SECURITY);
      return;
    }
    if (key === 'privacy') {
      this.goPage(PAGES.MINE_PRIVACY);
      return;
    }
    if (key === 'settings') {
      this.goPage(PAGES.MINE_SETTINGS);
      return;
    }
    if (key === 'messages') {
      this.goPage(PAGES.MORE_MESSAGES);
      return;
    }
    if (key === 'schedules') {
      this.goPage(PAGES.MORE_SCHEDULES);
      return;
    }
    if (key === 'credits') {
      this.goPage(PAGES.CREDITS);
      return;
    }
    if (key === 'member') {
      this.goPage(PAGES.CREDITS_MEMBER);
      return;
    }
    if (key === 'checkin') {
      this.goPage(PAGES.CREDITS_CHECKIN);
      return;
    }
    const allEntries = MINE_GROUPS.reduce<MineEntry[]>((list, group) => list.concat(group.items), []);
    const entry = allEntries.find((item) => item.key === key);
    wx.showToast({
      title: entry ? `${entry.title}将在后续阶段接入` : '该功能将在后续阶段接入',
      icon: 'none',
    });
  },
});
