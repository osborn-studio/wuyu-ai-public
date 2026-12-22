import { config } from './config.ts';
import { all, one, run, transaction } from './db.ts';
import type { AdminSources, Role } from '../shared/types.ts';

export function configuredAdmin(userId: string) {
  // Demonstration accounts never inherit real enterprise environment grants.
  return config.demo ? userId === 'demo-admin' : config.adminIds.includes(userId);
}
export function adminSources(userId: string): AdminSources {
  return { config: configuredAdmin(userId), page: !!one('SELECT 1 FROM admin_grants WHERE user_id=?', userId) };
}
export function effectiveRole(userId: string): Role {
  const sources = adminSources(userId);
  return sources.config || sources.page ? 'admin' : 'employee';
}
export function refreshUserRoles() {
  transaction(() => {
    for (const user of all('SELECT id,role FROM users')) {
      const role = effectiveRole(user.id);
      if (role !== user.role) run('UPDATE users SET role=? WHERE id=?', role, user.id);
    }
  });
}
