<script setup lang="ts">
/* ============ Страница «DNS»: зоны и записи сайтов/почты ============
   Записи хранятся в state.json; при установленном BIND 9 применяются
   в /etc/bind/zones + named.conf.local. Без BIND — редактор и выгрузка. */
import { computed, onMounted, reactive, ref } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PageLoader from '../components/PageLoader.vue';
import UiSelect from '../components/ui/UiSelect.vue';

interface ZoneRow {
  domain: string;
  records: number;
  serial: number;
  updated: string;
  applied: boolean;
  created: boolean;
  is_site: boolean;
  is_mail: boolean;
}
interface Rec {
  id: string;
  name: string;
  type: string;
  value: string;
  ttl: number;
  priority: number;
}

const loaded = ref(false);
const loadErr = ref('');
const zones = ref<ZoneRow[]>([]);
const bind = ref<any>({ installed: false, active: false });
const defaultIp = ref('');
const current = ref('');
const detail = ref<any>(null);
const zoneLoading = ref(false);

const currentRow = computed(() => zones.value.find((z) => z.domain === current.value) || null);
const candidates = computed(() => zones.value.filter((z) => !z.created));

async function load(): Promise<void> {
  loadErr.value = '';
  try {
    const d = await api('/api/dns');
    zones.value = d.zones || [];
    bind.value = d.bind || {};
    defaultIp.value = d.default_ip || '';
    loaded.value = true;
    if (!current.value && zones.value.length) current.value = zones.value[0].domain;
    if (current.value) await selectZone(current.value);
  } catch (e: any) {
    loadErr.value = (e && e.message) || String(e);
    loaded.value = true;
    toastErr(e);
  }
}

async function selectZone(domain: string): Promise<void> {
  current.value = domain;
  zoneLoading.value = true;
  detail.value = null;
  try {
    detail.value = await api('/api/dns/zone?domain=' + encodeURIComponent(domain));
  } catch (e) { toastErr(e); detail.value = null; }
  zoneLoading.value = false;
}

/* ---------- создание зоны ---------- */
const createOpen = ref(false);
const newDomain = ref('');

function openCreate(preset = ''): void {
  newDomain.value = preset || (candidates.value[0] ? candidates.value[0].domain : '');
  createOpen.value = true;
}

async function createZone(): Promise<void> {
  const domain = newDomain.value.trim().toLowerCase();
  if (!domain) return;
  try {
    const r = await api('/api/dns/zone/create', { method: 'POST', body: { domain } });
    toast(r.message);
    createOpen.value = false;
    await load();
    await selectZone(domain);
  } catch (e) { toastErr(e); }
}

function deleteZone(): void {
  const d = current.value;
  if (!d) return;
  confirmDlg('Удалить DNS-зону?',
    'Записи зоны ' + d + ' будут удалены из панели' +
    (currentRow.value?.applied ? ' и из конфигурации BIND' : '') +
    '. Сайт и его файлы не затрагиваются.',
    async () => {
      try {
        const r = await api('/api/dns/zone/delete', { method: 'POST', body: { domain: d } });
        toast(r.message);
        current.value = '';
        await load();
      } catch (e) { toastErr(e); }
    });
}

/* ---------- записи ---------- */
const recOpen = ref(false);
const recEdit = ref('');
const recErr = ref('');
const recSaving = ref(false);
const form = reactive({
  name: '@', type: 'A', value: '', ttl: 3600, priority: 10,
});

const TYPE_OPTIONS = ['A', 'AAAA', 'CNAME', 'MX', 'TXT', 'NS', 'SRV', 'CAA']
  .map((t) => ({ value: t, label: t }));
const TTL_OPTIONS = [
  { value: 300, label: '5 минут' },
  { value: 3600, label: '1 час' },
  { value: 21600, label: '6 часов' },
  { value: 86400, label: '1 день' },
];

function openRecord(r?: Rec): void {
  recErr.value = '';
  recEdit.value = r ? r.id : '';
  form.name = r ? r.name : '@';
  form.type = r ? r.type : 'A';
  form.value = r ? r.value : '';
  form.ttl = r ? r.ttl : 3600;
  form.priority = r ? r.priority : 10;
  recOpen.value = true;
}

async function saveRecord(): Promise<void> {
  if (recSaving.value) return;
  recSaving.value = true;
  recErr.value = '';
  try {
    const r = await api('/api/dns/record/save', { method: 'POST', body: {
      domain: current.value,
      id: recEdit.value || undefined,
      name: form.name,
      type: form.type,
      value: form.value,
      ttl: Number(form.ttl),
      priority: Number(form.priority),
    } });
    toast(r.message);
    recOpen.value = false;
    await load();
  } catch (e: any) {
    recErr.value = (e && e.message) || String(e);
  }
  recSaving.value = false;
}

