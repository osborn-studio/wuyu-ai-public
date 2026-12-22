import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { api, ApiError, post, setCsrf } from './api';
import type { User } from '../../shared/types';
interface Auth { user: User | null; demo: boolean; loading: boolean; autoLoginAllowed: boolean; refresh: (force?: boolean) => Promise<void>; logout: () => Promise<void> }
const Context = createContext<Auth>(null!);
export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null), [demo, setDemo] = useState(false), [loading, setLoading] = useState(true), [autoLoginAllowed, setAutoLoginAllowed] = useState(true);
  const generation = useRef(0), pending = useRef<Promise<void> | null>(null), lastChecked = useRef(0), signedIn = useRef(false);
  signedIn.current = !!user;
  const refresh = useCallback((force = false): Promise<void> => {
    if (force) { generation.current++; pending.current = null; }
    if (pending.current) return pending.current;
    const current = generation.current;
    const task = (async () => {
      try {
        const data = await api<{ user: User; csrfToken: string; demo: boolean }>('/auth/me');
        if (current !== generation.current) return;
        setUser(data.user); setAutoLoginAllowed(true); setDemo(data.demo); setCsrf(data.csrfToken);
      } catch (e) {
        // A temporary network failure must not discard the current page or answers.
        if (current === generation.current && e instanceof ApiError && e.status === 401) { setUser(null); setCsrf(''); }
      } finally { if (current === generation.current) { setLoading(false); lastChecked.current = Date.now(); } }
    })();
    pending.current = task;
    void task.finally(() => { if (pending.current === task) pending.current = null; });
    return task;
  }, []);
  useEffect(() => {
    void refresh();
    const expired = () => { generation.current++; pending.current = null; setUser(null); setCsrf(''); };
    const changed = () => { void refresh(true); };
    const check = () => { if (signedIn.current && document.visibilityState === 'visible' && Date.now() - lastChecked.current > 2000) void refresh(); };
    const timer = setInterval(check, 30000);
    window.addEventListener('session-expired', expired); window.addEventListener('permissions-changed', changed); window.addEventListener('focus', check); document.addEventListener('visibilitychange', check);
    return () => { clearInterval(timer); generation.current++; pending.current = null; window.removeEventListener('session-expired', expired); window.removeEventListener('permissions-changed', changed); window.removeEventListener('focus', check); document.removeEventListener('visibilitychange', check); };
  }, [refresh]);
  const logout = async () => { generation.current++; pending.current = null; setAutoLoginAllowed(false); await post('/auth/logout'); setCsrf(''); setUser(null); };
  return <Context.Provider value={{ user, demo, loading, autoLoginAllowed, refresh, logout }}>{children}</Context.Provider>;
}
export const useAuth = () => useContext(Context);
