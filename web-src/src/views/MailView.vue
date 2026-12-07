<script setup lang="ts">
/* ============ Страница: Почта — домены и ящики ============ */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import { genPassword } from '../lib/pw';
import { copyText } from '../lib/clipboard';
import { fmtDate, fmtSize } from '../lib/format';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PwField from '../components/PwField.vue';
import UiSelect from '../components/ui/UiSelect.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';

const loaded = ref(false);
const data = ref<any | null>(null);
const st = computed<any>(() => (data.value || {}).status || {});
const domains = computed<any[]>(() => (data.value || {}).domains || []);
const mailboxes = computed<any[]>(() => (data.value || {}).mailboxes || []);
const aliases = computed<any[]>(() => (data.value || {}).aliases || []);
const hostname = location.hostname;

const loadErr = ref('');

async function load(): Promise<void> {
  let d: any;
  try { d = await api('/api/mail'); }
  catch (e: any) {
    loadErr.value = (e && e.message) || String(e);
    loaded.value = true; // иначе страница навсегда остаётся на «Загрузка…»
    if (!data.value) toastErr(e);
    return;
  }
  loadErr.value = '';
  data.value = d;
  loaded.value = true;
}

/* ---------- установка почтового стека ---------- */
let unmounted = false;
const mailInstalling = ref(false);
const mailInstallStep = ref('');

function mailInstallAll(): void {
  if (mailInstalling.value) return;
  confirmDlg('Установка почты', 'Установить Postfix, Dovecot и Mailutils? Займёт 1–3 минуты.',
    async () => {
      mailInstalling.value = true;
      let errs = 0;
      for (const n of ['postfix', 'dovecot', 'mailutils']) {
        if (unmounted) return;
        mailInstallStep.value = 'Устанавливаю ' + n + '…';
        try { await api('/api/software/install', { method: 'POST', body: { name: n } }); }
        catch (e) { errs++; toastErr(e); continue; }
        for (let i = 0; i < 150; i++) {  // ждём завершения фоновой задачи
          await new Promise((r2) => setTimeout(r2, 2000));
          if (unmounted) return;
          try {
            const t = await api('/api/packages/task');
            if (!t.running) break;
          } catch (e2) { /* тихо */ }
        }
      }
      if (unmounted) return;
      mailInstallStep.value = 'Проверяю установку…';
      await load();
      const ok = !!(st.value.postfix_installed && st.value.dovecot_installed);
      mailInstalling.value = false;
      mailInstallStep.value = '';
      if (ok) toast('Почтовый стек установлен');
      else toast('Почтовый сервер не установился полностью — откройте «Пакеты и обновления», там журнал операций', 'err');
      if (errs && ok) toast('Часть пакетов не установилась — проверьте журнал операций', 'warn');
    });
}

/* ---------- веб-почта ---------- */
const wm = ref<any>({ clients: [], sites: [], apps: [] });
const wmClient = ref('snappymail');
const wmSite = ref('');
const wmBusy = ref(false);
const wmStep = ref('');
const wmAccessOpen = ref(false);
const wmAccessData = ref<any>({});
const wmAccessErr = ref('');

async function wmLoad(): Promise<void> {
  try {
    const d = await api('/api/webmail');
    wm.value = d;
    const free = (d.sites || []).filter((s: any) => !s.installed);
    if (!free.some((s: any) => s.domain === wmSite.value)) {
      wmSite.value = free.length ? free[0].domain : '';
    }
    if (!(d.clients || []).some((c: any) => c.id === wmClient.value)) {
      wmClient.value = (d.clients || [])[0]?.id || 'snappymail';
    }
  } catch (e) { /* страница почты важнее */ }
}

async function wmInstall(): Promise<void> {
  if (wmBusy.value || !wmSite.value) return;
  const c = (wm.value.clients || []).find((x: any) => x.id === wmClient.value);
  confirmDlg('Установить веб-почту',
    'Установить ' + (c?.name || wmClient.value) + ' в сайт ' + wmSite.value +
    '? Клиент будет доступен по адресу /webmail/.',
    async () => {
      wmBusy.value = true;
      wmStep.value = 'Запускаю установку…';
      try {
        const r = await api('/api/webmail/install', { method: 'POST',
          body: { site: wmSite.value, client: wmClient.value } });
        toast(r.message);
        for (let i = 0; i < 180; i++) {
          await new Promise((r2) => setTimeout(r2, 2000));
          if (unmounted) return;
          try {
            const t = await api('/api/packages/task');
            wmStep.value = t.running ? 'Устанавливаю (журнал — в «Пакетах»)' : 'Проверяю…';
            if (!t.running) break;
          } catch (e2) { /* тихо */ }
        }
        await wmLoad();
        if ((wm.value.apps || []).length) toast('Веб-почта установлена');
        else toast('Установка не завершилась — смотрите журнал задач', 'err');
      } catch (e) { toastErr(e); }
      wmBusy.value = false;
      wmStep.value = '';
    });
}

