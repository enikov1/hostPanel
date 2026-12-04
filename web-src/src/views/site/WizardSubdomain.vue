<script setup lang="ts">
/* ============ Мастер поддомена ( wizardSubdomain + subCreate ) ============ */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import UiIcon from '../../components/UiIcon.vue';
import AppModal from '../../components/AppModal.vue';
import UiSelect from '../../components/ui/UiSelect.vue';
import { WEBSERVERS } from './siteShared';

const props = defineProps<{ open: boolean; parentId: number; parentDomain: string }>();
const emit = defineEmits<{ close: []; created: [] }>();

const phpVersions = ref<string[]>([]);
const name = ref('');
const ws = ref('nginx');
const php = ref('');
const sslKind = ref('none');
const busy = ref(false);
const stepText = ref('Запускаем задачу…');
const steps = ref<{ key: string; title: string; state: string }[]>([]);
const elapsed = ref(0);
const error = ref('');
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let elapsedTimer: ReturnType<typeof setInterval> | null = null;
let alive = true;

const progressPct = computed(() => {
  if (!busy.value) return 100;
  const done = steps.value.filter((s) => s.state === 'done').length;
  return Math.max(5, Math.round((done / Math.max(1, steps.value.length)) * 100));
});

function stopTimers(): void {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; }
}

async function loadOptions(): Promise<void> {
  let v: string[] = [];
  try { v = Object.keys((await api('/api/php')).versions || {}).sort().reverse(); }
  catch (e) { v = []; }
  phpVersions.value = v;
  php.value = v[0] || '';
}

watch(() => props.open, (v) => {
  if (v) {
    stopTimers();
    busy.value = false; error.value = ''; elapsed.value = 0;
    steps.value = []; stepText.value = 'Запускаем задачу…';
    name.value = ''; ws.value = 'nginx'; sslKind.value = 'none';
    void loadOptions();
  }
});

onBeforeUnmount(() => { alive = false; stopTimers(); });

function fullDomain(): string {
  return (name.value.trim() || '…') + '.' + (props.parentDomain || '');
}

async function create(): Promise<void> {
  if (busy.value) return;
  const sub = name.value.trim();
  if (!sub) { toast('Укажите имя поддомена', 'warn'); return; }
  error.value = '';
  const domain = sub + '.' + (props.parentDomain || '');
  busy.value = true;
  elapsed.value = 0;
  stepText.value = 'Запускаем задачу…';
  steps.value = [];
  elapsedTimer = setInterval(() => { elapsed.value++; }, 1000);
  let jobId = 0;
  try {
    const r = await api('/api/sites/create-bg', { method: 'POST', body: {
      domain, parent: props.parentId, webserver: ws.value,
      php: php.value, ssl_kind: sslKind.value } });
    jobId = Number(r.job_id || 0);
  } catch (e) {
    stopTimers(); busy.value = false;
    error.value = (e as Error).message || String(e);
    toastErr(e);
    return;
  }
  if (!jobId) {
    stopTimers(); busy.value = false;
    error.value = 'Сервер не вернул идентификатор задачи — попробуйте ещё раз.';
    return;
  }
  let failures = 0;
  const tick = async (): Promise<void> => {
    if (!alive || !busy.value) return;
    try {
      const d = await api('/api/jobs/' + jobId);
      failures = 0;
      const j = d.job;
      steps.value = j.steps || [];
      stepText.value = j.message || 'Выполняется…';
      if (j.running) {
        pollTimer = setTimeout(() => { void tick(); }, 700);
        return;
      }
      stopTimers();
      busy.value = false;
      if (!j.ok) {
        error.value = j.error || 'не удалось создать поддомен';
        return;
      }
      toast('поддомен ' + (j.result && j.result.domain || domain) + ' создан');
      emit('created');
      emit('close');
    } catch (e: any) {
      if (!alive || !busy.value) return;
      if (++failures >= 5) {
        stopTimers(); busy.value = false;
        error.value = 'Не удалось получить статус: ' + ((e && e.message) || e);
        return;
      }
      pollTimer = setTimeout(() => { void tick(); }, 1200);
    }
  };
  await tick();
}
</script>

<template>
  <AppModal :open="open" :title="'Новый поддомен' + (parentDomain ? ' для ' + parentDomain : '')"
            :locked="busy" @close="emit('close')">
    <template v-if="busy">
      <div class="row" style="align-items:center;gap:10px;margin:4px 0 10px">
        <span class="spinner"></span>
        <b>{{ stepText }}</b>
        <span class="spacer"></span>
        <span class="faint">{{ elapsed }} с</span>
      </div>
      <div class="progress"><i :style="{ width: progressPct + '%' }"></i></div>
      <div v-for="s in steps" :key="s.key" class="faint"
           style="display:flex;gap:8px;margin-top:8px;font-size:13px">
        <UiIcon v-if="s.state === 'done'" name="check" :size="13" />
        <span v-else-if="s.state === 'current'" class="spinner" style="width:12px;height:12px"></span>
        <span v-else style="width:13px"></span>
        <span :style="s.state === 'current' ? 'color:var(--text);font-weight:600' : ''">{{ s.title }}</span>
      </div>
      <div class="faint" style="font-size:12px;margin-top:10px">Не закрывайте окно — поддомен появится в списке сразу после создания.</div>
    </template>
    <template v-else>
      <div v-if="error" class="notice err"><b>Не удалось создать поддомен.</b><br>{{ error }}</div>
      <div class="notice info">Полное имя поддомена: <b>{{ fullDomain() }}</b>.
        Папка создастся внутри сайта: subdomains/&lt;имя&gt;/public_html. SSL выпускается отдельно.</div>
      <div class="field">
        <label>Имя поддомена (без точки)</label>
        <input v-model="name" type="text" placeholder="например, blog или shop" @keyup.enter="create()">
      </div>
      <div class="field">
        <label>Веб-сервер</label>
        <UiSelect v-model="ws" :options="WEBSERVERS.map(w => ({ value: w[0], label: w[1] }))" />
      </div>
      <div class="field">
        <label>Версия PHP</label>
        <UiSelect v-model="php" :options="phpVersions.map(v => ({ value: v, label: 'PHP ' + v }))" />
      </div>
      <div class="field">
        <label>SSL</label>
        <UiSelect v-model="sslKind"
                  :options="[{ value: 'none', label: 'Без SSL' },
                    { value: 'letsencrypt', label: 'Let\'s Encrypt' },
                    { value: 'selfsigned', label: 'Самоподписанный' }]" />
      </div>
    </template>
    <template #footer>
      <button v-if="!busy" class="btn primary" @click="create()">
        <UiIcon name="check" :size="15" /> {{ error ? 'Повторить' : 'Создать поддомен' }}</button>
      <span v-else class="faint" style="font-size:12.5px">Создаём поддомен…</span>
      <button v-if="!busy" class="btn" @click="emit('close')">Отмена</button>
    </template>
  </AppModal>
</template>
