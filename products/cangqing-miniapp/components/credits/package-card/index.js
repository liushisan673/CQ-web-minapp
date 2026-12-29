"use strict";
/** 套餐卡片（M5）：名称/价格/积分/有效期/说明全部来自服务端，不写死。 */
Component({
    options: { styleIsolation: 'apply-shared' },
    properties: {
        packageId: { type: String, value: '' },
        name: { type: String, value: '' },
        typeLabel: { type: String, value: '' },
        priceLabel: { type: String, value: '' },
        creditsLabel: { type: String, value: '' },
        validityLabel: { type: String, value: '' },
        memberLabel: { type: String, value: '' },
        description: { type: String, value: '' },
        limitLabel: { type: String, value: '' },
        actionText: { type: String, value: '购买' },
        disabled: { type: Boolean, value: false },
    },
    methods: {
        handleBuy() {
            if (this.data.disabled)
                return;
            this.triggerEvent('buy', { packageId: this.data.packageId });
        },
    },
});
