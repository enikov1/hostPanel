<script setup lang="ts">
/* Автобан fail2ban: один общий jail по access-логам всех сайтов.
   Включение, пороги, редактируемые конфиги filter/jail, текущие баны,
   ручной бан/разбан, кандидаты из логов и последние события. */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import { isValidIp, isValidNet } from '../lib/net';
import UiIcon from '../components/UiIcon.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';
import UiSelect from '../components/ui/UiSelect.vue';
import IpBadge from '../components/IpBadge.vue';
import AppModal from '../components/AppModal.vue';

interface BanRow {
  ip: string; jail: string; jail_label?: string;
  remaining: number | null; until: string;
  manual: boolean; reason: string;
  country_code?: string; country_name?: string;
  cloudflare?: boolean; bot?: string;
}
interface JailRow {
  name: string; exists: boolean; currently_banned: number;
  total_banned: number; files: string[];
}
interface EventRow {
  ts: string; action: string; ip: string; jail: string;
  country_code?: string; country_name?: string; cloudflare?: boolean;
}
interface CandidateRow {
  ip: string; count: number; last: string; site: string;
  sample: string; reason: string; banned: boolean;
  country_code?: string; country_name?: string;
  cloudflare?: boolean; bot?: string;
}
interface F2bStatus {
  available: boolean; demo: boolean; settings: any; jail: any;
  jails: JailRow[]; banned: BanRow[]; files: string[];
  events: EventRow[]; configs: any; total_banned: number;
  geo_available?: boolean;
  client_ip?: string;
}

interface BanDetail {
  ip: string; jail: string; jail_label?: string; found: boolean;
  manual?: boolean; reason?: string; site?: string; time?: string;
  request?: string; code?: string; ua?: string; count?: number;
  filter?: string; custom_filter?: boolean;
  last?: { time?: string; site?: string; request?: string; code?: string; ua?: string };
  note?: string; until?: string | number; seconds?: number;
}

const loaded = ref(false);
const loadError = ref('');
const status = ref<F2bStatus | null>(null);
const saving = ref(false);

const form = reactive({
  enabled: false,
  maxretry: 20,
  findtimeMin: 10,
  bantimeMin: 60,
  ignoreip: [] as string[],
  trigger_paths: true,
  trigger_args: true,
  trigger_ua: true,
  filter_custom: false,
  jail_custom: false,
  filter_conf: '',
  jail_conf: '',
  default_filter: '',
  default_jail: '',
});

const newIgnore = ref('');
const manualIp = ref('');
const manualSeconds = ref<string | number>(86400);
const manualReason = ref('');
const banning = ref(false);

const candidates = ref<CandidateRow[]>([]);
const candLoading = ref(false);

const detailOpen = ref(false);
const detailLoading = ref(false);
const detailError = ref('');
const detail = ref<BanDetail | null>(null);

const DURATIONS = [
  { value: 3600, label: '1 час' },
  { value: 86400, label: '24 часа' },
  { value: 604800, label: '7 дней' },
  { value: 2592000, label: '30 дней' },
  { value: 315360000, label: 'навсегда' },
];

const available = computed(() =>
  !!(status.value && (status.value.available || status.value.demo)));

const autobanOn = computed(() => !!status.value?.settings?.enabled);

const statePill = computed(() => {
  if (!loaded.value) return { cls: 'gray', text: 'проверка…' };
  const r = status.value;
  if (!r) return { cls: 'gray', text: 'нет данных' };
  if (!r.available && !r.demo) return { cls: 'warn', text: 'fail2ban не установлен' };
  if (r.settings?.enabled && r.jail?.exists) {
    if (!r.demo && !(r.files || []).length) {
      return { cls: 'warn', text: 'включён, но access-логи не подключены' };
    }
    return { cls: 'ok', text: 'работает' };
  }
  if (r.settings?.enabled) return { cls: 'warn', text: 'включён, jail не запущен' };
  return { cls: 'gray', text: 'выключен' };
});

const filesText = computed(() => {
  const n = status.value?.files?.length || 0;
  return n ? n + ' лог(ов) в фильтре' : 'логи пока не подключены';
});

