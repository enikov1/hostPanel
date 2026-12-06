<script setup lang="ts">
/* Вкладка «Антивирус»: ClamAV-проверка docroot в фоне.
   Задача живёт на сервере, поэтому вкладку можно закрыть/переключить:
   при возврате прогресс и последний результат восстанавливаются. */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import UiIcon from '../../components/UiIcon.vue';
import PageLoader from '../../components/PageLoader.vue';
import { siteState } from './siteShared';

interface AvLast {
  created: string;
  finished?: string;
  clean: boolean;
  infected: Array<{ path: string; signature: string }>;
  infected_count: number;
  files: number;
  duration: number;
  error?: string;
  version?: string;
  db_age_days?: number | null;
}

const st = ref<any>(null);
const loading = ref(true);
const scanning = ref(false);
const task = ref<any>(null);
const last = ref<AvLast | null>(null);
const history = ref<any[]>([]);
const now = ref(Date.now());
let pollTimer: ReturnType<typeof setInterval> | null = null;
let clockTimer: ReturnType<typeof setInterval> | null = null;
let alive = true;
let doneShown = false;

const site = computed(() => siteState.site);
const siteId = computed(() => site.value?.id || 0);
const running = computed(() => !!task.value?.running);
const scanDisabled = computed(() =>
  running.value || scanning.value || !st.value?.installed);
const elapsed = computed(() => {
  const t = task.value;
  if (!t || !t.started_ts) return 0;
  const end = t.running ? now.value / 1000 : (t.finished_ts || now.value / 1000);
  return Math.max(0, Math.floor(end - Number(t.started_ts)));
});
const lastLog = computed(() => {
  const lines = task.value?.log || [];
  return lines.length ? lines[lines.length - 1] : '';
});
const phaseLabel = computed(() => {
  const p = task.value?.phase;
  if (!p || p === 'scan' || p === 'подготовка') {
    return p === 'подготовка' ? 'подготовка…' : 'ClamAV проверяет файлы…';
  }
  if (p === 'готово') return 'готово';
  if (p === 'ошибка') return 'ошибка';
  return String(p);
});
const lastPill = computed(() => {
  const l = last.value;
  if (!l) return { cls: 'gray', text: 'нет данных' };
  if (l.error) return { cls: 'err', text: 'ошибка' };
  if (l.infected_count) return { cls: 'err', text: 'угроз: ' + l.infected_count };
  return { cls: 'ok', text: 'чисто' };
});

function fmtDuration(sec: number | undefined): string {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (s < 60) return s + ' с';
  const m = Math.floor(s / 60);
  const rest = s % 60;
  return m + ' мин' + (rest ? ' ' + rest + ' с' : '');
}

function fmtAge(days: number | null | undefined): string {
  if (days === null || days === undefined) return '—';
  if (days <= 0) return 'сегодня';
  return days + ' дн. назад';
}

function historyPill(h: any): { cls: string; text: string } {
  if (h.error) return { cls: 'err', text: 'ошибка' };
  if (h.infected_count) return { cls: 'err', text: 'угроз: ' + h.infected_count };
  return { cls: 'ok', text: 'чисто' };
}

function stopTimers(): void {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  if (clockTimer) { clearInterval(clockTimer); clockTimer = null; }
}

function startTimers(): void {
  stopTimers();
  clockTimer = setInterval(() => { now.value = Date.now(); }, 1000);
  pollTimer = setInterval(() => { void pollTask(); }, 1000);
}

function announce(t: any): void {
  if (!t) return;
  if (t.error) {
    toast('Антивирус: ' + String(t.error).slice(0, 300), 'err');
    return;
  }
  const r = t.result || {};
  if (r.infected_count) {
    toast('Антивирус: найдено файлов — ' + r.infected_count, 'err');
  } else {
    toast('Антивирус: угроз не найдено');
  }
}

async function loadStatus(): Promise<void> {
  if (!siteId.value) return;
  try {
    const d = await api('/api/av/status?site_id=' + siteId.value);
    st.value = d;
    task.value = d.task || null;
    last.value = d.last || null;
    history.value = d.history || [];
    scanning.value = !!task.value?.running;
    if (task.value?.running) {
      doneShown = false;
      startTimers();
    } else {
      stopTimers();
    }
  } catch (e) {
    toastErr(e);
  } finally {
    loading.value = false;
  }
}

