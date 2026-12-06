<script setup lang="ts">
/* ============ Страница «FTP»: аккаунты Pure-FTPd ============
   Виртуальный пользователь получает chroot в папку сайта и права
   www-data — загруженные файлы сразу видны PHP/nginx. */
import { computed, onMounted, reactive, ref } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PageLoader from '../components/PageLoader.vue';
import PwField from '../components/PwField.vue';
import UiSelect from '../components/ui/UiSelect.vue';

interface FtpSite { id: number; domain: string; home: string }
interface FtpAcc {
  id: string; login: string; site_id: number; domain: string;
  path: string; quota_mb: number; created: string;
  site_domain: string; home_exists: boolean;
}

const loaded = ref(false);
const loadErr = ref('');
const accounts = ref<FtpAcc[]>([]);
const sites = ref<FtpSite[]>([]);
const status = ref<any>({});
const ports = ref<string[]>([]);

const siteOptions = computed(() => sites.value.map((s) => ({
  value: s.id, label: s.domain + ' — ' + s.home,
})));

async function load(): Promise<void> {
  loadErr.value = '';
  try {
    const d = await api('/api/ftp');
    accounts.value = d.accounts || [];
    sites.value = d.sites || [];
    status.value = d.status || {};
    ports.value = d.ports || [];
    loaded.value = true;
  } catch (e: any) {
    loadErr.value = (e && e.message) || String(e);
    loaded.value = true;
    toastErr(e);
  }
}

/* ---------- установка ---------- */
const installing = ref(false);
const installStep = ref('');

function installFtp(): void {
  if (installing.value) return;
  confirmDlg('Установить Pure-FTPd?',
    'Будет установлен FTP-сервер (пакет pure-ftpd). После установки ' +
    'откройте порты 21/tcp и 30000–30009/tcp в брандмауэре. ' +
    'Сайты и их настройки не затрагиваются.',
    async () => {
      installing.value = true;
      installStep.value = 'Устанавливаю Pure-FTPd…';
      try {
        await api('/api/software/install', { method: 'POST', body: { name: 'pureftpd' } });
        for (let i = 0; i < 180; i++) {
          await new Promise((r2) => setTimeout(r2, 2000));
          try {
            const t = await api('/api/packages/task');
            if (!t.running) break;
          } catch (e) { /* тихо */ }
        }
        installStep.value = 'Проверяю службу…';
        await load();
        if (status.value.installed) toast('Pure-FTPd установлен');
        else toast('FTP не установился — журнал в «Пакеты и обновления»', 'err');
      } catch (e) { toastErr(e); }
      installing.value = false;
      installStep.value = '';
    });
}

/* ---------- открыть порты ---------- */
const opening = ref(false);

async function openPorts(): Promise<void> {
  if (opening.value) return;
  opening.value = true;
  try {
    const r = await api('/api/ftp/ports', { method: 'POST', body: {} });
    toast(r.message);
  } catch (e) { toastErr(e); }
  opening.value = false;
}

/* ---------- аккаунт ---------- */
const dlg = ref(false);
const editId = ref('');
const formErr = ref('');
const saving = ref(false);
const form = reactive({
  site_id: 0,
  login: '',
  password: '',
  quota_mb: 0,
});

function openCreate(): void {
  editId.value = '';
  formErr.value = '';
  form.site_id = sites.value.length ? sites.value[0].id : 0;
  form.login = '';
  form.password = '';
  form.quota_mb = 0;
  dlg.value = true;
}

function openEdit(a: FtpAcc): void {
  editId.value = a.id;
  formErr.value = '';
  form.site_id = a.site_id;
  form.login = a.login;
  form.password = '';
  form.quota_mb = a.quota_mb || 0;
  dlg.value = true;
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  formErr.value = '';
  try {
    const r = await api('/api/ftp/accounts/save', { method: 'POST', body: {
      id: editId.value || undefined,
      site_id: form.site_id,
      login: form.login,
      password: form.password,
      quota_mb: Number(form.quota_mb) || 0,
    } });
    toast(r.message);
    dlg.value = false;
    await load();
  } catch (e: any) {
    formErr.value = (e && e.message) || String(e);
  }
  saving.value = false;
}

