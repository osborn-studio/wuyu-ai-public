import { config } from '../config.ts';
import { effectiveRole } from '../permissions.ts';
import { avatarUrl } from '../../shared/profile.ts';
import { HttpError, now } from '../domain.ts';
import { all, one, run, transaction } from '../db.ts';
import type { Department } from '../../shared/types.ts';
let tokenCache: { value: string; expires: number } | null = null;
let tokenPending: Promise<string> | null = null;
export function dingtalkConfigured() { return !!(config.DINGTALK_CORP_ID && config.DINGTALK_APP_KEY && config.DINGTALK_APP_SECRET); }
async function jsonFetch(url: string, init: RequestInit = {}): Promise<any> {
  let res: globalThis.Response;
  try { res = await fetch(url, { ...init, signal: AbortSignal.timeout(20000) }); }
  catch { throw new HttpError(502, '钉钉接口连接失败或超时，请检查网络'); }
  let data: any;
  try { data = await res.json(); } catch { throw new HttpError(502, '钉钉接口返回了无效响应'); }
  if (!res.ok || (data.errcode && data.errcode !== 0)) {
    const code = data.errcode || data.code || res.status;
    const known: Record<string, string> = { '40009': '部门不存在或当前接口不支持此部门类型', '40089': '应用密钥无效', '40096': '应用不存在或 AppKey 无效', '40001': '应用凭证无效', '60011': '无权访问此成员或部门，请检查通讯录授权范围', '60020': '调用来源 IP 不在钉钉白名单中', '50002': '缺少接口权限，请在钉钉应用后台开通通讯录权限', '403': '权限不足，请检查钉钉应用权限' };
    throw new HttpError(502, `钉钉接口错误 ${code}：${known[String(code)] || '请检查应用凭证、通讯录权限和授权范围'}`);
  }
  return data;
}
export async function getAppToken() {
  if (!dingtalkConfigured()) throw new HttpError(503, '请先在 .env 中填写钉钉企业 ID、AppKey 和 AppSecret');
  if (tokenCache && tokenCache.expires > Date.now()) return tokenCache.value;
  if (tokenPending) return tokenPending;
  tokenPending = (async () => {
    const url = new URL('https://oapi.dingtalk.com/gettoken');
    url.searchParams.set('appkey', config.DINGTALK_APP_KEY); url.searchParams.set('appsecret', config.DINGTALK_APP_SECRET);
    const data = await jsonFetch(url.toString());
    if (!data.access_token) throw new HttpError(502, '钉钉未返回应用访问凭证');
    tokenCache = { value: data.access_token, expires: Date.now() + Math.max(60, (data.expires_in || 7200) - 300) * 1000 };
    return tokenCache.value;
  })();
  try { return await tokenPending; } finally { tokenPending = null; }
}
async function legacy(api: string, body: Record<string, unknown>, retry = true): Promise<any> {
  const token = await getAppToken();
  try {
    const data = await jsonFetch(`https://oapi.dingtalk.com${api}?access_token=${encodeURIComponent(token)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    return data.result ?? data;
  } catch (e) {
    if (retry && e instanceof Error && /40014|42001/.test(e.message)) { tokenCache = null; return legacy(api, body, false); }
    if (e instanceof HttpError) throw new HttpError(e.status, `${e.message}（${api}${body.dept_id !== undefined ? `，部门 ${body.dept_id}` : ''}）`);
    throw e;
  }
}
export async function probeDingtalk() {
  await getAppToken();
  const departments = await legacy('/topapi/v2/department/listsub', { dept_id: 1 });
  return { token: true, departmentAccess: true, rootChildCount: Array.isArray(departments) ? departments.length : 0 };
}
export async function fetchOrganization() {
  const skippedDepartments: { id: string; name: string; reason: string }[] = [];
  const departments: Department[] = [], users = new Map<string, { id: string; name: string; avatar: string; departmentIds: string[]; unionId: string | null }>();
  const root = await legacy('/topapi/v2/department/get', { dept_id: 1, language: 'zh_CN' });
  const queue = [{ id: '1', name: root.name || '企业组织', parentId: null as string | null }], seen = new Set<string>();
  while (queue.length) {
    const dept = queue.shift()!;
    if (seen.has(dept.id)) continue;
    if (seen.size >= 5000) throw new HttpError(502, '组织部门超过同步上限，请缩小应用通讯录授权范围');
    seen.add(dept.id); departments.push(dept);
    const children = await legacy('/topapi/v2/department/listsub', { dept_id: Number(dept.id), language: 'zh_CN' });
    if (!Array.isArray(children)) throw new HttpError(502, '钉钉部门列表格式异常');
    for (const child of children) {
      // 钉钉可能将家校通讯录（-7）等虚拟节点混入根列表；企业部门/成员接口不支持它们。
      const id = Number(child.dept_id);
      if (!Number.isSafeInteger(id)) throw new HttpError(502, '钉钉返回了无效的部门 ID');
      if (id <= 0) { skippedDepartments.push({ id: String(id), name: child.name, reason: '特殊通讯录节点，不属于企业员工部门 API 范围' }); continue; }
      queue.push({ id: String(id), name: child.name, parentId: dept.id });
    }
    let cursor = 0, hasMore = true;
    const cursors = new Set<number>();
    while (hasMore) {
      if (cursors.has(cursor)) throw new HttpError(502, '钉钉成员分页游标重复，同步已中止');
      cursors.add(cursor);
      const page = await legacy('/topapi/v2/user/list', { dept_id: Number(dept.id), cursor, size: 100, order_field: 'entry_asc', contain_access_limit: false, language: 'zh_CN' });
      if (!Array.isArray(page.list)) throw new HttpError(502, '钉钉成员列表格式异常');
      for (const u of page.list) {
        const previous = users.get(u.userid);
        users.set(u.userid, { id: u.userid, name: u.name, avatar: avatarUrl(u.avatar) || previous?.avatar || '', unionId: u.unionid || null, departmentIds: [...new Set([...(previous?.departmentIds || []), ...(u.dept_id_list || [dept.id]).map(String)])] });
      }
      hasMore = !!page.has_more; cursor = Number(page.next_cursor);
      if (hasMore && !Number.isFinite(cursor)) throw new HttpError(502, '钉钉成员分页游标无效');
    }
  }
  return { departments, users: [...users.values()], skippedDepartments };
}
let syncing = false;
export async function syncOrganization() {
  if (config.demo) throw new HttpError(409, '当前为独立演示库。请设置 DEMO_MODE=false 后连接企业通讯录');
  if (syncing) throw new HttpError(409, '组织同步正在进行中');
  syncing = true;
  try {
    const data = await fetchOrganization();
    if (!data.users.length || !data.departments.length) throw new HttpError(502, '钉钉返回空组织，保留现有通讯录。请检查应用通讯录授权范围');
    transaction(() => {
      run('DELETE FROM departments'); run('UPDATE users SET active=0');
      for (const d of data.departments) run('INSERT INTO departments(id,name,parent_id) VALUES(?,?,?)', d.id, d.name, d.parentId);
      for (const u of data.users) run(`INSERT INTO users(id,name,avatar,department_ids,role,active,union_id) VALUES(?,?,?,?,?,1,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,avatar=excluded.avatar,department_ids=excluded.department_ids,role=excluded.role,active=1,union_id=excluded.union_id`, u.id, u.name, u.avatar, JSON.stringify(u.departmentIds), effectiveRole(u.id), u.unionId);
      run('DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE active=0)');
      run('INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', 'org_synced_at', now());
      run('INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', 'org_sync_note', data.skippedDepartments.length ? `已排除 ${data.skippedDepartments.length} 个企业员工接口不支持的特殊通讯录节点：${data.skippedDepartments.map(d => d.name).join('、')}` : '');
    });
    return { departments: data.departments.length, users: data.users.length, skippedDepartments: data.skippedDepartments, syncedAt: now() };
  } finally { syncing = false; }
}
export async function exchangeLogin(code: string) {
  if (!dingtalkConfigured()) throw new HttpError(503, '请先配置钉钉企业 ID、AppKey 和 AppSecret');
  // JSAPI requestAuthCode 的一次性授权码必须由当前企业应用的 token 换取真实 userid。
  let identity: any;
  try { identity = await legacy('/topapi/v2/user/getuserinfo', { code }); }
  catch (e) {
    if (e instanceof HttpError && /40078|40029|40035|invalid.*code|invalid.*auth/i.test(e.message)) throw new HttpError(401, '钉钉免登授权码无效或已过期，请重新验证');
    throw e;
  }
  if (typeof identity.userid !== 'string' || !identity.userid) throw new HttpError(403, '钉钉未返回本企业有效成员身份');
  const detail = await legacy('/topapi/v2/user/get', { userid: identity.userid, language: 'zh_CN' });
  if (detail.userid !== identity.userid || !detail.name || detail.active === false) throw new HttpError(403, '该企业成员不可用或不在应用可见范围内');
  run(`INSERT INTO users(id,name,avatar,department_ids,role,active,union_id) VALUES(?,?,?,?,?,1,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,avatar=excluded.avatar,department_ids=excluded.department_ids,role=excluded.role,active=1,union_id=excluded.union_id`, detail.userid, detail.name, avatarUrl(detail.avatar), JSON.stringify((detail.dept_id_list || []).map(String)), effectiveRole(detail.userid), detail.unionid || identity.unionid || null);
  return detail.userid as string;
}
export async function notifyExam(examId: string) {
  if (config.demo) throw new HttpError(409, '演示模式不会发送钉钉工作通知');
  if (!/^\d+$/.test(config.DINGTALK_AGENT_ID)) throw new HttpError(503, '发送工作通知需要配置有效的 DINGTALK_AGENT_ID');
  const exam = one('SELECT * FROM exams WHERE id=?', examId);
  if (!exam || exam.status !== 'published') throw new HttpError(409, '仅已发布考试可发送通知');
  const users = all('SELECT a.user_id FROM exam_assignments a JOIN users u ON u.id=a.user_id WHERE a.exam_id=? AND u.active=1', examId).map(u => u.user_id);
  if (!users.length) throw new HttpError(409, '没有可接收通知的考生');
  const tasks: string[] = [];
  for (let i = 0; i < users.length; i += 100) {
    try {
      const result = await legacy('/topapi/message/corpconversation/asyncsend_v2', { agent_id: Number(config.DINGTALK_AGENT_ID), userid_list: users.slice(i, i + 100).join(','), to_all_user: false, msg: { msgtype: 'link', link: { messageUrl: `${config.APP_URL}/my-exams`, picUrl: '@lALPDfJ6V_FPDmvNAfTNAfQ', title: `考试邀请 · ${exam.title}`, text: `请于 ${new Date(exam.ends_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })} 前完成考试。点击进入知序。` } } });
      tasks.push(String(result.task_id));
    } catch (e) { throw new HttpError(502, `已有 ${Math.min(i, users.length)} 人的通知被钉钉接受，后续发送失败。${e instanceof Error ? e.message : ''} 请避免立即重复全量发送。`); }
  }
  return { accepted: users.length, taskIds: tasks, message: '钉钉已接受发送任务，实际送达以钉钉记录为准' };
}
