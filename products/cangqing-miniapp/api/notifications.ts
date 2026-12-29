/** 消息中心：公告与个人通知（B4 统一通知服务；与网页端共用已读状态） */
import { request } from '../utils/request';

export interface AnnouncementItem {
  id?: string;
  announcement_id: string;
  title: string;
  body: string;
  content_format?: 'markdown' | 'plain';
  level: 'info' | 'notice' | 'warning';
  clients?: string[];
  pinned: boolean;
  popup_enabled: boolean;
  start_at?: string | null;
  end_at?: string | null;
  published_at?: string | null;
  is_read: boolean;
  read_at?: string | null;
}

export interface NotificationItem {
  notification_id: string;
  type: string;
  title: string;
  body: string;
  content_format?: 'markdown' | 'plain';
  level: string;
  link?: string;
  related_ref?: string;
  mandatory?: boolean;
  is_read: boolean;
  read_at?: string | null;
  created_at: string;
  expires_at?: string | null;
}

export interface UnreadCountResponse {
  notifications_unread: number;
  announcements_unread: number;
  total_unread: number;
}

export interface PagedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  unread_count?: number;
}

export function listAnnouncements(
  page = 1,
  pageSize = 20,
  client: 'web' | 'miniapp' = 'miniapp',
): Promise<PagedResponse<AnnouncementItem>> {
  return request<PagedResponse<AnnouncementItem>>(
    `/api/announcements?client=${client}&page=${page}&page_size=${pageSize}`,
  );
}

export function getAnnouncement(
  announcementId: string,
  client: 'web' | 'miniapp' = 'miniapp',
): Promise<AnnouncementItem> {
  return request<AnnouncementItem>(
    `/api/announcements/${encodeURIComponent(announcementId)}?client=${client}`,
  );
}

export function getPopupAnnouncement(
  client: 'web' | 'miniapp' = 'miniapp',
): Promise<AnnouncementItem | null> {
  return request<AnnouncementItem | null>(`/api/announcements/popup?client=${client}`);
}

export function readAnnouncement(
  announcementId: string,
  client: 'web' | 'miniapp' = 'miniapp',
): Promise<{ read_at: string }> {
  return request<{ read_at: string }>(
    `/api/announcements/${encodeURIComponent(announcementId)}/read?client=${client}`,
    { method: 'POST' },
  );
}

export function readAllAnnouncements(
  client: 'web' | 'miniapp' = 'miniapp',
): Promise<{ updated_count: number }> {
  return request<{ updated_count: number }>(`/api/announcements/read-all?client=${client}`, {
    method: 'POST',
  });
}

export function listNotifications(
  status: 'unread' | 'all' = 'all',
  page = 1,
  pageSize = 20,
): Promise<PagedResponse<NotificationItem>> {
  return request<PagedResponse<NotificationItem>>(
    `/api/notifications?status=${status}&page=${page}&page_size=${pageSize}`,
  );
}

export function getNotification(notificationId: string): Promise<NotificationItem> {
  return request<NotificationItem>(`/api/notifications/${encodeURIComponent(notificationId)}`);
}

export function readNotification(notificationId: string): Promise<{ read_at: string }> {
  return request<{ read_at: string }>(
    `/api/notifications/${encodeURIComponent(notificationId)}/read`,
    { method: 'POST' },
  );
}

export function readAllNotifications(): Promise<{ updated_count: number }> {
  return request<{ updated_count: number }>('/api/notifications/read-all', { method: 'POST' });
}

export function getUnreadCount(
  client: 'web' | 'miniapp' = 'miniapp',
): Promise<UnreadCountResponse> {
  return request<UnreadCountResponse>(`/api/notifications/unread-count?client=${client}`);
}