function remove(a: FtpAcc): void {
  confirmDlg('Удалить FTP-аккаунт?',
    'Аккаунт ' + a.login + ' будет удалён. Файлы сайта ' +
    (a.site_domain || a.domain) + ' останутся на месте.',
    async () => {
      try {
        const r = await api('/api/ftp/accounts/delete', { method: 'POST',
          body: { id: a.id } });
        toast(r.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

onMounted(load);
</script>

<template>
  <div v-table>
    <div v-if="loadErr && !accounts.length" class="notice err">
      Не удалось загрузить FTP-аккаунты: {{ loadErr }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <PageLoader v-else-if="!loaded" text="Загружаем FTP-аккаунты…" />

    <template v-else>
      <div class="toolbar">
        <button class="btn primary" :disabled="!sites.length || !status.installed"
                :title="!status.installed ? 'Сначала установите Pure-FTPd' : ''"
                @click="openCreate">
          <UiIcon name="plus" :size="15" /> Создать аккаунт</button>
        <button class="btn" :disabled="opening" @click="openPorts">
          <UiIcon name="shield" :size="15" /> Открыть порты FTP</button>
        <span class="spacer"></span>
        <span v-if="status.installed" class="pill" :class="status.active ? 'ok' : 'warn'">
          <span class="dot"></span>Pure-FTPd {{ status.active ? 'работает' : 'не запущен' }}</span>
        <span v-else class="pill warn"><span class="dot"></span>FTP не установлен</span>
        <button class="btn sm" title="Обновить" @click="load()">
          <UiIcon name="refresh" :size="14" /></button>
      </div>

      <div v-if="!status.installed" class="notice warn" style="display:flex;gap:12px;align-items:center">
        <UiIcon name="folder" :size="18" />
        <div style="flex:1">
          <b>FTP-сервер не установлен.</b> Установите Pure-FTPd, чтобы
          подключаться к папкам сайтов из FileZilla, WinSCP и других клиентов.
        </div>
        <button class="btn primary sm" :disabled="installing" @click="installFtp()">
          {{ installing ? (installStep || 'Устанавливаю…') : 'Установить Pure-FTPd' }}</button>
      </div>
      <div v-else-if="!status.active" class="notice warn">
        Pure-FTPd установлен, но служба не запущена:
        <span class="mono">systemctl status pure-ftpd</span>.
      </div>

      <div class="notice info" style="margin-bottom:14px">
        Порт: <b class="mono">21</b> · пассивные:
        <b class="mono">{{ (ports[1] || '30000:30009').replace(':', '–') }}</b>.
        Если снаружи не подключается — откройте порты кнопкой выше и проверьте
        брандмауэр. Аккаунт работает в пределах папки своего сайта
        (chroot), файлы создаются с правами www-data.
        <template v-if="status.tls">
          <b>FTPS включён</b> (самоподписанный сертификат): в клиенте выберите
          «FTP over TLS»; проверку сертификата можно отключить.
        </template>
        <template v-else>
          <b>FTPS не включён:</b> передавайте пароль только по доверенной сети.
        </template>
      </div>

      <div class="card" style="padding:6px 10px">
        <div class="twrap">
          <table>
            <thead><tr><th>Логин</th><th>Сайт</th><th>Папка</th>
              <th>Квота</th><th>Создан</th><th></th></tr></thead>
            <tbody>
              <tr v-for="a in accounts" :key="a.id">
                <td><b class="mono">{{ a.login }}</b></td>
                <td>{{ a.site_domain || a.domain }}</td>
                <td class="mono faint" style="overflow-wrap:anywhere">{{ a.path }}</td>
                <td>{{ a.quota_mb ? a.quota_mb + ' МБ' : 'без лимита' }}</td>
                <td class="faint">{{ a.created || '—' }}</td>
                <td>
                  <div class="actions-cell">
                    <button class="btn sm" title="Изменить пароль/квоту"
                            @click="openEdit(a)">
                      <UiIcon name="edit" :size="13" /> Изменить</button>
                    <button class="btn sm" title="Удалить аккаунт" @click="remove(a)">
                      <UiIcon name="trash" :size="13" /></button>
                  </div>
                </td>
              </tr>
              <tr v-if="!accounts.length">
                <td colspan="6" class="empty">
                  Аккаунтов пока нет. Создайте первый — он будет привязан к папке сайта.
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div v-if="!sites.length" class="notice warn" style="margin-top:12px">
        Нет сайтов с папкой внутри {{ '/var/www' }} — сначала создайте сайт.
      </div>
    </template>

    <AppModal :open="dlg" :title="editId ? 'Изменить FTP-аккаунт' : 'Новый FTP-аккаунт'"
              @close="dlg = false">
      <div v-if="formErr" class="notice err">{{ formErr }}</div>
      <div class="field">
        <label>Сайт</label>
        <UiSelect v-model="form.site_id" :options="siteOptions" />
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Аккаунт получит доступ только к папке этого сайта (chroot).
        </div>
      </div>
      <div class="field">
        <label>Логин</label>
        <input v-model="form.login" type="text" class="mono"
               placeholder="например, site_admin" autocomplete="off">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          3–32 символа: латиница, цифры, точка, дефис, подчёркивание.
        </div>
      </div>
      <div class="field">
        <label>{{ editId ? 'Новый пароль (пусто — не менять)' : 'Пароль' }}</label>
        <PwField v-model="form.password" />
      </div>
      <div class="field">
        <label>Квота, МБ (0 — без ограничения)</label>
        <input v-model.number="form.quota_mb" type="number" min="0" max="102400">
      </div>
      <template #footer>
        <button class="btn primary" :disabled="saving" @click="save()">
          <UiIcon name="check" :size="15" /> {{ saving ? 'Сохраняем…' : 'Сохранить' }}</button>
        <button class="btn" @click="dlg = false">Отмена</button>
      </template>
    </AppModal>
  </div>
</template>
