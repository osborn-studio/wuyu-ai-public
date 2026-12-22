import { useEffect, useState } from 'react';
import { DEFAULT_THEME, THEMES, THEME_STORAGE_KEY, validTheme, type ThemeId } from '../../shared/themes';
function applyTheme(id: ThemeId) {
  const theme = THEMES.find(t => t.id === id)!;
  const root = document.documentElement;
  root.setAttribute('data-theme', id);
  root.style.setProperty('--theme-hue', String(theme.hue));
  root.style.setProperty('--theme-saturation', `${theme.saturation}%`);
  root.style.setProperty('--theme-soft-saturation', `${theme.softSaturation}%`);
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme.swatch);
}
export function useTheme() {
  const [theme, setTheme] = useState<ThemeId>(() => { const saved = document.documentElement.getAttribute('data-theme'); return validTheme(saved) ? saved : DEFAULT_THEME; });
  useEffect(() => { applyTheme(theme); }, [theme]);
  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key !== THEME_STORAGE_KEY && event.key !== null) return;
      const next = validTheme(event.newValue) ? event.newValue : DEFAULT_THEME;
      applyTheme(next); setTheme(next);
    };
    window.addEventListener('storage', sync);
    return () => window.removeEventListener('storage', sync);
  }, []);
  function choose(next: ThemeId) {
    applyTheme(next); setTheme(next);
    try { localStorage.setItem(THEME_STORAGE_KEY, next); } catch { /* Restricted WebViews still support switching during this visit. */ }
  }
  return { theme, choose, themes: THEMES };
}
