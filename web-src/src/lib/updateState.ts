/* ============ Состояние обновления панели ============
   Обновление идёт в фоне на сервере; здесь — оверлей ожидания.
   Метка в localStorage позволяет показать заглушку и после перезагрузки
   страницы, пока панель перезапускается. */
import { reactive } from 'vue';

const KEY = 'hp_update_state';

export const updateState = reactive({
  active: false,
  from: '',
  target: '',
  started: 0,
  phase: 'update', // update | restart | ready | error
  error: '',
  log: [] as string[],
});

let timer: ReturnType<typeof setInterval> | null = null;
let reloading = false;

function stopPolling(): void {
  if (timer) { clearInterval(timer); timer = null; }
}

function setPersisted(from: string, target: string, started: number): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ from, target, started }));
  } catch (e) { /* приватный режим браузера */ }
}

function clearPersisted(): void {
  try { localStorage.removeItem(KEY); } catch (e) { /* noop */ }
}

function fail(message: string): void {
  updateState.phase = 'error';
  updateState.error = message;
  stopPolling();
}

async function tick(): Promise<void> {
  if (!updateState.active || updateState.phase === 'error') return;
  // 1) пока панель жива — берём лог фоновой задачи
  try {
    const r = await fetch('/api/panel/update', { cache: 'no-store' });
    if (r.ok) {
      const j = await r.json();
      if (j && j.task) {
        updateState.log = (j.task.log || []).slice(-40);
        if (j.task.error) {
          fail(String(j.task.error));
          return;
        }
        if (j.task.done && !j.task.running) updateState.phase = 'restart';
      }
    }
  } catch (e) { /* панель уже перезапускается */ }
  // 2) версия через публичный endpoint: он ответит и после рестарта
  try {
    const r = await fetch('/api/login-state', { cache: 'no-store' });
    if (r.ok) {
      const s = await r.json();
      const ver = String((s && s.version) || '');
      if (ver && ver !== updateState.from) {
        updateState.phase = 'ready';
        stopPolling();
        if (!reloading) {
          reloading = true;
          setTimeout(() => { window.location.reload(); }, 700);
        }
        return;
      }
    }
  } catch (e) { /* сервер ещё недоступен */ }
  if (Date.now() - updateState.started > 15 * 60 * 1000) {
    fail('Панель не ответила за 15 минут. Проверьте службу hostpanel на сервере: ' +
         'systemctl status hostpanel');
  }
}

function startPolling(): void {
  stopPolling();
  void tick();
  timer = setInterval(() => { void tick(); }, 2000);
}

/** Начать обновление: вызывается из настроек перед POST /panel/update/run. */
export function beginPanelUpdate(from: string, target: string): void {
  updateState.active = true;
  updateState.from = from || '';
  updateState.target = target || '';
  updateState.started = Date.now();
  updateState.phase = 'update';
  updateState.error = '';
  updateState.log = [];
  setPersisted(updateState.from, updateState.target, updateState.started);
  startPolling();
}

/** Закрыть оверлей после ошибки (страница остаётся рабочей). */
export function cancelPanelUpdate(): void {
  stopPolling();
  updateState.active = false;
  clearPersisted();
}

/** При загрузке приложения: продолжить ожидание, если обновление шло. */
export function resumePanelUpdate(): void {
  let data: any = null;
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) data = JSON.parse(raw);
  } catch (e) { data = null; }
  if (!data || typeof data !== 'object') {
    clearPersisted();
    return;
  }
  const from = String(data.from || '');
  const target = String(data.target || '');
  const started = Number(data.started) || Date.now();
  if (!from && !target) { clearPersisted(); return; }
  if (Date.now() - started > 24 * 3600 * 1000) { clearPersisted(); return; }
  // если панель уже обновилась — метка больше не нужна
  fetch('/api/login-state', { cache: 'no-store' })
    .then((r) => r.json())
    .then((s) => {
      const ver = String((s && s.version) || '');
      if (ver && ver === target) { clearPersisted(); return; }
      if (ver && from && ver !== from) { clearPersisted(); return; }
      // версия прежняя: продолжаем только если задача действительно идёт
      // (или уже завершилась с ошибкой), иначе метка устарела
      return fetch('/api/panel/update', { cache: 'no-store' })
        .then((r) => (r.ok ? r.json() : null))
        .then((j) => {
          const task = j && j.task ? j.task : null;
          const running = !!(task && task.running);
          const failed = !!(task && task.error);
          if (!running && !failed && Date.now() - started > 120000) {
            clearPersisted();
            return;
          }
          updateState.active = true;
          updateState.from = from;
          updateState.target = target;
          updateState.started = started;
          updateState.phase = failed ? 'error' : 'update';
          updateState.error = failed && task ? String(task.error) : '';
          updateState.log = task ? (task.log || []) : [];
          startPolling();
        });
    })
    .catch(() => {
      // панель сейчас недоступна — показываем ожидание
      updateState.active = true;
      updateState.from = from;
      updateState.target = target;
      updateState.started = started;
      updateState.phase = 'restart';
      updateState.error = '';
      updateState.log = [];
      startPolling();
    });
}