const hasCfCandidates = computed(() =>
  candidates.value.some((c) => c.cloudflare));

const enabledModel = computed<boolean>({
  get: () => form.enabled,
  set: (v: boolean) => {
    form.enabled = v;
    if (!form.jail_custom) return;
    const rx = /^(\s*enabled\s*=).*$/m;
    if (rx.test(form.jail_conf)) {
      form.jail_conf = form.jail_conf.replace(rx, `$1 ${v}`);
    } else {
      form.jail_conf += (form.jail_conf &&
        !form.jail_conf.endsWith('\n') ? '\n' : '') + `enabled = ${v}\n`;
    }
    form.jail_custom = true;
  },
});

function hydrate(r: F2bStatus): void {
  status.value = r;
  const s = r.settings || {};
  form.enabled = !!s.enabled;
  form.maxretry = Number(s.maxretry) || 20;
  form.findtimeMin = Math.max(1, Math.round((Number(s.findtime) || 600) / 60));
  form.bantimeMin = Math.max(1, Math.round((Number(s.bantime) || 3600) / 60));
  form.ignoreip = Array.isArray(s.ignoreip) ? [...s.ignoreip] : [];
  form.trigger_paths = !!s.trigger_paths;
  form.trigger_args = !!s.trigger_args;
  form.trigger_ua = !!s.trigger_ua;
  const c = r.configs || {};
  form.filter_conf = c.filter || '';
  form.jail_conf = c.jail || '';
  form.default_filter = c.default_filter || '';
  form.default_jail = c.default_jail || '';
  form.filter_custom = !!c.custom_filter;
  form.jail_custom = !!c.custom_jail;
}

async function load(): Promise<void> {
  loadError.value = '';
  try {
    const r = await api('/api/fail2ban');
    hydrate(r as F2bStatus);
    loaded.value = true;
    await loadCandidates();
  } catch (e) {
    loadError.value = (e as Error).message || String(e);
    toastErr(e);
  }
}

/** Обновление без перезаписи формы: баны/события/статус. */
async function refreshLive(): Promise<void> {
  try {
    const r = await api('/api/fail2ban');
    status.value = r as F2bStatus;
  } catch {
    /* фоновое обновление не должно мешать работе */
  }
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  try {
    const body = {
      enabled: form.enabled,
      maxretry: Number(form.maxretry) || 20,
      findtime: Math.max(60, Math.round(Number(form.findtimeMin) * 60)),
      bantime: Math.max(60, Math.round(Number(form.bantimeMin) * 60)),
      ignoreip: [...form.ignoreip],
      trigger_paths: form.trigger_paths,
      trigger_args: form.trigger_args,
      trigger_ua: form.trigger_ua,
      filter_custom: form.filter_custom,
      filter_conf: form.filter_conf,
      jail_custom: form.jail_custom,
      jail_conf: form.jail_conf,
    };
    const r = await api('/api/fail2ban/save', { method: 'POST', body });
    toast(r.message);
    await load();
  } catch (e) {
    toastErr(e);
  } finally {
    saving.value = false;
  }
}

function addIgnore(): void {
  const v = newIgnore.value.trim();
  if (!v) return;
  if (!isValidNet(v)) {
    toast('Некорректный IP или подсеть: ' + v, 'err');
    return;
  }
  if (!form.ignoreip.includes(v)) form.ignoreip.push(v);
  newIgnore.value = '';
}

function delIgnore(ip: string): void {
  form.ignoreip = form.ignoreip.filter((x) => x !== ip);
}

function resetFilter(): void {
  form.filter_conf = form.default_filter;
  form.filter_custom = false;
}

function resetJail(): void {
  form.jail_conf = form.default_jail;
  form.jail_custom = false;
}

async function loadCandidates(): Promise<void> {
  candLoading.value = true;
  try {
    const d = await api('/api/fail2ban/candidates?hours=24&limit=50');
    candidates.value = d.candidates || [];
  } catch {
    candidates.value = [];
  } finally {
    candLoading.value = false;
  }
}

