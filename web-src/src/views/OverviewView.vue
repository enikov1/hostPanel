<script setup lang="ts">
/* ============ Страница «Обзор» (старый id 'overview') ============ */
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue';
import { useRouter } from 'vue-router';
import { api } from '../api/client';
import { toastErr } from '../lib/toast';
import { fmtSize, fmtDate, humanUptime } from '../lib/format';
import { drawLine, cssVar } from '../lib/charts';
import { me } from '../stores';
import StatCard from '../components/StatCard.vue';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PageLoader from '../components/PageLoader.vue';
import BrandLogo from '../components/BrandLogo.vue';
import type { OverviewData, SvcInfo, NotificationItem, SystemInfo } from './monitoring/types';

const router = useRouter();

/** feather-иконка для служб без брендового логотипа */
function svcFallback(name: string): string {
  const n = (name || '').toLowerCase();
  if (n.startsWith('fail2ban')) return 'shield';
  if (n.startsWith('postfix')) return 'ext';
  if (n.startsWith('dovecot')) return 'archive';
  if (n.startsWith('memcached')) return 'zap';
  if (n.startsWith('cron')) return 'clock';
  return 'pkg';
}

const d = ref<OverviewData | null>(null);
const loadError = ref('');
const cpuCanvas = ref<HTMLCanvasElement | null>(null);
let timer: ReturnType<typeof setInterval> | null = null;

const m = computed(() => d.value?.metrics);
const hist = computed<number[]>(() => {
  const h = m.value?.hist || [];
  return h.length ? h : [0, 0];
});
const sitesLoad = computed(() => d.value?.sites_load || { cpu: 0, mem_mb: 0, php_workers: 0 });
const svcTop = computed<SvcInfo[]>(() =>
  ((d.value?.services || []) as SvcInfo[]).filter((s) => s.exists).slice(0, 7));
const notices = computed<NotificationItem[]>(() =>
  ((d.value?.notifications || []) as NotificationItem[]).slice(0, 6));

/* ---- чек-лист «Первые шаги»: от нуля до готового сайта ---- */
interface QsStep { done: boolean; t: string; d: string; path: string; query?: Record<string, string> }
const quickStart = computed<QsStep[] | null>(() => {
  if (!d.value) return null;
  const svcs = d.value.services || [];
  const phpOk = svcs.some((s) => s.exists && /^php[\d.]+-fpm$/.test(s.name));
  const mailOk = svcs.some((s) => s.exists && (s.name === 'postfix' || s.name === 'dovecot'));
  const steps: QsStep[] = [
    { done: !me.must_change_password, t: 'Сменить стандартный пароль панели',
      d: 'Вход admin/admin небезопасен', path: '/settings' },
    { done: phpOk, t: 'Установить PHP (или Node.js) для сайта',
      d: 'Раздел «Установка ПО» — одна кнопка', path: '/software' },
    { done: d.value.sites_count > 0, t: 'Создать первый сайт',
      d: 'Мастер за минуту соберёт сайт и базу', path: '/sites', query: { wizard: '1' } },
    { done: d.value.dbs_count > 0, t: 'Создать базу данных',
      d: 'Нужна для WordPress, магазинов и т.п.', path: '/databases', query: { create: '1' } },
    { done: mailOk, t: 'Настроить почту на своём домене',
      d: 'Свой ящик вида info@ваш-домен.ru', path: '/mail' },
    { done: d.value.backups_count > 0, t: 'Сделать первую резервную копию',
      d: 'Страховка от потери данных', path: '/backups' },
  ];
  return steps;
});
const qsLeft = computed(() => (quickStart.value || []).filter((s) => !s.done).length);

function qsGo(s: QsStep): void {
  router.push(s.query ? { path: s.path, query: s.query } : s.path);
}

function goSitesWizard(): void {
  router.push({ path: '/sites', query: { wizard: '1' } });
}
function goCreateBackup(): void {
  router.push({ path: '/backups', query: { create: '1' } });
}
function goPackages(): void {
  router.push('/packages');
}
function goServices(): void {
  router.push('/services');
}

