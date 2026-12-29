/** 定时任务只读接口（M6：对齐网页版只读列表/运行记录，写接口未放行不封装） */
import { request } from '../utils/request';

export interface ScheduleItem {
  id: string;
  name: string;
  project_id: string;
  project_name?: string;
  employee_id?: string | null;
  employee_name?: string;
  prompt?: string;
  cron: string;
  cron_text?: string;
  timezone?: string;
  enabled: boolean;
  next_run_at?: string | null;
  last_run_at?: string | null;
  last_status?: string | null;
  last_error?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface ScheduleRun {
  id: string;
  schedule_id: string;
  session_id?: string;
  status: string;
  started_at?: string;
  finished_at?: string | null;
  error?: string | null;
}

export function listSchedules(): Promise<{ items: ScheduleItem[] }> {
  return request<{ items: ScheduleItem[] }>('/api/schedules');
}

export function listScheduleRuns(scheduleId: string): Promise<{ items: ScheduleRun[] }> {
  return request<{ items: ScheduleRun[] }>(
    `/api/schedules/${encodeURIComponent(scheduleId)}/runs`,
  );
}