function fmtLeft(sec: number | null | undefined): string {
  if (sec === null || sec === undefined) return '—';
  if (sec >= 315360000) return 'навсегда';
  if (sec <= 0) return 'истёк';
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d) return d + ' д' + (h ? ' ' + h + ' ч' : '');
  if (h) return h + ' ч' + (m ? ' ' + m + ' мин' : '');
  return m + ' мин';
}

function unban(row: BanRow): void {
  const label = row.jail_label || row.jail;
  confirmDlg('Разбанить IP?',
    row.ip + ' будет разбанен в jail ' + label + '.',
    async () => {
      try {
        const r = await api('/api/fail2ban/unban', {
          method: 'POST', body: { ip: row.ip, jail: row.jail } });
        toast(r.message);
        await refreshLive();
      } catch (e) { toastErr(e); }
    }, false);
}

function unbanAll(): void {
  confirmDlg('Снять все блокировки?',
    'Будут разбанены все IP во всех jail: автобан сайтов, вход в панель '
    + 'и ручные блокировки.',
    async () => {
      try {
        const r = await api('/api/fail2ban/unban_all', {
          method: 'POST', body: {} });
        toast(r.message);
        await refreshLive();
      } catch (e) { toastErr(e); }
    }, false);
}

async function showBanDetail(row: BanRow): Promise<void> {
  detailOpen.value = true;
  detailLoading.value = true;
  detailError.value = '';
  detail.value = null;
  try {
    const r = await api('/api/fail2ban/ban-detail?ip=' +
      encodeURIComponent(row.ip) + '&jail=' + encodeURIComponent(row.jail));
    detail.value = r as BanDetail;
  } catch (e: any) {
    detailError.value = (e && e.message) || String(e);
  }
  detailLoading.value = false;
}

async function doManualBan(): Promise<void> {
  const ip = manualIp.value.trim();
  if (!isValidIp(ip)) {
    toast('Введите корректный IP-адрес', 'err');
    return;
  }
  if (!autobanOn.value) {
    toast('Сначала включите автобан и сохраните настройки', 'err');
    return;
  }
  if (banning.value) return;
  banning.value = true;
  try {
    const r = await api('/api/fail2ban/ban', {
      method: 'POST',
      body: { ip, seconds: Number(manualSeconds.value),
              reason: manualReason.value.trim() },
    });
    toast(r.message);
    manualIp.value = '';
    manualReason.value = '';
    await refreshLive();
    await loadCandidates();
  } catch (e) {
    toastErr(e);
  } finally {
    banning.value = false;
  }
}

function banCandidate(c: CandidateRow): void {
  if (!autobanOn.value) {
    toast('Сначала включите автобан и сохраните настройки', 'err');
    return;
  }
  if (c.cloudflare) {
    toast('Это IP Cloudflare (edge-сервер) — бан заблокирует посетителей', 'err');
    return;
  }
  if (c.bot) {
    toast('Это IP поискового робота (' + c.bot + ') — банить нельзя', 'err');
    return;
  }
  confirmDlg('Забанить IP?',
    c.ip + ' — ' + c.count + ' подозрительных запросов (сайт ' +
    (c.site || '—') + '). Бан на 24 часа.',
    async () => {
      try {
        const r = await api('/api/fail2ban/ban', {
          method: 'POST',
          body: { ip: c.ip, seconds: 86400,
                  reason: 'сканер: ' + (c.reason || 'из логов') },
        });
        toast(r.message);
        await refreshLive();
        await loadCandidates();
      } catch (e) { toastErr(e); }
    });
}

let timer: ReturnType<typeof setInterval> | null = null;

onMounted(async () => {
  await load();
  timer = setInterval(() => {
    if (!saving.value && !banning.value) void refreshLive();
  }, 30000);
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
  timer = null;
});
</script>

