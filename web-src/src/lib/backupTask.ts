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

function clearTimer(): void {
  if (timer) { clearTimeout(timer); timer = null; }
}

export function dismissBackupTask(): void {
  backupTask.visible = false;
  backupTask.error = '';
  backupTask.done = false;
  backupTask.backup = null;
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

export async function refreshBackupTask(silent = true): Promise<void> {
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
    if (t.running) backupTask.visible = true;
    if (t.done && !t.running) {
      backupTask.visible = true;
      announceDone();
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
      backupTask.error = '';
      backupTask.done = false;
      backupTask.backup = null;
      backupTask.visible = true;
    } else {
      backupTask.running = true;
      backupTask.visible = true;
    }
    toast(r.message || 'Резервное копирование запущено');
    clearTimer();
    timer = setTimeout(() => { void refreshBackupTask(true); }, 500);
    return true;
  } catch (e) {
    toastErr(e);
    return false;
  }
}
