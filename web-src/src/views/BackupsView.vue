<script setup lang="ts">
/* ============ Страница «Резервные копии» (старый id 'backups') ============ */
import { ref, reactive, onMounted, onBeforeUnmount } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, downloadFile } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { backupTask, startBackup } from '../lib/backupTask';
import { confirmDlg } from '../lib/confirm';
import { fmtSize, fmtDate } from '../lib/format';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';
import UiSelect from '../components/ui/UiSelect.vue';

interface Backup { id: string; created: string; size: number; sites?: string[]; dbs?: string[]; with_db?: boolean; with_pg?: boolean; with_mail?: boolean; remote?: string; remote_target?: string; encrypted?: boolean; sha256?: string }

const loading = ref(true);
const loadError = ref('');
const backups = ref<Backup[]>([]);
const route = useRoute();
const router = useRouter();

/* ---------- шифрование ---------- */
const encDlg = ref(false);
const encEnabled = ref(false);
const encKeyExists = ref(false);
const encBusy = ref(false);

async function loadEnc(): Promise<void> {
  try {
    const d = await api('/api/backups/encryption');
    encEnabled.value = !!d.enabled;
    encKeyExists.value = !!d.key_exists;
  } catch (e) { /* тихо */ }
}

async function saveEnc(): Promise<void> {
  if (encBusy.value) return;
  encBusy.value = true;
  try {
    const r = await api('/api/backups/encryption', { method: 'POST',
      body: { enabled: encEnabled.value } });
    toast(r.message);
    await loadEnc();
  } catch (e) { toastErr(e); }
  encBusy.value = false;
}

async function dlKey(): Promise<void> {
  try {
    await downloadFile('/api/backup/key', 'hostpanel-backup.key');
  } catch (e) { toastErr(e); }
}

/* ---------- удалённое хранилище ---------- */
const remoteDlg = ref(false);
const remoteBusy = ref(false);
const remoteTestBusy = ref(false);
const remotePassSet = ref(false);
const remoteS3SecretSet = ref(false);
const remote = reactive({
  enabled: false, kind: 'ftp', proto: 'ftps', host: '', port: 21,
  user: '', pass: '', path: '/hostpanel-backups',
  s3_endpoint: '', s3_region: '', s3_bucket: '', s3_access: '',
  s3_secret: '', s3_prefix: 'hostpanel',
});

async function loadRemote(): Promise<void> {
  try {
    const d = await api('/api/backups/remote');
    remote.enabled = !!d.enabled;
    remote.kind = d.kind === 's3' ? 's3' : 'ftps';
    remote.proto = d.proto || 'ftps';
    remote.host = d.host || '';
    remote.port = Number(d.port) || 21;
    remote.user = d.user || '';
    remote.path = d.path || '/hostpanel-backups';
    remote.pass = '';
    remotePassSet.value = !!d.pass_set;
    remote.s3_endpoint = d.s3_endpoint || '';
    remote.s3_region = d.s3_region || '';
    remote.s3_bucket = d.s3_bucket || '';
    remote.s3_access = d.s3_access || '';
    remote.s3_secret = '';
    remote.s3_prefix = d.s3_prefix || 'hostpanel';
    remoteS3SecretSet.value = !!d.s3_secret_set;
  } catch (e) { /* тихо */ }
}

function remoteOpen(): void {
  void loadRemote();
  remoteDlg.value = true;
}

async function remoteSave(): Promise<void> {
  if (remoteBusy.value) return;
  remoteBusy.value = true;
  try {
    const r = await api('/api/backups/remote/save', { method: 'POST', body: {
      enabled: remote.enabled, kind: remote.kind, proto: remote.proto,
      host: remote.host, port: Number(remote.port), user: remote.user,
      pass: remote.pass, path: remote.path,
      s3_endpoint: remote.s3_endpoint, s3_region: remote.s3_region,
      s3_bucket: remote.s3_bucket, s3_access: remote.s3_access,
      s3_secret: remote.s3_secret, s3_prefix: remote.s3_prefix,
    } });
    toast(r.message);
    remoteDlg.value = false;
  } catch (e) { toastErr(e); }
  remoteBusy.value = false;
}

async function remoteTest(): Promise<void> {
  if (remoteTestBusy.value) return;
  remoteTestBusy.value = true;
  try {
    const r = await api('/api/backups/remote/test', { method: 'POST', body: {
      enabled: remote.enabled, kind: remote.kind, proto: remote.proto,
      host: remote.host, port: Number(remote.port), user: remote.user,
      pass: remote.pass, path: remote.path,
      s3_endpoint: remote.s3_endpoint, s3_region: remote.s3_region,
      s3_bucket: remote.s3_bucket, s3_access: remote.s3_access,
      s3_secret: remote.s3_secret, s3_prefix: remote.s3_prefix,
    } });
    toast(r.message);
  } catch (e) { toastErr(e); }
  remoteTestBusy.value = false;
}

