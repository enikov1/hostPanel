<script lang="ts">
/* Модульное состояние, живущее между заходами на страницу (как в старом ts-src). */
import { ref as moduleRef } from 'vue';

let dbFilterSaved = 'all';
const sqlHist = moduleRef<string[]>([]);
</script>

<script setup lang="ts">
/* ============ Страница «Базы данных» (старый id 'dbs') ============ */
import { ref, computed, onMounted, onBeforeUnmount, nextTick, reactive } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, apiForm, downloadFile } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import { fmtSize, cronHuman } from '../lib/format';
import { genPassword } from '../lib/pw';
import { backupTask, startBackup } from '../lib/backupTask';
import { me } from '../stores';
import UiIcon from '../components/UiIcon.vue';
import BrandLogo from '../components/BrandLogo.vue';
import AppModal from '../components/AppModal.vue';
import PwField from '../components/PwField.vue';
import CredRow from '../components/CredRow.vue';
import CodeEditor from '../components/CodeEditor.vue';
import UiSelect from '../components/ui/UiSelect.vue';
import UiRadio from '../components/ui/UiRadio.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';

const router = useRouter();
const route = useRoute();

interface DbEngine { id: string; name: string; available: boolean }
interface DbRow { name: string; engine?: string; user?: string; tables?: number; size_bytes?: number; charset?: string; collation?: string }

const loading = ref(true);
const failed = ref(false);
const engines = ref<DbEngine[]>([]);
const dbs = ref<DbRow[]>([]);
const charsets = ref<{ id: string; label: string; charset: string; collation: string }[]>([]);

const dbFilter = ref(dbFilterSaved);

const avail = computed(() => engines.value.filter((e) => e.available));
const filt = computed(() => {
  const f = dbFilter.value;
  return f === 'all' || avail.value.some((e) => e.id === f) ? f : 'all';
});
const filtered = computed(() =>
  dbs.value.filter((x) => filt.value === 'all' || (x.engine || 'mysql') === filt.value));

function engName(id?: string): string {
  const e = engines.value.find((x) => x.id === (id || 'mysql'));
  return e ? e.name : (id || 'mysql');
}

/** бренд для логотипа по id СУБД ('pg' → postgresql, 'mysql'/'mariadb') */
function dbBrand(engine?: string): string {
  return engine === 'pg' ? 'postgresql' : (engine || 'mysql');
}

function setFilter(f: string): void {
  dbFilter.value = f;
  dbFilterSaved = f;
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const d = await api('/api/db');
    engines.value = d.engines || [];
    dbs.value = d.dbs || [];
    charsets.value = d.charsets || [];
    failed.value = false;
  } catch (e) {
    failed.value = true;
    toastErr(e);
  }
  loading.value = false;
}

function onBackupDone(): void {
  void load();
  if (dbBackupOpen.value && dbBackupRow.value) {
    void openDbBackup(dbBackupRow.value);
  }
}

onMounted(async () => {
  await load();
  window.addEventListener('hp-backup-done', onBackupDone);
  // «Создать базу» с Обзора приходит как /databases?create=1
  if (route.query.create === '1') {
    dbCreateDlg();
    void router.replace({ path: '/databases' });
  }
});
onBeforeUnmount(() => {
  window.removeEventListener('hp-backup-done', onBackupDone);
});

/* ---------- создание базы ---------- */
const crtDlg = ref(false);
const crtEngine = ref('mysql');
const crtName = ref('');
const crtUser = ref('');
const crtPass = ref('');
const crtCharset = ref('utf8mb4_unicode_ci');
const crtNameEl = ref<HTMLInputElement | null>(null);

function dbCreateDlg(engine?: string): void {
  const av = avail.value;
  if (!av.length) return;
  const cur = engine || dbFilter.value || 'mysql';
  crtEngine.value = av.some((x) => x.id === cur) ? cur : av[0].id;
  const auto = 'db_' + Math.random().toString(36).slice(2, 7);
  crtName.value = auto;
  crtUser.value = auto + '_u';
  crtPass.value = genPassword();
  crtCharset.value = charsets.value[0]?.id || 'utf8mb4_unicode_ci';
  crtDlg.value = true;
  void nextTick();
  setTimeout(() => { crtNameEl.value?.select(); }, 60);
}

const credsDlg = ref(false);
const creds = ref<{ name: string; user: string; pass: string; engine: string } | null>(null);

async function dbCreate(): Promise<void> {
  const name = crtName.value.trim(), user = crtUser.value.trim(),
        pass = crtPass.value, engine = crtEngine.value;
  try {
    await api('/api/db/create', { method: 'POST', body: {
      name, user, password: pass, engine,
      charset: engine === 'mysql' ? crtCharset.value : '' } });
    crtDlg.value = false;
    creds.value = { name, user, pass, engine };
    credsDlg.value = true;
    void load();
  } catch (e) { toastErr(e); }
}

function credsDone(): void {
  credsDlg.value = false;
}

function credsToSites(): void {
  credsDlg.value = false;
  router.push('/sites');
}

/* ---------- импорт SQL-дампа в базу ---------- */
const impDlg = ref(false);
const impName = ref('');
const impEngine = ref('mysql');
const impFileEl = ref<HTMLInputElement | null>(null);
const impOut = ref<{ kind: 'ok' | 'err'; msg: string } | null>(null);
const impBusy = ref(false);

function dbImportDlg(name: string, engine: string): void {
  impName.value = name;
  impEngine.value = engine;
  impOut.value = null;
  impDlg.value = true;
}

async function dbImportRun(): Promise<void> {
  const inp = impFileEl.value;
  if (!inp || !inp.files || !inp.files.length) { toast('выберите файл дампа', 'warn'); return; }
  impOut.value = null;
  impBusy.value = true;
  const fd = new FormData();
  fd.append('name', impName.value);
  fd.append('engine', impEngine.value);
  fd.append('file', inp.files[0]);
  try {
    const j = await apiForm('/api/db/import', fd);
    impOut.value = { kind: 'ok', msg: j.message || 'готово' };
    setTimeout(() => { impDlg.value = false; void load(); }, 1500);
  } catch (e: any) {
    impOut.value = { kind: 'err', msg: e.message || String(e) };
  }
  impBusy.value = false;
}