<template>
  <div v-table>
    <div v-if="loadError" class="notice err" style="margin-bottom:10px">
      Не удалось загрузить автобан: {{ loadError }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <div v-else-if="!loaded" class="notice info" style="margin-bottom:10px">
      Проверяю fail2ban…
    </div>

    <div class="toolbar">
      <span class="pill" :class="statePill.cls"><span class="dot"></span>{{ statePill.text }}</span>
      <span class="muted">{{ status?.total_banned || 0 }} забанено</span>
      <span class="muted faint">{{ filesText }}</span>
      <span class="spacer"></span>
      <button class="btn sm" title="Обновить" @click="load()">
        <UiIcon name="refresh" :size="14" /></button>
    </div>

    <div v-if="status && !available" class="notice warn" style="margin-bottom:12px">
      fail2ban не установлен. Автобан не сможет работать — установите пакет в
      разделе <router-link to="/software">«Установка ПО»</router-link>.
    </div>
    <div v-if="status && autobanOn && !status.demo && !(status.files || []).length"
         class="notice warn" style="margin-bottom:12px">
      fail2ban запущен, но не видит access-логи сайтов (используется
      systemd-journal вместо файлов). Нажмите «Сохранить настройки и конфиги»
      ниже — панель переключит jail на чтение файлов.
    </div>
    <div v-if="status && status.geo_available === false"
         class="notice warn" style="margin-bottom:12px">
      База стран GeoLite2 не установлена — флаги рядом с IP не показываются.
      Установите «GeoLite2 / geoip2» в разделе
      <router-link to="/software">«Установка ПО»</router-link>.
    </div>

    <div class="card" style="margin-bottom:12px">
      <div class="card-h">
        <span class="card-t">Настройки автобана</span>
        <span class="pill" :class="form.enabled ? 'ok' : 'gray'" style="margin-left:auto">
          {{ form.enabled ? 'включён' : 'выключен' }}</span>
      </div>
      <div class="faint" style="font-size:12px;margin-bottom:10px">
        Один общий фильтр по access-логам всех сайтов. Бан выполняется через ufw
        и действует на весь сервер, поэтому добавляйте свои адреса в исключения.
        Поисковые роботы (Googlebot, Bingbot, YandexBot и др.) не банятся.
      </div>

      <UiCheckbox v-model="enabledModel" style="margin:8px 0">
        <span style="margin-left:2px"><b>Включить автобан</b>
          <span class="faint" style="display:block;font-size:12px;margin-top:2px">
            Срабатывает на 403 WAF, разведочные пути и инъекции в параметрах.
            Гео- и IP-блокировки сами по себе баны не вызывают.</span></span>
      </UiCheckbox>

      <div v-if="form.jail_custom" class="notice info" style="margin:8px 0">
        Используется ручной конфиг jail: пороги, срок и исключения из формы
        ниже не применяются — меняйте их прямо в тексте конфига.
      </div>
      <div v-else class="row">
        <div class="field" style="flex:1">
          <label>Срабатываний до бана</label>
          <input v-model.number="form.maxretry" type="number" min="1" max="1000">
        </div>
        <div class="field" style="flex:1">
          <label>Окно подсчёта, минут</label>
          <input v-model.number="form.findtimeMin" type="number" min="1" max="10080">
        </div>
        <div class="field" style="flex:1">
          <label>Срок бана, минут</label>
          <input v-model.number="form.bantimeMin" type="number" min="1" max="525600">
        </div>
      </div>

      <div v-if="form.filter_custom" class="notice info" style="margin:8px 0">
        Используется ручной конфиг фильтра: галочки признаков ниже не влияют.
      </div>
      <div v-else>
        <UiCheckbox v-model="form.trigger_paths" style="margin:6px 0">
          <span style="margin-left:2px">Разведочные пути
            <span class="faint">(.env, .git, wp-config, phpunit, actuator,
              swagger, graphql, phpmyadmin, .sql, backup…)</span></span>
        </UiCheckbox>
        <UiCheckbox v-model="form.trigger_args" style="margin:6px 0">
          <span style="margin-left:2px">Инъекции в параметрах
            <span class="faint">(SQLi/XSS, в т.ч. URL-encoded)</span></span>
        </UiCheckbox>
        <UiCheckbox v-model="form.trigger_ua" style="margin:6px 0">
          <span style="margin-left:2px">403 при пустом или «инструментальном»
            User-Agent <span class="faint">(sqlmap, nikto, curl, python-requests…)</span></span>
        </UiCheckbox>
      </div>

      <div class="field" style="margin-top:12px">
        <label>Исключения (IP или подсети, не банятся)</label>
        <div class="chips" style="margin-bottom:6px">
          <span v-for="ip in form.ignoreip" :key="ip" class="chip mono">
            {{ ip }}
            <button type="button" title="Убрать" @click="delIgnore(ip)">×</button>
          </span>
          <span v-if="!form.ignoreip.length" class="faint">список пуст</span>
        </div>
        <div class="row">
          <input v-model="newIgnore" class="mono" style="flex:1"
                 placeholder="1.2.3.4 или 10.0.0.0/8"
                 :disabled="form.jail_custom" @keyup.enter="addIgnore()">
          <button class="btn" type="button" :disabled="form.jail_custom"
                  @click="addIgnore()">Добавить</button>
        </div>
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Локальные 127.0.0.1/8 и ::1 исключены всегда.
          <span v-if="status?.client_ip">Ваш IP:
            <b class="mono">{{ status.client_ip }}</b> — добавьте его, если
            планируете проверять защиту.</span>
        </div>
      </div>

      <div class="row" style="margin-top:12px;align-items:center">
        <button class="btn primary" :disabled="saving" @click="save()">
          <UiIcon name="check" :size="14" />
          {{ saving ? 'Сохраняю…' : 'Сохранить настройки и конфиги' }}</button>
        <span class="faint" style="font-size:12px">
          Конфиг проверяется через fail2ban-client -t; при ошибке изменения
          откатываются.</span>
      </div>
    </div>

    <div class="card" style="margin-bottom:12px">
      <div class="card-h">
        <span class="card-t">Конфиги fail2ban</span>
        <span class="pill"
              :class="form.filter_custom || form.jail_custom ? 'warn' : 'gray'"
              style="margin-left:auto">
          {{ form.filter_custom || form.jail_custom ? 'ручной режим' : 'автогенерация' }}</span>
      </div>
      <div class="faint" style="font-size:12px;margin-bottom:10px">
        Любую строку можно изменить. Ручной текст сохраняется как есть;
        «Сбросить» возвращает автоматическую сборку из настроек выше.
      </div>

      <div class="field">
        <label>Фильтр — /etc/fail2ban/filter.d/hostpanel-sites.conf</label>
        <textarea v-model="form.filter_conf" class="mono" rows="12"
                  spellcheck="false" @input="form.filter_custom = true"></textarea>
        <div class="row" style="align-items:center;margin-top:4px">
          <span class="faint" style="font-size:11.5px">
            failregex/ignoreregex; {{ form.filter_custom ? 'ручной текст' : 'собирается автоматически' }}</span>
          <span class="spacer"></span>
          <button class="btn sm" type="button" @click="resetFilter()">
            Сбросить к сгенерированному</button>
        </div>
      </div>

      <div class="field" style="margin-top:10px">
        <label>Jail — /etc/fail2ban/jail.d/hostpanel-sites.local</label>
        <textarea v-model="form.jail_conf" class="mono" rows="10"
                  spellcheck="false" @input="form.jail_custom = true"></textarea>
        <div class="row" style="align-items:center;margin-top:4px">
          <span class="faint" style="font-size:11.5px">
            секция [hostpanel-sites] и строка enabled обязательны;
            {{ form.jail_custom ? 'ручной текст' : 'собирается автоматически' }}</span>
          <span class="spacer"></span>
          <button class="btn sm" type="button" @click="resetJail()">
            Сбросить к сгенерированному</button>
        </div>
      </div>
    </div>

    <div class="card" style="padding:6px 10px;margin-bottom:12px">
      <div class="card-h" style="padding:8px 4px 4px">
        <span class="card-t">Сейчас заблокированы</span>
        <span class="spacer"></span>
        <button v-if="status?.banned?.length" class="btn sm" @click="unbanAll()">
          Разбанить все</button>
      </div>
      <div class="twrap">
        <table>
          <thead><tr>
            <th>IP</th><th>Jail</th><th>Осталось</th><th>Причина</th><th></th>
          </tr></thead>
          <tbody>
            <tr v-for="row in status?.banned || []" :key="row.jail + row.ip">
              <td><IpBadge :ip="row.ip" :info="row" compact /></td>
              <td class="muted mono">{{ row.jail_label || row.jail }}</td>
              <td>{{ fmtLeft(row.remaining) }}</td>
              <td class="muted">
                <span v-if="row.manual" class="pill warn">вручную</span>
                <span v-if="row.reason"> {{ row.reason }}</span>
                <template v-else-if="!row.manual">
                  <span class="faint">авто (фильтр)</span>
                  <button class="detail-link" @click="showBanDetail(row)"
                          title="Показать, что именно совпало в логе">
                    детали</button>
                </template>
              </td>
              <td><div class="actions-cell">
                <button class="btn sm" @click="unban(row)">Разбанить</button>
              </div></td>
            </tr>
          </tbody>
        </table>
        <div v-if="!(status?.banned || []).length" class="empty">
          сейчас никто не забанен
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:12px">
      <div class="card-h"><span class="card-t">Заблокировать вручную</span></div>
      <div v-if="loaded && !autobanOn" class="notice info" style="margin-bottom:8px">
        Автобан выключен — включите его выше и сохраните настройки,
        чтобы банить вручную.
      </div>
      <div class="row" style="align-items:flex-end">
        <div class="field" style="flex:2;margin:0">
          <label>IP-адрес</label>
          <input v-model="manualIp" class="mono" placeholder="203.0.113.7">
        </div>
        <div class="field" style="flex:1;margin:0">
          <label>Срок</label>
          <UiSelect v-model="manualSeconds" :options="DURATIONS" />
        </div>
        <div class="field" style="flex:2;margin:0">
          <label>Причина (необязательно)</label>
          <input v-model="manualReason" maxlength="200"
                 placeholder="например: подозрительная активность">
        </div>
        <button class="btn danger" :disabled="banning || !available || !autobanOn"
                @click="doManualBan()">
          <UiIcon name="shield" :size="14" />
          {{ banning ? 'Баню…' : 'Забанить' }}</button>
      </div>
    </div>

    <div class="card" style="padding:6px 10px;margin-bottom:12px">
      <div class="card-h" style="padding:8px 4px 4px">
        <span class="card-t">Кандидаты из логов (24 часа)</span>
        <span class="spacer"></span>
        <button class="btn sm" :disabled="candLoading" @click="loadCandidates()">
          <UiIcon name="refresh" :size="13" />
          {{ candLoading ? 'Сканирую…' : 'Обновить' }}</button>
      </div>
      <div v-if="hasCfCandidates" class="notice info" style="margin:8px 0">
        В логах видны IP Cloudflare — это edge-серверы, их банить нельзя.
        Чтобы видеть реальные IP посетителей, откройте сайт → «Фильтры» →
        «Применить правила»: панель добавит доверие к CF-Connecting-IP.
      </div>
      <div class="twrap">
        <table>
          <thead><tr>
            <th>IP</th><th>Сайт</th><th>Событий</th><th>Последний</th>
            <th>Пример</th><th></th>
          </tr></thead>
          <tbody>
            <tr v-for="c in candidates" :key="c.ip">
              <td>
                <IpBadge :ip="c.ip" :info="c" compact />
                <span v-if="c.banned" class="pill err" style="margin-left:6px">забанен</span>
              </td>
              <td class="muted">{{ c.site || '—' }}</td>
              <td><b>{{ c.count }}</b> <span class="faint">· {{ c.reason }}</span></td>
              <td class="faint">{{ c.last }}</td>
              <td class="mono faint" style="max-width:260px;overflow:hidden;
                  text-overflow:ellipsis;white-space:nowrap" :title="c.sample">
                {{ c.sample }}</td>
              <td><div class="actions-cell">
                <button class="btn sm"
                        :disabled="!available || !autobanOn || c.banned || !!c.bot || !!c.cloudflare"
                        :title="c.bot ? 'Поисковый робот не банится' : (c.cloudflare ? 'IP Cloudflare банить нельзя' : '')"
                        @click="banCandidate(c)">
                  {{ c.banned ? 'Забанен' : (c.bot ? 'Робот' : (c.cloudflare ? 'Cloudflare' : 'Забанить')) }}</button>
              </div></td>
            </tr>
          </tbody>
        </table>
        <div v-if="!candidates.length" class="empty">
          {{ candLoading ? 'сканирую логи…' : 'подозрительных IP не найдено' }}
        </div>
      </div>
      <div class="faint" style="font-size:11.5px;padding:8px 4px">
        Считаются 4xx на разведочные пути, инъекции в параметрах и 403 с
        пустым/инструментальным User-Agent. Уже забаненные тоже показываются.
        IP Cloudflare (edge) и поисковые роботы помечены и не банятся.
      </div>
    </div>

    <div class="card" style="padding:6px 10px">
      <div class="card-h" style="padding:8px 4px 4px">
        <span class="card-t">Последние события fail2ban</span>
      </div>
      <div class="twrap">
        <table>
          <thead><tr><th>Время</th><th>Действие</th><th>IP</th><th>Jail</th></tr></thead>
          <tbody>
            <tr v-for="e in status?.events || []" :key="e.ts + e.action + e.ip + e.jail">
              <td class="mono faint">{{ e.ts }}</td>
              <td>
                <span class="pill" :class="e.action === 'ban' ? 'err' : 'ok'">
                  {{ e.action === 'ban' ? 'бан' : 'разбан' }}</span>
              </td>
              <td><IpBadge :ip="e.ip" :info="e" compact /></td>
              <td class="muted mono">{{ e.jail }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="!(status?.events || []).length" class="empty">
          событий пока нет
        </div>
      </div>
    </div>

    <AppModal :open="detailOpen" title="Детали блокировки"
              @close="detailOpen = false">
      <div v-if="detailLoading" class="muted">Ищу совпадение в логах…</div>
      <div v-else-if="detailError" class="notice err">{{ detailError }}</div>
      <div v-else-if="detail">
        <div class="kv">
          <b>IP</b><span class="mono">{{ detail.ip }}</span>
          <b>Jail</b><span class="mono">{{ detail.jail_label || detail.jail }}</span>
          <b>Причина</b><span>{{ detail.found ? (detail.reason || '—') : 'не найдена' }}</span>
          <template v-if="detail.found && !detail.manual">
            <b>Сайт</b><span>{{ detail.site || '—' }}</span>
            <b>Время</b><span class="mono">{{ detail.time || '—' }}</span>
            <b>Запрос</b><span class="mono detail-wrap">{{ detail.request || '—' }}</span>
            <b>Код</b><span>{{ detail.code || '—' }}</span>
            <b>User-Agent</b><span class="mono detail-wrap">{{ detail.ua || '—' }}</span>
            <b>Совпадений</b><span>{{ detail.count || 1 }}</span>
          </template>
          <template v-if="detail.manual">
            <b>Срок</b><span>{{ detail.seconds ? fmtLeft(detail.seconds) : '—' }}</span>
          </template>
        </div>
        <div v-if="detail.note" class="faint" style="font-size:12.5px;margin-top:8px">
          {{ detail.note }}
        </div>
        <div v-if="!detail.found && !detail.manual" class="notice warn"
             style="margin-top:10px">
          {{ detail.reason }}
        </div>
        <div v-if="detail.last" class="detail-last">
          <div class="detail-last-t">Последний запрос с этого IP</div>
          <div class="mono">{{ detail.last.time }} · {{ detail.last.site }}</div>
          <div class="mono detail-wrap">{{ detail.last.request }}</div>
          <div class="faint">код {{ detail.last.code }}</div>
        </div>
      </div>
      <template #footer>
        <button class="btn primary" @click="detailOpen = false">Понятно</button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.detail-link {
  margin-left: 6px; padding: 0; border: 0; background: none;
  color: var(--primary); font: 500 12px/1.4 var(--font); cursor: pointer;
  text-decoration: underline dotted;
}
.detail-link:hover { text-decoration: underline; }
.detail-wrap { overflow-wrap: anywhere; }
.detail-last {
  margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border-2);
  display: flex; flex-direction: column; gap: 3px; font-size: 12.5px;
}
.detail-last-t { font-weight: 600; color: var(--muted); }
</style>
