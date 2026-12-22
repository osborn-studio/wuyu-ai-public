export const THEMES = [
  { id: 'green', name: '清新绿', hue: 140, saturation: 30, softSaturation: 22, swatch: '#39734c' },
  { id: 'blue', name: '沉稳蓝', hue: 212, saturation: 60, softSaturation: 35, swatch: '#235996' },
  { id: 'purple', name: '雅致紫', hue: 265, saturation: 44, softSaturation: 28, swatch: '#684194' },
  { id: 'orange', name: '活力橙', hue: 28, saturation: 62, softSaturation: 35, swatch: '#94561f' },
  { id: 'rose', name: '玫瑰红', hue: 342, saturation: 48, softSaturation: 28, swatch: '#8f3055' },
  { id: 'slate', name: '石墨灰', hue: 220, saturation: 0, softSaturation: 0, swatch: '#575757' },
] as const;
export type ThemeId = typeof THEMES[number]['id'];
export const THEME_STORAGE_KEY = 'zhixu-theme';
export const DEFAULT_THEME: ThemeId = 'green';
export function validTheme(value: unknown): value is ThemeId { return typeof value === 'string' && THEMES.some(theme => theme.id === value); }

// Served as a blocking same-origin script before the app paints, compatible with production CSP.
export const themeInitScript = `(function(){var themes=${JSON.stringify(THEMES)},id=${JSON.stringify(DEFAULT_THEME)};try{var saved=localStorage.getItem(${JSON.stringify(THEME_STORAGE_KEY)});for(var i=0;i<themes.length;i++)if(themes[i].id===saved)id=saved;}catch(_){}var t=themes[0];for(var j=0;j<themes.length;j++)if(themes[j].id===id)t=themes[j];var root=document.documentElement;root.setAttribute('data-theme',t.id);root.style.setProperty('--theme-hue',String(t.hue));root.style.setProperty('--theme-saturation',t.saturation+'%');root.style.setProperty('--theme-soft-saturation',t.softSaturation+'%');})();`;
