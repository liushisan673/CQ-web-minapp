import { getErrorMessage } from '../../../utils/format';
import { reauthSendCode, reauthVerify } from '../../../api/auth';

let cooldownTimer: ReturnType<typeof setInterval> | null = null;

function clearCooldownTimer(): void {
  if (cooldownTimer) {
    clearInterval(cooldownTimer);
    cooldownTimer = null;
  }
}

Component({
  options: { styleIsolation: 'apply-shared' },
  properties: {
    show: { type: Boolean, value: false },
    title: { type: String, value: '安全验证' },
    phoneBound: { type: Boolean, value: true },
    passwordUsable: { type: Boolean, value: false },
  },
  data: {
    method: 'code' as 'code' | 'password',
    code: '',
    password: '',
    devCode: '',
    cooldown: 0,
    sending: false,
    verifying: false,
    error: '',
  },
  observers: {
    show(value: boolean) {
      if (value) {
        this.setData({
          method: this.data.phoneBound ? 'code' : 'password',
          code: '',
          password: '',
          devCode: '',
          cooldown: 0,
          sending: false,
          verifying: false,
          error: '',
        });
      } else {
        clearCooldownTimer();
      }
    },
  },
  lifetimes: {
    detached() {
      clearCooldownTimer();
    },
  },
  methods: {
    setMethod(event: WechatMiniprogram.TouchEvent) {
      const method = String(event.currentTarget.dataset.method || 'code');
      this.setData({ method: method === 'password' ? 'password' : 'code', error: '' });
    },
    onCodeInput(event: WechatMiniprogram.Input) {
      this.setData({ code: String(event.detail.value || '') });
    },
    onPasswordInput(event: WechatMiniprogram.Input) {
      this.setData({ password: String(event.detail.value || '') });
    },
    startCooldown(seconds: number) {
      clearCooldownTimer();
      this.setData({ cooldown: seconds });
      cooldownTimer = setInterval(() => {
        const next = Math.max(0, Number(this.data.cooldown) - 1);
        this.setData({ cooldown: next });
        if (next <= 0) {
          clearCooldownTimer();
        }
      }, 1000);
    },
    async handleSendCode() {
      if (this.data.sending || this.data.cooldown > 0) return;
      this.setData({ sending: true, error: '' });
      try {
        const result = await reauthSendCode();
        if (result.dev_code) {
          this.setData({ devCode: result.dev_code });
        }
        this.startCooldown(60);
      } catch (error) {
        this.setData({ error: getErrorMessage(error, '验证码发送失败') });
      } finally {
        this.setData({ sending: false });
      }
    },
    async handleConfirm() {
      if (this.data.verifying) return;
      if (this.data.method === 'code' && !String(this.data.code || '').trim()) {
        this.setData({ error: '请输入短信验证码' });
        return;
      }
      if (this.data.method === 'password' && !this.data.password) {
        this.setData({ error: '请输入当前密码' });
        return;
      }
      this.setData({ verifying: true, error: '' });
      try {
        const body = this.data.method === 'code'
          ? { code: String(this.data.code || '').trim() }
          : { password: this.data.password };
        const result = await reauthVerify(body);
        this.triggerEvent('success', { reauth_token: result.reauth_token });
      } catch (error) {
        this.setData({ error: getErrorMessage(error, '验证失败') });
      } finally {
        this.setData({ verifying: false });
      }
    },
    handleCancel() {
      this.triggerEvent('cancel');
    },
    noop() {
      // 阻止点击面板关闭
    },
  },
});