async function load(): Promise<void> {
  loading.value = true;
  loadError.value = '';
  try {
    const d = await api('/api/backups');
    backups.value = d.backups || [];
  } catch (e) {
    loadError.value = (e as Error).message || String(e);
    toastErr(e);
  }
  loading.value = false;
}

onMounted(() => {
  void load();
  void loadRemote();
  void loadEnc();
  window.addEventListener('hp-backup-done', load);
  // ссылка с «Обзора»: /backups?create=1 должна сразу открыть диалог
  if (route.query.create === '1') {
    createBackupDlg();
    void router.replace({ path: '/backups' });
  }
});
onBeforeUnmount(() => {
  window.removeEventListener('hp-backup-done', load);
});

/* ---------- создание копии ---------- */
const crtDlg = ref(false);
const crtWithDb = ref(true);
const crtMail = ref(false);

function createBackupDlg(): void {
  crtWithDb.value = true;
  crtMail.value = false;
  crtDlg.value = true;
}

const creating = ref(false);

async function createBackup(): Promise<void> {
  if (creating.value || backupTask.running) return;
  creating.value = true;
  try {
    const ok = await startBackup({
      with_db: crtWithDb.value, include_mail: crtMail.value });
    if (ok) crtDlg.value = false;
  } finally {
    creating.value = false;
  }
}

/* ---------- восстановление ---------- */
const restoring = ref('');

function restoreBackup(b: Backup): void {
  if (restoring.value) return;
  confirmDlg('Восстановление',
    'Файлы сайтов будут заменены содержимым копии от ' + fmtDate(b.created) +
    '. Это может занять несколько минут. Продолжить?',
    async () => {
      if (restoring.value) return;
      restoring.value = b.id;
      try {
        const r = await api('/api/backups/restore', { method: 'POST', timeoutMs: 1800000, body: { id: b.id } });
        toast(r.message || 'готово');
        void load();
      } catch (e) { toastErr(e); }
      finally { restoring.value = ''; }
    });
}

/* ---------- удаление ---------- */
const deleting = ref('');
function delBackup(b: Backup): void {
  if (deleting.value) return;
  confirmDlg('Удалить копию', 'Резервная копия будет удалена навсегда.',
    async () => {
      if (deleting.value) return;
      deleting.value = b.id;
      try {
        const r = await api('/api/backups/delete', { method: 'POST', body: { id: b.id } });
        toast(r.message || 'готово');
        void load();
      } catch (e) { toastErr(e); }
      finally { deleting.value = ''; }
    });
}

/* ---------- проверка целостности ---------- */
const verifying = ref('');
async function verifyBackup(b: Backup): Promise<void> {
  if (verifying.value) return;
  verifying.value = b.id;
  try {
    const r = await api('/api/backups/verify', {
      method: 'POST', body: { id: b.id } });
    toast(r.message);
  } catch (e) { toastErr(e); }
  finally { verifying.value = ''; }
}

/* ---------- скачивание ---------- */
const downloading = ref('');
async function dlBackup(b: Backup): Promise<void> {
  if (downloading.value) return;
  downloading.value = b.id;
  try {
    await downloadFile('/api/backup/download?id=' + encodeURIComponent(b.id),
      'backup_' + b.id + '.tar.gz');
  } catch (e) { toastErr(e); }
  finally { downloading.value = ''; }
}
</script>

