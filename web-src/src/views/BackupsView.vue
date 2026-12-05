<script setup lang="ts">
/* ============ Страница «Резервные копии» (старый id 'backups') ============ */
import { ref, onMounted } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, downloadFile } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import { fmtSize, fmtDate } from '../lib/format';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';

interface Backup { id: string; created: string; size: number; sites?: string[]; with_db?: boolean; with_pg?: boolean; with_mail?: boolean }

const loading = ref(true);
const backups = ref<Backup[]>([]);
const route = useRoute();
const router = useRouter();

async function load(): Promise<void> {
  try {
    const d = await api('/api/backups');
    backups.value = d.backups || [];
  } catch (e) {
    backups.value = [];
    toastErr(e);
  }
  loading.value = false;
}

onMounted(() => {
  void load();
  // ссылка с «Обзора»: /backups?create=1 должна сразу открыть диалог
  if (route.query.create === '1') {
    createBackupDlg();
    void router.replace({ path: '/backups' });
  }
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
  creating.value = true;
  try {
    toast('Создаётся резервная копия…');
    const r = await api('/api/backups/create', { method: 'POST', body: { with_db: crtWithDb.value, include_mail: crtMail.value } });
    crtDlg.value = false;
    // сервер уже пишет размер в message — второй раз не добавляем
    toast(r.message || 'готово');
    void load();
  } catch (e) { toastErr(e); }
  creating.value = false;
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
        const r = await api('/api/backups/restore', { method: 'POST', body: { id: b.id } });
        toast(r.message || 'готово');
        void load();
      } catch (e) { toastErr(e); }
      finally { restoring.value = ''; }
    });
}

/* ---------- удаление ---------- */
function delBackup(b: Backup): void {
  confirmDlg('Удалить копию', 'Резервная копия будет удалена навсегда.',
    async () => {
      try {
        const r = await api('/api/backups/delete', { method: 'POST', body: { id: b.id } });
        toast(r.message || 'готово');
        void load();
      } catch (e) { toastErr(e); }
    });
}

/* ---------- скачивание ---------- */
async function dlBackup(b: Backup): Promise<void> {
  try {
    await downloadFile('/api/backup/download?id=' + encodeURIComponent(b.id),
      'backup_' + b.id + '.tar.gz');
  } catch (e) { toastErr(e); }
}
</script>

<template>
  <div v-table>
    <div v-if="loading" class="empty loading">Загрузка…</div>

    <template v-else>
      <div class="toolbar">
        <button class="btn primary" @click="createBackupDlg()">
          <UiIcon name="plus" :size="15" />Создать резервную копию</button>
        <span class="tb-spacer"></span>
        <span class="muted" style="font-size:13px">Копий: {{ backups.length }}</span>
      </div>

      <div class="card" style="padding:6px 10px">
        <div class="twrap">
          <table>
            <thead><tr>
              <th>Дата</th><th>Состав</th><th>Размер</th><th></th>
            </tr></thead>
            <tbody>
              <tr v-for="b in backups" :key="b.id">
                <td class="mono">{{ fmtDate(b.created) }}</td>
                <td>{{ (b.sites || []).join(', ') || '—' }}<template v-if="b.with_db"> + MySQL</template><template v-if="b.with_pg"> + PostgreSQL</template><template v-if="b.with_mail"> + почта</template></td>
                <td>{{ fmtSize(b.size) }}</td>
                <td>
                  <div class="actions-cell">
                    <button class="btn sm" title="Скачать копию" @click="dlBackup(b)">
                      <UiIcon name="down" :size="13" /></button>
                    <button class="btn sm" :disabled="!!restoring" @click="restoreBackup(b)">
                      <span v-if="restoring === b.id" class="spinner" style="width:12px;height:12px"></span>
                      <UiIcon v-else name="refresh" :size="13" /> {{ restoring === b.id ? 'Восстанавливаю…' : 'Восстановить' }}</button>
                    <button class="btn sm icon danger" title="Удалить копию"
                            :disabled="!!restoring" @click="delBackup(b)">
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
  </div>
</template>
