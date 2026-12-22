import { z } from 'zod';
const optionSchema = z.object({ id: z.string().regex(/^[A-H]$/), text: z.string().trim().min(1).max(2000) });
export const questionSchema = z.object({
  id: z.string().min(1).max(80), type: z.enum(['single', 'multiple']), stem: z.string().trim().min(1).max(5000),
  options: z.array(optionSchema).min(2).max(8), correctAnswers: z.array(z.string()).min(1).max(8),
  explanation: z.string().max(5000), points: z.number().int().min(1).max(100), source: z.string().max(2000),
}).superRefine((q, ctx) => {
  const ids = q.options.map(o => o.id);
  if (new Set(ids).size !== ids.length) ctx.addIssue({ code: 'custom', message: '选项标识不能重复' });
  if (new Set(q.correctAnswers).size !== q.correctAnswers.length || q.correctAnswers.some(id => !ids.includes(id))) ctx.addIssue({ code: 'custom', message: '正确答案必须是有效且不重复的选项' });
  if (q.type === 'single' && q.correctAnswers.length !== 1) ctx.addIssue({ code: 'custom', message: '单选题必须有且仅有一个正确答案' });
  if (q.type === 'multiple' && q.correctAnswers.length < 2) ctx.addIssue({ code: 'custom', message: '多选题至少需要两个正确答案' });
});
export const paperSchema = z.object({ title: z.string().trim().min(2).max(120), description: z.string().max(2000), questions: z.array(questionSchema).min(1).max(100) }).superRefine((p, ctx) => {
  if (new Set(p.questions.map(q => q.id)).size !== p.questions.length) ctx.addIssue({ code: 'custom', message: '题目 ID 不能重复' });
});
export const generationSchema = z.object({
  topic: z.string().trim().min(2).max(200), instructions: z.string().max(4000).default(''),
  singleCount: z.number().int().min(0).max(50), multipleCount: z.number().int().min(0).max(50),
  pointsPerQuestion: z.number().int().min(1).max(100).default(5), difficulty: z.enum(['基础', '适中', '进阶']).default('适中'),
}).refine(d => d.singleCount + d.multipleCount > 0 && d.singleCount + d.multipleCount <= 50, '题目总数应为 1–50 道');
export const examSchema = z.object({
  title: z.string().trim().min(2).max(120), templateId: z.string().min(1),
  durationMinutes: z.number().int().min(1).max(480), passScore: z.number().int().min(1),
  startsAt: z.iso.datetime({ offset: true }), endsAt: z.iso.datetime({ offset: true }),
  reviewPolicy: z.enum(['after_close', 'immediate']).default('after_close'),
  userIds: z.array(z.string().min(1)).max(10000), departmentIds: z.array(z.string()).max(1000).default([]),
}).refine(d => new Date(d.endsAt) > new Date(d.startsAt), '考试结束时间必须晚于开始时间');
export const answersSchema = z.record(z.string(), z.array(z.string().max(10)).max(8));
