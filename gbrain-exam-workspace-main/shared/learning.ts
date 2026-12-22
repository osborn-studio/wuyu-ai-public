import type { MyExam } from './types.ts';

export type LearningPeriod = 7 | 30 | 90;
export function learningTime(exams: MyExam[]): number {
  const time = Date.parse(exams[0]?.serverTime || '');
  return Number.isFinite(time) ? time : Date.now();
}
export function groupMyExams(exams: MyExam[], time = learningTime(exams)) {
  const groups: Record<'active' | 'upcoming' | 'completed' | 'missed', MyExam[]> = { active: [], upcoming: [], completed: [], missed: [] };
  for (const exam of exams) {
    if (exam.status === 'draft') continue;
    if (exam.attemptStatus === 'submitted') groups.completed.push(exam);
    else if (exam.status === 'closed' || Date.parse(exam.endsAt) <= time) groups.missed.push(exam);
    else if (Date.parse(exam.startsAt) > time) groups.upcoming.push(exam);
    else groups.active.push(exam);
  }
  groups.active.sort((a, b) => Number(b.attemptStatus === 'in_progress') - Number(a.attemptStatus === 'in_progress') || Date.parse(a.deadlineAt || a.endsAt) - Date.parse(b.deadlineAt || b.endsAt));
  groups.upcoming.sort((a, b) => Date.parse(a.startsAt) - Date.parse(b.startsAt));
  groups.completed.sort((a, b) => Date.parse(b.submittedAt || b.endsAt) - Date.parse(a.submittedAt || a.endsAt));
  groups.missed.sort((a, b) => Date.parse(b.endsAt) - Date.parse(a.endsAt));
  return groups;
}
const round = (value: number) => Math.round(value * 10) / 10;
export function scoreRate(exam: MyExam): number { return exam.score !== null && exam.totalPoints > 0 ? round(exam.score / exam.totalPoints * 100) : 0; }
export function learningReport(exams: MyExam[], days: LearningPeriod, time = learningTime(exams)) {
  const since = time - days * 86400000;
  const completed = groupMyExams(exams, time).completed.filter(exam => {
    const submitted = Date.parse(exam.submittedAt || '');
    return exam.score !== null && exam.totalPoints > 0 && submitted >= since && submitted <= time;
  });
  const count = completed.length, passed = completed.filter(exam => exam.score! >= exam.passScore).length;
  return {
    completed, trend: completed.slice(0, 12).reverse(),
    summary: {
      count, passed,
      averageRate: count ? round(completed.reduce((total, exam) => total + exam.score! / exam.totalPoints * 100, 0) / count) : null,
      passRate: count ? round(passed / count * 100) : null,
      bestRate: count ? Math.max(...completed.map(scoreRate)) : null,
    },
  };
}
