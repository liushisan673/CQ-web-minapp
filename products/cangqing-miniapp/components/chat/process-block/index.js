"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    properties: {
        summary: {
            type: String,
            value: '处理过程',
        },
        items: {
            type: Array,
            value: [],
        },
        collapsed: {
            type: Boolean,
            value: true,
        },
    },
    data: {
        expanded: false,
    },
    observers: {
        collapsed(value) {
            this.setData({ expanded: !value });
        },
    },
    methods: {
        handleToggle() {
            this.setData({ expanded: !this.data.expanded });
        },
    },
});