/* ---------- смена пароля пользователя базы ---------- */
const pwDlg = ref(false);
const pwName = ref('');
const pwEngine = ref('mysql');
const pwUsers = ref<string[]>([]);
const pwUser = ref('');
const pwNew = ref('');

const pwDoneDlg = ref(false);
const pwDone = ref<{ name: string; user: string; pass: string } | null>(null);

let pwGen = 0;

async function dbPassDlg(name: string, engine?: string): Promise<void> {
  const gen = ++pwGen;
  pwEngine.value = engine || 'mysql';
  pwName.value = name;
  let users: string[] = [];
  try {
    users = (await api('/api/db/users?name=' + encodeURIComponent(name) +
      '&engine=' + encodeURIComponent(pwEngine.value))).users || [];
  } catch (e) { /* тихо — как в исходнике */ }
  if (gen !== pwGen) return; // пользователь уже открыл пароль другой базы
  if (!users.length) users = [name.replace(/[^\w]/g, '').slice(0, 14) + '_u'];
  pwUsers.value = users;
  pwUser.value = users[0];
  pwNew.value = genPassword();
  pwDlg.value = true;
}

async function dbPassSave(): Promise<void> {
  try {
    await api('/api/db/pass', { method: 'POST', body: {
      name: pwName.value,
      user: pwUser.value,
      password: pwNew.value,
      engine: pwEngine.value } });
    pwDone.value = { name: pwName.value, user: pwUser.value, pass: pwNew.value };
    pwDlg.value = false;
    pwDoneDlg.value = true;
  } catch (e) { toastErr(e); }
}

/* ---------- пользователи базы (отдельные логины/права/хосты) ---------- */
const usrDlg = ref(false);
const usrName = ref('');
const usrEngine = ref('mysql');
const usrList = ref<any[]>([]);
const usrLoading = ref(false);
const usrErr = ref('');
const usrBusy = ref(false);
const usrPrivLabels = ref<Record<string, string>>({
  all: 'Все права', write: 'Чтение и запись', read: 'Только чтение',
});
const usrForm = reactive({
  user: '', host: 'localhost', password: '', privs: 'all',
});
const usrCreated = ref<{ user: string; host: string; pass: string } | null>(null);

async function dbUsersLoad(): Promise<void> {
  usrLoading.value = true;
  usrErr.value = '';
  try {
    const d = await api('/api/db/users_full?name=' +
      encodeURIComponent(usrName.value) + '&engine=' +
      encodeURIComponent(usrEngine.value));
    usrList.value = d.users || [];
    if (d.priv_labels) usrPrivLabels.value = d.priv_labels;
  } catch (e: any) { usrErr.value = (e && e.message) || String(e); }
  usrLoading.value = false;
}

async function dbUsersDlg(name: string, engine?: string): Promise<void> {
  usrName.value = name;
  usrEngine.value = engine || 'mysql';
  usrDlg.value = true;
  usrForm.user = '';
  usrForm.host = 'localhost';
  usrForm.privs = 'all';
  usrForm.password = genPassword();
  await dbUsersLoad();
}

async function dbUserCreate(): Promise<void> {
  if (usrBusy.value) return;
  usrBusy.value = true;
  usrErr.value = '';
  try {
    const r = await api('/api/db/users/create', { method: 'POST', body: {
      name: usrName.value,
      user: usrForm.user.trim().toLowerCase(),
      password: usrForm.password,
      host: usrForm.host,
      privs: usrForm.privs,
      engine: usrEngine.value,
    } });
    toast(r.message);
    usrCreated.value = {
      user: usrForm.user.trim().toLowerCase(),
      host: usrForm.host,
      pass: usrForm.password,
    };
    usrForm.user = '';
    usrForm.password = genPassword();
    await dbUsersLoad();
  } catch (e: any) { usrErr.value = (e && e.message) || String(e); }
  usrBusy.value = false;
}

async function dbUserPrivs(u: any, privs: string): Promise<void> {
  try {
    const r = await api('/api/db/users/privs', { method: 'POST', body: {
      name: usrName.value, user: u.user, host: u.host,
      privs, engine: usrEngine.value } });
    toast(r.message);
    await dbUsersLoad();
  } catch (e) { toastErr(e); }
}

function dbUserDrop(u: any): void {
  confirmDlg('Удалить пользователя базы?',
    'Пользователь ' + u.user + '@' + u.host + ' потеряет доступ к базе ' +
    usrName.value + '. Сама база и её данные не удаляются.',
    async () => {
      try {
        const r = await api('/api/db/users/drop', { method: 'POST', body: {
          name: usrName.value, user: u.user, host: u.host,
          engine: usrEngine.value } });
        toast(r.message);
        await dbUsersLoad();
      } catch (e) { toastErr(e); }
    });
}

/* ---------- сервис базы: очистка, кодировка, обслуживание ---------- */
const svcOpen = ref(false);
const svcRow = ref<DbRow | null>(null);
const svcInfo = ref<any | null>(null);
const svcTables = ref<any[]>([]);
const svcLoading = ref(false);
const svcBusy = ref('');
const svcCharset = ref('');

async function dbService(row: DbRow): Promise<void> {
  svcRow.value = row;
  svcOpen.value = true;
  svcLoading.value = true;
  svcInfo.value = null;
  svcTables.value = [];
  const q = '?name=' + encodeURIComponent(row.name) +
    '&engine=' + encodeURIComponent(row.engine || 'mysql');
  try {
    const [i, t] = await Promise.all([
      api('/api/db/info' + q),
      api('/api/db/tables' + q),
    ]);
    svcInfo.value = i.info;
    svcTables.value = t.tables || [];
    const cur = charsets.value.find((c) => c.charset === i.info.charset);
    svcCharset.value = cur ? cur.id : (charsets.value[0]?.id || '');
  } catch (e) { toastErr(e); }
  svcLoading.value = false;
}

async function svcReload(): Promise<void> {
  if (svcRow.value) await dbService(svcRow.value);
  await load();
}

