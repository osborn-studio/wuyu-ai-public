import { randomUUID } from 'node:crypto';
import { z } from 'zod';
import { adminSources } from './permissions.ts';
import { avatarUrl } from '../shared/profile.ts';
import { all, one, run, transaction, type Row } from './db.ts';
import { paperSchema, answersSchema, examSchema } from '../shared/validation.ts';
import type { Question, Paper, User, Exam, TemplateSummary, Attempt, Grade } from '../shared/types.ts';
export class HttpError extends Error { constructor(public status: number, message: string) { super(message); } }
export const now = () => new Date().toISOString();
export const uid = () => randomUUID();
export function requireRow(row: Row | undefined, message = '记录不存在'): Row { if (!row) throw new HttpError(404, message); return row; }
export function mapUser(row: Row): User {
  const sources = adminSources(row.id);
  return { id: row.id, name: row.name, avatar: avatarUrl(row.avatar), departmentIds: JSON.parse(row.department_ids), role: sources.config || sources.page ? 'admin' : 'employee', active: !!row.active, adminSources: sources };
}
export function sumPoints(questions: Question[]) { return questions.reduce((n, q) => n + q.points, 0); }
export function grade(questions: Question[], answers: Record<string, string[]>): { score: number; correctCount: number; grades: Grade[] } {
  const grades = questions.map(q => {
    const selected = [...new Set(answers[q.id] || [])].sort();
    const correct = selected.length === q.correctAnswers.length && selected.every(id => q.correctAnswers.includes(id));
    return { questionId: q.id, selected, correctAnswers: q.correctAnswers, correct, earned: correct ? q.points : 0, points: q.points, explanation: q.explanation, source: q.source };
  });
  return { score: grades.reduce((n, g) => n + g.earned, 0), correctCount: grades.filter(g => g.correct).length, grades };
}
export function validateAnswers(questions: Question[], raw: unknown) {
  const answers = answersSchema.parse(raw);
  for (const [id, selected] of Object.entries(answers)) {
    const q = questions.find(q => q.id === id);
    if (!q || selected.some(o => !q.options.some(v => v.id === o)) || new Set(selected).size !== selected.length || (q.type === 'single' && selected.length > 1)) throw new HttpError(400, '答案中包含无效题目或选项');
  }
  return answers;
}
export function saveTemplate(raw: unknown, userId: string, source = 'manual', prompt = '', templateId?: string, baseVersion?: number) {
  const paper = paperSchema.parse(raw);
  return transaction(() => {
    const time = now(), id = templateId || uid(), versionId = uid();
    let version = 1;
    if (templateId) {
      requireRow(one('SELECT * FROM templates WHERE id=?', id));
      const previous = one('SELECT MAX(version) AS v FROM template_versions WHERE template_id=?', id)!.v as number;
      if (baseVersion !== previous) throw new HttpError(409, '模板已有新版本，请刷新后再编辑');
      version = previous + 1;
    } else run('INSERT INTO templates(id,title,description,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?)', id, paper.title, paper.description, userId, time, time);
    run('INSERT INTO template_versions(id,template_id,version,data_json,source,prompt,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)', versionId, id, version, JSON.stringify(paper), source, prompt, userId, time);
    run('UPDATE templates SET title=?,description=?,current_version_id=?,updated_at=? WHERE id=?', paper.title, paper.description, versionId, time, id);
    return getTemplate(id);
  });
}
const templateQuery = `SELECT t.*,v.version,v.data_json,v.source FROM templates t JOIN template_versions v ON v.id=t.current_version_id`;
export function mapTemplate(row: Row): TemplateSummary {
  const paper: Paper = JSON.parse(row.data_json);
  return { id: row.id, title: row.title, description: row.description, version: row.version, versionId: row.current_version_id, questionCount: paper.questions.length, totalPoints: sumPoints(paper.questions), source: row.source, createdAt: row.created_at, updatedAt: row.updated_at };
}
export function listTemplates() { return all(templateQuery + ' ORDER BY t.updated_at DESC').map(mapTemplate); }
export function getTemplate(id: string) {
  const row = requireRow(one(templateQuery + ' WHERE t.id=?', id));
  return { ...mapTemplate(row), paper: JSON.parse(row.data_json) as Paper, versions: all('SELECT * FROM template_versions WHERE template_id=? ORDER BY version DESC', id).map(v => ({ id: v.id, version: v.version, source: v.source, prompt: v.prompt, createdAt: v.created_at, paper: JSON.parse(v.data_json) as Paper })) };
}
export const examQuery = `SELECT e.*,v.version AS template_version,(SELECT COUNT(*) FROM exam_assignments a WHERE a.exam_id=e.id) AS assigned_count,(SELECT COUNT(*) FROM attempts a WHERE a.exam_id=e.id AND a.submitted_at IS NOT NULL) AS submitted_count FROM exams e JOIN template_versions v ON v.id=e.template_version_id`;
export function mapExam(row: Row): Exam {
  const questions: Question[] = JSON.parse(row.questions_json);
  return { id: row.id, title: row.title, templateId: row.template_id, templateVersion: row.template_version, durationMinutes: row.duration_minutes, passScore: row.pass_score, totalPoints: sumPoints(questions), questionCount: questions.length, startsAt: row.starts_at, endsAt: row.ends_at, status: row.status, reviewPolicy: row.review_policy, assignedCount: row.assigned_count, submittedCount: row.submitted_count, createdAt: row.created_at };
}
export function getExam(id: string) { return mapExam(requireRow(one(examQuery + ' WHERE e.id=?', id))); }
export function expandRecipients(userIds: string[], departmentIds: string[]) {
  const departments = all('SELECT * FROM departments'), known = new Set(departments.map(d => d.id));
  if (departmentIds.some(id => !known.has(id))) throw new HttpError(400, '选择的部门已不存在，请刷新组织架构');
  const selected = new Set(departmentIds);
  let changed = true;
  while (changed) { changed = false; for (const d of departments) if (selected.has(d.parent_id) && !selected.has(d.id)) { selected.add(d.id); changed = true; } }
  const users = all('SELECT * FROM users WHERE active=1'), ids = new Set(userIds);
  if (userIds.some(id => !users.some(u => u.id === id))) throw new HttpError(400, '选择的人员已停用或不存在');
  for (const user of users) if ((JSON.parse(user.department_ids) as string[]).some(id => selected.has(id))) ids.add(user.id);
  if (!ids.size) throw new HttpError(400, '请至少指定一名考生');
  return [...ids];
}
export function saveExam(raw: unknown, creator: string, id?: string) {
  const data = examSchema.parse(raw);
  return transaction(() => {
    if (id && requireRow(one('SELECT * FROM exams WHERE id=?', id)).status !== 'draft') throw new HttpError(409, '只有草稿可以修改');
    const template = getTemplate(data.templateId), recipients = expandRecipients(data.userIds, data.departmentIds);
    if (data.passScore > template.totalPoints) throw new HttpError(400, '及格分不能超过总分');
    if (new Date(data.endsAt).getTime() <= Date.now()) throw new HttpError(400, '考试结束时间必须在未来');
    const examId = id || uid(), created = now();
    const params = [data.title, data.templateId, template.versionId, JSON.stringify(template.paper.questions), data.durationMinutes, data.passScore, new Date(data.startsAt).toISOString(), new Date(data.endsAt).toISOString(), data.reviewPolicy];
    if (id) run('UPDATE exams SET title=?,template_id=?,template_version_id=?,questions_json=?,duration_minutes=?,pass_score=?,starts_at=?,ends_at=?,review_policy=? WHERE id=?', ...params, id);
    else run(`INSERT INTO exams(title,template_id,template_version_id,questions_json,duration_minutes,pass_score,starts_at,ends_at,review_policy,id,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,'draft',?,?)`, ...params, examId, creator, created);
    run('DELETE FROM exam_assignments WHERE exam_id=?', examId);
    for (const userId of recipients) run('INSERT INTO exam_assignments(exam_id,user_id,assigned_at) VALUES(?,?,?)', examId, userId, created);
    return getExam(examId);
  });
}
export function finalizeAttempt(attempt: Row, auto = false) {
  if (attempt.submitted_at) return attempt;
  const exam = requireRow(one('SELECT * FROM exams WHERE id=?', attempt.exam_id));
  const result = grade(JSON.parse(exam.questions_json), JSON.parse(attempt.answers_json));
  run('UPDATE attempts SET submitted_at=?,score=?,correct_count=?,graded_json=?,auto_submitted=? WHERE id=? AND submitted_at IS NULL', now(), result.score, result.correctCount, JSON.stringify(result.grades), auto ? 1 : 0, attempt.id);
  return requireRow(one('SELECT * FROM attempts WHERE id=?', attempt.id));
}
export function settleExpired() {
  transaction(() => { for (const a of all(`SELECT a.* FROM attempts a JOIN exams e ON e.id=a.exam_id WHERE a.submitted_at IS NULL AND (a.deadline_at<=? OR e.status='closed')`, now())) finalizeAttempt(a, true); });
}
export function startAttempt(examId: string, userId: string) {
  return transaction(() => {
    const exam = requireRow(one('SELECT * FROM exams WHERE id=?', examId));
    if (!one('SELECT 1 FROM exam_assignments WHERE exam_id=? AND user_id=?', examId, userId)) throw new HttpError(403, '你不在本场考试的指定名单中');
    const existing = one('SELECT * FROM attempts WHERE exam_id=? AND user_id=?', examId, userId);
    if (existing) return existing.id as string;
    const time = Date.now();
    if (exam.status !== 'published' || time < Date.parse(exam.starts_at) || time >= Date.parse(exam.ends_at)) throw new HttpError(409, '当前不在可参加考试的时间范围内');
    const id = uid(), deadline = new Date(Math.min(time + exam.duration_minutes * 60000, Date.parse(exam.ends_at))).toISOString();
    run('INSERT INTO attempts(id,exam_id,user_id,started_at,deadline_at) VALUES(?,?,?,?,?)', id, examId, userId, new Date(time).toISOString(), deadline);
    return id;
  });
}
export function ownedAttempt(id: string, user: User) {
  const row = requireRow(one('SELECT * FROM attempts WHERE id=?', id));
  if (user.role !== 'admin' && row.user_id !== user.id) throw new HttpError(403, '无权访问他人的答卷');
  return row;
}
export function attemptView(id: string, user: User): Attempt {
  let attempt = ownedAttempt(id, user);
  const exam = requireRow(one('SELECT * FROM exams WHERE id=?', attempt.exam_id));
  if (!attempt.submitted_at && (Date.parse(attempt.deadline_at) <= Date.now() || exam.status === 'closed')) attempt = finalizeAttempt(attempt, true);
  const questions: Question[] = JSON.parse(exam.questions_json);
  const review = !!attempt.submitted_at && (user.role === 'admin' || exam.review_policy === 'immediate' || exam.status === 'closed' || Date.parse(exam.ends_at) <= Date.now());
  return { id: attempt.id, examId: exam.id, title: exam.title, status: attempt.submitted_at ? 'submitted' : 'in_progress', questions: questions.map(({ correctAnswers, explanation, source, ...q }) => q), answers: JSON.parse(attempt.answers_json), startedAt: attempt.started_at, deadlineAt: attempt.deadline_at, submittedAt: attempt.submitted_at, score: attempt.score, totalPoints: sumPoints(questions), passScore: exam.pass_score, autoSubmitted: !!attempt.auto_submitted, grades: review ? JSON.parse(attempt.graded_json) : null, reviewAvailable: review, serverTime: now() };
}
export function saveAnswers(id: string, user: User, raw: unknown, submit: boolean) {
  return transaction(() => {
    let attempt = ownedAttempt(id, user);
    if (attempt.user_id !== user.id) throw new HttpError(403, '不能替其他考生答题');
    const exam = requireRow(one('SELECT * FROM exams WHERE id=?', attempt.exam_id));
    if (attempt.submitted_at) return attemptView(id, user);
    if (Date.parse(attempt.deadline_at) <= Date.now() || exam.status === 'closed') {
      finalizeAttempt(attempt, true);
      return attemptView(id, user);
    }
    const answers = validateAnswers(JSON.parse(exam.questions_json), raw);
    run('UPDATE attempts SET answers_json=? WHERE id=?', JSON.stringify(answers), id);
    if (submit) finalizeAttempt(requireRow(one('SELECT * FROM attempts WHERE id=?', id)));
    return attemptView(id, user);
  });
}
export function report(examId: string) {
  settleExpired();
  const exam = getExam(examId), departments = new Map(all('SELECT * FROM departments').map(d => [d.id, d.name]));
  const rows = all(`SELECT u.*,a.id AS attempt_id,a.started_at,a.submitted_at,a.score,a.auto_submitted,a.graded_json FROM exam_assignments x JOIN users u ON u.id=x.user_id LEFT JOIN attempts a ON a.user_id=x.user_id AND a.exam_id=x.exam_id WHERE x.exam_id=? ORDER BY a.submitted_at DESC,u.name`, examId);
  const submitted = rows.filter(r => r.submitted_at), questions: Question[] = JSON.parse(one('SELECT questions_json FROM exams WHERE id=?', examId)!.questions_json);
  return { exam, results: rows.map(r => ({ userId: r.id, name: r.name, avatar: avatarUrl(r.avatar), department: (JSON.parse(r.department_ids) as string[]).map(id => departments.get(id)).filter(Boolean).join(' / '), attemptId: r.attempt_id, status: r.submitted_at ? 'submitted' : r.attempt_id ? 'in_progress' : 'not_started', score: r.score, startedAt: r.started_at, submittedAt: r.submitted_at, autoSubmitted: !!r.auto_submitted })), summary: { assigned: rows.length, submitted: submitted.length, average: submitted.length ? Math.round(submitted.reduce((n, r) => n + r.score, 0) / submitted.length * 10) / 10 : 0, passRate: submitted.length ? Math.round(submitted.filter(r => r.score >= exam.passScore).length / submitted.length * 100) : 0 }, questions: questions.map(q => { const correctCount = submitted.filter(r => (JSON.parse(r.graded_json) as Grade[]).some(g => g.questionId === q.id && g.correct)).length; return { id: q.id, stem: q.stem, correctCount, total: submitted.length, correctRate: submitted.length ? Math.round(correctCount / submitted.length * 100) : 0 }; }) };
}
export function csvCell(value: unknown) {
  let text = String(value ?? '');
  if (/^[\s]*[=+\-@\t\r]/.test(text)) text = "'" + text;
  return '"' + text.replaceAll('"', '""') + '"';
}
