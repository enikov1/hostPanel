/* ============ Сеть: глобальное состояние и автопереподключение ============
   При обрыве связи показываем одно понятное окно вместо ошибок в каждом
   разделе. Пока сеть недоступна, панель опрашивает публичный
   /api/login-state; после восстановления окно закрывается, а GET-запросы,
   которые ждали сеть, повторяются автоматически. */
import { reactive } from 'vue';
import { toast } from './toast';

export const netState = reactive({
  down: false,
  since: 0,
  attempts: 0,
  checking: false,
  offline: false,
  lastError: '',
});

let timer: ReturnType<typeof setInterval> | null = null;
let probeBusy = false;
let started = false;
let waiters: Array<() => void> = [];

/* После рестарта панели возможен флаппинг: probe уже видит 200, а ещё
   не завершившиеся GET-запросы падают с 502. Несколько секунд после
   восстановления не считаем такие ошибки новым обрывом и не показываем
   повторные «связь восстановлена». */
const RESTORE_GRACE_MS = 3000;
const MIN_DOWNTIME_TOAST_MS = 2000;
const RESTORE_TOAST_GAP_MS = 15000;
let ignoreErrorsUntil = 0;
let lastRestoreToast = 0;

function stopProbe(): void {
  if (timer) { clearInterval(timer); timer = null; }
}

function restore(): void {
  if (!netState.down) return;
  const downFor = Date.now() - netState.since;
  netState.down = false;
  netState.attempts = 0;
  netState.checking = false;
  netState.offline = false;
  netState.lastError = '';
  stopProbe();
  ignoreErrorsUntil = Date.now() + RESTORE_GRACE_MS;
  const list = waiters;
  waiters = [];
  for (const fn of list) {
    try { fn(); } catch (e) { /* noop */ }
  }
  const now = Date.now();
  if (downFor >= MIN_DOWNTIME_TOAST_MS &&
      now - lastRestoreToast >= RESTORE_TOAST_GAP_MS) {
    lastRestoreToast = now;
    toast('Связь с панелью восстановлена');
  }
  window.dispatchEvent(new Event('hp-network-restored'));
}

async function probe(): Promise<void> {
  if (probeBusy) return;
  probeBusy = true;
  netState.checking = true;
  try {
    const r = await fetch('/api/login-state', { cache: 'no-store' });
    if (r.ok) {
      try { await r.json(); } catch (e) { /* тело не важно */ }
      restore();
    } else {
      netState.attempts++;
    }
  } catch (e) {
    netState.attempts++;
    netState.offline = !navigator.onLine;
  } finally {
    probeBusy = false;
    netState.checking = false;
  }
}

function startProbe(): void {
  if (timer) return;
  void probe();
  timer = setInterval(() => { void probe(); }, 2000);
}

/** Вызывается API-клиентом при сетевой ошибке или 502/503/504. */
export function reportNetworkError(err?: unknown): void {
  netState.lastError = err instanceof Error ? err.message : String(err || '');
  if (Date.now() < ignoreErrorsUntil) return;  // хвост запросов после рестарта
  if (!netState.down) {
    netState.down = true;
    netState.since = Date.now();
    netState.attempts = 0;
    netState.offline = !navigator.onLine;
    startProbe();
  }
}

/** Ждём восстановления связи (для повторного GET-запроса). */
export function waitForNetwork(): Promise<void> {
  if (!netState.down) return Promise.resolve();
  return new Promise<void>((resolve) => { waiters.push(resolve); });
}

/** Кнопка «Проверить сейчас» в окне. */
export function checkNow(): void {
  void probe();
}

/** Один раз при старте приложения. */
export function startNetworkWatch(): void {
  if (started) return;
  started = true;
  window.addEventListener('offline', () => {
    netState.offline = true;
    reportNetworkError(new Error('интернет отключён'));
  });
  window.addEventListener('online', () => {
    netState.offline = false;
    if (netState.down) void probe();
  });
  if (!navigator.onLine) {
    netState.offline = true;
    reportNetworkError(new Error('интернет отключён'));
  }
}
