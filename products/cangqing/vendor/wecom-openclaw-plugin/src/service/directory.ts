import { ServiceError } from "./errors.js";

/**
 * 企业微信通讯录只读能力契约（P0：姓名 → userid）。
 *
 * 与智能表格/文档一致：真实实现通过 ToolDeps.directory 注入，未注入时显式失败。
 * 只读，不创建/修改通讯录；手机号与邮箱在服务端脱敏后再返回。
 */

export type DirectoryUser = {
  userid: string;
  name: string;
  department_ids: number[];
};

export type DirectoryUserDetail = DirectoryUser & {
  mobile?: string;
  email?: string;
  position?: string;
  status?: number;
  alias?: string;
};

export type DirectoryDepartment = {
  id: number;
  name: string;
  parent_id: number;
  order?: number;
};

export type DirectoryTag = {
  id: number;
  name: string;
};

export interface DirectoryClient {
  /** 按姓名 / userid 模糊搜索；query 为空时返回前 limit 个成员 */
  searchUsers(query: string, limit: number, departmentId?: number): Promise<DirectoryUser[]>;
  getUser(userid: string): Promise<DirectoryUserDetail>;
  listDepartments(): Promise<DirectoryDepartment[]>;
  listTags(): Promise<DirectoryTag[]>;
}

export class UnavailableDirectoryClient implements DirectoryClient {
  async searchUsers(): Promise<DirectoryUser[]> {
    throw unavailable();
  }

  async getUser(): Promise<DirectoryUserDetail> {
    throw unavailable();
  }

  async listDepartments(): Promise<DirectoryDepartment[]> {
    throw unavailable();
  }

  async listTags(): Promise<DirectoryTag[]> {
    throw unavailable();
  }
}

export function createUnavailableDirectoryClient(): DirectoryClient {
  return new UnavailableDirectoryClient();
}

function unavailable(): ServiceError {
  return new ServiceError(
    "DIRECTORY_UNAVAILABLE",
    "通讯录能力未启用；需要企业 corpId + 应用 Secret，并在企微后台为应用开通通讯录读取权限",
  );
}

/** 手机号脱敏：138****5678 */
export function maskMobile(value: string): string {
  const digits = String(value || "").trim();
  if (digits.length < 7) return digits ? "***" : "";
  return `${digits.slice(0, 3)}****${digits.slice(-4)}`;
}

/** 邮箱脱敏：f***@example.com */
export function maskEmail(value: string): string {
  const email = String(value || "").trim();
  const at = email.indexOf("@");
  if (at <= 0) return email ? "***" : "";
  return `${email.slice(0, 1)}***${email.slice(at)}`;
}