async function pollTask(): Promise<void> {
  if (!alive) return;
  try {
    const d = await api('/api/av/task');
    const t = d.task || {};
    task.value = t;
    if (t.running) {
      scanning.value = true;
      return;
    }
    scanning.value = false;
    stopTimers();
    await loadStatus();
    if (!doneShown) {
      doneShown = true;
      announce(t);
    }
  } catch (e) {
    scanning.value = false;
    stopTimers();
    toastErr(e);
  }
}

async function scan(): Promise<void> {
  if (!site.value || scanDisabled.value) return;
  if (running.value) {
    toast('Проверка уже выполняется' +
      (task.value?.domain ? ': ' + task.value.domain : ''), 'warn');
    return;
  }
  doneShown = false;
  scanning.value = true;
  try {
    const r = await api('/api/av/scan', { method: 'POST',
      body: { id: site.value.id }, timeoutMs: 60000 });
    task.value = r.task || null;
    if (r.task?.running) {
      toast(r.message || 'проверка запущена');
      startTimers();
    } else {
      scanning.value = false;
      await loadStatus();
      toast(r.message || 'проверка завершена');
      if (!doneShown && r.task) {
        doneShown = true;
        announce(r.task);
      }
    }
  } catch (e) {
    scanning.value = false;
    stopTimers();
    toastErr(e);
  }
}

