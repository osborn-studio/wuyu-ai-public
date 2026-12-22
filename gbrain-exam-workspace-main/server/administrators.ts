import { z } from 'zod';
import { config } from './config.ts';
import { all, one, run, transaction } from './db.ts';
import { HttpError, mapUser, now, requireRow, uid } from './domain.ts';
import { effectiveRole } from './permissions.ts';
import type { Administrator, AdministratorDirectory } from '../shared/types.ts';

const memberQuery = `SELECT u.*,g.id AS grant_id,g.granted_at,a.name AS granted_by_name FROM users u LEFT JOIN admin_grants g ON g.user_id=u.id LEFT JOIN users a ON a.id=g.granted_by`;
function member(row: NonNullable<ReturnType<typeof one>>): Administrator {
  return { ...mapUser(row), pageGrantId: row.grant_id || null, grantedAt: row.granted_at || null, grantedBy: row.granted_by_name || null };
}
export function administrators(): AdministratorDirectory {
  const members = all(memberQuery + ' ORDER BY u.name').map(member).filter(u => u.active || u.role === 'admin');
  return { members, departments: all('SELECT * FROM departments').map(d => ({ id: d.id, name: d.name, parentId: d.parent_id })), demo: config.demo };
}
const changeSchema = z.object({ enabled: z.boolean(), expectedGrantId: z.string().uuid().nullable() }).strict();
export function changePageGrant(actorId: string, userId: string, raw: unknown): Administrator {
  const change = changeSchema.parse(raw);
  return transaction(() => {
    const actor = one('SELECT * FROM users WHERE id=? AND active=1', actorId);
    if (!actor || effectiveRole(actorId) !== 'admin') throw new HttpError(403, '管理员权限已变更，请刷新身份后重试');
    const user = requireRow(one('SELECT * FROM users WHERE id=?', userId), '成员不存在，请先同步通讯录');
    if (change.enabled && !user.active) throw new HttpError(409, '该成员已停用，不能添加管理员授权');
    const existing = one('SELECT * FROM admin_grants WHERE user_id=?', userId);
    if ((existing?.id || null) !== change.expectedGrantId) throw new HttpError(409, '该成员的页面授权已变更，请刷新名单后重试');
    if (!!existing !== change.enabled) {
      const time = now(), grantId = existing?.id || uid();
      if (change.enabled) run('INSERT INTO admin_grants(user_id,id,granted_by,granted_at) VALUES(?,?,?,?)', userId, grantId, actorId, time);
      else run('DELETE FROM admin_grants WHERE user_id=?', userId);
      run('UPDATE users SET role=? WHERE id=?', effectiveRole(userId), userId);
      run('INSERT INTO admin_grant_events(id,user_id,actor_id,action,grant_id,created_at) VALUES(?,?,?,?,?,?)', uid(), userId, actorId, change.enabled ? 'grant' : 'revoke', grantId, time);
    }
    return member(requireRow(one(memberQuery + ' WHERE u.id=?', userId)));
  });
}
