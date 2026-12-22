import { useCallback, useEffect, useState } from 'react';
let csrfToken = '';
export function setCsrf(value: string) { csrfToken = value; }
export class ApiError extends Error { constructor(public status: number, message: string) { super(message); } }
export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${url}`, { ...init, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', ...(csrfToken ? { 'X-CSRF-Token': csrfToken } : {}), ...init?.headers } });
  const data = await res.json().catch(() => ({ error: '服务返回了无效响应' }));
  if (!res.ok) { if (res.status === 401 && !url.startsWith('/auth/')) window.dispatchEvent(new Event('session-expired')); if (res.status === 403 && !url.startsWith('/auth/')) window.dispatchEvent(new Event('permissions-changed')); throw new ApiError(res.status, data.error || '请求失败'); }
  return data as T;
}
export const post = <T,>(url: string, data: unknown = {}) => api<T>(url, { method: 'POST', body: JSON.stringify(data) });
export const put = <T,>(url: string, data: unknown) => api<T>(url, { method: 'PUT', body: JSON.stringify(data) });
export function useResource<T>(url: string, poll = 0) {
  const [data, setData] = useState<T | null>(null), [error, setError] = useState(''), [loading, setLoading] = useState(true), [revision, setRevision] = useState(0);
  const reload = useCallback(() => setRevision(n => n + 1), []);
  useEffect(() => {
    let active = true, timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try { const value = await api<T>(url); if (active) { setData(value); setError(''); } }
      catch (e) { if (active) setError(e instanceof Error ? e.message : '加载失败'); }
      finally { if (active) { setLoading(false); if (poll) timer = setTimeout(load, poll); } }
    };
    setLoading(true); void load();
    return () => { active = false; clearTimeout(timer); };
  }, [url, revision, poll]);
  return { data, error, loading, reload, setData };
}
export const formatDate = (value: string | null, withTime = true) => value ? new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', ...(withTime ? { hour: '2-digit', minute: '2-digit', hour12: false } : {}) }).format(new Date(value)) : '—';
export function examState(exam: { status: string; startsAt: string; endsAt: string }) { return exam.status === 'draft' ? '草稿' : exam.status === 'closed' || Date.parse(exam.endsAt) <= Date.now() ? '已结束' : Date.parse(exam.startsAt) > Date.now() ? '未开始' : '进行中'; }
export function localInputDate(value: string | number = Date.now()) { const d = new Date(value); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); }
