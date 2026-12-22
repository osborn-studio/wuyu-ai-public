import { useState } from 'react';
import { ArrowRight, BookOpen, CalendarDays, ChartNoAxesCombined, CheckCheck, ChevronDown, Clock3, Play } from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';
import { Badge, Confirm, Empty, ErrorBox, PageHeading, Spinner } from '../components/ui';
import { ExamHistory } from '../components/ExamHistory';
import { formatDate, post, useResource } from '../lib/api';
import { groupMyExams } from '../../shared/learning';
import type { Attempt, MyExam } from '../../shared/types';
import './learning.css';
export default function MyExams() {
  const { data, loading, error, reload } = useResource<MyExam[]>('/my-exams', 15000);
  const [tab, setTab] = useState<'active' | 'upcoming'>('active'), [start, setStart] = useState<MyExam | null>(null), navigate = useNavigate();
  const groups = groupMyExams(data || []), list = groups[tab];
  return <>
    <PageHeading title="我的考试"><Link className="button" to="/my-analysis"><ChartNoAxesCombined size={16}/>考试分析<ArrowRight size={15}/></Link></PageHeading>
    {error && <ErrorBox message={error} retry={reload}/>}
    {loading && !data ? <Spinner/> : data && <>
      <section className="learning-section" aria-label="待完成考试">
        <div className="learning-section-heading"><div className="exam-status-tabs" role="group" aria-label="筛选待完成考试">
          <button className={tab === 'active' ? 'active' : ''} aria-pressed={tab === 'active'} onClick={() => setTab('active')}>进行中 <span>{groups.active.length}</span></button>
          <button className={tab === 'upcoming' ? 'active' : ''} aria-pressed={tab === 'upcoming'} onClick={() => setTab('upcoming')}>未开始 <span>{groups.upcoming.length}</span></button>
        </div></div>
        {!list.length ? <div className="panel learning-empty"><Empty title={tab === 'active' ? '暂无进行中的考试' : '暂无待开考安排'} action={tab === 'active' && groups.upcoming.length > 0 ? <button className="button small" onClick={() => setTab('upcoming')}>查看 {groups.upcoming.length} 场未开始考试<ArrowRight size={14}/></button> : undefined}/></div> : <div className="exam-card-strip learning-scroll" role="region" aria-label={tab === 'active' ? '进行中的考试' : '未开始的考试'} tabIndex={0} key={tab}>
          {list.map(exam => { const ongoing = exam.attemptStatus === 'in_progress', available = tab === 'active'; return <article className={`panel student-exam-card ${ongoing ? 'exam-in-progress' : ''}`} key={exam.id}>
            <div className="student-exam-top"><span className="student-exam-icon"><BookOpen size={23}/></span><Badge tone={ongoing ? 'green' : available ? 'amber' : 'neutral'}>{ongoing ? '答题中' : available ? '待参加' : '未开始'}</Badge></div>
            <h2>{exam.title}</h2><div className="exam-meta"><span>{exam.questionCount} 道题</span><span>{exam.totalPoints} 分</span><span><Clock3 size={14}/>{exam.durationMinutes} 分钟</span></div>
            <div className="student-exam-dates"><span><CalendarDays size={15}/>开始 {formatDate(exam.startsAt)}</span><span><Clock3 size={15}/>{ongoing ? '交卷截止' : '考试截止'} {formatDate(ongoing ? exam.deadlineAt : exam.endsAt)}</span></div>
            <div className="student-rules"><CheckCheck size={15}/>及格线 {exam.passScore} 分 · 仅一次机会</div>
            <div className="student-exam-action">{ongoing ? <Link className="button primary full-width" to={`/attempts/${exam.attemptId}`}>继续答题<ArrowRight size={16}/></Link> : <button className="button primary full-width" disabled={!available} onClick={() => setStart(exam)}>{available ? <><Play size={15}/>开始考试</> : '考试尚未开始'}</button>}</div>
          </article>; })}
        </div>}
      </section>
      <section className="panel completed-exams" aria-labelledby="completed-heading"><div className="learning-section-heading"><div><h2 id="completed-heading">已完成 <span className="section-count">{groups.completed.length}</span></h2></div><Link className="text-button" to="/my-analysis">查看分析<ArrowRight size={14}/></Link></div>
        {groups.completed.length ? <ExamHistory exams={groups.completed}/> : <Empty title="暂无已完成考试"/>}
      </section>
      {groups.missed.length > 0 && <details className="panel missed-exams"><summary><span>已结束 · 未参加 <span className="section-count">{groups.missed.length}</span></span><ChevronDown size={17}/></summary><div className="exam-history-scroll learning-scroll" role="region" aria-label="已结束但未参加的考试" tabIndex={0}><ul className="missed-list">{groups.missed.map(exam => <li key={exam.id}><div><h3>{exam.title}</h3><p>截止 {formatDate(exam.endsAt)}</p></div><Badge>未参加</Badge></li>)}</ul></div></details>}
    </>}
    {start && <Confirm title="确认开始考试？" confirmText="开始计时并答题" onClose={() => setStart(null)} onConfirm={async () => { const attempt = await post<Attempt>(`/my-exams/${start.id}/start`); navigate(`/attempts/${attempt.id}`); }}><p><strong>{start.title}</strong></p><p>共 {start.questionCount} 道题，总分 {start.totalPoints} 分，及格线 {start.passScore} 分。开始后计时 {start.durationMinutes} 分钟，每场考试仅有一次机会。</p><p>刷新页面不影响计时；到达答题时限或整场考试截止时间后，将按已保存答案自动交卷。多选题必须全部选对才得分。</p></Confirm>}
  </>;
}