const dbClearing = ref('');
function dbClear(row?: DbRow): void {
  const r0 = row || svcRow.value;
  if (!r0 || dbClearing.value) return;
  confirmDlg('Очистить базу данных',
    'Все таблицы и представления базы «' + r0.name + '» будут удалены. ' +
    'Сама база останется, пользователь и пароль не изменятся. ' +
    'Продолжить? Сначала лучше сделать экспорт.',
    async () => {
      if (dbClearing.value) return;
      dbClearing.value = r0.name;
      try {
        const r = await api('/api/db/clear', { method: 'POST', body: {
          name: r0.name, engine: r0.engine || 'mysql' } });
        toast(r.message);
        if (svcOpen.value) await svcReload(); else await load();
      } catch (e) { toastErr(e); }
      finally { dbClearing.value = ''; }
    });
}

async function dbMaint(action: string): Promise<void> {
  const r0 = svcRow.value;
  if (!r0 || svcBusy.value) return;
  svcBusy.value = action;
  try {
    const r = await api('/api/db/maintenance', { method: 'POST', body: {
      name: r0.name, engine: r0.engine || 'mysql', action } });
    toast(r.message);
    await svcReload();
  } catch (e) { toastErr(e); }
  finally { svcBusy.value = ''; }
}

async function dbCharsetApply(): Promise<void> {
  const r0 = svcRow.value;
  if (!r0 || svcBusy.value || !svcCharset.value) return;
  svcBusy.value = 'charset';
  try {
    const r = await api('/api/db/charset', { method: 'POST', body: {
      name: r0.name, engine: r0.engine || 'mysql',
      charset: svcCharset.value } });
    toast(r.message);
    await svcReload();
  } catch (e) { toastErr(e); }
  finally { svcBusy.value = ''; }
}

/* ---------- SQL-консоль (MariaDB / PostgreSQL) ---------- */
const sqlDlg = ref(false);
const sqlDbs = ref<DbRow[]>([]);
const sqlDb = ref('');
const sqlEngine = ref('mysql');
const sqlText = ref('');
const sqlHistSel = ref('');
const sqlOut = ref<{ kind: 'busy' | 'ok' | 'err'; info?: string;
  columns?: string[]; rows?: unknown[][] } | null>(null);
/** SQL без ведущих комментариев — для проверки опасных операций:
 *  «-- x\nDROP TABLE» раньше проходил мимо подтверждения. */
