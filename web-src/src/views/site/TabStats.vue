<script setup lang="ts">
/* ============ Вкладка «Статистика» карточки сайта ============
   Фильтры (период, код, IP, URL, только ошибки/боты), графики
   запросов/трафика и почасовой активности, коды статусов,
   топ страниц / IP / ботов / источников / User-Agent. */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue';
import { api } from '../../api/client';
import { drawLine, cssVar } from '../../lib/charts';
import { fmtSize } from '../../lib/format';
import StatCard from '../../components/StatCard.vue';
import UiIcon from '../../components/UiIcon.vue';
import UiSelect from '../../components/ui/UiSelect.vue';
import UiCheckbox from '../../components/ui/UiCheckbox.vue';
import IpBadge from '../../components/IpBadge.vue';
import { siteState } from './siteShared';

const loading = ref(true);
const err = ref('');
const st = ref<any | null>(null);
const cv = ref<HTMLCanvasElement | null>(null);
const cvHours = ref<HTMLCanvasElement | null>(null);

/* ---------- фильтры ---------- */
const fPeriod = ref('14');
const fCode = ref('');
const fIp = ref('');
const fUrl = ref('');
const fErrors = ref(false);
const fBots = ref(false);
const fBot = ref('');
const knownBots = ref<string[]>([]);
const filterActive = ref(false);
let applyTimer: ReturnType<typeof setTimeout> | null = null;

const periodLabel = computed(() => {
  if (fPeriod.value === 'today') return 'сегодня';
  if (fPeriod.value === 'all') return 'всё время';
  return fPeriod.value + ' дн.';
});
const blockedTotal = computed(() => Number(st.value?.blocked_total || 0));
const searchBots = computed(() => Number(st.value?.search_bot_requests || 0));
const botOptions = computed(() => ([
  { value: '', label: 'все роботы' },
  ...knownBots.value.map((name) => ({ value: name, label: name })),
]));

function codesText(codes: any[] | undefined): string {
  return (codes || []).map((c) => c[0] + '×' + c[1]).join(' · ');
}

function codeClass(code: string): string {
  if (code.startsWith('2')) return 'ok';
  if (code.startsWith('3')) return 'gray';
  if (code.startsWith('4')) return 'warn';
  return 'err';
}

function pick(list: Array<[string, number]>, code: string): number {
  const found = (list || []).find((c) => c[0] === code);
  return found ? found[1] : 0;
}

function err4xx(): number {
  return (st.value?.codes || [])
    .filter((c: any[]) => c[0].startsWith('4'))
    .reduce((a: number, c: any[]) => a + c[1], 0);
}
function err5xx(): number {
  return (st.value?.codes || [])
    .filter((c: any[]) => c[0].startsWith('5'))
    .reduce((a: number, c: any[]) => a + c[1], 0);
}

let statsGen = 0;

async function load(): Promise<void> {
  const s = siteState.site;
  if (!s) return;
  const gen = ++statsGen;
  loading.value = true;
  err.value = '';
  try {
    const q = new URLSearchParams();
    q.set('period', fPeriod.value);
    q.set('days', fPeriod.value === 'all' ? '90' :
      (fPeriod.value === 'today' ? '1' : fPeriod.value));
    if (fCode.value) q.set('code', fCode.value);
    if (fIp.value.trim()) q.set('ip', fIp.value.trim());
    if (fUrl.value.trim()) q.set('url', fUrl.value.trim());
    if (fErrors.value) q.set('errors_only', '1');
    if (fBots.value) q.set('bots_only', '1');
    if (fBot.value) q.set('bot', fBot.value);
    filterActive.value =
      !!(fCode.value || fIp.value.trim() || fUrl.value.trim() ||
         fErrors.value || fBots.value || fBot.value);
    const d = await api('/api/site/' + s.id + '/stats?' + q.toString());
    if (gen !== statsGen) return; // устаревший ответ при быстром переключении
    st.value = d.stats;
    if (!fBot.value) {
      knownBots.value = (d.stats?.top_bots || []).map((b: any) => b.name);
    }
    loading.value = false;   // сначала рендерим canvas, потом рисуем
    await nextTick(draw);
  } catch (e: any) {
    if (gen !== statsGen) return;
    err.value = e.message || String(e);
    loading.value = false;
  }
}

function applyFilters(): void { load(); }

function resetFilters(): void {
  fCode.value = '';
  fIp.value = '';
  fUrl.value = '';
  fErrors.value = false;
  fBots.value = false;
  fBot.value = '';
  applyFilters();
}

