<script setup lang="ts">
/* ============ Страница «Живучесть» (старый id 'health') ============ */
import { ref, onMounted, onBeforeUnmount, nextTick } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import { fmtDate } from '../lib/format';
import { drawUptime } from '../lib/charts';
import UiIcon from '../components/UiIcon.vue';
import type { SiteRow, HealthReport } from './monitoring/types';

interface HealthRow { s: SiteRow; h: HealthReport | null }

const rows = ref<HealthRow[]>([]);
const loading = ref(true);
const loadErr = ref('');
const sparks = new Map<number, HTMLCanvasElement>();
let timer: ReturnType<typeof setInterval> | null = null;
let inFlight = false;

function setSpark(id: number, el: unknown): void {
  if (el instanceof HTMLCanvasElement) sparks.set(id, el);
  else sparks.delete(id);
}

function upPillCls(u: number | null | undefined): string {
  if (u == null) return 'gray';
  return u >= 99.5 ? 'ok' : u >= 97 ? 'warn' : 'err';
}
function upPillTxt(u: number | null | undefined): string {
  return u == null ? 'нет данных' : u + '%';
}
function respTxt(r: HealthRow): string {
  const last = r.h?.last;
  if (!last) return '—';
  return last.ok ? last.ms + ' мс' : 'HTTP ' + (last.code || '—');
}
function respTitle(r: HealthRow): string {
  const last = r.h?.last;
  if (!last) return '';
  if (last.error) return last.error;
  if (last.via === 'public' || last.via === 'public-fallback')
    return 'Проверка через публичный домен (как видит посетитель)';
  return 'Проверка локального nginx';
}
function respCls(r: HealthRow): string {
  const last = r.h?.last;
  if (!last) return '';
  return last.ok ? 'ok' : 'err';
}
function extTxt(r: HealthRow): string {
  const ext = r.h?.last?.ext;
  if (!ext) return '';
  return ext.ok ? 'внешн. ок' : 'внешн. fail';
}
function extCls(r: HealthRow): string {
  const ext = r.h?.last?.ext;
  if (!ext) return '';
  return ext.ok ? 'ok' : 'err';
}
function incCount(r: HealthRow): number {
  return (r.h?.incidents || []).length;
}

function resetHealth(r: HealthRow): void {
  confirmDlg('Сбросить историю проверок?',
    'Для сайта ' + r.s.domain + ' будут удалены накопленные проверки, ' +
    'проценты доступности и инциденты. Следующая проверка начнёт историю заново.',
    async () => {
      try {
        const res = await api('/api/site/' + r.s.id + '/health_reset',
          { method: 'POST', body: {} });
        toast(res.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

async function load(): Promise<void> {
  if (inFlight) return; // не наслаиваем опросы
  inFlight = true;
  loadErr.value = '';
  let sites: SiteRow[];
  try {
    sites = (await api('/api/sites')).sites;
  } catch (e: any) {
    rows.value = [];
    loadErr.value = (e && e.message) || String(e);
    toastErr(e);
    loading.value = false;
    inFlight = false;
    return;
  }
  const rs: HealthRow[] = await Promise.all(sites.map(async (s) => {
    let h: HealthReport | null = null;
    try { h = (await api('/api/site/' + s.id + '/health')).report; } catch (e) { /* сайт без отчёта */ }
    return { s, h };
  }));
  rows.value = rs;
  await nextTick();
  rs.forEach((r) => {
    if (r.h && r.h.series) {
      drawUptime(sparks.get(r.s.id) || null, r.h.series.slice(-140));
    }
  });
  loading.value = false;
  inFlight = false;
}

onMounted(() => {
  void load();
  // страница про состояние «прямо сейчас» — обновляем раз в 30 секунд
  timer = setInterval(() => { void load(); }, 30000);
});
onBeforeUnmount(() => { if (timer) clearInterval(timer); });
</script>

<template>
  <div v-table>
    <div v-if="loading" class="empty loading">Загрузка…</div>
    <div v-else-if="loadErr" class="notice err">Не удалось загрузить данные: {{ loadErr }}</div>
    <div v-else class="card" style="padding:6px 10px">
      <div class="twrap"><table>
        <thead><tr>
          <th>Сайт</th><th>Доступность 24 ч</th><th>7 дней</th><th>Ответ</th>
          <th>Инциденты</th><th>Проверки (12 ч)</th><th></th>
        </tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="r.s.id">
            <td><b>{{ r.s.domain }}</b>
              <span v-if="r.s.cdn === 'cloudflare'" class="pill info"
                    title="Домен proxied через Cloudflare: проверяем публичный ответ (то, что видят посетители), при неудаче — локальный nginx">
                Cloudflare</span>
              <span v-if="!r.s.enabled" class="pill warn">отключён</span>
              <span v-if="r.s.maintenance" class="pill warn">обслуживание</span></td>
            <td><span class="pill" :class="upPillCls(r.h?.uptime_24h)">{{ upPillTxt(r.h?.uptime_24h) }}</span></td>
            <td>{{ r.h?.uptime_7d != null ? r.h.uptime_7d + '%' : '—' }}</td>
            <td>
              <span v-if="r.h?.last" class="pill" :class="respCls(r)"
                    :title="respTitle(r)">{{ respTxt(r) }}</span>
              <template v-else>—</template>
              <span v-if="extTxt(r)" class="pill" :class="extCls(r)"
                    :title="extCls(r) === 'ok'
                      ? 'Проверка через публичный IP сервера'
                      : 'Через публичный IP сайт недоступен: проверьте файрвол/порты'">
                {{ extTxt(r) }}</span>
            </td>
            <td>
              <template v-if="incCount(r)">
                <span class="pill err">{{ incCount(r) }}</span>
                <div class="faint" style="font-size:11.5px">
                  последний: {{ fmtDate((r.h?.incidents || [])[0]?.start) }}</div>
              </template>
              <span v-else class="pill ok">0</span>
            </td>
            <td style="min-width:200px">
              <canvas class="spark" :ref="(el) => setSpark(r.s.id, el)"></canvas>
            </td>
            <td>
              <button class="btn sm" title="Сбросить историю проверок"
                      @click="resetHealth(r)">
                <UiIcon name="refresh" :size="13" /> Сброс</button>
            </td>
          </tr>
        </tbody>
      </table></div>
    </div>
    <div class="notice info">
      Панель сама проверяет каждый включённый сайт раз в минуту (интервал меняется в настройках).
      Инциденты и уведомления о недоступности появляются автоматически.
    </div>
  </div>
</template>
