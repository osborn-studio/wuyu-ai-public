import { ArrowUpRight, FileCheck2 } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Badge } from './ui';
import { formatDate } from '../lib/api';
import type { MyExam } from '../../shared/types';
export function ExamHistory({ exams, returnTo = '/my-exams', label = '已完成的考试' }: { exams: MyExam[]; returnTo?: '/my-exams' | '/my-analysis'; label?: string }) {
  return <div className="exam-history-scroll learning-scroll" role="region" aria-label={label} tabIndex={0}>
    <ul className="exam-history-list">{exams.map(exam => <li className="exam-history-row" key={exam.id}>
      <span className="history-icon"><FileCheck2 size={20}/></span>
      <div className="history-title"><h3>{exam.title}</h3><p>{formatDate(exam.submittedAt)} 交卷{exam.autoSubmitted ? ' · 自动交卷' : ''}<span> · {exam.questionCount} 道题</span></p></div>
      <div className="history-score"><strong>{exam.score ?? '—'}</strong><span> / {exam.totalPoints} 分</span></div>
      <Badge tone={exam.score !== null && exam.score >= exam.passScore ? 'green' : 'red'}>{exam.score !== null && exam.score >= exam.passScore ? '已通过' : '未通过'}</Badge>
      {exam.attemptId && <Link className="history-action text-button" to={`/attempts/${exam.attemptId}`} state={{ returnTo }}>查看答卷<ArrowUpRight size={15}/></Link>}
    </li>)}</ul>
  </div>;
}
