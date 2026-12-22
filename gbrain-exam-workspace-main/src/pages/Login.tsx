import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowRight, BookOpen, Check, LoaderCircle, Network, Sparkles } from 'lucide-react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { Brand } from '../components/Layout';
import { Avatar } from '../components/Avatar';
import { ErrorBox, Spinner } from '../components/ui';
import { api, post, useResource } from '../lib/api';
import { useAuth } from '../lib/auth';
import { isDingTalkClient, requestDingTalkCode } from '../lib/dingtalk';
import { workspaceDestination } from '../lib/workspace';
import { userRoleLabel, type User } from '../../shared/types';
import './login.css';

export default function Login() {
  const { user, refresh, loading, autoLoginAllowed } = useAuth(), navigate = useNavigate(), location = useLocation();
  const config = useResource<{ demo: boolean; dingtalkEnabled: boolean; corpId: string }>('/config');
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [role, setRole] = useState<'admin' | 'employee'>('admin'), [stage, setStage] = useState('');
  const attempted = useRef(false), verifying = useRef(false), alive = useRef(true);
  const entryState = location.state as { from?: string; autoLogin?: boolean } | null;
  const canManage = user?.role === 'admin' || (!!config.data?.demo && !user);
  const selectedRole = canManage ? role : 'employee';
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const dingLogin = useCallback(async () => {
    if (verifying.current) return;
    verifying.current = true; attempted.current = true; setBusy(true); setError(''); setStage('正在连接钉钉…');
    try {
      if (!isDingTalkClient()) throw new Error('请在钉钉客户端内打开。');
      const context = await api<{ corpId: string; loginToken: string }>('/auth/dingtalk/context');
      const code = await requestDingTalkCode(context.corpId);
      if (alive.current) setStage('正在验证企业身份…');
      await post('/auth/dingtalk', { code, loginToken: context.loginToken });
      if (alive.current) await refresh(true);
      // Members continue directly; administrators choose their workspace below.
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { verifying.current = false; if (alive.current) { setBusy(false); setStage(''); } }
  }, [refresh]);
  useEffect(() => {
    if (!loading && !user && autoLoginAllowed && config.data?.dingtalkEnabled && entryState?.autoLogin !== false && !attempted.current && isDingTalkClient()) void dingLogin();
  }, [loading, user, autoLoginAllowed, config.data?.dingtalkEnabled, entryState?.autoLogin, dingLogin]);

  const enter = async () => {
    setBusy(true); setError('');
    try {
      if (!user) {
        if (!config.data?.demo) throw new Error('请先验证钉钉身份，再选择入口。');
        const users = await api<User[]>('/auth/demo-users'), chosen = users.find(u => u.role === selectedRole);
        if (!chosen) throw new Error('没有可用的演示账号');
        await post('/auth/demo', { userId: chosen.id }); await refresh(true);
      }
      navigate(workspaceDestination(selectedRole, entryState?.from), { replace: true });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  if (loading || config.loading) return <Spinner text="正在确认当前身份…"/>;
  if (user && user.role !== 'admin') return <Navigate to={workspaceDestination('employee', entryState?.from)} replace/>;

  return <div className="login-page">
    <div className="login-story">
      <Brand light/>
      <div className="login-story-body">
        <h1>企业考试<br/>工作台</h1>
        <div className="login-art" aria-hidden="true"><div className="art-orbit"/><div className="art-document back"/><div className="art-document"><span className="art-label">KNOWLEDGE CHECK</span><div className="art-title">考试试卷</div><div className="art-rule"/><div className="art-answer"><span><Check size={14}/></span><i/></div><div className="art-answer"><span>B</span><i/></div><div className="art-answer"><span>C</span><i/></div><div className="art-score">100<small>POINTS OF POSSIBILITY</small></div></div><span className="floating-spark"><Sparkles size={28}/></span></div>
      </div>
      <div className="login-story-footer">知序 · 企业考试工作台</div>
    </div>
    <div className="login-form-area">
      <div className="login-form">
        <span className="welcome-icon"><BookOpen size={26}/></span>
        <h2>欢迎回到知序</h2>
        {(error || config.error) && <ErrorBox message={error || config.error}/>}
        {!user && config.data?.demo && <div className="demo-login-note"><i/>演示模式</div>}
        <div className="role-selector" role="group" aria-label="选择工作空间">
          <button type="button" className={selectedRole === 'admin' ? 'selected' : ''} aria-pressed={selectedRole === 'admin'} disabled={!canManage || busy} onClick={() => setRole('admin')}><Sparkles size={22}/><strong>管理员</strong><span>{user && !canManage ? '当前账号未获管理权限' : '命题、发布与成绩分析'}</span></button>
          <button type="button" className={selectedRole === 'employee' ? 'selected' : ''} aria-pressed={selectedRole === 'employee'} disabled={busy} onClick={() => setRole('employee')}><BookOpen size={22}/><strong>学习空间</strong><span>参加考试与查看个人分析</span></button>
        </div>
        {user ? <button type="button" className="login-identity" aria-label={`进入${selectedRole === 'admin' ? '管理工作台' : '学习工作台'}`} aria-busy={busy} disabled={busy} onClick={() => void enter()}>
          <Avatar name={user.name} avatar={user.avatar}/><span className="login-identity-copy"><strong>{user.name}</strong><span>{userRoleLabel(user)}</span></span>
          {busy ? <LoaderCircle className="spin" size={18}/> : <ArrowRight size={18}/>}
        </button> : config.data?.demo ? <>
          <button className="button primary login-submit" disabled={busy} onClick={() => void enter()}>{busy && <LoaderCircle className="spin" size={18}/>}进入{selectedRole === 'admin' ? '管理工作台' : '学习工作台'}<ArrowRight size={18}/></button>
        </> : <>
          <button className="button primary login-submit" disabled={busy || !config.data?.dingtalkEnabled} onClick={() => void dingLogin()}>{busy ? <LoaderCircle className="spin" size={19}/> : <Network size={19}/>} {busy ? stage || '正在验证钉钉身份' : error ? '重新验证钉钉身份' : '验证钉钉身份'}<ArrowRight size={18}/></button>
          {config.data?.dingtalkEnabled === false && <ErrorBox message="钉钉登录未配置，请联系管理员。"/>}
        </>}
      </div>
    </div>
  </div>;
}
