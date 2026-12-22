import express from 'express';
import helmet from 'helmet';
import cookieParser from 'cookie-parser';
import { rateLimit } from 'express-rate-limit';
import fs from 'node:fs';
import path from 'node:path';
import { ZodError, z } from 'zod';
import { config } from './config.ts';
import { all, one, run, transaction } from './db.ts';
import { HttpError, attemptView, csvCell, examQuery, finalizeAttempt, getExam, getTemplate, listTemplates, mapExam, mapUser, now, ownedAttempt, report, requireRow, saveAnswers, saveExam, saveTemplate, settleExpired, startAttempt } from './domain.ts';
import { admin, auth, checkOrigin, cookieOptions, createSession, csrf, hash, randomToken } from './security.ts';
import { dingtalkConfigured, exchangeLogin, notifyExam, probeDingtalk, syncOrganization } from './integrations/dingtalk.ts';
import { administrators, changePageGrant } from './administrators.ts';
import { enqueueGeneration, inspectCodex, listJobs, mapJob } from './integrations/codex.ts';
export function createApp() {
  const app = express();
  app.disable('x-powered-by');
  if (config.TRUST_PROXY === '1') app.set('trust proxy', 1);
  app.use(helmet({ contentSecurityPolicy: config.NODE_ENV === 'production' ? { directives: { defaultSrc: ["'self'"], scriptSrc: ["'self'", 'https://g.alicdn.com/dingding/dingtalk-jsapi/'], styleSrc: ["'self'", "'unsafe-inline'"], imgSrc: ["'self'", 'data:', 'https:'], connectSrc: ["'self'"], frameAncestors: ["'none'"], upgradeInsecureRequests: config.secure ? [] : null } } : false, crossOriginEmbedderPolicy: false, strictTransportSecurity: config.secure ? undefined : false }));
  app.use(express.json({ limit: '2mb' }), cookieParser(), checkOrigin);
  app.use('/api', (_req, res, next) => { res.setHeader('Cache-Control', 'no-store'); next(); });
  app.get('/api/health', (_req, res) => res.json({ ok: true }));
  app.get('/api/config', (_req, res) => res.json({ demo: config.demo, dingtalkEnabled: dingtalkConfigured() && !config.demo, corpId: config.demo ? '' : config.DINGTALK_CORP_ID, loginMode: 'dingtalk-jsapi' }));
  app.use('/api/auth', rateLimit({ windowMs: 10 * 60000, limit: 80, skip: req => req.method === 'GET' && req.path === '/me', standardHeaders: 'draft-8', legacyHeaders: false, message: { error: '登录请求过于频繁，请稍后再试' } }));
  app.get('/api/auth/demo-users', (_req, res) => { if (!config.demo) throw new HttpError(404, '演示登录未开启'); res.json(all('SELECT * FROM users WHERE active=1').map(mapUser)); });
  app.post('/api/auth/demo', (req, res) => {
    if (!config.demo) throw new HttpError(404, '演示登录未开启');
    const data = z.object({ userId: z.string() }).parse(req.body);
    const user = requireRow(one('SELECT * FROM users WHERE id=? AND active=1', data.userId), '演示用户不存在');
    if (!user.id.startsWith('demo-')) throw new HttpError(403, '只允许使用演示用户');
    createSession(res, user.id); res.json({ user: mapUser(user) });
  });
  const loginCookie = { ...cookieOptions, path: '/api/auth/dingtalk' };
  app.get('/api/auth/dingtalk/context', (_req, res) => {
    if (config.demo) throw new HttpError(409, '演示模式请使用演示身份登录');
    if (!dingtalkConfigured()) throw new HttpError(503, '请先配置钉钉应用凭据');
    const loginToken = randomToken();
    run('DELETE FROM login_challenges WHERE expires_at<=?', now());
    run('INSERT INTO login_challenges(token_hash,expires_at) VALUES(?,?)', hash(loginToken), new Date(Date.now() + 10 * 60000).toISOString());
    res.cookie('zx_ding_login', loginToken, { ...loginCookie, maxAge: 10 * 60000 });
    res.json({ corpId: config.DINGTALK_CORP_ID, loginToken });
  });
  app.post('/api/auth/dingtalk', async (req, res) => {
    if (config.demo) throw new HttpError(409, '演示模式请使用演示身份登录');
    const { code, loginToken } = z.object({ code: z.string().trim().min(1).max(2048), loginToken: z.string().regex(/^[a-f0-9]{64}$/) }).parse(req.body);
    if (loginToken !== req.cookies.zx_ding_login) throw new HttpError(403, '登录校验不匹配，请重新验证');
    const consumed = run('DELETE FROM login_challenges WHERE token_hash=? AND expires_at>?', hash(loginToken), now());
    res.clearCookie('zx_ding_login', loginCookie);
    if (!consumed.changes) throw new HttpError(403, '登录校验已过期或已使用，请重新验证');
    const id = await exchangeLogin(code);
    if (typeof req.cookies.zx_session === 'string') run('DELETE FROM sessions WHERE token_hash=?', hash(req.cookies.zx_session));
    createSession(res, id);
    res.json({ user: mapUser(requireRow(one('SELECT * FROM users WHERE id=?', id))) });
  });
  app.use('/api', auth, csrf);
  app.get('/api/auth/me', (req, res) => res.json({ user: req.user, csrfToken: req.csrf, demo: config.demo }));
  app.post('/api/auth/logout', (req, res) => { run('DELETE FROM sessions WHERE token_hash=?', hash(req.cookies.zx_session)); res.clearCookie('zx_session', cookieOptions); res.json({ ok: true }); });
  app.get('/api/my-exams', (req, res) => {
    settleExpired();
    const exams = all(examQuery + ` WHERE e.status!='draft' AND EXISTS(SELECT 1 FROM exam_assignments x WHERE x.exam_id=e.id AND x.user_id=?) ORDER BY e.created_at DESC`, req.user!.id).map(row => {
      const a = one('SELECT * FROM attempts WHERE exam_id=? AND user_id=?', row.id, req.user!.id);
      return { ...mapExam(row), attemptId: a?.id || null, attemptStatus: a?.submitted_at ? 'submitted' : a ? 'in_progress' : 'not_started', score: a?.score ?? null, deadlineAt: a?.deadline_at || null, submittedAt: a?.submitted_at || null, autoSubmitted: !!a?.auto_submitted, serverTime: now() };
    });
    res.json(exams);
  });
  app.post('/api/my-exams/:id/start', (req, res) => { const id = startAttempt(String(req.params.id), req.user!.id); res.json(attemptView(id, req.user!)); });
  app.get('/api/attempts/:id', (req, res) => res.json(attemptView(String(req.params.id), req.user!)));
  app.put('/api/attempts/:id/answers', (req, res) => res.json(saveAnswers(String(req.params.id), req.user!, req.body.answers, false)));
  app.post('/api/attempts/:id/submit', (req, res) => res.json(saveAnswers(String(req.params.id), req.user!, req.body.answers, true)));
  app.use('/api', admin);
  app.get('/api/dashboard', (_req, res) => {
    settleExpired();
    const templates = listTemplates(), exams = all(examQuery + ' ORDER BY e.created_at DESC').map(mapExam), visible = exams.filter(e => e.status !== 'draft');
    const assigned = visible.reduce((n, e) => n + e.assignedCount, 0), submitted = visible.reduce((n, e) => n + e.submittedCount, 0);
    const trend = Array.from({ length: 7 }, (_, i) => { const day = new Date(); day.setHours(0, 0, 0, 0); day.setDate(day.getDate() - (6 - i)); const end = new Date(day.getTime() + 86400000); return { label: `${day.getMonth() + 1}/${day.getDate()}`, count: one('SELECT COUNT(*) AS n FROM attempts WHERE submitted_at>=? AND submitted_at<?', day.toISOString(), end.toISOString())!.n }; });
    res.json({ templates: templates.length, published: visible.filter(e => e.status === 'published' && Date.parse(e.endsAt) > Date.now()).length, participants: assigned, completionRate: assigned ? Math.round(submitted / assigned * 100) : 0, trend, exams: exams.slice(0, 5), recentTemplates: templates.slice(0, 3) });
  });
  app.get('/api/templates', (_req, res) => res.json(listTemplates()));
  app.get('/api/templates/:id', (req, res) => res.json(getTemplate(String(req.params.id))));
  app.post('/api/templates', (req, res) => res.status(201).json(saveTemplate(req.body, req.user!.id)));
  app.put('/api/templates/:id', (req, res) => { const data = z.object({ paper: z.unknown(), baseVersion: z.number().int().min(1) }).parse(req.body); res.json(saveTemplate(data.paper, req.user!.id, 'manual', '', String(req.params.id), data.baseVersion)); });
  app.get('/api/generations', (_req, res) => res.json(listJobs()));
  app.get('/api/generations/:id', (req, res) => res.json(mapJob(requireRow(one('SELECT * FROM generation_jobs WHERE id=?', req.params.id)))));
  app.post('/api/generations', rateLimit({ windowMs: 3600000, limit: 20, standardHeaders: 'draft-8', legacyHeaders: false, message: { error: '每小时最多创建 20 个生成任务' } }), (req, res) => res.status(202).json(enqueueGeneration(req.body, req.user!.id)));
  app.get('/api/administrators', (_req, res) => res.json(administrators()));
  app.put('/api/administrators/:userId/page-grant', (req, res) => res.json(changePageGrant(req.user!.id, String(req.params.userId), req.body)));
  app.get('/api/org', (_req, res) => res.json({ departments: all('SELECT * FROM departments').map(d => ({ id: d.id, name: d.name, parentId: d.parent_id })), users: all('SELECT * FROM users WHERE active=1 ORDER BY name').map(mapUser), syncedAt: one("SELECT value FROM metadata WHERE key='org_synced_at'")?.value || null, syncNote: one("SELECT value FROM metadata WHERE key='org_sync_note'")?.value || '', demo: config.demo }));
  app.post('/api/org/sync', async (_req, res) => res.json(await syncOrganization()));
  app.get('/api/integrations', async (_req, res) => res.json({ codex: await inspectCodex(), dingtalk: { configured: dingtalkConfigured(), notificationConfigured: !!config.DINGTALK_AGENT_ID, loginMode: 'dingtalk-jsapi', adminCount: all('SELECT * FROM users WHERE active=1').map(mapUser).filter(u => u.role === 'admin').length, configuredAdminCount: config.adminIds.length, pageAdminCount: one('SELECT COUNT(*) AS n FROM admin_grants')!.n }, demo: config.demo }));
  app.post('/api/integrations/dingtalk/check', async (_req, res) => res.json(await probeDingtalk()));
  app.get('/api/exams', (_req, res) => { settleExpired(); res.json(all(examQuery + ' ORDER BY e.created_at DESC').map(mapExam)); });
  app.get('/api/exams/:id', (req, res) => { const id = String(req.params.id); res.json({ ...getExam(id), userIds: all('SELECT user_id FROM exam_assignments WHERE exam_id=?', id).map(r => r.user_id) }); });
  app.post('/api/exams', (req, res) => res.status(201).json(saveExam(req.body, req.user!.id)));
  app.put('/api/exams/:id', (req, res) => res.json(saveExam(req.body, req.user!.id, String(req.params.id))));
  app.post('/api/exams/:id/publish', (req, res) => {
    const id = String(req.params.id), exam = getExam(id);
    if (exam.status !== 'draft') throw new HttpError(409, '只有草稿可以发布');
    if (Date.parse(exam.endsAt) <= Date.now()) throw new HttpError(400, '考试结束时间已过，请先调整时间');
    if (!one('SELECT 1 FROM exam_assignments a JOIN users u ON u.id=a.user_id WHERE a.exam_id=? AND u.active=1', id)) throw new HttpError(400, '没有有效考生，请更新考试名单');
    run("UPDATE exams SET status='published' WHERE id=?", id); res.json(getExam(id));
  });
  app.post('/api/exams/:id/close', (req, res) => {
    const id = String(req.params.id), exam = getExam(id);
    if (exam.status !== 'published') throw new HttpError(409, '当前考试不能结束');
    transaction(() => { run("UPDATE exams SET status='closed' WHERE id=?", id); for (const a of all('SELECT * FROM attempts WHERE exam_id=? AND submitted_at IS NULL', id)) finalizeAttempt(a, true); });
    res.json(getExam(id));
  });
  app.post('/api/exams/:id/notify', async (req, res) => res.json(await notifyExam(String(req.params.id))));
  app.get('/api/exams/:id/results', (req, res) => res.json(report(String(req.params.id))));
  app.get('/api/exams/:id/results.csv', (req, res) => {
    const data = report(String(req.params.id));
    const rows: unknown[][] = [['姓名', '用户 ID', '部门', '状态', '得分', '总分', '是否及格', '开始时间', '交卷时间', '自动交卷']];
    for (const r of data.results) rows.push([r.name, r.userId, r.department, ({ not_started: '未参加', in_progress: '答题中', submitted: '已交卷' })[r.status], r.score, data.exam.totalPoints, r.score === null ? '' : r.score >= data.exam.passScore ? '是' : '否', r.startedAt, r.submittedAt, r.autoSubmitted ? '是' : '否']);
    res.setHeader('Content-Type', 'text/csv; charset=utf-8'); res.setHeader('Content-Disposition', `attachment; filename="exam-results.csv"; filename*=UTF-8''${encodeURIComponent(data.exam.title + '-成绩.csv')}`); res.send('\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n'));
  });
  app.use('/api', (_req, _res, next) => next(new HttpError(404, '接口不存在')));
  const dist = path.join(config.root, 'dist');
  if (fs.existsSync(dist)) { app.use(express.static(dist)); app.get('/{*path}', (_req, res) => res.sendFile(path.join(dist, 'index.html'))); }
  app.use((error: any, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    if (error instanceof ZodError) return res.status(400).json({ error: error.issues.map(i => `${i.path.join('.')}: ${i.message}`).slice(0, 5).join('；') });
    if (error instanceof HttpError) return res.status(error.status).json({ error: error.message });
    if (error?.type === 'entity.too.large') return res.status(413).json({ error: '提交内容过大' });
    if (error instanceof SyntaxError && 'body' in error) return res.status(400).json({ error: '请求 JSON 格式无效' });
    console.error('[api] internal error:', error?.code || error?.name || 'unknown');
    return res.status(500).json({ error: '服务暂时异常，请稍后重试' });
  });
  return app;
}
