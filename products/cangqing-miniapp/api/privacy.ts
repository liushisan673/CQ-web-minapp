/** 隐私协议当前版本与接受记录（B9-1 / migration 075） */
import { request } from '../utils/request';

export interface PrivacyDocument {
  doc_id?: string;
  doc_type: string;
  version: string;
  title: string;
  content: string;
  content_format?: string;
  effective_at: string;
  published_at?: string | null;
}

export interface PrivacyConsent {
  consent_id: string;
  doc_type: string;
  doc_version: string;
  client_type: string;
  accepted_at: string;
  action: string;
}

export const PRIVACY_DOC_TYPES = [
  { type: 'privacy_policy', label: '隐私政策' },
  { type: 'user_agreement', label: '用户服务协议' },
  { type: 'third_party_services', label: '第三方服务说明' },
  { type: 'personal_info_collection_list', label: '个人信息收集清单' },
] as const;

export const DEVICE_NOTICE_TYPE = 'device_info_notice';

export function getCurrentDocument(docType: string): Promise<{ document: PrivacyDocument }> {
  return request<{ document: PrivacyDocument }>(
    `/api/privacy/documents/${encodeURIComponent(docType)}/current`,
    { withAuth: false },
  );
}

export function acceptConsent(
  docType: string,
  docVersion: string,
  clientType: 'web' | 'miniapp' = 'miniapp',
): Promise<{ detail: string; duplicate?: boolean; consent: PrivacyConsent }> {
  return request<{ detail: string; duplicate?: boolean; consent: PrivacyConsent }>(
    '/api/privacy/consents',
    {
      method: 'POST',
      data: { doc_type: docType, doc_version: docVersion, client_type: clientType },
    },
  );
}

export function listConsents(docType?: string): Promise<{ items: PrivacyConsent[] }> {
  const query = docType ? `?doc_type=${encodeURIComponent(docType)}` : '';
  return request<{ items: PrivacyConsent[] }>(`/api/privacy/consents${query}`);
}
