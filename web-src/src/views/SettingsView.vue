<script setup lang="ts">
/* ============ Страница: Настройки (пароль, уведомления, 2FA, диск, миграция) ============ */
import { reactive, ref, computed, watch, onMounted, onBeforeUnmount } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import { esc } from '../lib/format';
import { me, session } from '../stores';
import { applyTheme, currentTheme, themeState } from '../lib/theme';
import { copyText } from '../lib/clipboard';
import { beginPanelUpdate } from '../lib/updateState';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PwField from '../components/PwField.vue';
import UiSelect from '../components/ui/UiSelect.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';

/* ---------- настройки панели ---------- */
const settings = reactive({
  theme: 'light',
  backup_retention: 7,
  panel_port: 8080,
  health_interval: 60,
  fm_restricted: true,
  weekly_report_enabled: false,
  public_status: false,
  password_policy: { min_len: 10, upper: true, digit: true, special: false },
  panel_allow_ips: '',
});
const expert = ref(!!me.expert);
// Форма инициализирована дефолтами: до успешной загрузки её нельзя
// сохранять, иначе сбой GET /api/settings затрёт реальные panel_port,
// panel_allow_ips, retention и политику паролей.
const settingsLoaded = ref(false);
const settingsLoadErr = ref('');
const ntSec = ref(false);
/* типы событий уведомлений (отсутствующий ключ = включено) */
const notifyEvents = reactive({
  site_down: true, site_recover: true, backup: true,
  cert: true, password: true, security: true, av: true,
});
const NOTIFY_EVENT_LABELS: Record<string, string> = {
  site_down: 'Сайт недоступен',
  site_recover: 'Сайт восстановился',
  backup: 'Резервные копии (создание/восстановление)',
  cert: 'Сертификаты (перевыпуск, истечение)',
  password: 'Смена паролей и реквизитов',
  security: 'Безопасность: входы в панель, блокировки fail2ban',
  av: 'Антивирус: результаты проверок',
};

/* ---------- уведомления ---------- */
const ntEmail = reactive({
  enabled: false, host: '', port: 587, user: '', pass: '', from: '', to: '',
});
const ntEmailPassSet = ref(false);
const ntTgTokenSet = ref(false);
const ntTg = reactive({ enabled: false, token: '', chat: '' });

/* ---------- журнал, сессии, 2FA, диск ---------- */
const panelLog = ref('');
const sessions = ref<any[]>([]);
const curSid = ref('');
const totpOn = ref(false);
const disk = ref<any>(null);

/* ---------- пароль ---------- */
const pwOld = ref('');
const pwNew = ref('');

/* ---------- 2FA: модалка включения/выключения ---------- */
const totpDlg = ref(false);
const totpSecret = ref('');
const totpQr = ref('');
const totpCode = ref('');
const totpDisDlg = ref(false);
const totpPw = ref('');

/* ---------- импорт настроек ---------- */
const impDlg = ref(false);
const impData = ref<any>(null);
const impPreview = ref('');
const impReady = ref(false);
const impReport = ref<string[]>([]);
const impApplied = ref(false);

/* ---------- табы страницы (с deep-link ?tab=) ---------- */
type SettingsTab = 'general' | 'security' | 'notify' | 'maint';
const tab = ref<SettingsTab>('general');
const route = useRoute();
const router = useRouter();

function setTab(t: SettingsTab): void {
  tab.value = t;
  void router.replace({ path: '/settings', query: { ...route.query, tab: t } });
}

/* ---------- обновления панели (GitHub) ---------- */
const upd = ref<any>(null);
const updBusy = ref(false);
let updTimer: ReturnType<typeof setInterval> | null = null;

async function updCheck(silent = false, force = false): Promise<void> {
  if (!silent) updBusy.value = true;
  try {
    // force=1 обходит кеш панели и CDN GitHub: иначе свежий релиз
    // до 5 минут показывается как «актуально»
    upd.value = await api('/api/panel/update' + (force ? '?force=1' : ''));
  } catch (e) { if (!silent) toastErr(e); }
  finally { if (!silent) updBusy.value = false; }
}

async function updRun(): Promise<void> {
  confirmDlg('Обновить панель?',
    'Панель скачает версию ' + (upd.value?.latest || 'из репозитория') +
    ' с GitHub, заменит файлы (текущие сохранятся в бэкап) и перезапустится. ' +
    'Откроется заглушка с ходом обновления — страница обновится сама.',
    async () => {
      try {
        await api('/api/panel/update/run', { method: 'POST', body: {} });
        // полноэкранная заглушка: лог, ожидание перезапуска и автоперезагрузка
        beginPanelUpdate(String(upd.value?.current || ''),
                         String(upd.value?.latest || ''));
      } catch (e) { toastErr(e); }
    });
}

onBeforeUnmount(() => { if (updTimer) clearInterval(updTimer); });

