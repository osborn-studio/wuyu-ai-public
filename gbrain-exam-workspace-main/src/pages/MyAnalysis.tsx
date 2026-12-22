import { useState } from 'react';
import { ArrowLeft, ArrowUpRight, Award, BarChart3, CheckCircle2, Target, TrendingUp } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Badge, Empty, ErrorBox, PageHeading, SectionTitle, Spinner } from '../components/ui';
import { ExamHistory } from '../components/ExamHistory';
import { formatDate, useResource } from '../lib/api';
import { learningReport, scoreRate, type LearningPeriod } from '../../shared/learning';
import type { MyExam } from '../../shared/types';
import './learning.css';

function ScoreTrend({ exams }: { exams: MyExam[] }) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = exams.find(exam => exam.id === selectedId) || exams[exams.length - 1];
  return <>
    <div className="score-trend-scroll learning-scroll" role="region" aria-label="最近考试得分率趋势" tabIndex={0}>
      <div className="score-trend-chart"><div className="trend-axis" aria-hidden="true"><span>100%</span><span>50%</span><span>0%</span></div><div className="trend-columns">
        {exams.map((exam, index) => { const rate = scoreRate(exam); return <button key={exam.id} className={`trend-column ${exam.id === selected.id ? 'selected' : ''}`} aria-label={`${exam.title}，得分率 ${rate}%，${exam.score} / ${exam.totalPoints} 分`} aria-pressed={exam.id === selected.id} onClick={() => setSelectedId(exam.id)} onFocus={() => setSelectedId(exam.id)}>
          <span className="trend-value">{rate}%</span><span className="trend-meter"><span className={`trend-fill ${exam.score! >= exam.passScore ? 'passed' : 'failed'}`} style={{ height: `${rate}%` }}/></span><span className="trend-date">{formatDate(exam.submittedAt, false)}</span><span className="trend-number">{String(index + 1).padStart(2, '0')}</span>
        </button>; })}
      </div></div>
    </div>
    <div className="trend-detail" aria-live="polite"><div><strong>{selected.title}</strong><p>{formatDate(selected.submittedAt)} 交卷 · {selected.score} / {selected.totalPoints} 分 · 及格线 {selected.passScore} 分</p></div><Badge tone={selected.score! >= selected.passScore ? 'green' : 'red'}>{selected.score! >= selected.passScore ? '已通过' : '未通过'}</Badge><Link className="text-button" to={`/attempts/${selected.attemptId}`} state={{ returnTo: '/my-analysis' }}>查看答卷<ArrowUpRight size={15}/></Link></div>
  </>;
}
export default function MyAnalysis() {
  const { data, loading, error, reload } = useResource<MyExam[]>('/my-exams', 15000), [days, setDays] = useState<LearningPeriod>(30);
  const report = learningReport(data || [], days), summary = report.summary;
  const metrics = [
    { label: '已完成考试', value: summary.count, unit: '场', note: `最近 ${days} 天交卷`, icon: CheckCircle2 },
    { label: '平均得分率', value: summary.averageRate, unit: '%', note: '每场得分率的平均值', icon: TrendingUp },
    { label: '考试通过率', value: summary.passRate, unit: '%', note: `${summary.passed} 场通过 / ${summary.count} 场已完成`, icon: Target },
    { label: '最高得分率', value: summary.bestRate, unit: '%', note: '', icon: Award },
  ];
  return <>
    <PageHeading title="考试分析"><div className="period-picker" role="group" aria-label="统计时间范围">{([7, 30, 90] as const).map(period => <button key={period} className={days === period ? 'active' : ''} aria-pressed={days === period} onClick={() => setDays(period)}>近 {period} 天</button>)}</div></PageHeading>
    {error && <ErrorBox message={error} retry={reload}/>}
    {loading && !data ? <Spinner/> : data && <>
      <div className="metrics-grid learning-metrics">{metrics.map(({ label, value, unit, note, icon: Icon }) => <div className="metric-card" key={label}><div className="metric-label">{label}<Icon size={18}/></div><div className="metric-number">{value ?? '—'}{value !== null && <small>{unit}</small>}</div>{note && <p>{note}</p>}</div>)}</div>
      <p className="learning-report-note">仅统计已交卷考试（含自动交卷）。得分率 = 得分 ÷ 满分。</p>
      {report.completed.length ? <>
        <section className="panel learning-trend"><SectionTitle title="最近考试表现" subtitle="最近 12 场，按交卷时间排序" action={<BarChart3 size={20}/>}/><ScoreTrend exams={report.trend}/></section>
        <section className="panel learning-results"><SectionTitle title="近期考试明细" subtitle={`近 ${days} 天 · ${report.completed.length} 场`}/><ExamHistory exams={report.completed} returnTo="/my-analysis" label="近期考试成绩"/></section>
      </> : <section className="panel learning-analysis-empty"><Empty title={`最近 ${days} 天还没有交卷记录`} action={<Link className="button primary" to="/my-exams"><ArrowLeft size={15}/>前往我的考试</Link>}/></section>}
    </>}
  </>;
}