/* ---- данные ---- */
let inFlight = false;

async function load(first = false): Promise<void> {
  if (inFlight) return; // медленный ответ не должен наслаиваться на новый
  inFlight = true;
  try {
    const r = await api('/api/overview');
    d.value = r;
    loadError.value = '';
    await nextTick();
    drawChart();
  } catch (e) {
    loadError.value = (e as Error).message || String(e);
    if (first) toastErr(e); /* поллинг уже идёт — ошибки тихо */
  } finally { inFlight = false; }
}

function drawChart(): void {
  drawLine(cpuCanvas.value,
    [{ data: hist.value.length ? hist.value : [0], color: cssVar('--primary'), fill: true }],
    { max: 100, labels: ['60 с назад', 'сейчас'] });
}

async function clearNotices(): Promise<void> {
  try {
    await api('/api/notifications/read', { method: 'POST', body: {} });
    window.dispatchEvent(new Event('hp-notifications-cleared'));
    await load();
  } catch (e) { toastErr(e); }
}

function cpuBar(): string {
  const cpu = m.value?.cpu ?? 0;
  return cpu > 85 ? 'err' : cpu > 60 ? 'warn' : 'ok';
}
function ramBar(): string {
  return (m.value?.ram.percent ?? 0) > 90 ? 'err' : 'ok';
}
function diskBar(): string {
  const p = m.value?.disk.percent ?? 0;
  return p > 90 ? 'err' : p > 75 ? 'warn' : 'ok';
}
/** Скорость сети: малые значения — в Кбит/с, чтобы не показывать «0,0». */
function netText(n: any): string {
  if (!n || n.available === false) return '—';
  const a = Number(n.in_mbit) || 0;
  const b = Number(n.out_mbit) || 0;
  if (Math.max(a, b) >= 1) return a.toFixed(1) + ' / ' + b.toFixed(1) + ' Мбит/с';
  return Math.round(a * 1000) + ' / ' + Math.round(b * 1000) + ' Кбит/с';
}

function svcPillCls(s: SvcInfo): string {
  return s.state === 'active' ? 'ok' : s.state === 'inactive' ? 'gray' : 'err';
}
function svcPillTxt(s: SvcInfo): string {
  return s.state === 'active' ? 'работает' : 'остановлена';
}

/* ---- детальная информация о системе ---- */
const sysOpen = ref(false);
const sysLoading = ref(false);
const sysError = ref('');
const sysData = ref<SystemInfo | null>(null);

async function openSystemInfo(): Promise<void> {
  sysOpen.value = true;
  sysLoading.value = true;
  sysError.value = '';
  sysData.value = null;
  try {
    sysData.value = await api('/api/system/info');
  } catch (e: any) {
    sysError.value = (e && e.message) || String(e);
  }
  sysLoading.value = false;
}

function cpuTitle(): string {
  const model = m.value?.cpu_model || 'Процессор';
  const mhz = Number(m.value?.cpu_mhz) || 0;
  const cores = m.value?.cores || 0;
  return model + (mhz ? ' ' + mhz.toFixed(3) + ' MHz' : '') +
    ' (' + cores + ' cores)';
}

/** Байты в мегабайты — для строки «907 / 7940 MB». */
function mbText(bytes: number | undefined): string {
  return Math.round((Number(bytes) || 0) / (1024 * 1024)) + ' MB';
}

function gbText(bytes: number | undefined): string {
  const gb = (Number(bytes) || 0) / 1024 ** 3;
  return gb.toFixed(gb >= 100 ? 1 : 2) + ' GB';
}

function swapText(): string {
  const s = m.value?.swap;
  if (!s || !s.total) return '0 MB';
  return mbText(s.used) + ' / ' + mbText(s.total);
}

function mhzText(v: number | undefined): string {
  const mhz = Number(v) || 0;
  return mhz ? mhz.toFixed(3) : '—';
}