function wmRemove(row: any): void {
  confirmDlg('Удалить веб-почту',
    'Удалить ' + (row.client_name || 'веб-почту') + ' из ' + row.domain +
    '? Письма в ящиках не пострадают.',
    async () => {
      try {
        const r = await api('/api/webmail/remove', { method: 'POST',
          body: { site: row.domain } });
        toast(r.message);
        await wmLoad();
      } catch (e) { toastErr(e); }
    });
}

async function wmAccessDlg(row: any): Promise<void> {
  wmAccessErr.value = '';
  wmAccessData.value = {};
  wmAccessOpen.value = true;
  try { wmAccessData.value = await api('/api/webmail/access', {
    method: 'POST', body: { site: row.domain } }); }
  catch (e: any) { wmAccessErr.value = (e && e.message) || String(e); }
}

/* ---------- домены ---------- */
const domDlgOpen = ref(false);
const domName = ref('');

function mailDomainDlg(): void {
  domName.value = '';
  domDlgOpen.value = true;
}

async function mailDomainAdd(): Promise<void> {
  try {
    const r = await api('/api/mail/domains/add', { method: 'POST',
      body: { domain: domName.value.trim() } });
    toast(r.message);
    domDlgOpen.value = false;
    load();
  } catch (e) { toastErr(e); }
}

function mailDomainDel(domain: string): void {
  confirmDlg('Удалить домен', 'Удалить почтовый домен ' + domain + '? Сначала нужно удалить все его ящики.',
    async () => {
      try {
        const r = await api('/api/mail/domains/remove', { method: 'POST', body: { domain } });
        toast(r.message);
        load();
      } catch (e) { toastErr(e); }
    });
}

/* ---------- ящики ---------- */
const boxDlgOpen = ref(false);
const boxLocal = ref('');
const boxDomain = ref('');
const boxPass = ref('');

function mailBoxDlg(domain?: string): void {
  boxLocal.value = '';
  boxDomain.value = domain || (domains.value.length ? domains.value[0].domain : '');
  boxPass.value = genPassword();
  boxDlgOpen.value = true;
}

const boxCreatedOpen = ref(false);
const boxCreatedEmail = ref('');
const boxCreatedPass = ref('');

async function mailBoxAdd(): Promise<void> {
  const email = boxLocal.value.trim() + '@' + boxDomain.value;
  try {
    const r = await api('/api/mail/boxes/add', { method: 'POST',
      body: { email, password: boxPass.value } });
    boxDlgOpen.value = false;
    boxCreatedEmail.value = email;
    boxCreatedPass.value = (r.data && r.data.password) || '';
    boxCreatedOpen.value = true;
  } catch (e) { toastErr(e); }
}

const boxPwOpen = ref(false);
const boxPwEmail = ref('');
const boxPwVal = ref('');

function mailBoxPwDlg(email: string): void {
  boxPwEmail.value = email;
  boxPwVal.value = genPassword();
  boxPwOpen.value = true;
}

async function mailBoxPw(): Promise<void> {
  try {
    const r = await api('/api/mail/boxes/password', { method: 'POST',
      body: { email: boxPwEmail.value, password: boxPwVal.value } });
    toast(r.message);
    boxPwOpen.value = false;
  } catch (e) { toastErr(e); }
}

function mailBoxDel(email: string): void {
  confirmDlg('Удалить ящик', 'Удалить ящик ' + email + ' вместе со всеми письмами?',
    async () => {
      try {
        const r = await api('/api/mail/boxes/remove', { method: 'POST', body: { email } });
        toast(r.message);
        load();
      } catch (e) { toastErr(e); }
    });
}

async function mailBoxTest(email: string): Promise<void> {
  toast('Отправляю тестовое письмо…');
  try {
    const r = await api('/api/mail/boxes/test', { method: 'POST', body: { email } });
    toast(r.message);
  } catch (e) { toastErr(e); }
}

/* ---------- квота ящика ---------- */
const quotaOpen = ref(false);
const quotaEmail = ref('');
const quotaMb = ref(0);
const quotaUsed = ref(0);
const quotaLoading = ref(false);
const quotaBusy = ref(false);

