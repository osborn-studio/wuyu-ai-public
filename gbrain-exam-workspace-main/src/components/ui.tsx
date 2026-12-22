import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { AlertCircle, Check, CheckCircle2, ChevronRight, FileSearch, LoaderCircle, X } from 'lucide-react';
import { createPortal } from 'react-dom';
export function Spinner({ text = '正在加载…' }: { text?: string }) { return <div className="loading"><LoaderCircle className="spin" size={22}/><span>{text}</span></div>; }
export function ErrorBox({ message, retry }: { message: string; retry?: () => void }) { return <div className="error-box" role="alert"><AlertCircle size={19}/><span>{message}</span>{retry && <button className="text-button" onClick={retry}>重试</button>}</div>; }
export function Empty({ title, description, action }: { title: string; description?: string; action?: ReactNode }) { return <div className="empty-state"><div className="empty-icon"><FileSearch size={30}/></div><h3>{title}</h3>{description && <p>{description}</p>}{action}</div>; }
export function Badge({ children, tone = 'neutral' }: { children: ReactNode; tone?: string }) { return <span className={`badge ${tone}`}>{children}</span>; }
export function StatusBadge({ status }: { status: string }) { return <Badge tone={['进行中', '已完成', '已交卷', '已生成', '已连接', '及格'].includes(status) ? 'green' : ['草稿', '未参加'].includes(status) ? 'neutral' : ['失败', '未及格'].includes(status) ? 'red' : 'amber'}>{status === '进行中' && <i/>}{status}</Badge>; }
export function PageHeading({ eyebrow, title, description, children }: { eyebrow?: string; title: string; description?: string; children?: ReactNode }) { return <div className="page-heading"><div>{eyebrow && <div className="eyebrow">{eyebrow}</div>}<h1>{title}</h1>{description && <p>{description}</p>}</div><div className="heading-actions">{children}</div></div>; }
export function Modal({ title, subtitle, children, onClose, wide = false, drawer = false }: { title: string; subtitle?: string; children: ReactNode; onClose: () => void; wide?: boolean; drawer?: boolean }) {
  const root = useRef<HTMLDivElement>(null), closeRef = useRef(onClose); closeRef.current = onClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null, overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden'; root.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeRef.current();
      if (e.key === 'Tab') {
        const elements = root.current?.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href]');
        if (!elements?.length) return;
        const first = elements[0], last = elements[elements.length - 1];
        if (e.shiftKey && (document.activeElement === first || document.activeElement === root.current)) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && (document.activeElement === last || document.activeElement === root.current)) { e.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener('keydown', key);
    return () => { document.body.style.overflow = overflow; document.removeEventListener('keydown', key); previous?.focus(); };
  }, []);
  return createPortal(<div className={`modal-overlay ${drawer ? 'drawer-overlay' : ''}`} onMouseDown={e => e.target === e.currentTarget && onClose()}><div className={`modal ${wide ? 'wide' : ''} ${drawer ? 'drawer' : ''}`} role="dialog" aria-modal="true" aria-label={title} ref={root} tabIndex={-1}><div className="modal-heading"><div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div><button className="icon-button" aria-label="关闭弹窗" onClick={onClose}><X size={20}/></button></div>{children}</div></div>, document.body);
}
export function Confirm({ title, children, onConfirm, onClose, danger = false, confirmText = '确认' }: { title: string; children: ReactNode; onConfirm: () => Promise<unknown>; onClose: () => void; danger?: boolean; confirmText?: string }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  return <Modal title={title} onClose={() => !busy && onClose()}><div className="modal-body"><div className="confirm-copy">{children}</div>{error && <ErrorBox message={error}/>}</div><div className="modal-footer"><button className="button" disabled={busy} onClick={onClose}>取消</button><button className={`button ${danger ? 'danger' : 'primary'}`} disabled={busy} onClick={async () => { setBusy(true); try { await onConfirm(); onClose(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }}>{busy ? <LoaderCircle className="spin" size={16}/> : <Check size={16}/>} {confirmText}</button></div></Modal>;
}
const ToastContext = createContext<(message: string, error?: boolean) => void>(() => {});
export function ToastProvider({ children }: { children: ReactNode }) {
  const [messages, setMessages] = useState<{ id: number; text: string; error: boolean }[]>([]), counter = useRef(0);
  const toast = (text: string, error = false) => { const id = ++counter.current; setMessages(v => [...v.slice(-3), { id, text, error }]); setTimeout(() => setMessages(v => v.filter(m => m.id !== id)), 5000); };
  return <ToastContext.Provider value={toast}>{children}<div className="toast-container" aria-live="polite">{messages.map(m => <div key={m.id} className={`toast ${m.error ? 'error' : ''}`}>{m.error ? <AlertCircle size={18}/> : <CheckCircle2 size={18}/>}<span>{m.text}</span><button aria-label="关闭提示" onClick={() => setMessages(v => v.filter(x => x.id !== m.id))}><X size={15}/></button></div>)}</div></ToastContext.Provider>;
}
export const useToast = () => useContext(ToastContext);
export function SectionTitle({ title, subtitle, action }: { title: string; subtitle?: string; action?: ReactNode }) { return <div className="section-heading"><div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>{action}</div>; }
export function ArrowLabel({ children }: { children: ReactNode }) { return <>{children}<ChevronRight size={16}/></>; }