function downloadReport(): void {
  if (!last.value) return;
  const data = {
    site: site.value?.domain || '',
    generated: new Date().toISOString(),
    result: last.value,
  };
  const blob = new Blob([JSON.stringify(data, null, 2)],
    { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = ('av-' + (site.value?.domain || 'site') + '-' +
    String(last.value.created || '').replace(/[^\w.-]+/g, '_') + '.json');
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

watch(siteId, (v, old) => {
  if (!v || v === old) return;
  stopTimers();
  task.value = null;
  last.value = null;
  history.value = [];
  scanning.value = false;
  loading.value = true;
  doneShown = false;
  void loadStatus();
});

onMounted(() => { void loadStatus(); });
onBeforeUnmount(() => {
  alive = false;
  stopTimers();
});
</script>

<template>
  <div v-if="siteState.site">
    <div class="card">
      <div class="card-h">
        <span class="card-t">Антивирус файлов</span>
        <span class="card-spacer"></span>
        <span v-if="st?.installed" class="pill ok"><span class="dot"></span>ClamAV</span>
        <span v-else-if="st" class="pill warn">не установлен</span>
      </div>

      <PageLoader v-if="loading" text="Проверяю ClamAV…" />
      <template v-else>
        <div v-if="st && !st.installed" class="notice warn">
          ClamAV не установлен. Установите его в разделе
          <router-link to="/software">«Установка ПО»</router-link>.
        </div>
        <template v-else>
          <div class="av-top">
            <div class="av-meta">
              <div>
                <span class="faint">Версия</span>
                <b class="mono">{{ st?.version || '—' }}</b>
              </div>
              <div>
                <span class="faint">База сигнатур</span>
                <b>{{ fmtAge(st?.db_age_days) }}</b>
              </div>
            </div>
            <button class="btn primary" :disabled="scanDisabled" @click="scan()">
              <span v-if="running || scanning" class="spinner"
                    style="width:14px;height:14px"></span>
              <UiIcon v-else name="shield" :size="15" />
              {{ running || scanning ? 'Проверка выполняется…' : 'Проверить сайт' }}
            </button>
          </div>

          <div class="notice info" style="margin-top:12px">
            Проверяются все файлы папки сайта, включая загруженные через
            файловый менеджер, FTP/SFTP и самим сайтом. Панель ничего не
            удаляет — только показывает путь и сигнатуру.
          </div>

          <div v-if="running" class="av-run">
            <div class="av-run-h">
              <span class="spinner"></span>
              <b>Проверка идёт в фоне</b>
              <span class="faint">{{ task?.domain || site?.domain || '' }}</span>
              <span class="av-time mono">{{ fmtDuration(elapsed) }}</span>
            </div>
            <div class="av-bar"><i></i></div>
            <div class="av-run-note">
              <span>{{ phaseLabel }}</span>
              <span v-if="lastLog" class="faint"> · {{ lastLog }}</span>
            </div>
            <div class="faint" style="font-size:11.5px;margin-top:6px">
              Можно перейти на другую страницу — проверка продолжится,
              результат сохранится в карточке сайта.
            </div>
          </div>
        </template>
      </template>
    </div>

    <div v-if="!loading && st?.installed && last" class="card" style="margin-top:12px">
      <div class="card-h">
        <span class="card-t">Последняя проверка</span>
        <span class="card-spacer"></span>
        <span class="pill" :class="lastPill.cls">{{ lastPill.text }}</span>
      </div>
      <div class="av-last-meta">
        <span class="mono">{{ last.created }}</span>
        <span class="faint">·</span>
        <span>{{ last.files }} файлов</span>
        <span class="faint">·</span>
        <span>{{ fmtDuration(last.duration) }}</span>
        <span class="card-spacer"></span>
        <button class="btn sm" @click="downloadReport()">
          <UiIcon name="down" :size="13" /> Скачать отчёт
        </button>
      </div>
      <div v-if="last.error" class="notice err" style="margin-top:10px">
        {{ last.error }}
      </div>
      <div v-else-if="last.clean" class="notice ok" style="margin-top:10px">
        ClamAV не нашёл вирусов и вредоносных скриптов.
      </div>
      <div v-else class="twrap" style="margin-top:10px">
        <table>
          <thead><tr><th>Файл</th><th>Сигнатура</th></tr></thead>
          <tbody>
            <tr v-for="(f, i) in last.infected" :key="i">
              <td class="mono" style="overflow-wrap:anywhere">{{ f.path }}</td>
              <td class="mono">{{ f.signature }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="last.infected_count > last.infected.length"
             class="faint" style="font-size:11.5px;padding:6px 4px">
          Показаны первые {{ last.infected.length }} из {{ last.infected_count }}.
        </div>
      </div>
    </div>

    <div v-else-if="!loading && st?.installed && !last" class="card"
         style="margin-top:12px">
      <div class="empty">Проверок этого сайта ещё не было.</div>
    </div>

    <div v-if="!loading && st?.installed && history.length > 1" class="card"
         style="margin-top:12px;padding:6px 10px">
      <div class="card-h" style="padding:8px 4px 4px">
        <span class="card-t">История проверок</span>
        <span class="faint" style="font-size:11.5px">последние {{ history.length }}</span>
      </div>
      <div class="twrap">
        <table>
          <thead><tr>
            <th>Дата</th><th>Статус</th><th>Файлов</th><th>Время</th>
          </tr></thead>
          <tbody>
            <tr v-for="(h, i) in history" :key="i">
              <td class="mono">{{ h.created }}</td>
              <td>
                <span class="pill" :class="historyPill(h).cls">
                  {{ historyPill(h).text }}</span>
              </td>
              <td>{{ h.files ?? '—' }}</td>
              <td class="faint">{{ fmtDuration(h.duration) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<style scoped>
.av-top {
  display: flex; align-items: center; justify-content: space-between;
  gap: 16px; flex-wrap: wrap;
}
.av-meta { display: flex; gap: 28px; flex-wrap: wrap; }
.av-meta > div { display: flex; flex-direction: column; gap: 2px; }
.av-meta b { font-size: 13px; }
.av-run {
  margin-top: 14px; padding: 12px; border: 1px solid var(--border-2);
  border-radius: 10px; background: var(--sel);
}
.av-run-h { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.av-time { margin-left: auto; font-size: 12px; color: var(--muted); }
.av-bar {
  height: 7px; border-radius: 5px; background: var(--hover);
  overflow: hidden; margin: 8px 0 7px;
}
.av-bar i {
  display: block; width: 35%; height: 100%; background: var(--primary);
  border-radius: 5px; animation: av-slide 1.3s ease-in-out infinite;
}
.av-run-note { font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
.av-last-meta {
  display: flex; align-items: center; gap: 7px; flex-wrap: wrap;
  font-size: 12.5px; margin-bottom: 2px;
}
@keyframes av-slide {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(320%); }
}
</style>
