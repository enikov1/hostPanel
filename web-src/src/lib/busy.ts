/* ============ Счётчик активных API-запросов ============
   Тонкая полоса вверху панели показывает, что идёт работа, даже если
   запрос долгий и экран ещё не обновился. */
import { reactive } from 'vue';

export const busy = reactive({
  count: 0,
  label: '',
});

export function beginBusy(label = ''): void {
  busy.count++;
  if (label) busy.label = label;
}

export function endBusy(): void {
  busy.count = Math.max(0, busy.count - 1);
  if (busy.count === 0) busy.label = '';
}

/** Человекочитаемая подпись запроса для тонкой полосы. */
export function busyLabel(path: string): string {
  const p = String(path || '').split('?')[0];
  if (p.startsWith('/api/sites')) return 'Сайты';
  if (p.startsWith('/api/ips')) return 'IP-адреса';
  if (p.startsWith('/api/db')) return 'Базы данных';
  if (p.startsWith('/api/mail')) return 'Почта';
  if (p.startsWith('/api/files')) return 'Файлы';
  if (p.startsWith('/api/backup')) return 'Резервные копии';
  if (p.startsWith('/api/panel')) return 'Панель';
  if (p.startsWith('/api/system') || p.startsWith('/api/overview')) return 'Система';
  if (p.startsWith('/api/software') || p.startsWith('/api/packages')) return 'ПО';
  return 'Загрузка';
}
