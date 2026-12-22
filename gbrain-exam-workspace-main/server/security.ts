import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import type { Request, Response, NextFunction } from 'express';
import { config } from './config.ts';
import { one, run } from './db.ts';
import { HttpError, mapUser } from './domain.ts';
import type { User } from '../shared/types.ts';
declare global { namespace Express { interface Request { user?: User; csrf?: string; } } }
export const hash = (s: string) => createHash('sha256').update(s).digest('hex');
export const randomToken = () => randomBytes(32).toString('hex');
export const cookieOptions = { httpOnly: true, sameSite: 'lax' as const, secure: config.secure, path: '/' };
export function createSession(res: Response, userId: string) {
  const token = randomToken(), csrf = randomToken(), expires = new Date(Date.now() + 12 * 3600000);
  run('DELETE FROM sessions WHERE expires_at<=?', new Date().toISOString());
  run('INSERT INTO sessions(token_hash,user_id,csrf,expires_at) VALUES(?,?,?,?)', hash(token), userId, csrf, expires.toISOString());
  res.cookie('zx_session', token, { ...cookieOptions, expires });
}
export function auth(req: Request, _res: Response, next: NextFunction) {
  const token = req.cookies?.zx_session;
  if (typeof token !== 'string') return next(new HttpError(401, '请先登录'));
  const row = one('SELECT u.*,s.csrf FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>? AND u.active=1', hash(token), new Date().toISOString());
  if (!row) return next(new HttpError(401, '登录已过期，请重新登录'));
  req.user = mapUser(row); req.csrf = row.csrf;
  next();
}
export function admin(req: Request, _res: Response, next: NextFunction) { if (req.user?.role !== 'admin') return next(new HttpError(403, '此操作需要管理员权限')); next(); }
export function checkOrigin(req: Request, _res: Response, next: NextFunction) {
  if (['GET', 'HEAD', 'OPTIONS'].includes(req.method)) return next();
  const origin = req.headers.origin;
  if (origin && origin !== new URL(config.APP_URL).origin) return next(new HttpError(403, '请求来源不受信任，请检查 APP_URL 配置'));
  if (req.headers['sec-fetch-site'] === 'cross-site') return next(new HttpError(403, '拒绝跨站请求'));
  next();
}
export function csrf(req: Request, _res: Response, next: NextFunction) {
  if (['GET', 'HEAD', 'OPTIONS'].includes(req.method)) return next();
  const token = req.headers['x-csrf-token'];
  const received = typeof token === 'string' ? Buffer.from(token) : null;
  const expected = Buffer.from(req.csrf || '');
  if (!received || !expected.length || received.length !== expected.length || !timingSafeEqual(received, expected)) return next(new HttpError(403, '安全校验失败，请刷新页面后重试'));
  next();
}
