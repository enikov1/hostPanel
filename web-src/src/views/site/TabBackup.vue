<script setup lang="ts">
/* Вкладка «Резервные копии» карточки сайта: расписание, хранение, история. */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { api, downloadFile } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import { backupTask, startBackup } from '../../lib/backupTask';
import { cronHuman, fmtSize, fmtDate } from '../../lib/format';
import { siteState } from './siteShared';
import UiIcon from '../../components/UiIcon.vue';
import UiCheckbox from '../../components/ui/UiCheckbox.vue';
import UiSelect from '../../components/ui/UiSelect.vue';

const cfg = reactive({
  enabled: false,
  cron: '0 3 * * *',
  keep: 7,
  remote: 'inherit',
  with_db: true,
});
const remote = ref<any>({});
const backups = ref<any[]>([]);
const dbs = ref<any[]>([]);
const dbKey = ref('');
const downloading = ref('');
const loading = ref(true);
const saving = ref(false);
const err = ref('');

const site = computed(() => siteState.site);
const cronHint = computed(() => cronHuman(cfg.cron) || 'по расписанию');
const remoteTarget = computed(() => {
  if (!remote.value?.enabled) return '';
  return remote.value.s3_bucket || remote.value.host || 'хранилище';
});
const dbOptions = computed(() => {
  const out: Array<{ value: string; label: string; disabled?: boolean }> = [
    { value: '', label: 'Не использовать базу' },
  ];
  for (const d of dbs.value) {
    const eng = d.engine === 'pg' ? 'PostgreSQL' : 'MySQL';
    let label = d.name + ' (' + eng + ')';
    if (d.missing) label += ' — не найдена в СУБД';
    else if (d.owner) label += ' — уже у сайта ' + d.owner;
    out.push({ value: d.key, label, disabled: !!d.owner });
  }
  return out;
});
const dbMissing = computed(() =>
  !!dbKey.value && dbs.value.some((d) => d.key === dbKey.value && d.missing));

function dbNames(b: any): string {
  const names = (b.dbs || []).map((x: string) =>
    String(x).split(':').slice(-1)[0]).filter(Boolean);
  return names.length ? names.join(', ') : 'БД';
}

async function load(): Promise<void> {
  if (!site.value) return;
  loading.value = true;
  err.value = '';
  try {
    const d = await api('/api/site/' + site.value.id + '/backup');
    const b = d.backup || {};
    cfg.enabled = !!b.enabled;
    cfg.cron = b.cron || '0 3 * * *';
    cfg.keep = Number(b.keep) || 7;
    cfg.remote = b.remote || 'inherit';
    dbKey.value = d.db_key || '';
    dbs.value = d.dbs || [];
    cfg.with_db = !!dbKey.value && b.with_db !== false;
    remote.value = d.remote || {};
    backups.value = d.backups || [];
  } catch (e) {
    err.value = (e as Error).message || String(e);
    toastErr(e);
  } finally {
    loading.value = false;
  }
}

async function save(): Promise<boolean> {
  if (!site.value || saving.value) return false;
  saving.value = true;
  try {
    const r = await api('/api/site/' + site.value.id + '/backup/save', {
      method: 'POST', body: {
        backup: {
          enabled: cfg.enabled, cron: cfg.cron.trim(),
          keep: Number(cfg.keep) || 7, remote: cfg.remote,
          with_db: cfg.with_db,
        },
        db_key: dbKey.value,
      } });
    toast(r.message || 'настройки бэкапа сохранены');
    await load();
    return true;
  } catch (e) {
    toastErr(e);
    return false;
  } finally {
    saving.value = false;
  }
}

async function createNow(): Promise<void> {
  if (!site.value || backupTask.running) return;
  // сначала сохраняем расписание/хранение, чтобы копия шла с ними
  if (!(await save())) return;
  await startBackup({ site_ids: [site.value.id] });
}

async function downloadBackup(b: any): Promise<void> {
  if (downloading.value) return;
  downloading.value = b.id;
  try {
    await downloadFile('/api/backup/download?id=' + encodeURIComponent(b.id),
      'backup-' + b.id + '.tar.gz');
  } catch (e) {
    toastErr(e);
  } finally {
    downloading.value = '';
  }
}

watch(dbKey, (v) => {
  if (!v) cfg.with_db = false;
});

function backupTarget(b: any): string {
  if (b.remote === 'ok') return 'удалённо: ' + (b.remote_target || 'хранилище');
  if (b.remote) return 'локально (не загружено)';
  return 'локально';
}

onMounted(() => {
  void load();
  window.addEventListener('hp-backup-done', load);
});
onBeforeUnmount(() => {
  window.removeEventListener('hp-backup-done', load);
});
</script>

