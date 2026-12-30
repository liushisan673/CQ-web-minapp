"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.RUN_STATUS_MAP = exports.USAGE_EVENT_MAP = exports.LOT_SOURCE_MAP = exports.TX_TYPE_MAP = exports.AXIS_STATUS_MAP = exports.REVIEW_STATUS_MAP = exports.REFUND_STATUS_MAP = exports.ORDER_STATUS_MAP = void 0;
exports.mapLabel = mapLabel;
/** 计费状态中文映射集中入口（M5，展示口径以服务端返回为准，未知值原样展示）。 */
exports.ORDER_STATUS_MAP = {
    created: '待支付',
    pending_payment: '待支付',
    paid: '支付成功，积分到账中',
    fulfilled: '已到账',
    closed: '已关闭',
    partially_refunded: '部分退款',
    refunded: '已退款',
};
exports.REFUND_STATUS_MAP = {
    pending_review: '待审核',
    approved: '已通过待执行',
    processing: '处理中',
    pending_confirm: '结果待确认',
    reclaim_failed: '积分回收失败',
    rejected: '已驳回',
    cancelled: '已取消',
    expired: '已超期关闭',
    completed: '已完成',
    failed: '失败',
};
exports.REVIEW_STATUS_MAP = {
    pending: '待审核',
    approved: '审核通过',
    rejected: '审核拒绝',
};
exports.AXIS_STATUS_MAP = {
    pending: '待处理',
    processing: '处理中',
    unknown: '结果待确认',
    succeeded: '成功',
    skipped: '已跳过',
    failed: '失败',
};
exports.TX_TYPE_MAP = {
    GRANT: '发放',
    DEDUCT: '扣除',
    RESERVE: '预扣',
    RELEASE: '释放预扣',
    SETTLE: '消费结算',
    REFUND_FREEZE: '退款冻结',
    REFUND_UNFREEZE: '退款解冻',
    REFUND_RECLAIM: '退款回收',
};
exports.LOT_SOURCE_MAP = {
    PACKAGE: '套餐基础积分',
    PACKAGE_GIFT: '套餐赠送积分',
    CHECKIN: '每日签到',
    REGISTER: '注册赠送',
    ADJUST_GRANT: '运营发放',
    ADJUST_COMPENSATION: '运营补偿',
    TEST: '测试',
};
exports.USAGE_EVENT_MAP = {
    MODEL: '模型调用',
    TOOL: '工具调用',
    RESOURCE: '资源使用',
};
exports.RUN_STATUS_MAP = {
    created: '已创建',
    active: '进行中',
    waiting_approval: '等待审批',
    quota_exhausted: '额度不足',
    closing: '结算中',
    settling: '结算中',
    settled: '已结算',
    released: '已释放',
    expired: '已过期',
};
function mapLabel(map, value, fallback = '—') {
    if (!value) {
        return fallback;
    }
    return map[value] || value;
}
