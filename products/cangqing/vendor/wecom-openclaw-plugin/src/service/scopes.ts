/**
 * 调用方能力范围（scope）清单与通配符展开。
 *
 * `WECOM_SERVICE_CALLERS` 的 `scopes` 支持用 `"*"` 一次性授予全部能力，
 * 避免每新增一个业务域都要同步修改环境变量。展开在配置加载/令牌校验时完成，
 * 后续鉴权仍按具体 scope 精确判断，不会把通配符带进运行期。
 */

export const ALL_SCOPES = [
  "message.send",
  "message.push",
  "media.read",
  "media.write",
  "directory.read",
  "directory.write",
  "smartsheet.read",
  "smartsheet.write",
  "doc.read",
  "doc.write",
  "email.read",
  "email.write",
  "schedule.read",
  "schedule.write",
  "meeting.read",
  "meeting.write",
  "meetingroom.read",
  "meetingroom.write",
  "todo.read",
  "todo.write",
  "approval.read",
  "approval.write",
  "checkin.read",
  "checkin.write",
  "report.read",
  "hr.read",
  "hr.write",
  "kf.manage",
  "admin.manage",
  "action.read",
  "audit.read",
  "identity.act_as",
] as const;

export type Scope = (typeof ALL_SCOPES)[number];

/** scope 的中文说明，用于向导/控制台展示，鉴权逻辑不依赖它 */
export const SCOPE_LABELS: Record<Scope, string> = {
  "message.send": "发送应用消息",
  "message.push": "推送机器人消息",
  "media.read": "读取媒体文件",
  "media.write": "上传媒体文件",
  "directory.read": "读取通讯录",
  "directory.write": "写入通讯录",
  "smartsheet.read": "读取智能表格",
  "smartsheet.write": "写入智能表格",
  "doc.read": "读取文档",
  "doc.write": "编辑文档",
  "email.read": "读取邮件",
  "email.write": "收发邮件",
  "schedule.read": "读取日程",
  "schedule.write": "管理日程",
  "meeting.read": "读取会议",
  "meeting.write": "预约/管理会议",
  "meetingroom.read": "查询会议室",
  "meetingroom.write": "预订会议室",
  "todo.read": "读取待办",
  "todo.write": "管理待办",
  "approval.read": "读取审批",
  "approval.write": "提交/处理审批",
  "checkin.read": "读取打卡",
  "checkin.write": "打卡操作",
  "report.read": "读取汇报",
  "hr.read": "读取人事",
  "hr.write": "写入人事",
  "kf.manage": "管理微信客服",
  "admin.manage": "管理本服务配置",
  "action.read": "查询操作记录",
  "audit.read": "查询审计日志",
  "identity.act_as": "以成员身份操作",
};

const SCOPE_GROUP_LABELS: Record<string, string> = {
  message: "消息",
  media: "媒体",
  directory: "通讯录",
  smartsheet: "智能表格",
  doc: "文档",
  email: "邮件",
  schedule: "日程",
  meeting: "会议",
  meetingroom: "会议",
  todo: "待办",
  approval: "审批",
  checkin: "打卡",
  report: "汇报",
  hr: "人事",
  kf: "微信客服",
  admin: "服务管理",
  action: "操作记录",
  audit: "审计",
  identity: "身份代理",
};

export type ScopeCatalogItem = { id: Scope; label: string; group: string };

/** 给前端展示用的能力清单：按 scope 前缀分组，顺序与 ALL_SCOPES 一致 */
export function scopeCatalog(): ScopeCatalogItem[] {
  return ALL_SCOPES.map((id) => ({
    id,
    label: SCOPE_LABELS[id],
    group: SCOPE_GROUP_LABELS[id.split(".")[0]] ?? "其他",
  }));
}

export const WILDCARD_SCOPE = "*";

/** 展开通配符并去重，保持首次出现的顺序 */
export function expandScopes(scopes: readonly string[]): string[] {
  const result = new Set<string>();
  for (const item of scopes) {
    const scope = item.trim();
    if (!scope) continue;
    if (scope === WILDCARD_SCOPE) {
      for (const known of ALL_SCOPES) result.add(known);
      continue;
    }
    result.add(scope);
  }
  return [...result];
}
