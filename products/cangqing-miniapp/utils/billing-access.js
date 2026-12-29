"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.getCachedBillingAccess = getCachedBillingAccess;
exports.probeBillingAccess = probeBillingAccess;
/** 计费可用性探测（M5）：后端 off/未开通/接口不可用时隐藏积分/会员/签到入口，不影响对话主链路。 */
const billing_1 = require("../api/billing");
let lastAccess = { available: false, mode: 'unknown' };
function getCachedBillingAccess() {
    return lastAccess;
}
/** 探测计费是否可用（少量轻量请求，不抛错）。 */
async function probeBillingAccess() {
    try {
        const res = await (0, billing_1.getBillingBalance)();
        if (res && res.enabled) {
            lastAccess = { available: true, mode: String(res.billing_mode || 'enforce'), balance: res };
            return lastAccess;
        }
        lastAccess = { available: false, mode: String((res && res.billing_mode) || 'off'), balance: res };
        return lastAccess;
    }
    catch (error) {
        lastAccess = { available: false, mode: 'unavailable' };
        return lastAccess;
    }
}
