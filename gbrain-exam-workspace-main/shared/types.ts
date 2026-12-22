export type Role = 'admin' | 'employee';
export type QuestionType = 'single' | 'multiple';
export interface Option { id: string; text: string }
export interface Question { id: string; type: QuestionType; stem: string; options: Option[]; correctAnswers: string[]; explanation: string; points: number; source: string }
export type PublicQuestion = Omit<Question, 'correctAnswers' | 'explanation' | 'source'>;
export interface Paper { title: string; description: string; questions: Question[] }
export interface AdminSources { config: boolean; page: boolean }
export interface User { id: string; name: string; avatar: string; departmentIds: string[]; role: Role; active: boolean; adminSources: AdminSources }
export interface Administrator extends User { pageGrantId: string | null; grantedAt: string | null; grantedBy: string | null }
export interface AdministratorDirectory { members: Administrator[]; departments: Department[]; demo: boolean }
export function userRoleLabel(user: User) { return user.adminSources?.config ? '超级管理员' : user.role === 'admin' ? '管理员' : '考生'; }
export interface Department { id: string; name: string; parentId: string | null }
export interface TemplateSummary { id: string; title: string; description: string; version: number; versionId: string; questionCount: number; totalPoints: number; source: string; createdAt: string; updatedAt: string }
export interface TemplateVersion { id: string; version: number; source: string; prompt: string; createdAt: string; paper: Paper }
export interface TemplateDetail extends TemplateSummary { paper: Paper; versions: TemplateVersion[] }
export interface GenerationRequest { topic: string; instructions: string; singleCount: number; multipleCount: number; pointsPerQuestion: number; difficulty: '基础' | '适中' | '进阶' }
export interface GenerationJob { id: string; status: 'queued' | 'running' | 'succeeded' | 'failed'; progress: string; error: string | null; templateId: string | null; request: GenerationRequest; evidence: { server: string; tool: string }[]; createdAt: string; updatedAt: string }
export interface Exam { id: string; title: string; templateId: string; templateVersion: number; durationMinutes: number; passScore: number; totalPoints: number; questionCount: number; startsAt: string; endsAt: string; status: 'draft' | 'published' | 'closed'; reviewPolicy: 'after_close' | 'immediate'; assignedCount: number; submittedCount: number; createdAt: string; userIds?: string[] }
export interface MyExam extends Exam { attemptId: string | null; attemptStatus: 'not_started' | 'in_progress' | 'submitted'; score: number | null; deadlineAt: string | null; submittedAt: string | null; autoSubmitted: boolean; serverTime: string }
export interface Grade { questionId: string; selected: string[]; correctAnswers: string[]; correct: boolean; earned: number; points: number; explanation: string; source: string }
export interface Attempt { id: string; examId: string; title: string; status: 'in_progress' | 'submitted'; questions: PublicQuestion[]; answers: Record<string, string[]>; startedAt: string; deadlineAt: string; submittedAt: string | null; score: number | null; totalPoints: number; passScore: number; autoSubmitted: boolean; grades: Grade[] | null; reviewAvailable: boolean; serverTime: string }
export interface ExamResult { userId: string; name: string; avatar: string; department: string; attemptId: string | null; status: 'not_started' | 'in_progress' | 'submitted'; score: number | null; startedAt: string | null; submittedAt: string | null; autoSubmitted: boolean }
export interface ResultReport { exam: Exam; results: ExamResult[]; summary: { assigned: number; submitted: number; average: number; passRate: number }; questions: { id: string; stem: string; correctCount: number; total: number; correctRate: number }[] }
export interface Dashboard { templates: number; published: number; participants: number; completionRate: number; trend: { label: string; count: number }[]; exams: Exam[]; recentTemplates: TemplateSummary[] }
