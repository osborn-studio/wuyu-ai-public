import { useEffect, useId, useRef, useState } from 'react';
import { Check, Palette } from 'lucide-react';
import { useTheme } from '../lib/theme';
import './theme-picker.css';
export function ThemePicker() {
  const [open, setOpen] = useState(false), { theme, choose, themes } = useTheme();
  const panel = useRef<HTMLDivElement>(null), toggle = useRef<HTMLButtonElement>(null), popover = useRef<HTMLDivElement>(null), id = useId();
  useEffect(() => {
    if (!open) return;
    popover.current?.querySelector<HTMLInputElement>('input:checked')?.focus();
    const outside = (event: PointerEvent) => { if (!panel.current?.contains(event.target as Node)) setOpen(false); };
    const focusOutside = (event: FocusEvent) => { if (!panel.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', outside); document.addEventListener('focusin', focusOutside);
    return () => { document.removeEventListener('pointerdown', outside); document.removeEventListener('focusin', focusOutside); };
  }, [open]);
  return <div className="theme-picker" ref={panel} onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setOpen(false); toggle.current?.focus(); } }}>
    <button ref={toggle} type="button" className="icon-button theme-toggle" title="切换主题色" aria-label="切换主题色" aria-expanded={open} aria-haspopup="dialog" aria-controls={open ? id : undefined} onClick={() => setOpen(value => !value)}><Palette size={19}/></button>
    {open && <div ref={popover} className="theme-popover" id={id} role="dialog" aria-label="主题颜色">
      <div className="theme-heading"><Palette size={15}/><strong>主题颜色</strong></div>
      <fieldset className="theme-options"><legend className="sr-only">选择主题颜色</legend>{themes.map(option => <label className={`theme-choice ${theme === option.id ? 'selected' : ''}`} key={option.id}>
        <input className="sr-only" type="radio" name={`theme-${id}`} aria-label={`${option.name}主题`} value={option.id} checked={theme === option.id} onChange={() => choose(option.id)}/>
        <span className="theme-swatch" style={{ backgroundColor: option.swatch }} aria-hidden="true"/><span>{option.name}</span>{theme === option.id && <Check size={13} aria-hidden="true"/>}
      </label>)}</fieldset>
    </div>}
  </div>;
}
