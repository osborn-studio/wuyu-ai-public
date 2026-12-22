import { Fragment, useState } from 'react';
import { Link, NavLink, Navigate, Outlet, useLocation } from 'react-router-dom';
import { ArrowLeftRight, BookOpen, ChartNoAxesCombined, ClipboardList, FileText, LayoutDashboard, Menu, Network, PanelLeftClose, PanelLeftOpen, Settings2, X } from 'lucide-react';
import { useAuth } from '../lib/auth';
import { Spinner } from './ui';
import { Avatar } from './Avatar';
import { userRoleLabel } from '../../shared/types';
import { ThemePicker } from './ThemePicker';
export function Brand({ light = false }: { light?: boolean }) { return <div className={`brand ${light ? 'light' : ''}`}><span className="brand-mark"><i/><i/><i/></span><div><strong>知序<span>Exam workspace</span></strong></div></div>; }
const adminItems = [{ to: '/dashboard', label: '工作概览', icon: LayoutDashboard }, { to: '/templates', label: '试卷模板', icon: FileText }, { to: '/exams', label: '考试管理', icon: ClipboardList }, { to: '/results', label: '成绩分析', icon: ChartNoAxesCombined }, { to: '/organization', label: '组织成员', icon: Network }, { to: '/settings', label: '集成设置', icon: Settings2 }];
const learningItems = [{ to: '/my-exams', label: '我的考试', icon: BookOpen }, { to: '/my-analysis', label: '考试分析', icon: ChartNoAxesCombined }];
export function Layout() {
  const { user, loading, demo, autoLoginAllowed } = useAuth(), [open, setOpen] = useState(false), [collapsed, setCollapsed] = useState(false), location = useLocation();
  if (loading) return <Spinner text="正在打开工作空间…"/>;
  if (!user) return <Navigate to="/login" state={{ from: location.pathname + location.search + location.hash, autoLogin: autoLoginAllowed }} replace/>;
  if (location.pathname.startsWith('/attempts') && (location.state as { workspace?: string } | null)?.workspace === 'admin' && user.role !== 'admin') return <Navigate to="/my-exams" replace/>;
  const learningArea = /^\/(my-exams|my-analysis)(?:\/|$)/.test(location.pathname) || (location.pathname.startsWith('/attempts') && (location.state as { workspace?: string } | null)?.workspace !== 'admin');
  const admin = user.role === 'admin' && !learningArea;
  const items = admin ? adminItems : learningItems, current = items.find(i => location.pathname.startsWith(i.to));
  const close = () => setOpen(false);
  return <div className={`app-shell ${collapsed ? 'nav-collapsed' : ''}`}>
    {open && <div className="sidebar-shade" onClick={close}/>}
    <aside className={`sidebar ${open ? 'open' : ''}`}>
      <Link to={admin ? '/dashboard' : '/my-exams'} className="brand-link" onClick={close}><Brand/></Link>
      <button className="mobile-close icon-button" onClick={close} aria-label="收起导航"><X size={20}/></button>
      <div className="nav-label">{admin ? '管理工作台' : '学习工作台'}</div>
      <nav>{items.map(({ to, label, icon: Icon }, index) => <Fragment key={to}>
        {admin && index === 4 && <div className="nav-label spaced">工作空间</div>}
        <NavLink to={to} end={to === '/dashboard'} onClick={close}><Icon size={19}/><span>{label}</span>{to === '/templates' && <span className="nav-ai">AI</span>}</NavLink>
      </Fragment>)}</nav>
      <div className="sidebar-bottom">
        {demo && <div className="demo-indicator"><i/>独立演示环境</div>}
        <div className="profile"><Avatar name={user.name} avatar={user.avatar}/><div className="profile-identity"><strong>{user.name}</strong><span>{userRoleLabel(user)}</span></div>
          <div className="profile-actions"><ThemePicker/>{user.role === 'admin' && <Link className="icon-button" to={admin ? '/my-exams' : '/dashboard'} title={admin ? '切换到学习空间' : '切换到管理空间'} aria-label="切换空间" onClick={close}><ArrowLeftRight size={17}/></Link>}</div>
        </div>
      </div>
    </aside>
    <div className="main-shell">
      <header className="topbar"><div className="breadcrumb"><button className="desktop-panel icon-button" onClick={() => setCollapsed(value => !value)} aria-label={collapsed ? '展开导航' : '收起导航'} title={collapsed ? '展开导航' : '收起导航'}>{collapsed ? <PanelLeftOpen size={17}/> : <PanelLeftClose size={17}/>}</button><button className="icon-button mobile-menu" onClick={() => setOpen(true)} aria-label="打开导航"><Menu size={21}/></button><span className="muted">{admin ? '管理工作台' : '学习工作台'}</span><span>/</span><strong>{location.pathname.startsWith('/attempts') ? admin ? '成绩分析' : '考试答卷' : current?.label || '我的考试'}</strong></div><div className="topbar-right"><span className="topbar-date">{new Date().toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'short' })}</span></div></header>
      <main className="main-content"><Outlet/></main>
    </div>
  </div>;
}
export function AdminOnly() { const { user } = useAuth(); return user?.role === 'admin' ? <Outlet/> : <Navigate to="/my-exams" replace/>; }