function sqlHead(s: string): string {
  let t = s;
  for (;;) {
    const n = t.replace(/^\s*(?:--[^\n]*(?:\n|$)|#[^\n]*(?:\n|$)|\/\*[\s\S]*?\*\/)/, '');
    if (n === t) return t.trim();
    t = n;
  }
}

let sqlDlgGen = 0;

async function dbSqlDlg(db?: string, engine?: string): Promise<void> {
  const gen = ++sqlDlgGen;
  if (!engine && !db) {
    engine = (avail.value[0] || ({} as DbEngine)).id || 'mysql';
  }
  let all: DbRow[] = [];
  try { all = (await api('/api/db')).dbs || []; } catch (e) { /* тихо */ }
  if (gen !== sqlDlgGen) return; // открыли консоль для другой базы
  if (db && !engine) {
    const row = all.find((x) => x.name === db);
    engine = row ? (row.engine || 'mysql') : 'mysql';
  }
  let list: DbRow[] = engine ? all.filter((x) => (x.engine || 'mysql') === engine) : all;
  if (db && !list.some((x) => x.name === db)) {
    list = [{ name: db, engine: engine || 'mysql' } as DbRow].concat(list);
  }
  if (!list.length) { toastErr(new Error('базы данных не найдены')); return; }
  if (!engine) engine = list[0].engine || 'mysql';
  sqlEngine.value = engine;
  sqlDbs.value = list;
  sqlDb.value = db || list[0].name;
  sqlText.value = db
    ? (engine === 'pg'
        ? "SELECT table_name FROM information_schema.tables WHERE table_schema='public';"
        : 'SHOW TABLES;')
    : (engine === 'pg' ? 'SELECT version();' : 'SELECT 1;');
  sqlHistSel.value = '';
  sqlOut.value = null;
  sqlDlg.value = true;
}

function sqlHistPick(): void {
  sqlText.value = sqlHist.value[+sqlHistSel.value] || '';
}

function sqlKey(e: KeyboardEvent): void {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault();
    void dbSqlRun();
  }
}

async function dbSqlExec(db: string, sql: string): Promise<void> {
  sqlOut.value = { kind: 'busy' };
  try {
    const r = await api('/api/db/query',
      { method: 'POST', body: { db, sql, engine: sqlEngine.value || 'mysql' } });
    sqlHist.value = [sql].concat(sqlHist.value.filter((q) => q !== sql)).slice(0, 15);
    if (r.columns && r.columns.length) {
      sqlOut.value = { kind: 'ok', info: r.info, columns: r.columns, rows: r.rows };
    } else {
      sqlOut.value = { kind: 'ok', info: r.info || 'выполнено' };
    }
  } catch (e: any) {
    sqlOut.value = { kind: 'err', info: e.message || String(e) };
  }
}

async function dbSqlRun(): Promise<void> {
  if (sqlOut.value && sqlOut.value.kind === 'busy') return; // нет двойного запуска
  const db = sqlDb.value;
  const sql = sqlText.value.trim();
  if (!sql) { toast('пустой запрос', 'warn'); return; }
  // Проверяем весь текст, а не только начало: SELECT 1; DROP TABLE ...
  // иначе деструктивная часть выполняется без подтверждения.
  if (/\b(DROP|TRUNCATE|DELETE|UPDATE|ALTER|RENAME)\b/i.test(sql)) {
    confirmDlg('Опасная операция',
      'Запрос «' + sql.slice(0, 80) + '» изменяет или удаляет данные. Выполнить?',
      () => { void dbSqlExec(db, sql); });
    return;
  }
  await dbSqlExec(db, sql);
}

/* ---------- резервные копии базы ---------- */
const dbBackupOpen = ref(false);
const dbBackupRow = ref<DbRow | null>(null);
const dbBackupLoading = ref(false);
const dbBackupSaving = ref(false);
const dbBackupErr = ref('');
const dbBackupRemote = ref<any>({});
const dbBackupList = ref<any[]>([]);
const dbBackupCfg = reactive({
  enabled: false, cron: '0 3 * * *', keep: 7, remote: 'inherit',
});
const dbBackupHint = computed(() => cronHuman(dbBackupCfg.cron) || 'по расписанию');
const dbBackupTarget = computed(() =>
  dbBackupRemote.value?.s3_bucket || dbBackupRemote.value?.host || '');

async function openDbBackup(row: DbRow): Promise<void> {
  if (backupTask.running) {
    toast('Резервное копирование уже выполняется', 'warn');
    return;
  }
  dbBackupRow.value = row;
  dbBackupErr.value = '';
  dbBackupOpen.value = true;
  dbBackupLoading.value = true;
  try {
    const d = await api('/api/db/backup?name=' + encodeURIComponent(row.name) +
      '&engine=' + encodeURIComponent(row.engine || 'mysql'));
    const b = d.backup || {};
    dbBackupCfg.enabled = !!b.enabled;
    dbBackupCfg.cron = b.cron || '0 3 * * *';
    dbBackupCfg.keep = Number(b.keep) || 7;
    dbBackupCfg.remote = b.remote || 'inherit';
    dbBackupRemote.value = d.remote || {};
    dbBackupList.value = d.backups || [];
  } catch (e: any) {
    dbBackupErr.value = e.message || String(e);
    toastErr(e);
  } finally {
    dbBackupLoading.value = false;
  }
}

async function saveDbBackup(): Promise<boolean> {
  const row = dbBackupRow.value;
  if (!row || dbBackupSaving.value) return false;
  dbBackupSaving.value = true;
  try {
    const r = await api('/api/db/backup/save', { method: 'POST', body: {
      name: row.name, engine: row.engine || 'mysql',
      backup: {
        enabled: dbBackupCfg.enabled, cron: dbBackupCfg.cron.trim(),
        keep: Number(dbBackupCfg.keep) || 7, remote: dbBackupCfg.remote,
      } } });
    toast(r.message || 'настройки бэкапа сохранены');
    await openDbBackup(row);
    return true;
  } catch (e) {
    toastErr(e);
    return false;
  } finally {
    dbBackupSaving.value = false;
  }
}

async function createDbBackup(): Promise<void> {
  const row = dbBackupRow.value;
  if (!row || backupTask.running) return;
  if (!(await saveDbBackup())) return;
  await startBackup({ db_names: [(row.engine || 'mysql') + ':' + row.name] });
}

/* ---------- экспорт дампа ---------- */
const dbExporting = ref('');
async function dbExport(row: DbRow): Promise<void> {
  if (dbExporting.value) return;
  dbExporting.value = row.name;
  try {
    await downloadFile('/api/db/export?name=' + encodeURIComponent(row.name) +
      '&engine=' + encodeURIComponent(row.engine || 'mysql'),
      row.name + '.sql');
  } catch (e) { toastErr(e); }
  finally { dbExporting.value = ''; }
}

/* ---------- удаление базы ---------- */
const dbDeleting = ref('');
function dbDel(name: string, engine: string): void {
  if (dbDeleting.value) return;
  confirmDlg('Удалить базу', 'База «' + name + '» и её данные будут удалены безвозвратно.',
    async () => {
      if (dbDeleting.value) return;
      dbDeleting.value = name;
      try {
        const r = await api('/api/db/delete',
          { method: 'POST', body: { name, engine: engine || 'mysql' } });
        toast(r.message || 'готово');
        void load();
      } catch (e) { toastErr(e); }
      finally { dbDeleting.value = ''; }
    });
}
</script>

<template>
  <div v-table>
    <div v-if="loading" class="empty loading">Загрузка…</div>

    <div v-else-if="failed" class="empty">
      Не удалось загрузить базы данных.
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>

    <!-- ни одной установленной СУБД -->
    <template v-else-if="!failed && !avail.length">
      <div class="hintbox">
        <UiIcon name="db" :size="16" />
        <div>База данных — это «хранилище», куда сайт складывает свою информацию:
          товары, записи, пользователей. Она нужна большинству сайтов
          (интернет-магазины, блоги, форумы).</div>
      </div>
      <div class="card" style="text-align:center;padding:46px 20px">
        <div class="empty" style="padding:0 0 14px">
          Сервер баз данных (MariaDB или PostgreSQL) ещё не установлен</div>
        <button class="btn primary" @click="router.push('/software')">
          Перейти в «Установка ПО»</button>
      </div>
    </template>

    <template v-else-if="!failed">
      <div class="hintbox">
        <UiIcon name="db" :size="16" />
        <div><b>Что такое база данных?</b> Это хранилище, куда сайт складывает свою
          информацию: товары, записи, пользователей. При установке сайта
          (WordPress, магазин и т.п.) вас попросят указать имя базы, пользователя
          и пароль — они появятся после нажатия кнопки «Создать базу». Здесь можно
          работать и с MariaDB, и с PostgreSQL.</div>
      </div>

      <div class="toolbar">
        <button class="btn primary" @click="dbCreateDlg()">
          <UiIcon name="plus" :size="15" />Создать базу</button>
        <button class="btn" @click="dbSqlDlg()">
          <UiIcon name="term" :size="15" /> SQL-консоль</button>
      </div>

      <div class="row" style="gap:8px;margin:0 0 10px;flex-wrap:wrap">
        <button class="btn sm" :class="{ primary: filt === 'all' }" @click="setFilter('all')">
          Все ({{ dbs.length }})</button>
        <button v-for="e in avail" :key="e.id" class="btn sm"
                :class="{ primary: filt === e.id }" @click="setFilter(e.id)">
          <BrandLogo :brand="dbBrand(e.id)" :size="14" fallback="db" />
          {{ e.name }} ({{ dbs.filter((x) => (x.engine || 'mysql') === e.id).length }})</button>
        <span v-for="e in engines.filter((x) => !x.available)" :key="e.id"
              class="pill warn" style="cursor:pointer"
              title="Установить в разделе «Установка ПО»"
              @click="router.push('/software')">{{ e.name }} не установлен — установить</span>
      </div>

      <template v-if="filtered.length">
        <div class="card" style="padding:6px 10px">
          <div class="twrap"><table>
            <thead><tr>
              <th>Название</th><th>СУБД</th><th>Пользователь</th>
              <th>Таблиц</th><th>Размер</th><th></th>
            </tr></thead>
            <tbody>
              <tr v-for="db in filtered" :key="(db.engine || 'mysql') + ':' + db.name">
                <td>
                  <b class="mono">{{ db.name }}</b>
                  <div v-if="db.charset" class="faint" style="font-size:11px">
                    {{ db.charset }}<template v-if="db.collation"> · {{ db.collation }}</template>
                  </div>
                </td>
                <td><span class="pill" :class="(db.engine || 'mysql') === 'pg' ? 'info' : 'gray'">
                  <BrandLogo :brand="dbBrand(db.engine)" :size="14" fallback="db" />
                  {{ engName(db.engine || 'mysql') }}</span></td>
                <td>
                  <span v-if="db.user" class="mono">{{ db.user }}</span>
                  <span v-else class="faint">—</span>
                </td>
                <td>{{ db.tables || 0 }}</td>
                <td>{{ fmtSize(db.size_bytes) }}</td>
                <td>
                  <div class="actions-cell" style="flex-wrap:wrap;justify-content:flex-end;max-width:420px">
                    <button class="btn sm" title="Скачать дамп базы (.sql)"
                            :disabled="!!dbExporting" @click="dbExport(db)">
                      <UiIcon name="down" :size="14" /> Экспорт</button>
                    <button class="btn sm" title="Резервные копии базы"
                            :disabled="backupTask.running"
                            @click="openDbBackup(db)">
                      <UiIcon name="archive" :size="14" /> Бэкап</button>
                    <button class="btn sm" title="Загрузить SQL-файл в базу"
                            @click="dbImportDlg(db.name, db.engine || 'mysql')">
                      <UiIcon name="up" :size="14" /> Импорт</button>
                    <button class="btn sm" title="Изменить пароль"
                            @click="dbPassDlg(db.name, db.engine || 'mysql')">
                      <UiIcon name="lock" :size="14" /> Пароль</button>
                    <button class="btn sm" title="Пользователи, права и удалённый доступ"
                            @click="dbUsersDlg(db.name, db.engine || 'mysql')">
                      <UiIcon name="server" :size="14" /> Пользователи</button>
                    <button v-if="me.expert" class="btn sm" title="SQL-запросы к базе"
                            @click="dbSqlDlg(db.name, db.engine || 'mysql')">
                      <UiIcon name="term" :size="14" /> SQL</button>
                    <button class="btn sm" title="Кодировка, таблицы, обслуживание"
                            @click="dbService(db)">
                      <UiIcon name="gear" :size="14" /> Сервис</button>
                    <button class="btn sm danger" title="Удалить все таблицы, оставив саму базу"
                            :disabled="!!dbClearing" @click="dbClear(db)">
                      <UiIcon name="refresh" :size="14" /> Очистить</button>
                    <button class="btn sm icon danger" title="Удалить базу"
                            :disabled="!!dbDeleting"
                            @click="dbDel(db.name, db.engine || 'mysql')">
                      <UiIcon name="trash" :size="14" /></button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table></div>
        </div>
        <div class="faint" style="font-size:12px;margin-top:10px">
          Экспорт скачивает дамп базы в файл .sql — его можно отдать разработчику
          или залить на другой сервер. Импорт выполняет SQL-файл (.sql, .sql.gz, .zip)
          в выбранную базу — так переносят сайт с другого хостинга.</div>
      </template>

      <div v-else class="card" style="text-align:center;padding:46px 20px">
        <div class="empty" style="padding:0 0 14px">
          <template v-if="filt === 'all'">Пока нет ни одной базы данных.<br>
            Если вашему сайту нужна база (например, для WordPress) — создайте её здесь.</template>
          <template v-else>Баз {{ engName(filt) }} пока нет.</template>
        </div>
        <button class="btn primary"
                @click="dbCreateDlg(filt === 'all' ? (avail[0] && avail[0].id || 'mysql') : filt)">
          <UiIcon name="plus" :size="15" />Создать базу</button>
      </div>
    </template>

    <!-- ======== новая база данных ======== -->
    <AppModal :open="crtDlg" title="Новая база данных" @close="crtDlg = false">
      <div v-if="avail.length > 1" class="field">
        <label>Тип СУБД</label>
        <div v-for="e in avail" :key="e.id" style="margin:4px 0">
          <UiRadio v-model="crtEngine" name="dbtype" :value="e.id">
            {{ e.name }}
            <span v-if="e.id === 'pg'" class="faint">— например, для 1С-Битрикс24 или приложений на Django</span>
          </UiRadio>
        </div>
      </div>
      <div v-else class="faint" style="font-size:12px;margin-bottom:8px">
        СУБД: <b>{{ avail[0] ? avail[0].name : 'MariaDB' }}</b>
        <template v-if="avail.length === 1 && avail[0].id === 'mysql'">
          (PostgreSQL можно установить в разделе «Установка ПО»)</template>
      </div>
      <div class="field">
        <label>Название базы (латиница, цифры, _)</label>
        <input ref="crtNameEl" v-model="crtName" type="text" class="mono"
               placeholder="например, shop_db">
      </div>
      <div class="field">
        <label>Пользователь</label>
        <input v-model="crtUser" type="text" class="mono" placeholder="например, shop_user">
      </div>
      <div v-if="crtEngine === 'mysql'" class="field">
        <label>Кодировка и сравнение</label>
        <UiSelect v-model="crtCharset"
                  :options="charsets.map((c) => ({ value: c.id, label: c.label }))" />
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Для новых сайтов обычно нужен utf8mb4 Unicode. cp1251/utf8 — только
          для старых баз, иначе кириллица может отображаться «кракозябрами».
        </div>
      </div>
      <PwField v-model="crtPass" label="Пароль базы"
               hint="Пароль понадобится при установке сайта (например, WordPress). Скопируйте его кнопкой справа." />
      <template #footer>
        <button class="btn primary" @click="dbCreate()">Создать</button>
        <button class="btn" @click="crtDlg = false">Отмена</button>
      </template>
    </AppModal>

    <!-- ======== реквизиты созданной базы ======== -->
    <AppModal :open="credsDlg"
              :title="'База «' + (creds ? creds.name : '') + '» создана'"
              @close="credsDlg = false">
      <template v-if="creds">
        <div class="notice ok">Готово! Скопируйте эти данные — они нужны при установке сайта.</div>
        <CredRow k="СУБД" :v="engName(creds.engine || 'mysql')" />
        <CredRow k="Сервер (хост)" v="localhost" />
        <CredRow k="Название базы" :v="creds.name" />
        <CredRow k="Пользователь" :v="creds.user" />
        <CredRow k="Пароль" :v="creds.pass" />
        <div class="hintbox" style="margin-top:12px">
          <UiIcon name="check" :size="16" />
          <div><b>Что дальше?</b> Создайте сайт в разделе «Сайты» и при установке
            (например, WordPress) введите эти данные в шаге настройки базы.</div>
        </div>
      </template>
      <template #footer>
        <button class="btn primary" @click="credsDone()">Готово</button>
        <button class="btn" @click="credsToSites()">Создать сайт →</button>
      </template>
    </AppModal>

    <!-- ======== сервис базы ======== -->
    <AppModal :open="svcOpen"
              :title="'Сервис базы «' + (svcRow ? svcRow.name : '') + '»'"
              wide @close="svcOpen = false">
      <div v-if="svcLoading" class="empty">Читаю параметры базы…</div>
      <template v-else-if="svcInfo">
        <div class="kv">
          <b>СУБД</b><span>{{ engName(svcInfo.engine) }}</span>
          <b>Кодировка</b><span class="mono">{{ svcInfo.charset || '—' }}</span>
          <b>Сравнение</b><span class="mono">{{ svcInfo.collation || '—' }}</span>
          <b>Таблиц</b><span>{{ svcInfo.tables }}</span>
          <b>Размер</b><span>{{ fmtSize(svcInfo.size_bytes) }}</span>
        </div>

        <div v-if="svcInfo.engine === 'mysql'" class="card" style="margin:12px 0;padding:12px 14px">
          <b>Кодировка по умолчанию</b>
          <div class="row" style="margin-top:8px;align-items:center;gap:8px">
            <UiSelect v-model="svcCharset" style="flex:1"
                      :options="charsets.map((c) => ({ value: c.id, label: c.label }))" />
            <button class="btn" :disabled="!!svcBusy" @click="dbCharsetApply()">
              Применить</button>
          </div>
          <div class="faint" style="font-size:11.5px;margin-top:6px">
            Меняет кодировку только для новых таблиц. Уже созданные таблицы
            нужно перекодировать отдельно (иначе кириллица может остаться
            «кракозябрами»).
          </div>
        </div>

        <div class="row" style="flex-wrap:wrap;gap:6px;margin:12px 0">
          <button class="btn sm" :disabled="!!svcBusy" @click="dbMaint('optimize')">
            {{ svcBusy === 'optimize' ? 'Оптимизирую…' : 'Оптимизировать' }}</button>
          <button class="btn sm" :disabled="!!svcBusy" @click="dbMaint('analyze')">
            {{ svcBusy === 'analyze' ? 'Анализирую…' : 'Анализ' }}</button>
          <button v-if="svcInfo.engine === 'mysql'" class="btn sm" :disabled="!!svcBusy"
                  @click="dbMaint('check')">
            {{ svcBusy === 'check' ? 'Проверяю…' : 'Проверить' }}</button>
          <button v-if="svcInfo.engine === 'mysql'" class="btn sm" :disabled="!!svcBusy"
                  @click="dbMaint('repair')">
            {{ svcBusy === 'repair' ? 'Починяю…' : 'Починить' }}</button>
          <span class="spacer"></span>
          <button class="btn sm danger" :disabled="!!svcBusy || !!dbClearing" @click="dbClear()">
            Очистить базу…</button>
        </div>

        <div class="card" style="padding:6px 10px">
          <div class="card-h" style="padding:8px 4px 0">
            <span class="card-t">Таблицы</span>
            <span class="pill gray" style="margin-left:auto">{{ svcTables.length }}</span>
          </div>
          <div class="twrap" style="max-height:280px;overflow:auto">
            <table>
              <thead><tr><th>Имя</th><th>Движок</th><th>Строк</th><th>Размер</th></tr></thead>
              <tbody>
                <tr v-for="t in svcTables" :key="t.name">
                  <td class="mono">{{ t.name }}</td>
                  <td class="muted">{{ t.engine || '—' }}</td>
                  <td>{{ t.rows }}</td>
                  <td>{{ fmtSize(t.size_bytes) }}</td>
                </tr>
                <tr v-if="!svcTables.length"><td colspan="4" class="empty">таблиц нет</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
      <template #footer>
        <button class="btn primary" @click="svcOpen = false">Закрыть</button>
      </template>
    </AppModal>

    <!-- ======== импорт дампа ======== -->
    <AppModal :open="impDlg" :title="'Импорт в базу «' + impName + '»'" :wide="true"
              @close="impDlg = false">
      <div class="notice warn">Содержимое SQL-файла будет выполнено в базе
        «<b>{{ impName }}</b>»: существующие таблицы с теми же именами будут
        перезаписаны. Сначала сделайте экспорт текущей базы.</div>
      <div class="faint" style="font-size:12px;margin:-6px 0 10px">
        Дампы с MySQL 8 (collations вида <span class="mono">utf8mb4_0900_*</span>)
        автоматически адаптируются под MariaDB: неподдерживаемые сравнения
        заменяются на совместимые, импорт не падает с ERROR 1273.
      </div>
      <div class="field">
        <label>Файл дампа (.sql, .sql.gz, .zip — до 200 МБ)</label>
        <input ref="impFileEl" type="file" accept=".sql,.gz,.zip">
      </div>
      <div v-if="impBusy" class="empty">Импортирую — не закрывайте окно…</div>
      <div v-else-if="impOut" class="notice" :class="impOut.kind">{{ impOut.msg }}</div>
      <template #footer>
        <button class="btn primary" :disabled="impBusy" @click="dbImportRun()">
          <UiIcon name="up" :size="15" /> Импортировать</button>
        <button class="btn" @click="impDlg = false">Отмена</button>
      </template>
    </AppModal>

    <!-- ======== пользователи базы ======== -->
    <AppModal :open="usrDlg"
              :title="'Пользователи базы «' + usrName + '» — ' + engName(usrEngine)"
              wide @close="usrDlg = false">
      <div v-if="usrErr" class="notice err">{{ usrErr }}</div>
      <div class="notice info">
        Отдельные логины позволяют выдать разработчику только чтение или
        доступ с конкретного IP. Хост <b class="mono">%</b> разрешает
        подключение снаружи — при этом MySQL должен слушать внешний
        интерфейс, а порт 3306 открыт в брандмауэре.
        <template v-if="usrEngine === 'pg'">
          В PostgreSQL хост задаётся в pg_hba.conf, а права — на таблицы.
        </template>
      </div>
      <div v-if="usrLoading" class="empty loading">Загружаю пользователей…</div>
      <template v-else>
        <div class="twrap">
          <table>
            <thead><tr><th>Логин</th><th>Хост</th><th>Права</th><th></th></tr></thead>
            <tbody>
              <tr v-for="u in usrList" :key="u.user + '@' + u.host">
                <td><b class="mono">{{ u.user }}</b></td>
                <td class="mono">{{ u.host }}</td>
                <td>
                  <UiSelect :model-value="u.privs"
                            :options="[
                              { value: 'all', label: 'Все права' },
                              { value: 'write', label: 'Чтение и запись' },
                              { value: 'read', label: 'Только чтение' }]"
                            @update:model-value="(v) => dbUserPrivs(u, String(v))" />
                </td>
                <td>
                  <button class="btn sm danger" title="Удалить пользователя"
                          @click="dbUserDrop(u)">
                    <UiIcon name="trash" :size="13" /></button>
                </td>
              </tr>
              <tr v-if="!usrList.length">
                <td colspan="4" class="empty">Пользователей нет.</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="card-h" style="margin:16px 0 8px">
          <span class="card-t">Добавить пользователя</span>
        </div>
        <div class="row">
          <div class="field" style="flex:1">
            <label>Логин</label>
            <input v-model="usrForm.user" type="text" class="mono"
                   placeholder="developer" autocomplete="off">
          </div>
          <div class="field" style="flex:1">
            <label>Хост</label>
            <input v-model="usrForm.host" type="text" class="mono"
                   placeholder="localhost, IP или %">
          </div>
          <div class="field" style="flex:1">
            <label>Права</label>
            <UiSelect v-model="usrForm.privs"
                      :options="[
                        { value: 'all', label: 'Все права' },
                        { value: 'write', label: 'Чтение и запись' },
                        { value: 'read', label: 'Только чтение' }]" />
          </div>
        </div>
        <PwField v-model="usrForm.password" label="Пароль"
                 hint="Минимум 8 символов. Сохраните пароль — он показывается только сейчас." />
      </template>
      <template #footer>
        <button class="btn primary" :disabled="usrBusy || !usrForm.user.trim()"
                @click="dbUserCreate()">
          <UiIcon name="plus" :size="15" /> {{ usrBusy ? 'Создаю…' : 'Создать пользователя' }}</button>
        <button class="btn" @click="usrDlg = false">Закрыть</button>
      </template>
    </AppModal>

    <!-- ======== пользователь создан ======== -->
    <AppModal :open="!!usrCreated" title="Пользователь базы создан"
              @close="usrCreated = null">
      <template v-if="usrCreated">
        <div class="notice ok">Сохраните реквизиты — пароль больше не покажется.</div>
        <CredRow k="База" :v="usrName" />
        <CredRow k="Пользователь" :v="usrCreated.user + '@' + usrCreated.host" />
        <CredRow k="Пароль" :v="usrCreated.pass" />
        <div class="faint" style="font-size:12px;margin-top:8px">
          Сервер (хост): <b class="mono">localhost</b>
          <template v-if="usrCreated.host === '%'">
            · доступ разрешён с любого адреса (нужен открытый порт 3306 и
            MySQL на внешнем интерфейсе)</template>
        </div>
      </template>
      <template #footer>
        <button class="btn primary" @click="usrCreated = null">Понятно</button>
      </template>
    </AppModal>

    <!-- ======== пароль базы ======== -->
    <AppModal :open="pwDlg"
              :title="'Пароль базы «' + pwName + '» — ' + engName(pwEngine)"
              @close="pwDlg = false">
      <div class="field">
        <label>Пользователь</label>
        <UiSelect v-model="pwUser" :options="pwUsers.map((u) => ({ value: u, label: u }))" />
      </div>
      <PwField v-model="pwNew" label="Новый пароль"
               hint="После смены пароля обновите его в настройках сайта, который использует эту базу — иначе сайт потеряет доступ." />
      <template #footer>
        <button class="btn primary" @click="dbPassSave()">Изменить пароль</button>
        <button class="btn" @click="pwDlg = false">Отмена</button>
      </template>
    </AppModal>

    <!-- ======== пароль изменён ======== -->
    <AppModal :open="pwDoneDlg" title="Пароль изменён" @close="pwDoneDlg = false">
      <template v-if="pwDone">
        <div class="notice ok">Новый пароль для базы
          <b class="mono">{{ pwDone.name }}</b> сохранён.</div>
        <CredRow k="Пользователь" :v="pwDone.user" />
        <CredRow k="Новый пароль" :v="pwDone.pass" />
        <div class="hintbox" style="margin-top:12px">
          <UiIcon name="lock" :size="16" />
          <div>Скопируйте пароль и обновите его в файле конфигурации вашего сайта
            (например, wp-config.php у WordPress).</div>
        </div>
      </template>
      <template #footer>
        <button class="btn primary" @click="pwDoneDlg = false">Готово</button>
      </template>
    </AppModal>

    <!-- ======== SQL-консоль ======== -->
    <AppModal :open="sqlDlg"
              :title="'SQL-консоль — ' + (sqlEngine === 'pg' ? 'PostgreSQL' : 'MySQL')"
              :wide="true" @close="sqlDlg = false">
      <div class="row">
        <div class="field" style="flex:1">
          <label>База данных</label>
          <UiSelect v-model="sqlDb"
                    :options="sqlDbs.map((x) => ({ value: x.name,
                      label: x.name + ((x.engine || 'mysql') !== sqlEngine
                        ? ' · ' + engName(x.engine || 'mysql') : '') }))" />
        </div>
        <div v-if="sqlHist.length" class="field" style="flex:1">
          <label>История</label>
          <UiSelect v-model="sqlHistSel" @change="sqlHistPick()"
                    :options="[{ value: '', label: '—' },
                      ...sqlHist.map((q, i) => ({ value: String(i),
                        label: q.slice(0, 60) + (q.length > 60 ? '…' : '') }))]" />
        </div>
      </div>
      <CodeEditor v-model="sqlText" lang="sql" @keydown="sqlKey" />
      <div class="faint" style="font-size:11.5px;margin-top:6px">
        Ctrl+Enter — выполнить. Запросы выполняются от
        {{ sqlEngine === 'pg' ? 'администратора PostgreSQL (postgres)' : 'root MySQL' }}.</div>
      <div style="margin-top:10px">
        <div v-if="sqlOut && sqlOut.kind === 'busy'" class="empty">Выполняется…</div>
        <template v-else-if="sqlOut && sqlOut.kind === 'ok'">
          <div class="notice ok" style="margin-bottom:8px">{{ sqlOut.info }}</div>
          <div v-if="sqlOut.columns && sqlOut.columns.length"
               class="twrap" style="max-height:300px;overflow:auto">
            <table>
              <thead><tr>
                <th v-for="c in sqlOut.columns" :key="c" class="mono">{{ c }}</th>
              </tr></thead>
              <tbody>
                <tr v-for="(row, ri) in sqlOut.rows" :key="ri">
                  <td v-for="(cell, ci) in row" :key="ci" class="mono">{{ cell }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
        <div v-else-if="sqlOut && sqlOut.kind === 'err'" class="notice err">{{ sqlOut.info }}</div>
      </div>
      <template #footer>
        <button class="btn primary" :disabled="sqlOut?.kind === 'busy'" @click="dbSqlRun()">
          <UiIcon name="check" :size="15" /> {{ sqlOut?.kind === 'busy' ? 'Выполняю…' : 'Выполнить' }}</button>
        <button class="btn" @click="sqlDlg = false">Закрыть</button>
      </template>
    </AppModal>

    <!-- ======== резервные копии базы ======== -->
    <AppModal :open="dbBackupOpen"
              :title="'Резервные копии базы «' + (dbBackupRow?.name || '') + '»'"
              wide @close="dbBackupOpen = false">
      <div v-if="dbBackupLoading" class="empty loading">Загрузка настроек…</div>
      <div v-else-if="dbBackupErr" class="notice err">{{ dbBackupErr }}</div>
      <template v-else>
        <UiCheckbox v-model="dbBackupCfg.enabled" style="margin:4px 0 8px">
          <span style="margin-left:2px"><b>Создавать копии по расписанию</b></span>
        </UiCheckbox>
        <div class="row">
          <div class="field" style="flex:1;margin:0">
            <label>Расписание (cron)</label>
            <input v-model="dbBackupCfg.cron" class="mono" placeholder="0 3 * * *">
            <div class="faint" style="font-size:11.5px;margin-top:4px">{{ dbBackupHint }}</div>
          </div>
          <div class="field" style="width:170px;margin:0">
            <label>Хранить копий</label>
            <input v-model.number="dbBackupCfg.keep" type="number" min="1" max="100">
          </div>
        </div>
        <div class="field" style="margin-top:10px">
          <label>Где хранить</label>
          <UiSelect v-model="dbBackupCfg.remote" :options="[
            { value: 'inherit', label: 'Как в общих настройках' },
            { value: 'local', label: 'Только на этом сервере' },
            { value: 'remote', label: 'Загружать в удалённое хранилище' },
          ]" />
          <div class="faint" style="font-size:11.5px;margin-top:4px">
            <template v-if="dbBackupRemote.enabled">Удалённое хранилище настроено:
              <b>{{ dbBackupTarget }}</b></template>
            <template v-else>Удалённое хранилище не настроено — копии останутся
              локально.</template>
          </div>
          <div v-if="dbBackupCfg.remote === 'remote' && !dbBackupRemote.enabled"
               class="notice warn" style="margin-top:8px">
            Удалённое хранение выбрано, но не настроено — копия будет локальной.
          </div>
        </div>
        <div class="row" style="margin-top:12px;align-items:center;gap:8px">
          <button class="btn primary" :disabled="dbBackupSaving" @click="saveDbBackup()">
            <UiIcon name="check" :size="14" />
            {{ dbBackupSaving ? 'Сохраняю…' : 'Сохранить' }}</button>
          <button class="btn" :disabled="backupTask.running || dbBackupSaving"
                  @click="createDbBackup()">
            <UiIcon name="archive" :size="14" />
            {{ backupTask.running ? 'Копия создаётся…' : 'Создать сейчас' }}</button>
        </div>

        <div class="g-title no-line" style="margin-top:14px">Последние копии базы</div>
        <div class="twrap">
          <table>
            <thead><tr><th>Дата</th><th>Размер</th><th>Хранилище</th></tr></thead>
            <tbody>
              <tr v-for="b in dbBackupList" :key="b.id">
                <td class="mono">{{ String(b.created || '').slice(0, 16) }}</td>
                <td>{{ fmtSize(b.size) }}</td>
                <td>
                  <span class="pill" :class="b.remote === 'ok' ? 'ok' : (b.remote ? 'warn' : 'gray')">
                    {{ b.remote === 'ok'
                      ? 'удалённо: ' + (b.remote_target || 'хранилище')
                      : (b.remote ? 'локально (не загружено)' : 'локально') }}</span>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!dbBackupList.length" class="empty">
            Копий этой базы пока нет.</div>
        </div>
      </template>
      <template #footer>
        <button class="btn" @click="dbBackupOpen = false">Закрыть</button>
      </template>
    </AppModal>
  </div>
</template>
