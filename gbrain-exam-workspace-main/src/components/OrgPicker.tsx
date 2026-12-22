import { useState } from 'react';
import { Avatar } from './Avatar';
import { Check, Network, Search, Users } from 'lucide-react';
import type { Department, User } from '../../shared/types';
export interface Organization { departments: Department[]; users: User[]; syncedAt: string | null; syncNote?: string; demo: boolean }
export function descendantIds(departments: Department[], root: string) { const ids = new Set([root]); let changed = true; while (changed) { changed = false; for (const d of departments) if (d.parentId && ids.has(d.parentId) && !ids.has(d.id)) { ids.add(d.id); changed = true; } } return ids; }
export function membersIn(departments: Department[], users: User[], root: string) { const ids = descendantIds(departments, root); return users.filter(u => u.departmentIds.some(d => ids.has(d))); }
export function departmentTree(departments: Department[]) {
  const result: (Department & { depth: number })[] = [], seen = new Set<string>();
  const visit = (d: Department, depth: number) => { if (seen.has(d.id)) return; seen.add(d.id); result.push({ ...d, depth }); for (const child of departments.filter(c => c.parentId === d.id).sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))) visit(child, depth + 1); };
  for (const d of departments.filter(d => !d.parentId || !departments.some(p => p.id === d.parentId))) visit(d, 0);
  for (const d of departments) if (!seen.has(d.id)) visit(d, 0);
  return result;
}
export function OrgPicker({ org, selected, onChange }: { org: Organization; selected: string[]; onChange: (ids: string[]) => void }) {
  const [department, setDepartment] = useState(''), [query, setQuery] = useState('');
  const users = (department ? membersIn(org.departments, org.users, department) : org.users).filter(u => u.name.includes(query) || u.id.toLowerCase().includes(query.toLowerCase()));
  const selectedSet = new Set(selected), allSelected = users.length > 0 && users.every(u => selectedSet.has(u.id));
  const toggle = (id: string) => onChange(selectedSet.has(id) ? selected.filter(v => v !== id) : [...selected, id]);
  const selectGroup = (ids: string[], remove: boolean) => onChange(remove ? selected.filter(id => !ids.includes(id)) : [...new Set([...selected, ...ids])]);
  return <div className="org-picker"><div className="picker-departments"><button type="button" className={!department ? 'active' : ''} onClick={() => setDepartment('')}><Users size={16}/>全部成员<span>{org.users.length}</span></button>{departmentTree(org.departments).map(d => { const members = membersIn(org.departments, org.users, d.id); return <div className="dept-picker-row" key={d.id}><input type="checkbox" aria-label={`选择部门 ${d.name}`} checked={!!members.length && members.every(u => selectedSet.has(u.id))} onChange={e => selectGroup(members.map(u => u.id), !e.target.checked)}/><button type="button" style={{ paddingLeft: `${8 + Math.min(d.depth, 8) * 10}px` }} className={department === d.id ? 'active' : ''} onClick={() => setDepartment(d.id)}><Network size={14}/><span>{d.name}</span></button></div>; })}</div><div className="picker-members"><div className="search-box"><Search size={16}/><input placeholder="搜索姓名或用户 ID" aria-label="搜索考试成员" value={query} onChange={e => setQuery(e.target.value)}/></div><div className="picker-select-all"><label><input type="checkbox" checked={allSelected} onChange={e => selectGroup(users.map(u => u.id), !e.target.checked)}/>选择当前列表</label><span>已选 {selected.length} 人</span></div><div className="member-options">{users.map(u => <label key={u.id} className={selectedSet.has(u.id) ? 'selected' : ''}><input type="checkbox" checked={selectedSet.has(u.id)} onChange={() => toggle(u.id)}/><Avatar name={u.name} avatar={u.avatar} size="small"/><div><strong>{u.name}</strong><small>{u.departmentIds.map(id => org.departments.find(d => d.id === id)?.name).filter(Boolean).join(' / ') || '未分配部门'}</small></div>{selectedSet.has(u.id) && <Check size={15}/>}</label>)}{!users.length && <p className="picker-empty">没有找到成员。请先同步钉钉组织架构。</p>}</div></div></div>;
}