/** Автоприменение с задержкой — чтобы не дёргать парс на каждый символ. */
function debouncedApply(): void {
  if (applyTimer) clearTimeout(applyTimer);
  applyTimer = setTimeout(applyFilters, 700);
}

function setPeriod(p: string): void {
  fPeriod.value = p;
  applyFilters();
}

function filterByBot(name: string): void {
  fBot.value = fBot.value === name ? '' : name;
  applyFilters();
}

function draw(): void {
  if (!st.value) return;
  const labels = (st.value.series || []).map((x: any) =>
    x.day.slice(8) + '.' + x.day.slice(5, 7));
  if (cv.value) {
    drawLine(cv.value, [
      { data: st.value.series.map((x: any) => x.requests),
        color: cssVar('--primary'), fill: true },
      { data: st.value.series.map((x: any) => +(x.bytes / 1048576).toFixed(2)),
        color: cssVar('--info') },
    ], { labels: [labels[0] || '', labels[labels.length - 1] || ''] });
  }
  if (cvHours.value) {
    const hrs = st.value.hours || [];
    // все 24 часа подряд, нули включительно
    const map: Record<string, number> = {};
    hrs.forEach((h: any[]) => { map[h[0]] = h[1]; });
    const data: number[] = [];
    const hLabels: string[] = [];
    for (let i = 0; i < 24; i++) {
      const key = ('0' + i).slice(-2) + ':00';
      data.push(map[key] || 0);
      hLabels.push(key);
    }
    drawLine(cvHours.value, [
      { data, color: cssVar('--ok'), fill: true },
    ], { labels: [hLabels[0], hLabels[23]] });
  }
}

onMounted(() => { load(); });

onBeforeUnmount(() => {
  if (applyTimer) { clearTimeout(applyTimer); applyTimer = null; }
});
</script>

