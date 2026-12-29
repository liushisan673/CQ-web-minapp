"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../config/constants");
const nav_1 = require("../../utils/nav");
Component({
    options: {
        multipleSlots: true,
        styleIsolation: 'apply-shared',
    },
    properties: {
        title: {
            type: String,
            value: '',
        },
        subtitle: {
            type: String,
            value: '',
        },
        showBack: {
            type: Boolean,
            value: false,
        },
        rightText: {
            type: String,
            value: '',
        },
    },
    data: {
        metrics: (0, nav_1.getNavMetrics)(),
    },
    lifetimes: {
        attached() {
            this.setData({ metrics: (0, nav_1.getNavMetrics)() });
        },
    },
    methods: {
        handleBack() {
            const pages = getCurrentPages();
            if (pages.length > 1) {
                wx.navigateBack();
                return;
            }
            wx.reLaunch({ url: constants_1.PAGES.HOME });
        },
        handleRight() {
            this.triggerEvent('right');
        },
    },
});
