/* Глобальное состояние фонового резервного копирования.
   Один бэкенд-таск на панель; виджет в Shell и кнопки блокируются. */
import { reactive } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from './toast';

export interface BackupMeta {
  id: string;
  created: string;
  size: number;
  sites?: string[];
  dbs?: string[];
  scope?: string;
  remote?: string;
  remote_target?: string;
}

export const backupTask = reactive({
  visible: false,
  running: false,
  kind: '',
  scope: '',
  progress: 0,
  phase: '',
  log: [] as string[],
  started: '',
  error: '',
  done: false,
  backup: null as BackupMeta | null,
});

let timer: ReturnType<typeof setTimeout> | null = null;
let hideTimer: ReturnType<typeof setTimeout> | null = null;
let doneAnnounced = false;
// задача запущена из этой вкладки: даже если она успела завершиться до
// первого опроса, её результат нужно показать, а не принять за старый
let sessionTask = false;

function clearTimer(): void {
  if (timer) { clearTimeout(timer); timer = null; }
}

export function dismissBackupTask(): void {
  backupTask.visible = false;
  backupTask.error = '';
  backupTask.done = false;
  backupTask.backup = null;
  sessionTask = false;
  if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
}

function announceDone(): void {
  if (doneAnnounced) return;
  doneAnnounced = true;
  if (backupTask.error) toast('Резервная копия: ' + backupTask.error, 'err');
  else toast('Резервная копия готова');
  window.dispatchEvent(new CustomEvent('hp-backup-done'));
  if (hideTimer) clearTimeout(hideTimer);
  hideTimer = setTimeout(() => { dismissBackupTask(); }, 10000);
}

export async function refreshBackupTask(silent = true,
                                        showFinished = true): Promise<void> {
  try {
    const d = await api('/api/backups/task');
    const t = d.task || {};
    backupTask.running = !!t.running;
    backupTask.kind = t.kind || '';
    backupTask.scope = t.scope || '';
    backupTask.progress = Number(t.progress) || 0;
    backupTask.phase = t.phase || '';
    backupTask.log = Array.isArray(t.log) ? t.log : [];
    backupTask.started = t.started || '';
    backupTask.error = t.error || '';
    backupTask.done = !!t.done;
    backupTask.backup = t.backup || null;
    if (t.running) {
      backupTask.visible = true;
    } else if (t.done && (showFinished || sessionTask)) {
      backupTask.visible = true;
      announceDone();
    } else if (t.done) {
      // Завершённая задача из прошлой сессии (например, после перезагрузки
      // страницы) — это не событие текущего UI, виджет не показываем.
      backupTask.visible = false;
      backupTask.done = false;
      backupTask.backup = null;
      backupTask.error = '';
      doneAnnounced = true;
    }
  } catch (e) {
    if (!silent) toastErr(e);
  }
  if (backupTask.running) {
    clearTimer();
    timer = setTimeout(() => { void refreshBackupTask(true); }, 1000);
  } else {
    clearTimer();
  }
}

export async function startBackup(body: Record<string, unknown>): Promise<boolean> {
  if (backupTask.running) {
    toast('Резервное копирование уже выполняется', 'warn');
    return false;
  }
  sessionTask = true;
  doneAnnounced = false;
  try {
    const r = await api('/api/backups/create', {
      method: 'POST', body, timeoutMs: 60000 });
    if (r.task) {
      backupTask.running = !!r.task.running;
      backupTask.kind = r.task.kind || '';
      backupTask.scope = r.task.scope || '';
      backupTask.progress = Number(r.task.progress) || 0;
      backupTask.phase = r.task.phase || 'подготовка';
      backupTask.log = r.task.log || [];
      backupTask.error = r.task.error || '';
      backupTask.done = !!r.task.done;
      backupTask.backup = r.task.backup || null;
      backupTask.visible = true;
      if (backupTask.done && !backupTask.running) announceDone();
    } else {
      backupTask.running = true;
      backupTask.visible = true;
    }
    toast(r.message || 'Резервное копирование запущено');
    clearTimer();
    timer = setTimeout(() => { void refreshBackupTask(true); }, 500);
    return true;
  } catch (e) {
    sessionTask = false;
    toastErr(e);
    return false;
  }
}
