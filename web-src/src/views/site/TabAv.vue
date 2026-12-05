<script setup lang="ts">
/* Вкладка «Антивирус»: ClamAV-проверка файлов сайта (только чтение). */
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import UiIcon from '../../components/UiIcon.vue';
import PageLoader from '../../components/PageLoader.vue';
import { siteState } from './siteShared';

const st = ref<any>(null);
const loading = ref(true);
const scanning = ref(false);
const job = ref<any>(null);
const result = ref<any>(null);
let timer: ReturnType<typeof setTimeout> | null = null;
let alive = true;

async function loadStatus(): Promise<void> {
  try { st.value = await api('/api/av/status'); }
  catch (e) { toastErr(e); }
  loading.value = false;
}

async function poll(id: number): Promise<void> {
  if (!alive) return;
  try {
    const d = await api('/api/jobs/' + id);
    job.value = d.job;
    if (d.job.running) {
      timer = setTimeout(() => { void poll(id); }, 1000);
      return;
    }
    scanning.value = false;
    if (!d.job.ok) {
      toast(d.job.error || 'проверка не удалась', 'err');
      return;
    }
    result.value = d.job.result;
    toast((d.job.result && d.job.result.infected &&
      d.job.result.infected.length)
      ? 'Найдены подозрительные файлы: ' + d.job.result.infected.length
      : 'Угроз не найдено');
  } catch (e) {
    scanning.value = false;
    toastErr(e);
  }
}

async function scan(): Promise<void> {
  if (!siteState.site || scanning.value) return;
  scanning.value = true;
  result.value = null;
  job.value = null;
  try {
    const r = await api('/api/av/scan', { method: 'POST',
      body: { id: siteState.site.id } });
    await poll(Number(r.job_id));
  } catch (e) {
    scanning.value = false;
    toastErr(e);
  }
}

onMounted(() => { void loadStatus(); });
onBeforeUnmount(() => {
  alive = false;
  if (timer) clearTimeout(timer);
});
</script>

<template>
  <div v-if="siteState.site">
    <div class="card">
      <div class="card-h">
        <span class="card-t">Антивирус файлов</span>
        <span class="card-spacer"></span>
        <span v-if="st && st.installed" class="pill ok"><span class="dot"></span>ClamAV</span>
        <span v-else-if="st" class="pill warn">не установлен</span>
      </div>
      <PageLoader v-if="loading" text="Проверяю ClamAV…" />
      <template v-else>
        <div v-if="st && !st.installed" class="notice warn">
          ClamAV не установлен. Установите его в разделе
          <router-link to="/software">«Установка ПО»</router-link>.
        </div>
        <template v-else>
          <div class="kv" style="margin-bottom:12px">
            <b>Версия</b><span class="mono">{{ st.version || '—' }}</span>
            <b>База сигнатур</b>
            <span>{{ st.db_age_days == null ? '—' : 'обновлена ' + st.db_age_days + ' дн. назад' }}</span>
          </div>
          <div class="notice info">
            Проверяются все файлы папки сайта, включая загруженные через
            файловый менеджер, FTP/SFTP и самим сайтом. Панель ничего не
            удаляет — только показывает путь и сигнатуру.
          </div>
          <button class="btn primary" :disabled="scanning" @click="scan()">
            <span v-if="scanning" class="spinner" style="width:14px;height:14px"></span>
            <UiIcon v-else name="shield" :size="15" />
            {{ scanning ? 'Проверяю файлы…' : 'Проверить сайт' }}</button>
        </template>
      </template>
    </div>

    <div v-if="job && job.running" class="card" style="margin-top:12px">
      <div class="card-h"><span class="card-t">Ход проверки</span></div>
      <div class="progress"><i :style="{ width: '60%' }"></i></div>
      <div class="faint" style="margin-top:8px">{{ job.message || 'Сканирую…' }}</div>
    </div>

    <div v-if="result" class="card" style="margin-top:12px">
      <div class="card-h"><span class="card-t">Результат</span>
        <span class="card-spacer"></span>
        <span class="pill" :class="result.clean ? 'ok' : 'err'">
          {{ result.clean ? 'угроз нет' : 'найдено: ' + result.infected.length }}</span>
      </div>
      <div v-if="result.clean" class="notice ok">
        ClamAV не нашёл вирусов и вредоносных скриптов.
      </div>
      <div v-else class="twrap">
        <table>
          <thead><tr><th>Файл</th><th>Сигнатура</th></tr></thead>
          <tbody>
            <tr v-for="(f, i) in result.infected" :key="i">
              <td class="mono" style="overflow-wrap:anywhere">{{ f.path }}</td>
              <td class="mono">{{ f.signature }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