<template>
  <div>
    <div v-if="loading" class="empty loading">Загрузка настроек бэкапа…</div>
    <div v-else-if="err" class="empty">
      {{ err }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <template v-else>
      <div class="card" style="margin-bottom:12px">
        <div class="card-h">
          <span class="card-t">Резервные копии сайта</span>
          <span class="pill" :class="cfg.enabled ? 'ok' : 'gray'" style="margin-left:auto">
            {{ cfg.enabled ? 'по расписанию' : 'выключено' }}</span>
        </div>
        <div class="faint" style="font-size:12px;margin-bottom:10px">
          Копии создаются в фоне (виджет слева снизу). В архиве — файлы сайта,
          дамп привязанной базы (если включён) и state панели.
        </div>

        <UiCheckbox v-model="cfg.enabled" style="margin:6px 0">
          <span style="margin-left:2px"><b>Создавать копии по расписанию</b></span>
        </UiCheckbox>

        <div class="row">
          <div class="field" style="flex:1;margin:0">
            <label>Расписание (cron)</label>
            <input v-model="cfg.cron" class="mono" placeholder="0 3 * * *">
            <div class="faint" style="font-size:11.5px;margin-top:4px">{{ cronHint }}</div>
          </div>
          <div class="field" style="width:170px;margin:0">
            <label>Хранить копий</label>
            <input v-model.number="cfg.keep" type="number" min="1" max="100">
          </div>
        </div>

        <div class="field" style="margin-top:10px">
          <label>Где хранить</label>
          <UiSelect v-model="cfg.remote" :options="[
            { value: 'inherit', label: 'Как в общих настройках' },
            { value: 'local', label: 'Только на этом сервере' },
            { value: 'remote', label: 'Загружать в удалённое хранилище' },
          ]" />
          <div class="faint" style="font-size:11.5px;margin-top:4px">
            <template v-if="remote.enabled">Удалённое хранилище настроено:
              <b>{{ remoteTarget }}</b></template>
            <template v-else>Удалённое хранилище не настроено — копии останутся
              локально. Настроить можно в разделе «Резервные копии».</template>
          </div>
          <div v-if="cfg.remote === 'remote' && !remote.enabled" class="notice warn" style="margin-top:8px">
            Выбрано удалённое хранение, но оно не настроено. Копия будет локальной,
            в списке появится честный статус «локально (не загружено)».
          </div>
        </div>

        <div class="field" style="margin-top:12px">
          <label>База данных сайта</label>
          <UiSelect v-model="dbKey" :options="dbOptions" />
          <div class="faint" style="font-size:11.5px;margin-top:4px">
            Именно эта база попадает в дамп копии сайта. Привязка сохраняется
            в карточке сайта; одну базу нельзя привязать к двум сайтам.
          </div>
          <div v-if="dbMissing" class="notice warn" style="margin-top:8px">
            Привязанная база не найдена в СУБД. Выберите другую базу или
            «Не использовать базу».
          </div>
        </div>

        <UiCheckbox v-model="cfg.with_db" :disabled="!dbKey" style="margin-top:10px">
          Включать дамп привязанной базы данных
        </UiCheckbox>
        <div v-if="!dbKey" class="faint" style="font-size:11.5px;margin-top:4px">
          База не привязана — копия будет только с файлами сайта.
        </div>

        <div class="row" style="margin-top:12px;align-items:center;gap:8px">
          <button class="btn primary" :disabled="saving" @click="save()">
            <UiIcon name="check" :size="14" />
            {{ saving ? 'Сохраняю…' : 'Сохранить расписание' }}</button>
          <button class="btn" :disabled="backupTask.running || saving" @click="createNow()">
            <UiIcon name="archive" :size="14" />
            {{ backupTask.running ? 'Копия создаётся…' : 'Создать сейчас' }}</button>
          <span class="faint" style="font-size:11.5px">
            Кнопка «Сохранить» в шапке карточки к бэкапам не относится.</span>
        </div>
      </div>

      <div class="card" style="padding:6px 10px">
        <div class="card-h" style="padding:8px 4px 4px">
          <span class="card-t">Последние копии сайта</span>
          <span class="card-spacer"></span>
          <button class="btn sm" :disabled="backupTask.running || saving"
                  @click="createNow()">
            <UiIcon name="plus" :size="13" /> Создать копию</button>
        </div>
        <div class="twrap">
          <table>
            <thead><tr>
              <th>Дата</th><th>Размер</th><th>Состав</th><th>Хранилище</th><th></th>
            </tr></thead>
            <tbody>
              <tr v-for="b in backups" :key="b.id">
                <td class="mono">{{ fmtDate(b.created) }}</td>
                <td>{{ fmtSize(b.size) }}</td>
                <td class="muted">
                  файлы сайта
                  <template v-if="b.with_db || b.with_pg"> + БД: {{ dbNames(b) }}</template>
                  <template v-else-if="(b.dbs || []).length"> · дамп БД не создан</template>
                </td>
                <td>
                  <span class="pill" :class="b.remote === 'ok' ? 'ok' : (b.remote ? 'warn' : 'gray')">
                    {{ backupTarget(b) }}</span>
                </td>
                <td><div class="actions-cell">
                  <button class="btn sm" :disabled="!!downloading"
                          title="Скачать архив"
                          @click="downloadBackup(b)">
                    <span v-if="downloading === b.id" class="spinner"
                          style="width:12px;height:12px"></span>
                    <UiIcon v-else name="down" :size="13" />
                  </button>
                </div></td>
              </tr>
            </tbody>
          </table>
          <div v-if="!backups.length" class="empty">
            Копий этого сайта пока нет — создайте первую.
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