async function load(): Promise<void> {
  settingsLoaded.value = false;
  settingsLoadErr.value = '';
  let d: any;
  try {
    d = await api('/api/settings');
    const [log, sess, totp] = await Promise.all([
      api('/api/panellog').then((x) => x.log).catch(() => []),
      api('/api/sessions').catch(() => null),
      api('/api/totp/status').catch(() => null)]);
    panelLog.value = (log || []).map((l: any) => l.ts + '  ' + l.text).join('\n');
    sessions.value = (sess && sess.sessions) || [];
    curSid.value = sess ? sess.current : '';
    totpOn.value = !!(totp && totp.enabled);
  } catch (e) {
    settingsLoadErr.value = (e as Error).message || String(e);
    toastErr(e);
    return;
  }
  const s = d.settings;
  settings.theme = currentTheme() === 'dark' ? 'dark' : 'light';
  settings.backup_retention = Number(s.backup_retention);
  settings.panel_port = Number(s.panel_port);
  settings.health_interval = Number(s.health_interval) || 60;
  settings.fm_restricted = s.fm_restricted !== false;
  settings.weekly_report_enabled = !!s.weekly_report_enabled;
  settings.public_status = !!s.public_status;
  const pp = s.password_policy || {};
  settings.password_policy = {
    min_len: Number(pp.min_len) || 10,
    upper: pp.upper !== false,
    digit: pp.digit !== false,
    special: !!pp.special,
  };
  settings.panel_allow_ips = (s.panel_allow_ips || []).join('\n');
  const n = s.notify || { email: {}, tg: {} };
  const e = n.email || {}, t = n.tg || {};
  ntSec.value = !!(n.security || {}).enabled;
  const ev = n.events || {};
  for (const k of Object.keys(notifyEvents))
    (notifyEvents as any)[k] = ev[k] !== false;
  ntEmail.enabled = !!e.enabled; ntEmail.host = e.host || '';
  ntEmail.port = Number(e.port) || 587; ntEmail.user = e.user || '';
  ntEmail.pass = ''; ntEmail.from = e.from || e.user || '';
  ntEmailPassSet.value = !!e.pass_set || !!e.pass;
  ntEmail.to = e.to || '';
  ntTg.enabled = !!t.enabled; ntTg.token = ''; ntTg.chat = t.chat || '';
  ntTgTokenSet.value = !!t.token_set || !!t.token;
  loadDiskCard();
  settingsLoaded.value = true;
}

/* ---------- сохранение настроек / темы ---------- */
async function settingsSave(): Promise<void> {
  if (!settingsLoaded.value) {
    toast('Настройки ещё не загружены — повторите загрузку', 'warn');
    return;
  }
  const expChanged = expert.value !== !!me.expert;
  try {
    const r = await api('/api/settings/save', { method: 'POST', body: {
      theme: settings.theme,
      backup_retention: +settings.backup_retention,
      panel_port: +settings.panel_port,
      health_interval: +settings.health_interval,
      fm_restricted: settings.fm_restricted,
      expert_mode: expert.value,
      weekly_report_enabled: settings.weekly_report_enabled,
      public_status: settings.public_status,
      password_policy: {
        min_len: Number(settings.password_policy.min_len) || 10,
        upper: settings.password_policy.upper,
        digit: settings.password_policy.digit,
        special: settings.password_policy.special,
      },
      panel_allow_ips: settings.panel_allow_ips,
      notify: { security: { enabled: notifyEvents.security } },
      notify_events: { ...notifyEvents } } });
    toast(r.message);
    if (expChanged) setTimeout(() => location.reload(), 700);
  } catch (e) { toastErr(e); }
}

function onThemeChange(): void {
  if (settingsLoaded.value) settingsSave();
  applyTheme(String(settings.theme));
}

/* ---------- смена пароля администратора ---------- */
const pwBusy = ref(false);
const pwError = ref('');

async function changePass(): Promise<void> {
  if (pwBusy.value) return;
  pwError.value = '';
  if (!pwOld.value) { pwError.value = 'Введите текущий пароль'; return; }
  if (pwNew.value.length < 8) {
    pwError.value = 'Новый пароль слишком короткий — минимум 8 символов';
    return;
  }
  pwBusy.value = true;
  try {
    await api('/api/password/change', { method: 'POST', body: {
      old: pwOld.value, new: pwNew.value } });
    pwOld.value = '';
    pwNew.value = '';
    session.defaultPw = false;
    me.must_change_password = false; // чек-лист «Первые шаги» обновится сразу
    toast('Пароль изменён');
  } catch (e: any) {
    pwError.value = (e && e.message) || String(e);
    toastErr(e);
  }
  pwBusy.value = false;
}

/* ---------- уведомления: e-mail и Telegram ---------- */
async function notifySave(): Promise<void> {
  const r = await api('/api/settings/save', { method: 'POST', body: {
    notify: {
      email: { enabled: ntEmail.enabled, host: ntEmail.host,
        port: +ntEmail.port || 587, user: ntEmail.user,
        pass: ntEmail.pass, from: ntEmail.from, to: ntEmail.to },
      tg: { enabled: ntTg.enabled, token: ntTg.token, chat: ntTg.chat } },
    // события — отдельным ключом: сервер объединяет именно notify_events,
    // из-за чего галочки «Что отправлять» раньше не сохранялись
    notify_events: { ...notifyEvents } } });
  toast(r.message);
}

async function notifySaveSafe(): Promise<void> {
  try { await notifySave(); } catch (e) { toastErr(e); }
}

async function notifyTest(): Promise<void> {
  try {
    await notifySave();
    const r = await api('/api/notify/test', { method: 'POST', body: {} });
    toast(r.message);
  } catch (e) { toastErr(e); }
}

/* ---------- безопасность: 2FA и активные сессии ---------- */
function shortUa(ua: string): string {
  const m = (ua || '').match(/(Edg|Chrome|Firefox|Safari|OPR)\/[\d.]+/);
  if (m) return m[0];
  if (/python|curl|wget/i.test(ua || '')) return (ua || '').slice(0, 40);
  return (ua || '').slice(0, 44) || 'неизвестное устройство';
}