<template>
  <div>
    <div v-if="loading" class="empty loading">Загрузка…</div>
    <div v-else-if="err" class="empty">нет данных: {{ err }}</div>
    <template v-else-if="st">
      <!-- фильтры -->
      <div class="card" style="margin:0 0 12px">
        <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
          <span class="muted" style="font-size:12.5px">Период:</span>
          <button class="btn sm" :class="fPeriod === 'today' ? 'primary' : ''"
                  @click="setPeriod('today')">Сегодня</button>
          <button v-for="n in ['7', '14', '30', '90']" :key="n" class="btn sm"
                  :class="fPeriod === n ? 'primary' : ''"
                  @click="setPeriod(n)">{{ n }} дн.</button>
          <button class="btn sm" :class="fPeriod === 'all' ? 'primary' : ''"
                  @click="setPeriod('all')">Всё время</button>
          <span style="width:1px;height:22px;background:var(--border)"></span>
          <UiSelect v-model="fCode" @change="applyFilters()"
                    :options="[{ value: '', label: 'любой код' },
                      { value: '200', label: '200 OK' },
                      { value: '301', label: '301 редирект' },
                      { value: '302', label: '302 редирект' },
                      { value: '404', label: '404 не найдено' },
                      { value: '403', label: '403 запрещено' },
                      { value: '500', label: '500 ошибка' }]" />
          <input v-model="fIp" class="sm" style="width:140px"
                 placeholder="IP-адрес" @input="debouncedApply()">
          <input v-model="fUrl" class="sm" style="width:170px"
                 placeholder="подстрока в URL" @input="debouncedApply()">
          <UiCheckbox v-model="fErrors" @update:model-value="applyFilters()">
            только ошибки (4xx/5xx)
          </UiCheckbox>
          <UiCheckbox v-model="fBots" @update:model-value="applyFilters()">
            только боты
          </UiCheckbox>
          <UiSelect v-if="knownBots.length" v-model="fBot"
                    :options="botOptions" @change="applyFilters()" />
          <button class="btn sm" @click="applyFilters()">
            <UiIcon name="refresh" :size="13" /> Применить
          </button>
          <button v-if="filterActive" class="btn sm" @click="resetFilters()">
            <UiIcon name="x" :size="13" /> Сбросить
          </button>
        </div>
        <div class="faint" style="font-size:11.5px;margin-top:6px">
          Период: <b>{{ periodLabel }}</b>. Статистика считается по access-логу;
          при фильтрах — по хвосту журнала до 20 МБ.
          <template v-if="filterActive"> Фильтр активен.</template>
        </div>
      </div>

      <!-- карточки -->
      <div class="grid g4" style="margin-bottom:12px">
        <StatCard ic="activity" cls="c1"
                  :val="Number(st.requests).toLocaleString('ru-RU')"
                  label="Запросов" />
        <StatCard ic="up" cls="c2" :val="fmtSize(st.bytes)" label="Трафик" />
        <StatCard ic="globe" cls="c3"
                  :val="Number(st.unique_ips).toLocaleString('ru-RU')"
                  label="Уникальных IP" />
        <StatCard ic="file" cls="c4"
                  :val="err4xx().toLocaleString('ru-RU') + ' / ' +
                        err5xx().toLocaleString('ru-RU')"
                  label="Ошибок 4xx / 5xx" />
        <StatCard ic="cpu" cls="c3"
                  :val="Number(st.bots).toLocaleString('ru-RU')"
                  :label="'Ботов · ' +
                    (st.requests ? Math.round(st.bots * 100 / st.requests) : 0) + '%'" />
        <StatCard ic="stat" cls="c1"
                  :val="st.requests ? fmtSize(st.bytes / st.requests) : '—'"
                  label="Средний ответ" />
        <StatCard ic="clock" cls="c2"
                  :val="st.requests && st.series.length
                    ? Math.round(st.requests / st.series.length)
                        .toLocaleString('ru-RU')
                    : 0"
                  label="Запросов в день (средн.)" />
        <StatCard ic="shield" cls="c4"
                  :val="st.requests ? Math.round(err4xx() + err5xx() != 0
                    ? (err4xx() + err5xx()) * 100 / st.requests : 0) + '%' : '0%'"
                  label="Доля ошибок" />
        <StatCard ic="shield" cls="c4"
                  :val="blockedTotal.toLocaleString('ru-RU')"
                  :label="'Заблокировано/отклонено' +
                    (st.requests ? ' · ' +
                      Math.round(blockedTotal * 100 / st.requests) + '%' : '')" />
        <StatCard ic="activity" cls="c3"
                  :val="searchBots.toLocaleString('ru-RU')"
                  label="Запросов поисковых роботов" />
      </div>

      <!-- графики -->
      <div class="card" style="margin:0 0 12px">
        <div class="card-h"><span class="card-t">Запросы и трафик по дням</span>
          <span style="margin-left:auto;display:flex;gap:14px;font-size:12px">
            <span><i style="display:inline-block;width:10px;height:10px;border-radius:2px;background:var(--primary);margin-right:5px"></i>запросы</span>
            <span><i style="display:inline-block;width:10px;height:10px;border-radius:2px;background:var(--info);margin-right:5px"></i>трафик, МБ</span>
          </span>
        </div>
        <canvas ref="cv" class="chart" style="height:220px"></canvas>
      </div>

      <div class="card" style="margin:0 0 12px">
        <div class="card-h"><span class="card-t">Активность по часам суток</span>
          <span class="faint" style="margin-left:auto;font-size:12px">когда сайт загружен сильнее всего</span>
        </div>
        <canvas ref="cvHours" class="chart" style="height:160px"></canvas>
      </div>

      <!-- коды статусов -->
      <div class="card" style="margin:0 0 12px">
        <div class="card-h"><span class="card-t">Коды ответов</span></div>
        <template v-if="st.codes && st.codes.length">
          <div v-for="c in st.codes" :key="c[0]" class="row"
               style="gap:10px;align-items:center;padding:4px 0">
            <span class="pill" :class="codeClass(c[0])" style="width:52px;text-align:center">{{ c[0] }}</span>
            <div class="bar" style="flex:1">
              <i :class="codeClass(c[0])"
                 :style="{ width: Math.max(2, c[1] * 100 / (st.codes[0] ? st.codes[0][1] : 1)) + '%',
                           background: codeClass(c[0]) === 'gray' ? 'var(--muted)' : '' }"></i>
            </div>
            <span class="mono" style="width:80px;text-align:right">
              {{ c[1].toLocaleString('ru-RU') }}</span>
            <span class="faint" style="width:52px;text-align:right">
              {{ st.requests ? Math.round(c[1] * 100 / st.requests) : 0 }}%</span>
          </div>
        </template>
        <div v-else class="empty">нет данных</div>
      </div>

      <!-- поисковые роботы -->
      <div v-if="st.top_bots && st.top_bots.length" class="card"
           style="margin:0 0 12px;padding:6px 10px">
        <div class="card-h" style="padding:8px 4px 4px">
          <span class="card-t">Поисковые роботы и известные боты</span>
          <span class="faint" style="margin-left:auto;font-size:11.5px">
            запросов: {{ searchBots.toLocaleString('ru-RU') }}
          </span>
        </div>
        <div class="twrap">
          <table>
            <thead><tr><th>Бот</th><th>Запросов</th><th>Коды</th>
              <th>Последний запрос</th><th>Блокировок</th><th></th></tr></thead>
            <tbody>
              <tr v-for="b in st.top_bots" :key="b.name">
                <td>
                  <b>{{ b.name }}</b>
                  <span class="pill" :class="b.search ? 'info' : 'gray'"
                        style="margin-left:6px">{{ b.search ? 'поиск' : 'бот' }}</span>
                </td>
                <td>{{ Number(b.requests).toLocaleString('ru-RU') }}</td>
                <td class="mono faint">{{ codesText(b.codes) || '—' }}</td>
                <td class="mono faint"
                    style="max-width:290px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
                    :title="b.last + ' · ' + b.last_url">
                  {{ b.last }}<template v-if="b.last_url"> · {{ b.last_url }}</template>
                </td>
                <td>
                  <span v-if="b.blocked" class="pill err">{{ b.blocked }}</span>
                  <span v-else class="faint">0</span>
                </td>
                <td>
                  <button class="btn sm" @click="filterByBot(b.name)">
                    {{ fBot === b.name ? 'Сбросить' : 'Только этот' }}</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- что отклонено/заблокировано -->
      <div v-if="st.blocked && st.blocked.length" class="card"
           style="margin:0 0 12px;padding:6px 10px">
        <div class="card-h" style="padding:8px 4px 4px">
          <span class="card-t">Заблокировано и отклонено</span>
          <span class="pill err" style="margin-left:auto">
            {{ blockedTotal.toLocaleString('ru-RU') }}</span>
        </div>
        <div class="split" style="margin:6px 4px 10px">
          <div>
            <div v-for="r in st.blocked" :key="r[0]" class="row"
                 style="gap:10px;align-items:center;padding:4px 0">
              <span style="width:230px">{{ r[0] }}</span>
              <div class="bar" style="flex:1">
                <i class="err" :style="{ width: Math.max(3,
                  r[1] * 100 / (st.blocked[0] ? st.blocked[0][1] : 1)) + '%',
                  background: 'var(--err)' }"></i>
              </div>
              <b class="mono" style="width:70px;text-align:right">
                {{ Number(r[1]).toLocaleString('ru-RU') }}</b>
              <span class="faint" style="width:44px;text-align:right">
                {{ st.requests ? Math.round(r[1] * 100 / st.requests) : 0 }}%</span>
            </div>
          </div>
          <div class="faint" style="font-size:11.5px;line-height:1.55">
            Причины определяются по коду, URL, User-Agent и настройкам фильтров
            сайта. Это аналитика по access-логу: после изменения правил старые
            записи могут классифицироваться приблизительно.
          </div>
        </div>
        <div v-if="st.blocked_samples && st.blocked_samples.length" class="twrap">
          <table>
            <thead><tr><th>Время</th><th>IP</th><th>Код</th><th>Причина</th>
              <th>Запрос</th><th>User-Agent</th></tr></thead>
            <tbody>
              <tr v-for="(s, i) in st.blocked_samples" :key="i">
                <td class="mono faint">{{ s.ts }}</td>
                <td><IpBadge :ip="s.ip" :info="st.ip_info?.[s.ip]" compact /></td>
                <td><span class="pill" :class="codeClass(s.code)">{{ s.code }}</span></td>
                <td class="muted">{{ s.reason }}</td>
                <td class="mono faint"
                    style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
                    :title="s.url">{{ s.url || '—' }}</td>
                <td class="mono faint"
                    style="max-width:230px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
                    :title="s.ua">{{ s.ua || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- параметры запросов / пути -->
      <div class="split" style="margin-bottom:12px">
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">Параметры запросов (query)</span></div>
          <template v-if="st.top_query_keys && st.top_query_keys.length">
            <div v-for="(q, i) in st.top_query_keys" :key="i" class="row"
                 style="justify-content:space-between;font-size:12.5px;padding:3px 0">
              <span class="mono">{{ q[0] }}</span>
              <span class="pill gray">{{ q[1].toLocaleString('ru-RU') }}</span>
            </div>
          </template>
          <div v-else class="empty">параметров в URL нет</div>
        </div>
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">Популярные пути</span></div>
          <template v-if="st.top_paths && st.top_paths.length">
            <div v-for="(p, i) in st.top_paths" :key="i" class="row"
                 style="justify-content:space-between;font-size:12.5px;padding:3px 0">
              <span class="mono" style="word-break:break-all">{{ p[0] }}</span>
              <span class="pill gray" style="flex-shrink:0;margin-left:8px">
                {{ p[1].toLocaleString('ru-RU') }}</span>
            </div>
          </template>
          <div v-else class="empty">нет данных</div>
        </div>
      </div>

      <!-- методы и источники -->
      <div class="split" style="margin-bottom:12px">
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">HTTP-методы</span></div>
          <div v-if="st.methods && st.methods.length" class="row"
               style="gap:8px;flex-wrap:wrap">
            <span v-for="m in st.methods" :key="m[0]" class="pill gray">
              {{ m[0] }} · {{ m[1].toLocaleString('ru-RU') }}</span>
          </div>
          <div v-else class="empty">нет данных</div>
        </div>
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">Откуда приходят (рефереры)</span></div>
          <template v-if="st.top_refs && st.top_refs.length">
            <div v-for="(r, i) in st.top_refs" :key="i" class="row"
                 style="justify-content:space-between;font-size:12.5px;padding:3px 0">
              <span class="mono">{{ r[0] }}</span>
              <span class="pill gray">{{ r[1].toLocaleString('ru-RU') }}</span>
            </div>
          </template>
          <div v-else class="empty">прямые заходы</div>
        </div>
      </div>

      <!-- топы: страницы, IP, боты/UA -->
      <div class="split">
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">Популярные URL (с query)</span></div>
          <template v-if="st.top_urls.length">
            <div v-for="(u, i) in st.top_urls" :key="i" class="row"
                 style="justify-content:space-between;font-size:12.5px;padding:3px 0">
              <span class="mono" style="word-break:break-all">{{ u[0] }}</span>
              <span class="pill gray" style="flex-shrink:0;margin-left:8px">{{ u[1].toLocaleString('ru-RU') }}</span>
            </div>
          </template>
          <div v-else class="empty">нет данных</div>
        </div>
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">Активные IP</span></div>
          <template v-if="st.top_ips.length">
            <div v-for="(u, i) in st.top_ips" :key="i" class="row"
                 style="justify-content:space-between;font-size:12.5px;padding:3px 0">
              <IpBadge :ip="u[0]" :info="st.ip_info?.[u[0]]" compact />
              <span class="pill gray">{{ u[1].toLocaleString('ru-RU') }}</span>
            </div>
          </template>
          <div v-else class="empty">нет данных</div>
        </div>
      </div>

      <div class="split" style="margin-top:12px">
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">User-Agent (клиенты)</span></div>
          <template v-if="st.top_uas && st.top_uas.length">
            <div v-for="(u, i) in st.top_uas" :key="i" class="row"
                 style="justify-content:space-between;font-size:12.5px;padding:3px 0">
              <span class="mono" style="word-break:break-all">{{ u[0] }}</span>
              <span class="pill gray" style="flex-shrink:0;margin-left:8px">{{ u[1].toLocaleString('ru-RU') }}</span>
            </div>
          </template>
          <div v-else class="empty">нет данных</div>
        </div>
        <div class="card" style="margin:0">
          <div class="card-h"><span class="card-t">Боты</span></div>
          <div class="kv">
            <b>Запросов ботов</b><span>{{ Number(st.bots).toLocaleString('ru-RU') }}
              ({{ st.requests ? Math.round(st.bots * 100 / st.requests) : 0 }}%)</span>
            <b>Поисковых роботов</b><span>{{ searchBots.toLocaleString('ru-RU') }}</span>
            <b>Известных ботов</b><span>{{ Number(st.known_bot_requests || 0).toLocaleString('ru-RU') }}</span>
            <b>Заблокировано/отклонено</b><span>{{ blockedTotal.toLocaleString('ru-RU') }}</span>
            <b>Людей/систем</b><span>{{ Number(st.requests - st.bots).toLocaleString('ru-RU') }}</span>
          </div>
          <div class="faint" style="font-size:11.5px;margin-top:6px">
            Поисковые роботы определяются по User-Agent; причины блокировок
            показаны выше. Для изменения правил откройте вкладку «Фильтры».
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