<template>
  <div v-table>
    <div v-if="loading" class="empty loading">Загрузка…</div>

    <div v-else-if="loadError" class="empty">
      Не удалось загрузить резервные копии: {{ loadError }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>

    <template v-else>
      <div class="toolbar">
        <button class="btn primary" :disabled="backupTask.running"
                @click="createBackupDlg()">
          <UiIcon name="plus" :size="15" />Создать резервную копию</button>
        <button class="btn" @click="remoteOpen()">
          <UiIcon name="up" :size="15" />Хранилище</button>
        <button class="btn" @click="encDlg = true">
          <UiIcon name="lock" :size="15" />Шифрование</button>
        <span v-if="remote.enabled && (remote.host || remote.s3_bucket)" class="pill ok">
          <span class="dot"></span>удалённо: {{ remote.s3_bucket || remote.host }}</span>
        <span v-else class="pill gray"><span class="dot"></span>только локально</span>
        <span class="tb-spacer"></span>
        <span class="muted" style="font-size:13px">Копий: {{ backups.length }}</span>
      </div>

      <div class="card" style="padding:6px 10px">
        <div class="twrap">
          <table>
            <thead><tr>
              <th>Дата</th><th>Состав</th><th>Размер</th><th>Хранилище</th><th></th>
            </tr></thead>
            <tbody>
              <tr v-for="b in backups" :key="b.id">
                <td class="mono">{{ fmtDate(b.created) }}</td>
                <td>
                  <template v-if="(b.sites || []).length">
                    {{ (b.sites || []).join(', ') }}
                    <template v-if="(b.dbs || []).length"> + БД: {{ (b.dbs || []).map((x) => x.split(':').slice(-1)[0]).join(', ') }}</template>
                  </template>
                  <template v-else-if="(b.dbs || []).length">
                    БД: {{ (b.dbs || []).map((x) => x.split(':').slice(-1)[0]).join(', ') }}
                  </template>
                  <template v-else>—</template>
                  <template v-if="!(b.dbs || []).length">
                    <template v-if="b.with_db"> + MySQL</template>
                    <template v-if="b.with_pg"> + PostgreSQL</template>
                  </template>
                  <template v-if="b.with_mail"> + почта</template>
                </td>
                <td>{{ fmtSize(b.size) }}
                  <span v-if="b.encrypted" class="pill ok" style="margin-left:4px"
                        title="Архив зашифрован AES-256">AES</span></td>
                <td>
                  <span v-if="b.remote === 'ok'" class="pill ok"
                        :title="'Загружено в ' + (b.remote_target || 'удалённое хранилище')">
                    удалённо: {{ b.remote_target || 'хранилище' }}</span>
                  <span v-else-if="b.remote" class="pill warn" :title="b.remote">
                    локально (не загружено)</span>
                  <span v-else class="faint">локально</span>
                </td>
                <td>
                  <div class="actions-cell">
                    <button class="btn sm" title="Проверить целостность"
                            :disabled="!!verifying" @click="verifyBackup(b)">
                      <span v-if="verifying === b.id" class="spinner" style="width:12px;height:12px"></span>
                      <UiIcon v-else name="shield" :size="13" /></button>
                    <button class="btn sm" title="Скачать копию"
                            :disabled="!!downloading" @click="dlBackup(b)">
                      <UiIcon name="down" :size="13" /></button>
                    <button class="btn sm" :disabled="!!restoring || !!deleting" @click="restoreBackup(b)">
                      <span v-if="restoring === b.id" class="spinner" style="width:12px;height:12px"></span>
                      <UiIcon v-else name="refresh" :size="13" /> {{ restoring === b.id ? 'Восстанавливаю…' : 'Восстановить' }}</button>
                    <button class="btn sm icon danger" title="Удалить копию"
                            :disabled="!!restoring || !!deleting" @click="delBackup(b)">
                      <UiIcon name="trash" :size="13" /></button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!backups.length" class="empty">
            Резервных копий пока нет — создайте первую.</div>
        </div>
      </div>
    </template>

    <!-- ======== создание копии ======== -->
    <AppModal :open="crtDlg" title="Резервное копирование" @close="crtDlg = false">
      <UiCheckbox v-model="crtWithDb">Включить дампы баз данных (MySQL и PostgreSQL)</UiCheckbox>
      <UiCheckbox v-model="crtMail">Включить почтовые ящики (/var/vmail)</UiCheckbox>
      <div class="notice info">В архив войдут файлы всех сайтов, дампы MySQL/PostgreSQL,
        настройки панели<template v-if="crtMail"> и письма почтовых ящиков</template>.
        Хранятся последние копии (см. Настройки).</div>
      <template #footer>
        <button class="btn primary" :disabled="creating" @click="createBackup()">
          <UiIcon name="archive" :size="15" /> Создать</button>
        <button class="btn" @click="crtDlg = false">Отмена</button>
      </template>
    </AppModal>

    <!-- удалённое хранилище -->
    <AppModal :open="remoteDlg" title="Удалённое хранилище копий"
              @close="remoteDlg = false">
      <UiCheckbox v-model="remote.enabled">
        Загружать каждую новую копию в удалённое хранилище
      </UiCheckbox>
      <div class="field">
        <label>Тип хранилища</label>
        <UiSelect v-model="remote.kind"
                  :options="[{ value: 'ftps', label: 'FTP/FTPS' },
                             { value: 's3', label: 'S3-совместимое (AWS, Yandex, MinIO)' }]" />
      </div>
      <template v-if="remote.kind !== 's3'">
        <div class="row">
          <div class="field" style="flex:1">
            <label>Протокол</label>
            <UiSelect v-model="remote.proto"
                      :options="[{ value: 'ftps', label: 'FTPS (TLS, рекомендуется)' },
                                 { value: 'ftp', label: 'FTP (без шифрования)' }]" />
          </div>
          <div class="field" style="width:110px">
            <label>Порт</label>
            <input v-model.number="remote.port" type="number" min="1" max="65535">
          </div>
        </div>
        <div class="field">
          <label>Хост</label>
          <input v-model="remote.host" type="text" class="mono"
                 placeholder="backup.example.com">
        </div>
        <div class="row">
          <div class="field" style="flex:1">
            <label>Пользователь</label>
            <input v-model="remote.user" type="text" class="mono" autocomplete="off">
          </div>
          <div class="field" style="flex:1">
            <label>Пароль</label>
            <input v-model="remote.pass" type="password" autocomplete="new-password"
                   :placeholder="remotePassSet ? 'сохранён — оставьте пустым' : 'пароль FTP'">
          </div>
        </div>
        <div class="field">
          <label>Папка на сервере</label>
          <input v-model="remote.path" type="text" class="mono"
                 placeholder="/hostpanel-backups">
        </div>
      </template>
      <template v-else>
        <div class="field">
          <label>Endpoint (пусто — AWS S3)</label>
          <input v-model="remote.s3_endpoint" type="text" class="mono"
                 placeholder="https://storage.yandexcloud.net">
        </div>
        <div class="row">
          <div class="field" style="flex:1">
            <label>Region</label>
            <input v-model="remote.s3_region" type="text" class="mono"
                   placeholder="ru-central1">
          </div>
          <div class="field" style="flex:1">
            <label>Бакет</label>
            <input v-model="remote.s3_bucket" type="text" class="mono"
                   placeholder="my-backups">
          </div>
        </div>
        <div class="field">
          <label>Access key</label>
          <input v-model="remote.s3_access" type="text" class="mono"
                 autocomplete="off">
        </div>
        <div class="field">
          <label>Secret key</label>
          <input v-model="remote.s3_secret" type="password"
                 autocomplete="new-password"
                 :placeholder="remoteS3SecretSet ? 'сохранён — оставьте пустым' : 'secret key'">
        </div>
        <div class="field">
          <label>Префикс в бакете</label>
          <input v-model="remote.s3_prefix" type="text" class="mono"
                 placeholder="hostpanel">
        </div>
        <div class="notice info">
          Для S3 нужен пакет <b>rclone</b> («Установка ПО»). Ключи
          передаются через временный rclone.conf 0600 и не видны в
          аргументах процесса. Endpoint — только https.
        </div>
      </template>
      <div class="notice info">
        Поддерживаются FTP, FTPS (явный TLS) и S3-совместимые хранилища.
        Пароли/ключи хранятся в state.json (0600) и не отдаются в интерфейс.
        Локальная копия остаётся на сервере при любой ошибке загрузки.
      </div>
      <template #footer>
        <button class="btn primary" :disabled="remoteBusy" @click="remoteSave()">
          <UiIcon name="check" :size="15" /> {{ remoteBusy ? 'Сохраняю…' : 'Сохранить' }}</button>
        <button class="btn" :disabled="remoteTestBusy || (remote.kind === 's3' ? !remote.s3_bucket : !remote.host)"
                @click="remoteTest()">
          {{ remoteTestBusy ? 'Проверяю…' : 'Проверить соединение' }}</button>
        <button class="btn" @click="remoteDlg = false">Закрыть</button>
      </template>
    </AppModal>

    <AppModal :open="encDlg" title="Шифрование резервных копий"
              @close="encDlg = false">
      <UiCheckbox v-model="encEnabled">
        Шифровать новые резервные копии (AES-256)
      </UiCheckbox>
      <div class="notice warn" style="margin-top:10px">
        Ключ хранится в <span class="mono">backup.key</span> на этом сервере.
        <b>Скачайте и сохраните его отдельно</b>: без ключа зашифрованные
        копии нельзя восстановить. Старые незашифрованные копии остаются
        доступными.
      </div>
      <div v-if="encKeyExists" class="row" style="margin-top:10px">
        <button class="btn" @click="dlKey">
          <UiIcon name="down" :size="14" /> Скачать ключ</button>
        <span class="faint" style="font-size:12px">Передавайте ключ только по защищённому каналу.</span>
      </div>
      <template #footer>
        <button class="btn primary" :disabled="encBusy" @click="saveEnc()">
          <UiIcon name="check" :size="15" /> {{ encBusy ? 'Сохраняю…' : 'Сохранить' }}</button>
        <button class="btn" @click="encDlg = false">Закрыть</button>
      </template>
    </AppModal>
  </div>
</template>
