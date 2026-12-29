"use strict";
/** 积分余额卡片（M5）：只展示服务端返回的格式化值，不在前端计算余额。 */
Component({
    options: { styleIsolation: 'apply-shared' },
    properties: {
        available: { type: String, value: '—' },
        frozen: { type: String, value: '—' },
        balance: { type: String, value: '—' },
        topup: { type: String, value: '—' },
        consumed: { type: String, value: '—' },
        refund: { type: String, value: '—' },
        compensation: { type: String, value: '—' },
        statusLabel: { type: String, value: '' },
        statusTone: { type: String, value: '' },
        expiringText: { type: String, value: '' },
    },
});
