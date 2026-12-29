/** 通用 API 类型（M0/M4） */
export interface ApiErrorPayload {
  detail?: string | Array<{ msg?: string; message?: string }> | { code?: string; message?: string; detail?: string };
  message?: string;
  code?: string;
}

export interface UserInfo {
  user_id?: string;
  username?: string;
  display_name?: string;
  role?: string;

  mobile?: string;
  email?: string;
  grade?: string;
  grade_label?: string;
  grade_bound?: boolean;
  masked_phone?: string;
  phone_bound?: boolean;
  password_usable?: boolean;
  wechat_bound?: boolean;
  wechat_identity_count?: number;
  deletion_pending?: boolean;
  deletion_requested_at?: string | null;
  deletion_effective_at?: string | null;
  account_status?: string;
}

export interface AuthMeResponse {
  auth_enabled: boolean;
  authenticated: boolean;
  user: UserInfo | null;
  needs_grade?: boolean;
}