function seenWhen(x: any): string {
  const t = new Date((x.seen || 0) * 1000);
  return isNaN(t.getTime()) ? '' : t.toLocaleString('ru-RU',
    { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

async function sessionDrop(sid: string): Promise<void> {
  try {
    const r = await api('/api/sessions/drop', { method: 'POST', body: { sid } });
    toast(r.message); load();
  } catch (e) { toastErr(e); }
}

async function dropOtherSessions(): Promise<void> {
  try {
    const d = await api('/api/sessions');
    const others = (d.sessions || []).filter((x: any) => x.sid !== d.current);
    for (const x of others)
      await api('/api/sessions/drop', { method: 'POST', body: { sid: x.sid } });
    toast(others.length ? ('Завершено сессий: ' + others.length)
                        : 'Других сессий нет');
    load();
  } catch (e) { toastErr(e); }
}

async function totpEnableDlg(): Promise<void> {
  try {
    const d = await api('/api/totp/setup');
    totpSecret.value = d.secret || '';
    totpCode.value = '';
    totpQr.value = '';
    totpDlg.value = true;
    if (d.qr) {
      api('/api/totp/qr?uri=' + encodeURIComponent(d.uri)).then((q: any) => {
        totpQr.value = q.svg.replace('<svg', '<svg style="width:190px;height:190px"');
      }).catch(() => { /* тихо */ });
    }
    setTimeout(() => {
      const el = document.getElementById('totp-code') as HTMLInputElement | null;
      if (el) el.focus();
    }, 300);
  } catch (e) { toastErr(e); }
}

async function totpConfirm(): Promise<void> {
  try {
    const r = await api('/api/totp/enable', { method: 'POST', body: {
      secret: totpSecret.value, code: totpCode.value } });
    totpDlg.value = false;
    toast(r.message); load();
  } catch (e) { toastErr(e); }
}

function totpDisableDlg(): void {
  totpPw.value = '';
  totpDisDlg.value = true;
}

async function totpDisable(): Promise<void> {
  try {
    const r = await api('/api/totp/disable', { method: 'POST', body: {
      password: totpPw.value } });
    totpDisDlg.value = false;
    toast(r.message); load();
  } catch (e) { toastErr(e); }
}

/* ---------- диск: куда уходит место ---------- */
async function loadDiskCard(): Promise<void> {
  let d: any;
  try { d = await api('/api/disk'); } catch (e) { disk.value = null; return; }
  disk.value = d;
}

async function diskClean(what: string): Promise<void> {
  const names: Record<string, string> = { apt: 'кэш apt', journal: 'журнал systemd (оставить 7 дней)',
    tmp: 'временные файлы панели', backups: 'старые резервные копии (остать последние 3)' };
  confirmDlg('Очистить: ' + (names[what] || what),
    'Выполнить очистку «' + (names[what] || what) + '»?', async () => {
      try {
        const r = await api('/api/disk/clean', { method: 'POST', body: { what } });
        toast(r.message); loadDiskCard();
      } catch (e) { toastErr(e); }
    }, false);
}

/* ---------- перенос настроек на другой сервер ---------- */
async function exportSettings(): Promise<void> {
  try {
    const d = await api('/api/settings/export');
    const blob = new Blob([JSON.stringify(d.data, null, 2)],
      { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'hostpanel-settings-' +
      new Date().toISOString().slice(0, 10) + '.json';
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(a.href);
    toast('Файл настроек скачан');
  } catch (e) { toastErr(e); }
}

function importDlg(): void {
  impData.value = null;
  impPreview.value = '';
  impReady.value = false;
  impReport.value = [];
  impApplied.value = false;
  impDlg.value = true;
}

function onImportFile(ev: Event): void {
  const inp = ev.target as HTMLInputElement;
  const f = inp.files && inp.files[0];
  if (!f) return;
  if (f.size > 2 * 1024 * 1024) { toast('Файл больше 2 МБ — это не файл настроек', 'warn'); return; }
  const rd = new FileReader();
  rd.onload = () => {
    try {
      const data = JSON.parse(String(rd.result));
      if (data.panel !== 'HostPanel') throw new Error('это не экспорт HostPanel');
      impData.value = data;
      const sites = (data.sites || []).length;
      const cron = (data.cron || []).length;
      const mailD = ((data.mail || {}).domains || []).length;
      impPreview.value = 'Файл от ' + esc(data.exported || '?') +
        ' (панель ' + esc(data.version || '?') + '): сайтов — ' + sites +
        ', задач — ' + cron + ', почтовых доменов — ' + mailD;
      impReady.value = true;
    } catch (e: any) { toast('Не удалось прочитать файл: ' + e.message, 'warn'); }
  };
  rd.readAsText(f);
}

async function importApply(): Promise<void> {
  const data = impData.value;
  if (!data) return;
  try {
    const r = await api('/api/settings/import', { method: 'POST', body: { data } });
    impPreview.value = r.summary || 'Готово';
    impReport.value = r.report || [];
    impReady.value = false;
    impApplied.value = true;
    impData.value = null;
    toast(r.summary || 'Импорт выполнен');
  } catch (e) { toastErr(e); }
}

/* ---------- перезагрузка сервера ---------- */
function serverRebootDlg(): void {
  confirmDlg('Перезагрузка сервера',
    'Действительно перезагрузить весь сервер? Панель и сайты будут недоступны 1–2 минуты.',
    async () => {
      try {
        const r = await api('/api/system/reboot', { method: 'POST', body: { confirm: 'reboot' } });
        toast(r.message);
      } catch (e) { toastErr(e); }
    });
}

/* ---------- HTTPS панели (Let's Encrypt на IP) ---------- */
const pc = ref<any>(null);
const pcBusy = ref(false);
const pagePort = location.port || '';
const externalPort = computed(() =>
  String(pc.value?.tls_port || pagePort ||
    (location.protocol === 'https:' ? '443' : '80')));
let pcTimer: ReturnType<typeof setTimeout> | null = null;

// шапка меняет тему локально — страница настроек должна видеть то же
// значение, иначе сохранение настроек вернёт старую тему
watch(themeState, (t) => {
  settings.theme = t === 'dark' ? 'dark' : 'light';
}, { immediate: true });

async function pcLoad(silent = false): Promise<void> {
  if (!silent) pcBusy.value = true;
  try {
    pc.value = await api('/api/panel/cert');
  } catch (e) {
    if (!silent) toastErr(e);
  } finally {
    if (!silent) pcBusy.value = false;
  }
}

function pcPoll(): void {
  if (pcTimer) clearTimeout(pcTimer);
  pcTimer = setTimeout(async () => {
    const wasError = pc.value?.task?.error || '';
    await pcLoad(true);
    if (pc.value?.task?.running) {
      pcPoll();
      return;
    }
    pcBusy.value = false;
    const err = pc.value?.task?.error || '';
    if (err && err !== wasError) toast(err, 'err');
    else if (!err) toast('Операция с сертификатом завершена');
  }, 2000);
}

async function pcStart(path: string, message: string): Promise<void> {
  if (pcBusy.value) return;
  pcBusy.value = true;
  try {
    const r = await api(path, { method: 'POST', body: {} });
    toast(r.message || message);
    await pcLoad(true);
    pcPoll();
  } catch (e) {
    pcBusy.value = false;
    toastErr(e);
  }
}

function pcEnable(): void {
  confirmDlg('Выпустить сертификат Let\'s Encrypt для IP?',
    'Панель установит отдельный certbot 5.4, создаст ACME-проверку на порту 80 ' +
    'и выпустит сертификат на ' + (pc.value?.ip || 'IP сервера') + '. ' +
    'Сертификат для IP действует около 6 дней и продлевается автоматически ' +
    'каждые 6 часов. После выпуска перезагрузите страницу.',
    () => { void pcStart('/api/panel/cert/enable', 'Выпуск запущен'); }, false);
}

function pcRenew(): void {
  void pcStart('/api/panel/cert/renew', 'Проверка продления запущена');
}

function pcReset(): void {
  confirmDlg('Вернуть самоподписанный сертификат?',
    'Let\'s Encrypt-сертификат перестанет использоваться, браузер снова ' +
    'будет показывать предупреждение. Автопродление панельного сертификата ' +
    'будет отключено.',
    () => { void pcStart('/api/panel/cert/reset', 'Возврат запущен'); });
}

onMounted(() => {
  const q = route.query.tab;
  if (typeof q === 'string' &&
      ['general', 'security', 'notify', 'maint'].includes(q)) {
    tab.value = q as SettingsTab;
  }
  load();
  updCheck(true);
  void pcLoad(true);
});
onBeforeUnmount(() => { if (pcTimer) clearTimeout(pcTimer); });
</script>

<template>
  <div v-table>
    <div class="tabs" style="margin-bottom:12px">
      <button class="tab" :class="{ active: tab === 'general' }" @click="setTab('general')">
        <UiIcon name="gear" :size="14" /> Общие</button>
      <button class="tab" :class="{ active: tab === 'security' }" @click="setTab('security')">
        <UiIcon name="lock" :size="14" /> Безопасность</button>
      <button class="tab" :class="{ active: tab === 'notify' }" @click="setTab('notify')">
        <UiIcon name="bell" :size="14" /> Уведомления</button>
      <button class="tab" :class="{ active: tab === 'maint' }" @click="setTab('maint')">
        <UiIcon name="wrench" :size="14" /> Обслуживание</button>
    </div>
    <div v-if="settingsLoadErr" class="notice err" style="margin-bottom:12px">
      Не удалось загрузить настройки: {{ settingsLoadErr }}.
      Сохранение заблокировано, чтобы не затереть реальные значения.
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <div v-show="tab === 'general'">
      <div class="card" style="margin-bottom:14px">
        <div class="card-h"><span class="card-t">Быстрый доступ к настройкам</span></div>
        <div class="row" style="flex-wrap:wrap;gap:8px">
          <router-link class="btn sm" to="/sites">Сайты</router-link>
          <router-link class="btn sm" to="/software">Версии PHP</router-link>
          <router-link class="btn sm" to="/software/settings">Параметры PHP / MySQL</router-link>
          <router-link class="btn sm" to="/mail">Почта и DNS</router-link>
          <router-link class="btn sm" to="/backups">Резервные копии</router-link>
          <router-link class="btn sm" to="/certificates">SSL</router-link>
          <router-link class="btn sm" to="/cron">Планировщик</router-link>
          <router-link class="btn sm" to="/firewall">Брандмауэр</router-link>
          <button class="btn sm" @click="setTab('security')">Пароль и 2FA</button>
          <button class="btn sm" @click="setTab('notify')">Уведомления</button>
          <button class="btn sm" @click="setTab('maint')">Обслуживание</button>
        </div>
        <div class="faint" style="font-size:11.5px;margin-top:8px">
          Те же настройки также ищутся в верхнем поиске: начните вводить
          «пароль», «php», «ssl», «почта» — Enter откроет первый результат.
        </div>
      </div>
      <div class="split">
        <div>
                  <div class="card">
                    <div class="card-h"><span class="card-t">Панель</span></div>
                    <div class="kv">
                      <b>Версия</b><span>{{ me.version }}</span>
                      <b>Режим</b><span>{{ me.demo ? 'демо (изменения не влияют на систему)' : 'рабочий' }}</span>
                      <b>Домашняя папка</b><span class="mono">{{ me.home }}</span>
                      <b>Корень сайтов</b><span class="mono">{{ me.www_root }}</span>
                    </div>
                    <label style="margin-top:12px">Тема интерфейса</label>
                    <UiSelect v-model="settings.theme" :options="[
                      { value: 'dark', label: 'тёмная' },
                      { value: 'light', label: 'светлая' }]" @change="onThemeChange" />
                    <label>Хранить резервных копий (шт.)</label>
                    <input v-model="settings.backup_retention" type="number">
                    <label>Порт панели (внешний, HTTPS)</label>
                    <input :value="externalPort" type="number" disabled>
                    <div class="faint" style="font-size:11.5px;margin:-2px 0 8px">
                      Сюда вы заходите в браузере. Порт слушает nginx;
                      он задаётся при установке/настройке HTTPS.
                    </div>
                    <label>Внутренний порт Python (PANEL_PORT)</label>
                    <input v-model="settings.panel_port" type="number" disabled>
                    <div class="faint" style="font-size:11.5px;margin:-2px 0 8px">
                      Python-процесс панели слушает только 127.0.0.1:{{ settings.panel_port }};
                      снаружи он закрыт, запросы проксирует nginx.
                    </div>
                    <label>Интервал проверок живучести, сек (15–3600)</label>
                    <input v-model="settings.health_interval" type="number">
                    <UiCheckbox v-model="settings.fm_restricted">
                      Ограничить файловый менеджер (/var/www, /etc/…, папка панели)
                    </UiCheckbox>
                    <UiCheckbox v-model="expert">
                      Режим «Эксперт» — показывать командную строку, SQL-консоль и редакторы конфигов
                    </UiCheckbox>
                    <UiCheckbox v-model="settings.weekly_report_enabled">
                      Еженедельный отчёт (понедельник 09:00, на e-mail/TG)
                    </UiCheckbox>
                    <UiCheckbox v-model="settings.public_status">
                      Публичная страница <span class="mono">/status</span> для внешних мониторингов (JSON без секретов)
                    </UiCheckbox>
                    <div class="faint" style="font-size:11.5px;margin-top:4px">По умолчанию включён «Простой» режим: скрыты инструменты для опытных, интерфейс короче.</div>
                    <button class="btn primary" style="margin-top:12px"
                            :disabled="!settingsLoaded" @click="settingsSave()">
                      <UiIcon name="check" :size="15" /> Сохранить
                    </button>
                  </div>
        </div>
        <div>
                  <div class="card">
                    <div class="card-h"><span class="card-t">Обновления панели</span>
                      <span v-if="upd && upd.update_available" class="pill warn"
                            style="margin-left:auto">доступна {{ upd.latest }}</span>
                      <span v-else-if="upd && !upd.error" class="pill ok"
                            style="margin-left:auto">актуальна</span>
                    </div>
                    <div class="kv">
                      <b>Установлена</b><span class="mono">v{{ me.version }}</span>
                      <template v-if="upd && upd.latest">
                        <b>В репозитории</b><span class="mono">v{{ upd.latest }}</span>
                      </template>
                      <b>Источник</b><span class="mono">github.com/{{ upd ? upd.repo : 'enikov1/hostPanel' }}</span>
                    </div>
                    <div v-if="upd && upd.error" class="notice warn" style="margin-top:8px">
                      Не удалось проверить обновления: {{ upd.error }}. Проверьте интернет на сервере и попробуйте ещё раз.
                    </div>
                    <div v-if="upd && upd.task && upd.task.running" class="notice info" style="margin-top:8px">
                      Обновление выполняется — панель перезапустится автоматически…
                    </div>
                    <div v-if="upd && upd.task && upd.task.log && upd.task.log.length"
                         class="logbox" style="max-height:180px;margin-top:8px">{{ upd.task.log.join('\n') }}</div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
                      <button class="btn" :disabled="updBusy || (upd && upd.task && upd.task.running)"
                              @click="updCheck(false, true)">
                        <UiIcon name="refresh" :size="15" /> {{ updBusy ? 'Проверяю…' : 'Проверить обновления' }}
                      </button>
                      <button v-if="upd && upd.update_available" class="btn primary"
                              :disabled="upd && upd.task && upd.task.running"
                              @click="updRun()">
                        <UiIcon name="up" :size="15" /> Обновить до v{{ upd.latest }}
                      </button>
                    </div>
                    <div class="faint" style="font-size:11.5px;margin-top:6px">
                      Перед заменой файлов панель сохраняет копию текущей версии; данные и настройки сайтов не затрагиваются.
                    </div>
                  </div>
        </div>
      </div>
    </div>
    <div v-show="tab === 'security'">
              <div class="card">
                <div class="card-h"><span class="card-t">Смена пароля администратора</span></div>
                <form class="modal-form" @submit.prevent="changePass()">
                  <div v-if="pwError" class="notice err" style="margin-bottom:10px">{{ pwError }}</div>
                  <div class="field">
                    <label>Текущий пароль</label>
                    <input v-model="pwOld" type="password" autocomplete="current-password">
                  </div>
                  <PwField v-model="pwNew" label="Новый пароль"
                           hint="Минимум 8 символов. Нажмите кнопку генерации — надёжный пароль создастся сам, скопируйте его." />
                  <button class="btn primary" style="margin-top:10px" type="submit" :disabled="pwBusy">
                    <span v-if="pwBusy" class="spinner" style="margin-right:6px"></span>
                    {{ pwBusy ? 'Меняю пароль…' : 'Сменить пароль' }}</button>
                </form>
              </div>
              <div class="card">
                <div class="card-h"><span class="card-t">Политика паролей и доступ к панели</span></div>
                <div class="field" style="max-width:260px">
                  <label>Минимальная длина пароля</label>
                  <input v-model.number="settings.password_policy.min_len"
                         type="number" min="8" max="64">
                </div>
                <UiCheckbox v-model="settings.password_policy.upper">
                  Требовать заглавную букву</UiCheckbox>
                <UiCheckbox v-model="settings.password_policy.digit">
                  Требовать цифру</UiCheckbox>
                <UiCheckbox v-model="settings.password_policy.special">
                  Требовать специальный символ</UiCheckbox>
                <div class="field" style="margin-top:12px">
                  <label>Доступ к панели только с этих IP / CIDR</label>
                  <textarea v-model="settings.panel_allow_ips" class="mono" rows="4"
                            placeholder="например:&#10;203.0.113.10&#10;10.0.0.0/8"></textarea>
                  <div class="faint" style="font-size:11.5px;margin-top:4px;line-height:1.55">
                    По одному адресу в строке. Пусто — доступ разрешён всем.
                    <b>127.0.0.1/::1 разрешены всегда</b>, чтобы не потерять
                    доступ через SSH-туннель. Если заблокировали себя —
                    на сервере выполните
                    <b class="mono">sudo python3 -m panel --reset-panel-ips</b>.
                  </div>
                </div>
                <div class="notice warn" style="margin-top:8px">
                  Ограничение действует на вход и все API панели. Убедитесь,
                  что ваш текущий IP в списке, прежде чем сохранять.
                </div>
                <button class="btn primary" style="margin-top:10px"
                        :disabled="!settingsLoaded" @click="settingsSave()">
                  <UiIcon name="check" :size="15" /> Сохранить политику</button>
              </div>
              <div class="card">
                <div class="card-h">
                  <span class="card-t">HTTPS панели</span>
                  <span v-if="pc" class="pill"
                        :class="pc.cert.kind === 'letsencrypt-ip' ? 'ok' : (pc.cert.kind === 'selfsigned' ? 'warn' : 'err')"
                        style="margin-left:auto">
                    {{ pc.cert.kind === 'letsencrypt-ip' ? "Let's Encrypt" :
                       (pc.cert.kind === 'selfsigned' ? 'самоподписанный' : 'нет сертификата') }}
                  </span>
                </div>
                <div v-if="!pc" class="faint" style="font-size:12.5px">Проверяю сертификат…</div>
                <template v-else>
                  <div class="kv">
                    <b>Адрес</b>
                    <span class="mono">https://{{ pc.ip || 'IP' }}:{{ pc.tls_port || pagePort || '7222' }}/</span>
                    <b>Сертификат</b>
                    <span class="trunc mono" :title="pc.cert.subject || pc.cert.issuer">
                      {{ pc.cert.subject || '—' }}</span>
                    <b>Действует до</b>
                    <span>
                      {{ pc.cert.expires || '—' }}
                      <span v-if="pc.cert.days_left !== null && pc.cert.days_left !== undefined"
                            class="faint">({{ pc.cert.days_left }} дн.)</span>
                    </span>
                    <b>Certbot</b>
                    <span>
                      <span v-if="pc.certbot.ok" class="pill ok">v{{ pc.certbot.version }}</span>
                      <span v-else class="pill warn">будет установлен 5.4+</span>
                      <span class="faint" style="margin-left:6px">&nbsp;системный:
                        {{ pc.certbot.system_version || 'нет' }}</span>
                    </span>
                    <b>Автопродление</b>
                    <span>{{ pc.renew_enabled ? 'каждые 6 часов' : 'выключено' }}</span>
                  </div>

                  <div v-if="pc.cert.days_left !== null && pc.cert.days_left !== undefined && pc.cert.days_left <= 2"
                       class="notice err" style="margin-top:8px">
                    Сертификат истекает через {{ pc.cert.days_left }} дн.
                    Нажмите «Проверить продление»; если ошибка повторяется —
                    проверьте, что порт 80 открыт снаружи.
                  </div>
                  <div v-if="pc.last_error" class="notice warn" style="margin-top:8px">
                    Последняя ошибка: {{ pc.last_error }}
                  </div>
                  <div v-if="pc.task && pc.task.running" class="notice info" style="margin-top:8px">
                    Выполняется: {{ pc.task.kind }}
                    <span class="dot pulse" style="margin-left:6px"></span>
                  </div>
                  <div v-if="pc.task && pc.task.log && pc.task.log.length"
                       class="logbox" style="max-height:180px;margin-top:8px">
                    {{ pc.task.log.join('\n') }}</div>

                  <div class="row" style="margin-top:10px;align-items:center;gap:8px">
                    <button class="btn primary"
                            :disabled="pcBusy || (pc.task && pc.task.running)"
                            @click="pcEnable()">
                      <UiIcon name="lock" :size="14" />
                      {{ pc.cert.kind === 'letsencrypt-ip'
                        ? 'Перевыпустить сертификат для IP'
                        : "Выпустить Let's Encrypt для IP" }}</button>
                    <button class="btn"
                            :disabled="pcBusy || (pc.task && pc.task.running) || !pc.renew_enabled"
                            @click="pcRenew()">
                      <UiIcon name="refresh" :size="14" /> Проверить продление</button>
                    <button v-if="pc.cert.kind === 'letsencrypt-ip'" class="btn danger"
                            :disabled="pcBusy || (pc.task && pc.task.running)"
                            @click="pcReset()">Вернуть самоподписанный</button>
                  </div>
                  <div class="faint" style="font-size:11.5px;margin-top:6px;line-height:1.55">
                    Сертификат Let's Encrypt для IP действует около 6 дней и
                    продлевается автоматически каждые 6 часов. Для выпуска нужен
                    открытый порт 80; по доменному имени этот сертификат не действует.
                    После выпуска перезагрузите страницу — браузер возьмёт новый сертификат.
                  </div>
                </template>
              </div>
              <div class="card">
                <div class="card-h"><span class="card-t">Безопасность входа</span></div>
                <div class="row" style="align-items:center;gap:10px;padding:2px 0 8px">
                  <span class="muted" style="font-size:13px">Двухфакторная аутентификация (приложение-аутентификатор)</span>
                  <span v-if="totpOn" class="pill ok">включена</span>
                  <span v-else class="pill warn">выключена</span>
                  <button v-if="totpOn" class="btn sm" @click="totpDisableDlg()">Выключить</button>
                  <button v-else class="btn sm primary" @click="totpEnableDlg()">Включить</button>
                </div>
                <div class="faint" style="font-size:12px;line-height:1.55;margin-bottom:6px">Второй шаг защиты: кроме пароля нужен код из приложения (Google Authenticator, Яндекс.Ключ и т.п.). Панель доступна из интернета — с 2FA украденный пароль не даст войти.</div>
                <b style="font-size:13px">Активные сессии</b>
                <template v-if="sessions.length">
                  <div v-for="x in sessions" :key="x.sid"
                       class="row" style="align-items:center;gap:8px;padding:7px 0;border-top:1px solid var(--border)">
                    <div style="flex:1;min-width:0">
                      <b>{{ shortUa(x.ua) }}</b>
                      <div class="muted" style="font-size:12px">{{ x.ip || '' }}<template v-if="seenWhen(x)"> · активность {{ seenWhen(x) }}</template></div>
                    </div>
                    <span v-if="x.sid === curSid" class="pill ok">это вы</span>
                    <button v-else class="btn sm" @click="sessionDrop(x.sid)">Завершить</button>
                  </div>
                </template>
                <div v-else class="empty">Нет активных сессий</div>
                <div style="margin-top:8px">
                  <button class="btn" @click="dropOtherSessions()"><UiIcon name="logout" :size="14" /> Выйти на всех других устройствах</button>
                </div>
              </div>
    </div>
    <div v-show="tab === 'notify'">
              <div class="card">
                <div class="card-h">
                  <span class="card-t">Уведомления</span>
                  <span style="margin-left:auto;display:flex;gap:8px;align-items:center">
                    <img src="/logos/mail.svg" width="18" height="18" alt="mail" title="E-mail">
                    <img src="/logos/telegram.svg" width="18" height="18" alt="Telegram" title="Telegram">
                  </span>
                </div>
                <div class="faint" style="font-size:12.5px;line-height:1.55;margin-bottom:6px">Панель сообщит на e-mail и в Telegram, когда сайт перестанет отвечать, когда восстановится и по итогам каждого автобэкапа.</div>
                <div class="g-title no-line">Что отправлять</div>
                <div class="faint" style="font-size:12px;margin:0 0 8px">
                  Выберите, о чём сообщать. События шлются во все включённые
                  каналы (e-mail / Telegram ниже).</div>
                <UiCheckbox v-for="(label, key) in NOTIFY_EVENT_LABELS"
                            :key="key"
                            v-model="(notifyEvents as any)[key]">
                  {{ label }}
                </UiCheckbox>
                <UiCheckbox v-model="ntEmail.enabled">
                  <img src="/logos/mail.svg" width="15" height="15" style="vertical-align:-3px;margin-right:4px">
                  E-mail (письмо через SMTP)
                </UiCheckbox>
                <div v-show="ntEmail.enabled" style="margin:4px 0 8px">
                  <div class="field"><label>SMTP-сервер (например smtp.yandex.ru)</label><input v-model="ntEmail.host" type="text"></div>
                  <div class="field"><label>Порт (465 — SSL, 587 — STARTTLS)</label><input v-model="ntEmail.port" type="number"></div>
                  <div class="field"><label>Логин SMTP</label><input v-model="ntEmail.user" type="text"></div>
                  <div class="field"><label>Пароль SMTP (или пароль приложения)
                    <span v-if="ntEmailPassSet" class="faint">— уже задан, оставьте пустым, чтобы не менять</span>
                  </label><input v-model="ntEmail.pass" type="password"
                                 autocomplete="new-password" placeholder="оставьте пустым, чтобы не менять"></div>
                  <div class="field"><label>От кого (адрес в письме)</label><input v-model="ntEmail.from" type="text"></div>
                  <div class="field"><label>Кому присылать уведомления</label><input v-model="ntEmail.to" type="text"></div>
                </div>
                <UiCheckbox v-model="ntTg.enabled">
                  <img src="/logos/telegram.svg" width="15" height="15" style="vertical-align:-3px;margin-right:4px">
                  Telegram (бот)
                </UiCheckbox>
                <div v-show="ntTg.enabled" style="margin:4px 0 8px">
                  <div class="field"><label>Токен бота (от @BotFather)
                    <span v-if="ntTgTokenSet" class="faint">— уже задан, оставьте пустым, чтобы не менять</span>
                  </label><input v-model="ntTg.token" type="password"
                                 autocomplete="new-password" placeholder="оставьте пустым, чтобы не менять"></div>
                  <div class="field"><label>Chat ID (узнать у @userinfobot)</label><input v-model="ntTg.chat" type="text"></div>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <button class="btn primary" @click="notifySaveSafe()"><UiIcon name="check" :size="15" /> Сохранить</button>
                  <button class="btn" @click="notifyTest()"><UiIcon name="bell" :size="15" /> Отправить тест</button>
                </div>
                <div class="faint" style="font-size:12px;margin-top:6px">Тест отправит сообщение во все включённые каналы — удобно проверить настройки до сбоя.</div>
              </div>
    </div>
    <div v-show="tab === 'maint'">
              <div class="card">
                <div class="card-h"><span class="card-t">Журнал панели (аудит)</span></div>
                <div class="logbox" style="max-height:260px">{{ panelLog }}</div>
              </div>
              <div class="card">
                <div class="card-h"><span class="card-t">Перенос на другой сервер</span></div>
                <div class="faint" style="font-size:12.5px;line-height:1.6;margin-bottom:8px">Файл настроек содержит: параметры панели, задачи планировщика, список сайтов (без файлов), почтовые домены и адреса ящиков, настройки уведомлений. Пароли баз и ящиков панель не хранит — их задаёте заново; SSL-сертификаты выпустите на новом сервере. Файл содержит пароль SMTP и ключ 2FA — храните бережно.</div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <button class="btn primary" @click="exportSettings()"><UiIcon name="down" :size="15" /> Скачать настройки</button>
                  <button class="btn" @click="importDlg()"><UiIcon name="up" :size="15" /> Импортировать из файла</button>
                </div>
              </div>
              <div class="card">
                <div class="card-h"><span class="card-t">Перезагрузка сервера</span></div>
                <div style="font-size:13px;line-height:1.6;color:var(--muted)">Полная перезагрузка сервера: панель и сайты будут недоступны 1–2 минуты.</div>
                <button class="btn danger" style="margin-top:10px" @click="serverRebootDlg()"><UiIcon name="refresh" :size="15" /> Перезагрузить сервер</button>
              </div>
              <div class="card">
                <div class="card-h"><span class="card-t">Как это работает</span></div>
                <div style="font-size:13px;line-height:1.7;color:var(--muted)">
                  Рабочий режим: панель запускается от root (обычно как systemd-служба hostpanel) и управляет nginx, Apache, PHP-FPM, systemd, certbot и MySQL напрямую. Все изменения конфигов валидируются (nginx -t и т.п.) и откатываются при ошибке, каждая операция пишется в журнал аудита.<br><br>
                  Демо-режим: полностью безопасен, конфиги не трогаются, а сайты, логи и статистика создаются в домашней папке панели.
                </div>
              </div>
    </div>
  </div>

    <AppModal :open="totpDlg" title="Включить двухфакторную аутентификацию" wide @close="totpDlg = false">
      <div class="faint" style="font-size:13px;line-height:1.6;margin-bottom:8px">
        1. Откройте приложение-аутентификатор и отсканируйте код (или введите ключ вручную).<br>
        2. Введите 6-значный код из приложения для подтверждения.
      </div>
      <div style="text-align:center;min-height:60px;background:#fff;border-radius:10px;padding:10px;margin-bottom:10px">
        <div v-if="!totpQr" class="muted" style="color:#333">Создаём QR-код…</div>
        <!-- SVG QR-кода с сервера -->
        <div v-else v-html="totpQr"></div>
      </div>
      <div class="field">
        <label>Ключ для ручного ввода</label>
        <div class="row" style="align-items:center;gap:8px">
          <b class="mono" style="flex:1;word-break:break-all">{{ totpSecret }}</b>
          <button class="btn sm" @click="copyText(totpSecret, $event.currentTarget as HTMLElement)"><UiIcon name="file" :size="13" /></button>
        </div>
      </div>
      <div class="field">
        <label>Код из приложения (6 цифр)</label>
        <input id="totp-code" v-model="totpCode" type="text" class="mono" maxlength="6" inputmode="numeric" placeholder="123456" autocomplete="one-time-code">
      </div>
      <template #footer>
        <button class="btn primary" @click="totpConfirm()"><UiIcon name="check" :size="15" /> Включить</button>
        <button class="btn" @click="totpDlg = false">Отмена</button>
      </template>
    </AppModal>

    <!-- 2FA: выключение -->
    <AppModal :open="totpDisDlg" title="Выключить 2FA" wide @close="totpDisDlg = false">
      <div class="notice warn">Без 2FA для входа хватит одного пароля — панель станет уязвимее.</div>
      <div class="field">
        <label>Подтвердите текущим паролем</label>
        <input v-model="totpPw" type="password" autocomplete="current-password">
      </div>
      <template #footer>
        <button class="btn danger" @click="totpDisable()">Выключить</button>
        <button class="btn" @click="totpDisDlg = false">Отмена</button>
      </template>
    </AppModal>

    <!-- импорт настроек -->
    <AppModal :open="impDlg" title="Импорт настроек" wide @close="impDlg = false">
      <div class="notice info">Выберите файл, скачанный на старом сервере. Настройки применятся, задачи заменятся, отсутствующие сайты будут созданы (файлы и базы в них загрузите отдельно).</div>
      <div class="field">
        <label>Файл настроек (JSON)</label>
        <input type="file" accept=".json,application/json" @change="onImportFile">
      </div>
      <div v-if="impPreview" class="notice ok">{{ impPreview }}</div>
      <div v-for="(x, i) in impReport" :key="i" class="muted" style="font-size:12.5px">• {{ x }}</div>
      <template #footer>
        <button v-if="impReady" class="btn primary" @click="importApply()"><UiIcon name="check" :size="15" /> Применить</button>
        <button class="btn" @click="impDlg = false">Отмена</button>
      </template>
    </AppModal>
</template>
