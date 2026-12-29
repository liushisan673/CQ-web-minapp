"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.listSchedules = listSchedules;
exports.listScheduleRuns = listScheduleRuns;
/** 定时任务只读接口（M6：对齐网页版只读列表/运行记录，写接口未放行不封装） */
const request_1 = require("../utils/request");
function listSchedules() {
    return (0, request_1.request)('/api/schedules');
}
function listScheduleRuns(scheduleId) {
    return (0, request_1.request)(`/api/schedules/${encodeURIComponent(scheduleId)}/runs`);
}