async function mailBoxQuotaDlg(email: string): Promise<void> {
  quotaEmail.value = email;
  quotaOpen.value = true;
  quotaLoading.value = true;
  quotaUsed.value = 0;
  quotaMb.value = 0;
  try {
    const d = await api('/api/mail/boxes/quota?email=' + encodeURIComponent(email));
    quotaUsed.value = Number(d.used_bytes) || 0;
    quotaMb.value = Number(d.quota_mb) || 0;
  } catch (e) { toastErr(e); }
  quotaLoading.value = false;
}

async function mailBoxQuotaSave(): Promise<void> {
  if (quotaBusy.value) return;
  quotaBusy.value = true;
  try {
    const r = await api('/api/mail/boxes/quota', { method: 'POST',
      body: { email: quotaEmail.value, quota_mb: Number(quotaMb.value) || 0 } });
    toast(r.message);
    quotaOpen.value = false;
    await load();
  } catch (e) { toastErr(e); }
  quotaBusy.value = false;
}

/* ---------- автоответчик ---------- */
const respOpen = ref(false);
const respEmail = ref('');
const respEnabled = ref(false);
const respSubject = ref('');
const respText = ref('');
const respBusy = ref(false);

function autoresponderDlg(m: any): void {
  respEmail.value = m.email;
  const a = m.autoresponder || {};
  respEnabled.value = !!a.enabled;
  respSubject.value = a.subject || 'Автоответ';
  respText.value = a.text || '';
  respOpen.value = true;
}

async function autoresponderSave(): Promise<void> {
  if (respBusy.value) return;
  respBusy.value = true;
  try {
    const r = await api('/api/mail/boxes/autoresponder', { method: 'POST', body: {
      email: respEmail.value, enabled: respEnabled.value,
      subject: respSubject.value, text: respText.value,
    } });
    toast(r.message);
    respOpen.value = false;
    await load();
  } catch (e) { toastErr(e); }
  respBusy.value = false;
}

/* ---------- DNS-записи почты: SPF/DKIM/DMARC ---------- */
const dnsOpen = ref(false);
const dnsLoading = ref(false);
const dnsDomain = ref('');
const dnsData = ref<any | null>(null);

async function mailDnsDlg(domain: string): Promise<void> {
  dnsDomain.value = domain;
  dnsData.value = null;
  dnsLoading.value = true;
  dnsOpen.value = true;
  let d: any;
  try { d = await api('/api/mail/dns?domain=' + encodeURIComponent(domain)); }
  catch (e) { dnsOpen.value = false; toastErr(e); return; }
  dnsData.value = d;
  dnsLoading.value = false;
}

/* ---------- очередь писем ---------- */
const queue = ref<any>({ available: false, entries: [], raw: '' });
const queueLoading = ref(false);

async function queueLoad(): Promise<void> {
  queueLoading.value = true;
  try { queue.value = await api('/api/mail/queue'); }
  catch (e) { toastErr(e); }
  queueLoading.value = false;
}

function queueDel(id: string): void {
  confirmDlg('Удалить письмо из очереди?',
    'Письмо ' + id + ' будет удалено без доставки.',
    async () => {
      try {
        const r = await api('/api/mail/queue/delete', { method: 'POST',
          body: { ids: [id] } });
        toast(r.message);
        await queueLoad();
      } catch (e) { toastErr(e); }
    });
}

function queueDelAll(): void {
  confirmDlg('Очистить очередь?',
    'Все недоставленные письма будут удалены. Это необратимо.',
    async () => {
      try {
        const r = await api('/api/mail/queue/delete', { method: 'POST',
          body: { all: true } });
        toast(r.message);
        await queueLoad();
      } catch (e) { toastErr(e); }
    });
}

async function queueShow(): Promise<void> {
  await queueLoad();
}

async function mailDkimGen(): Promise<void> {
  try {
    const r = await api('/api/mail/dkim/generate', { method: 'POST', body: { domain: dnsDomain.value } });
    toast(r.message);
    mailDnsDlg(dnsDomain.value);
  } catch (e) { toastErr(e); }
}

/* ---------- алиасы и переадресация ---------- */
const aliasDlg = ref(false);
const aliasId = ref('');
const aliasAddr = ref('');
const aliasTargets = ref('');
const aliasErr = ref('');
const aliasSaving = ref(false);

function aliasOpen(row?: any): void {
  aliasId.value = row ? row.id : '';
  aliasAddr.value = row ? row.alias : '';
  aliasTargets.value = row ? (row.targets || []).join(', ') : '';
  aliasErr.value = '';
  aliasDlg.value = true;
}

