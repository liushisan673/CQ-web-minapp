"use strict";
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    properties: {
        title: {
            type: String,
            value: '加载失败',
        },
        message: {
            type: String,
            value: '',
        },
        actionText: {
            type: String,
            value: '重试',
        },
        compact: {
            type: Boolean,
            value: false,
        },
    },
    methods: {
        handleRetry() {
            this.triggerEvent('retry');
        },
    },
});