function pctText(v: number | undefined): string {
  return (Number(v) || 0).toFixed(1) + '%';
}

onMounted(() => {
  load(true);
  timer = setInterval(() => { void load(); }, 5000);
});
onBeforeUnmount(() => { if (timer) clearInterval(timer); });
</script>

<template>
  <div v-table>
    <PageLoader v-if="!d && !loadError" text="Собираем состояние сервера…" />
    <div v-else-if="!d && loadError" class="empty">
      Не удалось получить состояние сервера: {{ loadError }}
      <button class="btn sm" style="margin-left:8px" @click="load(true)">Повторить</button>
    </div>
    <template v-if="d">
      <div v-if="loadError" class="notice err" style="margin-bottom:12px">
        Не удалось обновить данные: {{ loadError }} — показаны последние известные.
      </div>
      <!-- чек-лист «Первые шаги» -->
      <div v-if="qsLeft === 0" class="notice ok" style="margin-bottom:16px">
        <UiIcon name="check" :size="15" />
        Все первые шаги выполнены — сервер полностью готов к работе. Ниже — текущее состояние.
      </div>
      <div v-else class="card" style="margin-bottom:16px">
        <div class="card-h"><span class="card-t">Первые шаги</span><span class="card-spacer"></span>
          <span class="pill info">осталось шагов: {{ qsLeft }}</span></div>
        <div v-for="s in quickStart" :key="s.t" class="qs-item">
          <span class="qs-ico" :class="s.done ? 'done' : 'todo'">
            <UiIcon :name="s.done ? 'check' : 'clock'" :size="14" />
          </span>
          <span class="qs-t" :style="s.done ? 'text-decoration:line-through;color:var(--faint)' : ''">
            {{ s.t }}<small v-if="!s.done">{{ s.d }}</small>
          </span>
          <button v-if="!s.done" class="btn sm" @click="qsGo(s)">Перейти →</button>
        </div>
      </div>

      <!-- метрики -->
      <div class="grid g4" style="margin-bottom:16px">
        <StatCard ic="cpu" cls="c1" :val="(m?.cpu ?? 0) + '%'"
                  :label="'Процессор (' + (m?.cores ?? 0) + ' ядер)'"
                  :bar-pct="m?.cpu ?? 0" :bar-cls="cpuBar()" />
        <StatCard ic="server" cls="c2"
                  :val="fmtSize(m?.ram.used) + ' / ' + fmtSize(m?.ram.total)"
                  label="Оперативная память" :bar-pct="m?.ram.percent ?? 0" :bar-cls="ramBar()" />
        <StatCard ic="archive" cls="c3" :val="(m?.disk.percent ?? 0) + '%'"
                  :label="'Диск занят (' + fmtSize(m?.disk.used) + ' из ' + fmtSize(m?.disk.total) + ')'"
                  :bar-pct="m?.disk.percent ?? 0" :bar-cls="diskBar()" />
        <StatCard ic="activity" cls="c4" :val="netText(m?.net)"
                  label="Сеть (вход / выход)" :bar-pct="null" />
      </div>

      <!-- детальная информация о системе -->
      <div class="card sys-card" style="margin-bottom:16px">
        <div class="card-h">
          <span class="card-t">Информация о системе</span>
          <span class="card-spacer"></span>
          <span v-if="m?.os" class="pill gray">{{ m.os.name }}</span>
          <button class="btn sm" @click="openSystemInfo">
            <UiIcon name="activity" :size="14" /> Подробнее
          </button>
        </div>
        <div class="sys-grid">
          <div class="si si-wide">
            <div class="si-l">Процессор</div>
            <div class="si-v mono">{{ cpuTitle() }}</div>
            <button class="si-more" @click="openSystemInfo">Подробнее</button>
          </div>
          <div class="si">
            <div class="si-l">Оперативная память</div>
            <div class="si-v">{{ mbText(m?.ram.used) }} / {{ mbText(m?.ram.total) }}</div>
            <div class="bar"><i :class="ramBar()" :style="{ width: (m?.ram.percent ?? 0) + '%' }"></i></div>
          </div>
          <div class="si">
            <div class="si-l">Размер дискового пространства</div>
            <div class="si-v">{{ gbText(m?.disk.total) }}
              <span class="faint">занято {{ pctText(m?.disk.percent) }}</span></div>
            <div class="bar"><i :class="diskBar()" :style="{ width: (m?.disk.percent ?? 0) + '%' }"></i></div>
            <button class="si-more" @click="openSystemInfo">Подробнее</button>
          </div>
          <div class="si">
            <div class="si-l">Файл подкачки (swap)</div>
            <div class="si-v">{{ swapText() }}</div>
          </div>
          <div class="si">
            <div class="si-l">Средняя загрузка (1, 5, 15 мин)</div>
            <div class="si-v mono">{{ (m?.load || []).join('  ') }}</div>
          </div>
          <div class="si">
            <div class="si-l">Продолжительность работы</div>
            <div class="si-v">{{ humanUptime(m?.uptime_sec ?? 0) }}</div>
          </div>
          <div class="si">
            <div class="si-l">Количество процессов</div>
            <div class="si-v">{{ m?.processes ?? '—' }}</div>
            <button class="si-more" @click="openSystemInfo">Подробнее</button>
          </div>
        </div>
        <div class="row" style="margin-top:14px;flex-wrap:wrap;gap:10px">
          <button class="btn" @click="goServices">
            <UiIcon name="server" :size="15" /> Перейти в раздел</button>
          <span class="faint" style="font-size:12px">
            <template v-if="m?.os">Ядро {{ m.os.kernel }} · {{ m.os.arch }} · {{ m.os.hostname }}</template>
          </span>
        </div>
      </div>

      <div class="split">
        <div>
          <div class="card">
            <div class="card-h"><span class="card-t">Нагрузка процессора</span>
              <span class="card-spacer"></span>
              <span class="pill info"><span class="dot pulse"></span>в реальном времени</span></div>
            <canvas ref="cpuCanvas" class="chart"></canvas>
            <div class="muted" style="font-size:12.5px;margin-top:8px">
              Аптайм: <b>{{ humanUptime(m?.uptime_sec ?? 0) }}</b> ·
              Load average: <b>{{ (m?.load || []).join(' / ') }}</b>
            </div>
          </div>
          <div class="card">
            <div class="card-h"><span class="card-t">Нагрузка сайтов на систему</span></div>
            <div class="kv">
              <b>PHP-воркеры (все сайты)</b><span>{{ sitesLoad.php_workers }}</span>
              <b>CPU всех сайтов</b><span>{{ sitesLoad.cpu }}%</span>
              <b>Память всех сайтов</b><span>{{ fmtSize(sitesLoad.mem_mb * 1024 * 1024) }}</span>
            </div>
            <div class="row" style="margin-top:12px">
              <button class="btn primary" @click="goSitesWizard">
                <UiIcon name="plus" :size="15" />Создать сайт</button>
              <button class="btn" @click="goCreateBackup">
                <UiIcon name="archive" :size="15" />Создать бэкап</button>
              <button class="btn" @click="goPackages">
                <UiIcon name="pkg" :size="15" />Обновления</button>
            </div>
          </div>
        </div>
        <div>
          <div class="card">
            <div class="card-h"><span class="card-t">Сайты</span><span class="card-spacer"></span>
              <span class="pill gray">{{ d.sites_enabled }} из {{ d.sites_count }} активны</span></div>
            <div v-if="d.sites_maintenance" class="notice warn" style="margin-bottom:8px">
              {{ d.sites_maintenance }} сайт(ов) в режиме обслуживания</div>
            <div class="kv">
              <b>Базы данных</b><span>{{ d.dbs_count }}</span>
              <b>Резервные копии</b><span>{{ d.backups_count }}</span>
            </div>
          </div>
          <div class="card">
            <div class="card-h"><span class="card-t">Службы</span><span class="card-spacer"></span>
              <button class="btn sm" @click="goServices">все →</button></div>
            <div v-if="!svcTop.length" class="empty">нет данных</div>
            <div v-for="s in svcTop" :key="s.name"
                 class="row" style="justify-content:space-between;padding:5px 0">
              <span class="mono"><BrandLogo :brand="s.name" :size="16" :fallback="svcFallback(s.name)" /> {{ s.name }}</span>
              <span class="pill" :class="svcPillCls(s)">{{ svcPillTxt(s) }}</span>
            </div>
          </div>
          <div class="card">
            <div class="card-h"><span class="card-t">События</span><span class="card-spacer"></span>
              <button class="btn sm" @click="clearNotices">очистить</button></div>
            <div v-if="!notices.length" class="empty">событий нет</div>
            <div v-for="(n, i) in notices" :key="i"
                 style="padding:6px 0;border-bottom:1px solid var(--border);font-size:13px">
              {{ n.text }}
              <div class="faint" style="font-size:11.5px">{{ fmtDate(n.ts) }}</div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- подробная информация о системе -->
    <AppModal :open="sysOpen" title="Информация о системе" wide
              @close="sysOpen = false">
      <PageLoader v-if="sysLoading" text="Собираем данные о системе…" />
      <div v-else-if="sysError" class="notice err">
        Не удалось получить данные: {{ sysError }}
        <button class="btn sm" style="margin-left:8px" @click="openSystemInfo()">
          Повторить</button>
      </div>
      <template v-else-if="sysData">
        <div class="sys-modal">
          <div class="sys-sect">
            <div class="sys-sect-t">Операционная система</div>
            <div class="kv">
              <b>Система</b><span>{{ sysData.os.name }}</span>
              <b>Ядро</b><span class="mono">{{ sysData.os.kernel }} · {{ sysData.os.arch }}</span>
              <b>Сервер</b><span class="mono">{{ sysData.os.hostname }}</span>
              <b>Виртуализация</b><span>{{ sysData.os.virt || 'физический сервер' }}</span>
              <b>Часовой пояс</b><span>{{ sysData.os.timezone || '—' }}</span>
            </div>
          </div>

          <div class="sys-sect">
            <div class="sys-sect-t">Процессор</div>
            <div class="kv">
              <b>Модель</b><span>{{ sysData.cpu.model }}</span>
              <b>Частота</b><span>{{ mhzText(sysData.cpu.mhz) }} MHz</span>
              <b>Ядра / потоки</b><span>{{ sysData.cpu.cores }} / {{ sysData.cpu.threads }}</span>
              <b>Нагрузка</b><span>{{ (sysData.load || []).join(' · ') }}</span>
            </div>
            <div v-if="sysData.cpu.mhz_all.length > 1" class="sys-mhz">
              <span v-for="(v, i) in sysData.cpu.mhz_all" :key="i" class="chip mono">
                #{{ i }} · {{ mhzText(v) }} MHz</span>
            </div>
          </div>

          <div class="sys-sect">
            <div class="sys-sect-t">Память и подкачка</div>
            <div class="kv">
              <b>Оперативная память</b><span>{{ mbText(sysData.ram.used) }} / {{ mbText(sysData.ram.total) }} ({{ pctText(sysData.ram.percent) }})</span>
              <b>Свободно</b><span>{{ mbText(sysData.ram.available) }}</span>
              <b>Кеш и буферы</b><span>{{ mbText(sysData.ram.cached + sysData.ram.buffers) }}</span>
              <b>Файл подкачки</b><span>{{ sysData.swap.total ? mbText(sysData.swap.used) + ' / ' + mbText(sysData.swap.total) : 'не используется (0 MB)' }}</span>
            </div>
            <div class="bar" style="margin-top:8px"><i
              :class="ramBar()" :style="{ width: sysData.ram.percent + '%' }"></i></div>
          </div>

          <div class="sys-sect">
            <div class="sys-sect-t">Диски</div>
            <div class="twrap">
              <table>
                <thead><tr><th>Точка</th><th>Устройство</th><th>ФС</th>
                  <th>Всего</th><th>Занято</th><th>Свободно</th></tr></thead>
                <tbody>
                  <tr v-for="disk in sysData.disks" :key="disk.mount">
                    <td class="mono">{{ disk.mount }}</td>
                    <td class="mono faint">{{ disk.device }}</td>
                    <td>{{ disk.fs }}</td>
                    <td>{{ gbText(disk.total) }}</td>
                    <td>{{ gbText(disk.used) }} <span class="faint">({{ pctText(disk.percent) }})</span></td>
                    <td>{{ gbText(disk.free) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div class="sys-sect">
            <div class="sys-sect-t">Процессы
              <span class="faint sys-sect-hint">по нагрузке CPU</span></div>
            <div class="muted" style="font-size:12.5px;margin-bottom:8px">
              Всего процессов: <b>{{ sysData.processes }}</b> · в таблице все,
              отсортированы по CPU · аптайм:
              <b>{{ humanUptime(sysData.uptime_sec) }}</b>
            </div>
            <div class="twrap proc-scroll">
              <table>
                <thead><tr><th>PID</th><th>Процесс</th><th>CPU</th>
                  <th>Память</th><th>RSS</th><th>Команда</th></tr></thead>
                <tbody>
                  <tr v-for="p in sysData.top" :key="p.pid">
                    <td class="mono">{{ p.pid }}</td>
                    <td><b>{{ p.name }}</b></td>
                    <td>{{ p.cpu.toFixed(1) }}%</td>
                    <td>{{ p.mem.toFixed(1) }}%</td>
                    <td>{{ fmtSize(p.rss) }}</td>
                    <td class="mono faint" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
                        :title="p.args">{{ p.args }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div class="sys-sect">
            <div class="sys-sect-t">Сетевые интерфейсы</div>
            <div v-if="!sysData.interfaces.length" class="empty">нет данных</div>
            <div class="chips">
              <span v-for="a in sysData.interfaces" :key="a.ip + a.iface" class="chip mono">
                {{ a.ip }}<template v-if="a.prefix">/{{ a.prefix }}</template>
                <span class="faint">{{ a.iface }}</span>
              </span>
            </div>
          </div>
        </div>
      </template>
      <template #footer>
        <button class="btn primary" @click="sysOpen = false">Понятно</button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.sys-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 26px;
}
.si { padding: 10px 0; border-bottom: 1px solid var(--border-2); min-width: 0; }
.si-wide { grid-column: 1 / -1; }
.si-l { font-size: 11.5px; font-weight: 600; color: var(--faint);
  text-transform: uppercase; letter-spacing: .04em; margin-bottom: 4px; }
.si-v { font-size: 14px; color: var(--text); overflow-wrap: anywhere; }
.si .bar { margin-top: 6px; max-width: 340px; }
.si-more {
  margin-top: 5px; padding: 0; border: 0; background: none;
  color: var(--primary); font: 500 12px/1.4 var(--font); cursor: pointer;
}
.si-more:hover { text-decoration: underline; }
.sys-modal { display: flex; flex-direction: column; gap: 18px; }
.sys-sect-t { font-size: 13px; font-weight: 700; color: var(--text);
  margin-bottom: 7px; padding-bottom: 5px; border-bottom: 1px solid var(--border); }
.sys-sect-hint { font-size: 11px; font-weight: 500; text-transform: none;
  letter-spacing: 0; margin-left: 6px; }
.proc-scroll { max-height: 420px; overflow: auto; }
.proc-scroll thead th { position: sticky; top: 0; background: var(--panel);
  z-index: 1; }
.sys-mhz { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
.sys-mhz .chip { font-size: 11px; }
@media (max-width: 700px) {
  .sys-grid { grid-template-columns: 1fr; }
  .si-wide { grid-column: auto; }
}
</style>