async function aliasSave(): Promise<void> {
  if (aliasSaving.value) return;
  aliasSaving.value = true;
  aliasErr.value = '';
  try {
    const r = await api('/api/mail/aliases/save', { method: 'POST', body: {
      id: aliasId.value || undefined,
      alias: aliasAddr.value.trim(),
      targets: aliasTargets.value,
    } });
    toast(r.message);
    aliasDlg.value = false;
    await load();
  } catch (e: any) {
    aliasErr.value = (e && e.message) || String(e);
  }
  aliasSaving.value = false;
}

function aliasDel(row: any): void {
  confirmDlg('Удалить алиас?',
    'Письма на ' + row.alias + ' перестанут пересылаться. Ящики и письма не удаляются.',
    async () => {
      try {
        const r = await api('/api/mail/aliases/delete', { method: 'POST',
          body: { id: row.id } });
        toast(r.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

onMounted(() => { load(); queueLoad(); wmLoad(); });
onBeforeUnmount(() => { unmounted = true; });
</script>

<template>
  <div v-table>
    <div class="empty loading" v-if="!loaded">Загрузка…</div>
    <div v-else-if="loadErr && !data" class="notice err">
      Не удалось загрузить состояние почты: {{ loadErr }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>

    <template v-else>
      <div v-if="mailInstalling" class="notice info" style="display:flex;align-items:center;gap:10px">
        <span class="spinner"></span>
        <span>{{ mailInstallStep || 'Устанавливаю почтовые службы…' }}
          Это может занять 1–3 минуты, страницу можно не закрывать.</span>
      </div>
      <!-- статус почтового сервера -->
      <div class="card" style="padding:14px">
        <div class="row" style="align-items:center;flex-wrap:wrap;gap:8px">
          <div class="row" style="align-items:center;gap:8px;flex-wrap:wrap">
            <b>Почтовый сервер</b>
            <span class="pill" :class="st.postfix_active ? 'ok' : 'err'"><span class="dot"></span>{{ st.postfix_active ? 'Postfix работает' : 'Postfix остановлен' }}</span>
            <span class="pill" :class="st.dovecot_active ? 'ok' : 'err'"><span class="dot"></span>{{ st.dovecot_active ? 'Dovecot работает' : 'Dovecot остановлен' }}</span>
          </div>
          <span class="spacer"></span>
          <span class="muted" style="font-size:13px">доменов: <b>{{ st.domains }}</b> · ящиков: <b>{{ st.mailboxes }}</b></span>
        </div>
        <div class="notice info" style="margin-top:10px">
          SMTP: порт 25 и 587 (авторизация) · IMAP: 143/993 · POP3: 110/995.
          Для приёма внешней почты добавьте у регистратора MX-запись домена на этот сервер
          (A-запись: {{ (st.server_ips || []).join(', ') || 'IP сервера' }}).</div>
      </div>

      <!-- веб-почта: выбор бесплатного клиента -->
      <div v-if="st.postfix_installed && st.dovecot_installed" class="card" style="margin-top:12px;padding:14px">
        <div class="row" style="align-items:center;flex-wrap:wrap;gap:8px">
          <b>Веб-почта</b>
          <span class="pill" :class="(wm.apps || []).length ? 'ok' : ''">{{ (wm.apps || []).length ? 'установлена' : 'не установлена' }}</span>
          <span class="spacer"></span>
          <span class="faint" style="font-size:11.5px">бесплатные клиенты с открытым кодом</span>
        </div>

        <div v-if="wmBusy" class="notice info" style="margin-top:10px;display:flex;align-items:center;gap:10px">
          <span class="spinner"></span><span>{{ wmStep || 'Устанавливаю веб-почту…' }} Страницу можно не закрывать.</span>
        </div>

        <template v-if="(wm.apps || []).length">
          <div v-for="w in wm.apps" :key="w.domain" class="row" style="align-items:center;gap:8px;margin-top:10px;flex-wrap:wrap">
            <b>{{ w.client_name }}</b>
            <span class="muted">{{ w.version }}</span>
            <a :href="w.url" target="_blank" rel="noopener" class="mono">{{ w.url }}</a>
            <span class="spacer"></span>
            <button v-if="w.client === 'snappymail'" class="btn sm" @click="wmAccessDlg(w)">Доступы</button>
            <button class="btn sm danger" @click="wmRemove(w)">Удалить</button>
          </div>
        </template>

        <template v-else>
          <div class="row" style="margin-top:10px;gap:10px;flex-wrap:wrap;align-items:flex-end">
            <div class="field" style="min-width:220px">
              <label>Клиент</label>
              <UiSelect v-model="wmClient"
                        :options="(wm.clients || []).map((c: any) => ({ value: c.id, label: c.name + ' ' + c.version }))" />
            </div>
            <div class="field" style="min-width:240px">
              <label>Сайт (с PHP)</label>
              <UiSelect v-model="wmSite"
                        :options="(wm.sites || []).filter((s: any) => !s.installed)
                          .map((s: any) => ({ value: s.domain, label: s.domain + ' · PHP ' + s.php }))" />
            </div>
            <button class="btn primary" :disabled="wmBusy || !wmSite" @click="wmInstall()">
              <UiIcon name="down" :size="15" /> Установить</button>
          </div>
          <div class="faint" style="margin-top:8px;font-size:12px">
            {{ (wm.clients || []).find((c: any) => c.id === wmClient)?.description }}
            Адрес после установки: <span class="mono">https://{{ wmSite || 'сайт' }}/webmail/</span>
          </div>
          <div v-if="!(wm.sites || []).length" class="notice warn" style="margin-top:10px">
            Нет PHP-сайтов. Создайте сайт с PHP в разделе «Сайты».
          </div>
        </template>
      </div>

      <template v-if="!st.postfix_installed || !st.dovecot_installed">
        <div class="notice warn" style="margin-top:12px">Почтовые службы ещё не установлены.</div>
        <div class="row" style="margin-top:10px">
          <button class="btn primary" :disabled="mailInstalling" @click="mailInstallAll()">
            <UiIcon name="down" :size="15" /> Установить Postfix + Dovecot + Mailutils</button>
        </div>
      </template>

      <template v-else>
        <!-- почтовые домены -->
        <div class="card" style="margin-top:12px;padding:6px 10px">
          <div class="card-h" style="padding:10px 6px 0">
            <span class="card-t">Почтовые домены</span><span class="card-spacer"></span>
            <button class="btn sm primary" @click="mailDomainDlg()">
              <UiIcon name="plus" :size="14" /> Добавить домен</button>
            <span class="faint" style="font-size:11.5px">у каждого домена кнопка «DNS» — готовые SPF/DKIM/DMARC записи для регистратора</span>
          </div>
          <div class="twrap">
            <table>
              <thead><tr><th>Домен</th><th>Добавлен</th><th>Ящиков</th><th></th></tr></thead>
              <tbody>
                <tr v-if="!domains.length"><td colspan="4" class="muted">доменов нет</td></tr>
                <tr v-for="dm in domains" :key="dm.domain">
                  <td class="mono"><b>{{ dm.domain }}</b></td>
                  <td class="muted">{{ fmtDate(dm.created) }}</td>
                  <td>{{ mailboxes.filter((m: any) => m.domain === dm.domain).length }}</td>
                  <td>
                    <div class="actions-cell">
                      <button class="btn sm" @click="mailBoxDlg(dm.domain)">
                        <UiIcon name="plus" :size="13" /> Ящик</button>
                      <button class="btn sm" @click="mailDnsDlg(dm.domain)">DNS (SPF/DKIM)</button>
                      <button class="btn sm icon danger" @click="mailDomainDel(dm.domain)">
                        <UiIcon name="trash" :size="14" /></button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- ящики -->
        <div class="card" style="margin-top:12px;padding:6px 10px">
          <div class="card-h" style="padding:10px 6px 0">
            <span class="card-t">Ящики</span><span class="card-spacer"></span>
            <button class="btn sm primary" @click="mailBoxDlg()">
              <UiIcon name="plus" :size="14" /> Создать ящик</button>
          </div>
          <div class="twrap">
            <table>
              <thead><tr><th>Ящик</th><th>Домен</th><th>Квота</th><th>Создан</th><th></th></tr></thead>
              <tbody>
                <tr v-if="!mailboxes.length"><td colspan="5" class="muted">ящиков нет</td></tr>
                <tr v-for="m in mailboxes" :key="m.email">
                  <td class="mono"><b>{{ m.email }}</b></td>
                  <td class="muted">{{ m.domain }}</td>
                  <td>{{ m.quota_mb ? m.quota_mb + ' МБ' : '—' }}</td>
                  <td class="muted">{{ fmtDate(m.created) }}</td>
                  <td>
                    <div class="actions-cell">
                      <button class="btn sm" @click="mailBoxTest(m.email)">Тест доставки</button>
                      <button class="btn sm" @click="mailBoxQuotaDlg(m.email)">Квота</button>
                      <button class="btn sm" @click="autoresponderDlg(m)">
                        Автоответ<template v-if="m.autoresponder && m.autoresponder.enabled"> ✓</template></button>
                      <button class="btn sm" @click="mailBoxPwDlg(m.email)">Пароль</button>
                      <button class="btn sm icon danger" @click="mailBoxDel(m.email)">
                        <UiIcon name="trash" :size="14" /></button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="muted" style="font-size:12.5px;padding:8px 6px">
            Настройки почтового клиента: сервер входящей почты IMAP — {{ hostname }},
            порт 143 (SSL 993); SMTP — порт 587; логин и пароль — как у ящика.</div>
        </div>

        <!-- алиасы и переадресация -->
        <div class="card" style="margin-top:12px;padding:6px 10px">
          <div class="card-h" style="padding:10px 6px 0">
            <span class="card-t">Алиасы и переадресация</span><span class="card-spacer"></span>
            <button class="btn sm primary" @click="aliasOpen()">
              <UiIcon name="plus" :size="14" /> Добавить алиас</button>
          </div>
          <div class="twrap">
            <table>
              <thead><tr><th>Адрес</th><th>Пересылать на</th><th>Создан</th><th></th></tr></thead>
              <tbody>
                <tr v-if="!aliases.length">
                  <td colspan="4" class="muted">
                    Алиасов нет. Пример: <b class="mono">info@домен</b> → ваш личный ящик,
                    или <b class="mono">@домен</b> (catch-all) → один ящик для всех неизвестных адресов.
                  </td>
                </tr>
                <tr v-for="a in aliases" :key="a.id">
                  <td class="mono"><b>{{ a.alias }}</b></td>
                  <td>
                    <span v-for="t in a.targets" :key="t" class="chip mono"
                          style="margin:2px 4px 2px 0">{{ t }}</span>
                  </td>
                  <td class="muted">{{ fmtDate(a.created) }}</td>
                  <td>
                    <div class="actions-cell">
                      <button class="btn sm" @click="aliasOpen(a)">
                        <UiIcon name="edit" :size="13" /> Изменить</button>
                      <button class="btn sm icon danger" @click="aliasDel(a)">
                        <UiIcon name="trash" :size="14" /></button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="muted" style="font-size:12px;padding:8px 6px">
            Алиас принимает письмо и пересылает его на один или несколько
            адресов (в том числе внешних). Catch-all <b class="mono">@домен</b>
            собирает письма на несуществующие адреса домена.
          </div>
        </div>

        <!-- очередь писем -->
        <div class="card" style="margin-top:12px;padding:6px 10px">
          <div class="card-h" style="padding:10px 6px 0">
            <span class="card-t">Очередь писем</span><span class="card-spacer"></span>
            <button class="btn sm" :disabled="queueLoading" @click="queueShow()">
              <UiIcon name="refresh" :size="13" /> {{ queueLoading ? 'Загружаю…' : 'Проверить' }}</button>
            <button class="btn sm danger" v-if="queue.available && (queue.entries || []).length"
                    @click="queueDelAll()">
              <UiIcon name="trash" :size="13" /> Очистить</button>
          </div>
          <template v-if="queue.available">
            <div class="twrap" v-if="(queue.entries || []).length">
              <table>
                <thead><tr><th>ID</th><th>Размер</th><th>От</th>
                  <th>Кому</th><th>Причина</th><th></th></tr></thead>
                <tbody>
                  <tr v-for="q in queue.entries" :key="q.id">
                    <td class="mono">{{ q.id }}</td>
                    <td>{{ q.size }} B</td>
                    <td class="mono cell-clip">{{ q.sender }}</td>
                    <td class="mono cell-clip">{{ (q.recipients || []).join(', ') }}</td>
                    <td class="muted cell-clip">{{ q.reason || '—' }}</td>
                    <td><button class="btn sm icon danger" title="Удалить письмо"
                                @click="queueDel(q.id)">
                      <UiIcon name="trash" :size="13" /></button></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-else class="empty">Очередь пуста — все письма доставлены.</div>
          </template>
          <div v-else class="muted" style="font-size:12px;padding:8px 6px">
            {{ queue.raw || 'Нажмите «Проверить», чтобы загрузить очередь.' }}
          </div>
        </div>
      </template>
    </template>

    <!-- добавление домена -->
    <AppModal :open="domDlgOpen" title="Почтовый домен" @close="domDlgOpen = false">
      <div class="field">
        <label>Домен (MX-запись должна указывать на этот сервер)</label>
        <input v-model="domName" type="text" placeholder="example.ru">
      </div>
      <div class="notice info">Панель пропишет домен в Postfix; ящики создаются на следующем шаге.</div>
      <template #footer>
        <button class="btn primary" @click="mailDomainAdd()">Добавить</button>
        <button class="btn" @click="domDlgOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- доступы веб-почты -->
    <AppModal :open="wmAccessOpen" title="Доступы веб-почты" @close="wmAccessOpen = false">
      <div v-if="wmAccessErr" class="notice err">{{ wmAccessErr }}</div>
      <template v-else-if="wmAccessData.url">
        <div class="field">
          <label>Адрес веб-почты</label>
          <input type="text" readonly :value="wmAccessData.url">
        </div>
        <div v-if="wmAccessData.admin_url" class="field">
          <label>Админка клиента</label>
          <input type="text" readonly :value="wmAccessData.admin_url">
        </div>
        <div v-if="wmAccessData.password" class="field">
          <label>Логин администратора</label>
          <input type="text" readonly :value="wmAccessData.user">
        </div>
        <div v-if="wmAccessData.password" class="field">
          <label>Пароль администратора</label>
          <input type="text" readonly :value="wmAccessData.password">
        </div>
        <div v-else class="notice info">Roundcube не требует отдельного
          администратора: вход выполняется почтовым ящиком.</div>
        <div class="notice info">Пользователи входят своим адресом почты и
          паролем ящика. Настройки IMAP/SMTP уже прописаны панелью.</div>
      </template>
      <template #footer>
        <button class="btn" @click="wmAccessOpen = false">Закрыть</button>
      </template>
    </AppModal>

    <!-- создание ящика -->
    <AppModal :open="boxDlgOpen" title="Новый ящик" @close="boxDlgOpen = false">
      <div class="field">
        <label>Локальная часть (до @)</label>
        <input v-model="boxLocal" type="text" placeholder="info">
      </div>
      <div class="field">
        <label>Домен</label>
        <UiSelect v-model="boxDomain"
                  :options="!domains.length
                    ? [{ value: '', label: '— сначала добавьте домен —' }]
                    : domains.map((x: any) => ({ value: x.domain, label: x.domain }))" />
      </div>
      <PwField v-model="boxPass" label="Пароль (мин. 6 символов)" :gen="true"
               hint="Этот пароль вводится в почтовом клиенте. Скопируйте его кнопкой справа." />
      <template #footer>
        <button class="btn primary" @click="mailBoxAdd()">Создать</button>
        <button class="btn" @click="boxDlgOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- ящик создан -->
    <AppModal :open="boxCreatedOpen" title="Ящик создан"
              @close="boxCreatedOpen = false; load()">
      <div class="notice ok">Ящик <b>{{ boxCreatedEmail }}</b> создан.</div>
      <div class="field" style="margin-top:10px">
        <label>Пароль (сохраните — повторно не показывается)</label>
        <input type="text" class="mono" :value="boxCreatedPass" readonly>
      </div>
      <template #footer>
        <button class="btn primary" @click="boxCreatedOpen = false; load()">Готово</button>
      </template>
    </AppModal>

    <!-- автоответчик -->
    <AppModal :open="respOpen" :title="'Автоответчик: ' + respEmail"
              @close="respOpen = false">
      <UiCheckbox v-model="respEnabled">
        Включить автоответчик (отпуск / отсутствие)</UiCheckbox>
      <div class="field">
        <label>Тема письма</label>
        <input v-model="respSubject" type="text" maxlength="200">
      </div>
      <div class="field">
        <label>Текст автоответа</label>
        <textarea v-model="respText" rows="6" maxlength="2000"
                  placeholder="Спасибо за письмо! Я в отпуске и отвечу после возвращения."></textarea>
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Повторный ответ одному адресату — не чаще раза в 3 дня.
          Требуется Dovecot 2.3 и пакет «Dovecot Sieve» из «Установки ПО».
        </div>
      </div>
      <div class="notice info">
        Панель включит LMTP/Sieve, проверит <b>doveconf -n</b> и
        <b>postfix check</b>, при ошибке вернёт прежнюю доставку.
      </div>
      <template #footer>
        <button class="btn primary" :disabled="respBusy" @click="autoresponderSave()">
          <UiIcon name="check" :size="15" /> {{ respBusy ? 'Сохраняю…' : 'Сохранить' }}</button>
        <button class="btn" @click="respOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- квота ящика -->
    <AppModal :open="quotaOpen" :title="'Квота ящика ' + quotaEmail"
              @close="quotaOpen = false">
      <div v-if="quotaLoading" class="empty loading">Считаю занятое место…</div>
      <template v-else>
        <div class="kv" style="margin-bottom:12px">
          <b>Занято</b><span>{{ fmtSize(quotaUsed) }}</span>
          <b>Текущая квота</b><span>{{ quotaMb ? quotaMb + ' МБ' : 'без ограничения' }}</span>
        </div>
        <div class="field">
          <label>Квота, МБ (0 — без ограничения)</label>
          <input v-model.number="quotaMb" type="number" min="0" max="102400">
          <div class="faint" style="font-size:11.5px;margin-top:4px">
            Ограничение действует при доставке и для IMAP: при заполнении
            письма перестанут приниматься. Поддерживается Dovecot 2.3.
          </div>
        </div>
        <div class="notice info">
          Панель проверит конфиг Dovecot и перезапустит службу; при ошибке
          изменения откатятся. Существующие письма не удаляются, даже если
          ящик уже больше новой квоты.
        </div>
      </template>
      <template #footer>
        <button class="btn primary" :disabled="quotaBusy || quotaLoading"
                @click="mailBoxQuotaSave()">
          <UiIcon name="check" :size="15" /> {{ quotaBusy ? 'Сохраняю…' : 'Сохранить' }}</button>
        <button class="btn" @click="quotaOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- смена пароля ящика -->
    <AppModal :open="boxPwOpen" :title="'Смена пароля: ' + boxPwEmail" @close="boxPwOpen = false">
      <div class="field">
        <label>Новый пароль (мин. 6 символов)</label>
        <div class="row">
          <input v-model="boxPwVal" type="text">
          <button class="btn" @click="boxPwVal = genPassword()">Сгенерировать</button>
        </div>
      </div>
      <template #footer>
        <button class="btn primary" @click="mailBoxPw()">Сменить</button>
        <button class="btn" @click="boxPwOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- DNS-записи почты -->
    <AppModal :open="dnsOpen" :title="'DNS-записи почты — ' + dnsDomain" wide @close="dnsOpen = false">
      <div v-if="dnsLoading" class="empty">Загрузка…</div>
      <template v-else-if="dnsData">
        <div class="notice info">
          Добавьте эти записи у регистратора домена.
          Без SPF/DKIM/DMARC письма с вашего сервера почти наверняка попадают в спам.
          IP сервера: <b class="mono">{{ dnsData.server_ip || '—' }}</b>.
          Изменения DNS применяются до нескольких часов.</div>

        <template v-for="(rec, key) in { spf: dnsData.records.spf, dmarc: dnsData.records.dmarc, dkim: dnsData.records.dkim }" :key="key">
          <div class="kv">
            <b>{{ rec.type }} · <span class="mono">{{ rec.name }}</span></b>
            <span class="mono" style="word-break:break-all">{{ rec.value }}</span>
          </div>
          <div class="row" style="align-items:center;gap:8px;margin-bottom:8px">
            <span v-if="rec.ok" class="pill ok">запись есть в DNS</span>
            <span v-else class="pill warn">записи нет — добавьте у регистратора</span>
            <button class="btn sm" @click="copyText(rec.value, $event.currentTarget as HTMLElement)">
              <UiIcon name="file" :size="13" /> копировать</button>
          </div>
        </template>

        <div v-if="!dnsData.dkim_generated" class="row" style="margin-top:10px">
          <button class="btn" @click="mailDkimGen()">
            <UiIcon name="zap" :size="14" /> Сгенерировать DKIM-ключ</button>
          <span class="faint" style="font-size:11.5px">подпись писем DKIM требует также настройки opendkim в postfix — ключи сохранятся в панели</span>
        </div>
        <div v-if="dnsData.demo" class="notice info">демо-данные</div>
      </template>
      <template #footer>
        <button class="btn primary" @click="dnsOpen = false">Готово</button>
      </template>
    </AppModal>

    <!-- алиас -->
    <AppModal :open="aliasDlg" :title="aliasId ? 'Изменить алиас' : 'Новый алиас'"
              @close="aliasDlg = false">
      <div v-if="aliasErr" class="notice err">{{ aliasErr }}</div>
      <div class="field">
        <label>Адрес алиаса</label>
        <input v-model="aliasAddr" type="text" class="mono"
               placeholder="info@example.ru или @example.ru (catch-all)">
      </div>
      <div class="field">
        <label>Пересылать на (через запятую)</label>
        <input v-model="aliasTargets" type="text" class="mono"
               placeholder="admin@example.ru, me@gmail.com">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          До 10 адресов. Можно указать внешние почтовые сервисы.
        </div>
      </div>
      <template #footer>
        <button class="btn primary" :disabled="aliasSaving" @click="aliasSave()">
          <UiIcon name="check" :size="15" /> {{ aliasSaving ? 'Сохраняем…' : 'Сохранить' }}</button>
        <button class="btn" @click="aliasDlg = false">Отмена</button>
      </template>
    </AppModal>
  </div>
</template>