function deleteRecord(r: Rec): void {
  confirmDlg('Удалить запись?',
    r.name + ' ' + r.type + ' ' + r.value,
    async () => {
      try {
        const res = await api('/api/dns/record/delete', { method: 'POST',
          body: { domain: current.value, id: r.id } });
        toast(res.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

/* ---------- применение / выгрузка ---------- */
const applying = ref(false);

async function applyZone(): Promise<void> {
  if (!current.value || applying.value) return;
  applying.value = true;
  try {
    const r = await api('/api/dns/apply', { method: 'POST',
      body: { domain: current.value } });
    toast(r.message);
    await load();
  } catch (e) { toastErr(e); }
  applying.value = false;
}

async function applyAll(): Promise<void> {
  if (applying.value) return;
  applying.value = true;
  try {
    const r = await api('/api/dns/apply', { method: 'POST', body: {} });
    toast(r.message);
    await load();
  } catch (e) { toastErr(e); }
  applying.value = false;
}

const previewOpen = ref(false);

async function exportZone(): Promise<void> {
  try {
    const d = await api('/api/dns/export?domain=' + encodeURIComponent(current.value));
    const blob = new Blob([d.zone], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'db.' + current.value;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  } catch (e) { toastErr(e); }
}

/* ---------- установка BIND ---------- */
const installing = ref(false);
const installStep = ref('');

function installBind(): void {
  if (installing.value) return;
  confirmDlg('Установить BIND 9?',
    'Будет установлен DNS-сервер (пакеты bind9, bind9-utils, dnsutils). ' +
    'Если порт 53 уже занят systemd-resolved, служба не запустится — ' +
    'панель покажет это. Существующие сайты не затрагиваются.',
    async () => {
      installing.value = true;
      installStep.value = 'Устанавливаю BIND 9…';
      try {
        await api('/api/software/install', { method: 'POST', body: { name: 'bind9' } });
        for (let i = 0; i < 180; i++) {
          await new Promise((r2) => setTimeout(r2, 2000));
          try {
            const t = await api('/api/packages/task');
            if (!t.running) break;
          } catch (e) { /* тихо */ }
        }
        installStep.value = 'Проверяю службу…';
        await load();
        if (bind.value.installed) toast('BIND 9 установлен');
        else toast('BIND не установился — журнал в «Пакеты и обновления»', 'err');
      } catch (e) { toastErr(e); }
      installing.value = false;
      installStep.value = '';
    });
}

onMounted(load);
</script>

<template>
  <div v-table>
    <div v-if="loadErr && !zones.length" class="notice err">
      Не удалось загрузить DNS: {{ loadErr }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <PageLoader v-else-if="!loaded" text="Загружаем DNS-зоны…" />

    <template v-else>
      <div class="toolbar">
        <button class="btn primary" @click="openCreate()">
          <UiIcon name="plus" :size="15" /> Создать зону</button>
        <button class="btn" :disabled="applying || !zones.some(z => z.created)"
                @click="applyAll()">
          <UiIcon name="refresh" :size="15" /> Применить все</button>
        <span class="spacer"></span>
        <span v-if="bind.installed" class="pill" :class="bind.active ? 'ok' : 'warn'">
          <span class="dot"></span>BIND {{ bind.active ? 'работает' : 'не запущен' }}</span>
        <span v-else class="pill warn"><span class="dot"></span>BIND не установлен</span>
        <button class="btn sm" title="Обновить" @click="load()">
          <UiIcon name="refresh" :size="14" /></button>
      </div>

      <div v-if="!bind.installed" class="notice warn" style="display:flex;gap:12px;align-items:center">
        <UiIcon name="globe" :size="18" />
        <div style="flex:1">
          <b>DNS-сервер не установлен.</b> Записи можно вести и выгружать,
          но домены не будут получать ответы от этого сервера. Установите
          BIND 9 или делегируйте домен внешнему DNS.
        </div>
        <button class="btn primary sm" :disabled="installing" @click="installBind()">
          {{ installing ? (installStep || 'Устанавливаю…') : 'Установить BIND 9' }}</button>
      </div>
      <div v-else-if="!bind.active" class="notice warn">
        BIND установлен, но служба не запущена. Проверьте порт 53:
        <span class="mono">systemctl status bind9</span>. Пока служба не
        работает, изменения зон не будут отдаваться.
      </div>

      <div class="dns-split">
        <!-- список зон -->
        <div class="card dns-zones" style="padding:6px 8px">
          <div class="card-h" style="padding:8px 6px">
            <span class="card-t">Зоны</span>
            <span class="card-spacer"></span>
            <span class="pill gray">{{ zones.length }}</span>
          </div>
          <div v-if="!zones.length" class="empty">Нет доменов</div>
          <button v-for="z in zones" :key="z.domain" type="button"
                  class="dns-zone" :class="{ act: z.domain === current }"
                  @click="selectZone(z.domain)">
            <span class="dz-name mono">{{ z.domain }}</span>
            <span class="dz-meta">
              <span v-if="z.is_site" class="pill gray">сайт</span>
              <span v-if="z.is_mail" class="pill gray">почта</span>
              <span v-if="z.applied" class="pill ok">применена</span>
              <span v-else-if="z.created" class="pill warn">не применена</span>
              <span v-else class="pill gray">без зоны</span>
            </span>
            <span class="dz-count faint">{{ z.records }} зап.</span>
          </button>
        </div>

        <!-- редактор -->
        <div class="card dns-editor" style="margin:0">
          <div class="card-h">
            <span class="card-t mono">{{ current || 'DNS' }}</span>
            <span class="card-spacer"></span>
            <template v-if="current">
              <button class="btn sm" @click="previewOpen = true"
                      :disabled="!currentRow || !currentRow.created">
                <UiIcon name="file" :size="13" /> Зона</button>
              <button class="btn sm" @click="exportZone()"
                      :disabled="!currentRow || !currentRow.created">
                <UiIcon name="down" :size="13" /> Скачать</button>
              <button class="btn sm" :disabled="applying || !currentRow || !currentRow.created"
                      @click="applyZone()">
                <UiIcon name="check" :size="13" /> Применить</button>
              <button v-if="currentRow && currentRow.created" class="btn sm"
                      title="Удалить зону" @click="deleteZone()">
                <UiIcon name="trash" :size="13" /></button>
            </template>
          </div>

          <div v-if="!current" class="empty">Выберите домен слева или создайте зону.</div>
          <PageLoader v-else-if="zoneLoading" text="Загружаем записи…" />
          <template v-else-if="detail">
            <div v-if="!detail.created" class="notice info" style="margin:8px 0 14px">
              Для домена ещё нет зоны. Создайте её — панель добавит A-записи
              на IP <b class="mono">{{ defaultIp || 'сервера' }}</b>
              <template v-if="detail.defaults && detail.defaults.length">,
                MX/SPF/DMARC при наличии почты</template>.
              Записи можно изменить после создания.
              <div style="margin-top:10px">
                <button class="btn primary sm" @click="openCreate(current)">
                  <UiIcon name="plus" :size="13" /> Создать зону {{ current }}</button>
              </div>
            </div>

            <template v-else>
              <div class="row" style="gap:10px;flex-wrap:wrap;margin-bottom:10px">
                <span class="faint" style="font-size:12px">
                  Serial: <b class="mono">{{ detail.serial }}</b>
                  <template v-if="detail.updated"> · изменена {{ detail.updated }}</template>
                </span>
                <span class="spacer"></span>
                <button class="btn sm primary" @click="openRecord()">
                  <UiIcon name="plus" :size="13" /> Запись</button>
              </div>
              <div class="twrap">
                <table>
                  <thead><tr><th>Имя</th><th>Тип</th><th>Значение</th>
                    <th>TTL</th><th>Приоритет</th><th></th></tr></thead>
                  <tbody>
                    <tr v-for="r in detail.records" :key="r.id">
                      <td class="mono">{{ r.name }}</td>
                      <td><span class="pill gray">{{ r.type }}</span></td>
                      <td class="mono" style="overflow-wrap:anywhere">{{ r.value }}</td>
                      <td>{{ r.ttl }}</td>
                      <td>{{ r.type === 'MX' ? r.priority : '—' }}</td>
                      <td>
                        <div class="actions-cell">
                          <button class="btn sm" title="Изменить" @click="openRecord(r)">
                            <UiIcon name="edit" :size="13" /></button>
                          <button class="btn sm" title="Удалить" @click="deleteRecord(r)">
                            <UiIcon name="trash" :size="13" /></button>
                        </div>
                      </td>
                    </tr>
                    <tr v-if="!detail.records.length">
                      <td colspan="6" class="empty">Записей нет — добавьте первую.</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div class="notice info" style="margin-top:12px">
                Чтобы зона заработала в интернете, у регистратора домена
                укажите NS-серверы этого сервера (например,
                <b class="mono">ns1.{{ current }}</b>) и создайте glue-запись
                с IP сервера. Изменения DNS у регистратора применяются до
                нескольких часов.
              </div>
            </template>
          </template>
        </div>
      </div>
    </template>

    <!-- создание зоны -->
    <AppModal :open="createOpen" title="Новая DNS-зона" @close="createOpen = false">
      <div class="field">
        <label>Домен</label>
        <input v-model="newDomain" type="text" class="mono" placeholder="example.ru">
      </div>
      <div v-if="candidates.length" class="field">
        <label>Домены сайтов и почты без зоны</label>
        <div class="chips">
          <button v-for="z in candidates" :key="z.domain" type="button"
                  class="chip" @click="newDomain = z.domain">{{ z.domain }}</button>
        </div>
      </div>
      <div class="faint" style="font-size:12px">
        Будут добавлены A-записи на IP сервера, а для почтового домена —
        MX, SPF и DMARC. Все записи можно изменить.
      </div>
      <template #footer>
        <button class="btn primary" :disabled="!newDomain.trim()" @click="createZone()">
          <UiIcon name="check" :size="15" /> Создать</button>
        <button class="btn" @click="createOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- запись -->
    <AppModal :open="recOpen" :title="recEdit ? 'Изменить запись' : 'Новая запись'"
              @close="recOpen = false">
      <div v-if="recErr" class="notice err">{{ recErr }}</div>
      <div class="row">
        <div class="field" style="flex:1">
          <label>Имя</label>
          <input v-model="form.name" type="text" class="mono" placeholder="@ или www">
        </div>
        <div class="field" style="flex:1">
          <label>Тип</label>
          <UiSelect v-model="form.type" :options="TYPE_OPTIONS" />
        </div>
      </div>
      <div class="field">
        <label>Значение</label>
        <input v-model="form.value" type="text" class="mono"
               :placeholder="form.type === 'A' ? '1.2.3.4'
                 : form.type === 'MX' ? 'mail.example.ru'
                 : form.type === 'TXT' ? 'v=spf1 a mx ~all'
                 : 'значение записи'">
      </div>
      <div class="row">
        <div class="field" style="flex:1">
          <label>TTL</label>
          <UiSelect v-model="form.ttl" :options="TTL_OPTIONS" />
        </div>
        <div v-if="form.type === 'MX'" class="field" style="flex:1">
          <label>Приоритет MX</label>
          <input v-model.number="form.priority" type="number" min="0" max="65535">
        </div>
      </div>
      <div class="faint" style="font-size:11.5px">
        Для SRV значение: «приоритет вес порт цель». Для CAA:
        «флаги тег значение». Для TXT кавычки панель добавит сама.
      </div>
      <template #footer>
        <button class="btn primary" :disabled="recSaving" @click="saveRecord()">
          <UiIcon name="check" :size="15" /> {{ recSaving ? 'Сохраняем…' : 'Сохранить' }}</button>
        <button class="btn" @click="recOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- предпросмотр зоны -->
    <AppModal :open="previewOpen" :title="'Зона ' + current" wide @close="previewOpen = false">
      <div class="notice info">Так зона будет записана в файл BIND.</div>
      <pre class="dns-preview">{{ detail ? detail.zone : '' }}</pre>
      <template #footer>
        <button class="btn" @click="previewOpen = false">Закрыть</button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.dns-split { display: grid; grid-template-columns: 290px minmax(0, 1fr); gap: 14px; }
.dns-zones { align-self: start; }
.dns-zone {
  display: flex; flex-direction: column; gap: 4px; width: 100%;
  text-align: left; padding: 9px 10px; border: 0; border-radius: 8px;
  background: none; color: var(--text); font: inherit; cursor: pointer;
}
.dns-zone:hover { background: var(--hover); }
.dns-zone.act { background: var(--sel); }
.dz-name { font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.dz-meta { display: flex; gap: 4px; flex-wrap: wrap; }
.dz-meta .pill { font-size: 9.5px; padding: 1px 7px; }
.dz-count { font-size: 11px; }
.dns-preview {
  background: var(--bg); border: 1px solid var(--border);
  border-radius: 10px; padding: 12px 14px; overflow: auto;
  max-height: 52vh; font: 12px/1.55 var(--mono, monospace);
  color: var(--text); white-space: pre;
}
@media (max-width: 900px) {
  .dns-split { grid-template-columns: 1fr; }
}
</style>
