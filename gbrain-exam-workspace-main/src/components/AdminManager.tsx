import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Check, LoaderCircle, Plus, RefreshCw, Search, ShieldCheck } from 'lucide-react';
import { userRoleLabel, type Administrator, type AdministratorDirectory } from '../../shared/types';
import { ApiError, put, useResource } from '../lib/api';
import { useAuth } from '../lib/auth';
import { Avatar } from './Avatar';
import { Badge, Empty, ErrorBox, Modal, Spinner, useToast } from './ui';
import './admin-manager.css';

export function AdminManager({ onClose, onChanged }: { onClose: () => void; onChanged: () => void }) {
  const { data, loading, error, reload, setData } = useResource<AdministratorDirectory>('/administrators');
  const { user, refresh } = useAuth(), toast = useToast();
  const [adding, setAdding] = useState(false), [query, setQuery] = useState('');
  const [pending, setPending] = useState<{ member: Administrator; enabled: boolean } | null>(null);
  const [busy, setBusy] = useState(false), [saveError, setSaveError] = useState('');
  const back = useRef<HTMLButtonElement>(null), body = useRef<HTMLDivElement>(null);
  useEffect(() => { if (pending || adding) back.current?.focus(); }, [pending, adding]);
  useEffect(() => { if (body.current) body.current.scrollTop = 0; }, [pending, adding, query]);
  const reset = () => { setPending(null); setAdding(false); setQuery(''); setSaveError(''); };
  const refreshList = () => { reset(); reload(); };
  const select = (member: Administrator, enabled: boolean) => { setSaveError(''); setPending({ member, enabled }); };
  const members = (data?.members || []).filter(member => adding ? member.active : member.role === 'admin').filter(member => `${member.name} ${member.id}`.toLowerCase().includes(query.trim().toLowerCase())).sort((a, b) => Number(b.active) - Number(a.active) || Number(b.adminSources.config) - Number(a.adminSources.config) || a.name.localeCompare(b.name, 'zh-CN'));
  const save = async () => {
    if (!pending || busy) return;
    setBusy(true); setSaveError('');
    try {
      const updated = await put<Administrator>(`/administrators/${encodeURIComponent(pending.member.id)}/page-grant`, { enabled: pending.enabled, expectedGrantId: pending.member.pageGrantId });
      setData(current => current ? { ...current, members: current.members.map(member => member.id === updated.id ? updated : member) } : current);
      const self = updated.id === user?.id;
      toast(pending.enabled ? `已为${updated.name}添加页面授权` : updated.adminSources.config ? '页面授权已移除，超级管理员权限保留' : `已移除${updated.name}的页面授权`);
      reset(); onChanged();
      if (self) { if (updated.role !== 'admin') onClose(); await refresh(true); }
    } catch (e) {
      setSaveError((e as Error).message);
      if (e instanceof ApiError && e.status === 403) await refresh(true);
    } finally { setBusy(false); }
  };
  const memberIdentity = (member: Administrator) => <div className="admin-member-identity"><Avatar name={member.name} avatar={member.avatar}/><div><strong>{member.name}{member.id === user?.id && <small>我</small>}</strong><span>{member.departmentIds.map(id => data?.departments.find(d => d.id === id)?.name).filter(Boolean).join(' / ') || '未分配部门'}</span><code>{member.id}</code></div></div>;
  return <Modal drawer title="管理员管理" onClose={() => !busy && onClose()}>
    {!pending && <div className="admin-manager-controls">
      <div className="admin-manager-toolbar">
        {adding ? <button ref={back} className="text-button" onClick={reset}><ArrowLeft size={16}/>返回管理员名单</button> : <span><ShieldCheck size={16}/>{data?.members.filter(m => m.active && m.role === 'admin').length ?? '—'} 位有效管理员</span>}
        {adding ? null : <button className="button small primary" disabled={!data} onClick={() => { setAdding(true); setQuery(''); }}><Plus size={16}/>添加管理员</button>}
        <button className="icon-button" title="刷新名单" aria-label="刷新名单" onClick={reload}><RefreshCw size={16}/></button>
      </div>
      <div className="search-box"><Search size={16}/><input aria-label="搜索管理员或成员" placeholder="搜索姓名或用户 ID" value={query} onChange={e => setQuery(e.target.value)}/></div>
    </div>}
    <div className="admin-manager-body" ref={body}>
      {pending ? <>
        <button ref={back} className="text-button" disabled={busy} onClick={() => { setPending(null); setSaveError(''); }}><ArrowLeft size={16}/>返回名单</button>
        <div className="admin-confirm">
          <h3>{pending.enabled ? '添加页面授权' : '移除页面授权'}</h3>
          {memberIdentity(pending.member)}
          <p>{pending.enabled ? pending.member.adminSources.config ? '追加页面管理员授权，超级管理员身份保持不变。' : '添加后可管理试卷、考试、成绩及管理员名单。' : pending.member.adminSources.config ? '配置文件中的超级管理员权限仍然保留。' : pending.member.id === user?.id ? '移除后你将恢复为考生，并返回学习空间。' : '移除后该成员将恢复为考生，历史考试和答卷保留。'}</p>
        </div>
        {saveError && <ErrorBox message={saveError} retry={refreshList}/>}
      </> : <>
        {error && <ErrorBox message={error} retry={reload}/>}
        {loading && !data ? <Spinner/> : <ul className="admin-members" aria-label={adding ? '选择企业成员' : '管理员名单'}>{members.map(member => <li key={member.id}>
          {memberIdentity(member)}
          <div className="admin-member-detail"><Badge tone={member.role === 'admin' ? 'green' : 'neutral'}>{userRoleLabel(member)}</Badge>{!member.active && <Badge tone="amber">已停用</Badge>}<span className="admin-member-sources">{[member.adminSources.config && (data?.demo ? '演示配置' : '配置文件'), member.adminSources.page && '页面授权'].filter(Boolean).join(' + ')}</span></div>
          <div className="admin-member-action">{adding && member.adminSources.page ? <span className="muted"><Check size={14}/>已添加</span> : <button className="button small" disabled={!member.adminSources.page && !member.active} onClick={() => select(member, !member.adminSources.page)}>{member.adminSources.page ? '移除页面授权' : '添加页面授权'}</button>}</div>
        </li>)}</ul>}
        {!loading && !members.length && <Empty title={query ? '没有匹配的成员' : adding ? '暂无有效成员' : '暂无管理员'}/>}
      </>}
    </div>
    {pending && <div className="modal-footer"><button className="button" disabled={busy} onClick={() => setPending(null)}>取消</button><button className={`button ${pending.enabled ? 'primary' : 'danger'}`} disabled={busy} onClick={() => void save()}>{busy && <LoaderCircle className="spin" size={16}/>} {pending.enabled ? '确认添加' : '确认移除'}</button></div>}
  </Modal>;
}
