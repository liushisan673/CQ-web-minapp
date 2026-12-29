"use strict";
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    properties: {
        rows: {
            type: Number,
            value: 3,
        },
        title: {
            type: String,
            value: '',
        },
    },
    data: {
        rowList: [0, 1, 2],
    },
    observers: {
        rows(count) {
            const safeCount = Math.max(1, Math.min(6, Number(count) || 1));
            this.setData({ rowList: Array.from({ length: safeCount }, (_, index) => index) });
        },
    },
});
