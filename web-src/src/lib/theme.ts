/* ============ Тема оформления (light/dark) ============ */
import { ref } from 'vue';

/** Текущая тема, общая для шапки и страницы настроек. */
export const themeState = ref('light');

export function applyTheme(t: string): void {
  document.documentElement.setAttribute('data-theme', t);
  themeState.value = t;
  try { localStorage.setItem('hp_theme', t); } catch (e) { /* noop */ }
}

export function currentTheme(): string {
  return document.documentElement.getAttribute('data-theme') ||
    ((): string => {
      try { return localStorage.getItem('hp_theme') || 'light'; } catch (e) { return 'light'; }
    })();
}

themeState.value = currentTheme();

export function toggleTheme(): string {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  return next;
}
