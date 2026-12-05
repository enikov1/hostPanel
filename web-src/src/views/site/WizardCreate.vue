<script setup lang="ts">
/* ============ Мастер создания сайта ( wizardSite + wizardCreate ) ============ */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import UiIcon from '../../components/UiIcon.vue';
import AppModal from '../../components/AppModal.vue';
import CredRow from '../../components/CredRow.vue';
import UiSelect from '../../components/ui/UiSelect.vue';
import UiCheckbox from '../../components/ui/UiCheckbox.vue';
import { WEBSERVERS, openSiteUrl } from './siteShared';

const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ close: []; created: [siteId: number, domain: string] }>();

const router = useRouter();

/* данные для формы */
const phpVersions = ref<string[]>([]);
const engines = ref<any[]>([]);
const ipRows = ref<any[]>([]);
const defaultIp = ref('');

/* поля формы */
const domain = ref('');
const www = ref(false);
const siteIp = ref('');
const ws = ref('nginx');
const php = ref('');
const nodeV = ref('20');
const nodeP = ref(3000);
const nodeS = ref('app.js');
const sslKind = ref('none');
const email = ref('');
const createDb = ref(true);
const dbEng = ref('');

/* создание в фоне: прогресс и ошибки */
interface JobStep { key: string; title: string; state: string }
interface CreateJob {
  id: number; running: boolean; ok: boolean | null; step: number;
  steps: JobStep[]; message: string; error: string; result: any; elapsed: number;
}
const creating = ref(false);
const createJob = ref<CreateJob | null>(null);
const createError = ref('');
const elapsed = ref(0);
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let elapsedTimer: ReturnType<typeof setInterval> | null = null;
let createGen = 0;
let alive = true;

const createdOpen = ref(false);
const createdDomain = ref('');
const createdSiteId = ref(0);
const createdDb = ref<any | null>(null);
const createdWarnings = ref<string[]>([]);
const createdHttps = ref(false);

const phpBlock = computed(() => ws.value === 'nginx' || ws.value === 'nginx+apache' || ws.value === 'apache');
const nodeBlock = computed(() => ws.value === 'nginx+node');
const engBlock = computed(() => createDb.value && engines.value.length > 1);

/** Варианты IP для привязки сайта (listen nginx). */
const ipOptions = computed(() => {
  const opts = [{ value: '', label: 'Все адреса сервера (без привязки)' }];
  for (const r of ipRows.value) {
    const marks: string[] = [];
    if (r.default) marks.push('по умолчанию');
    if (r.nat) marks.push('NAT');
    if (r.role === 'dedicated') marks.push('выделенный');
    opts.push({
      value: String(r.ip),
      label: String(r.ip) + (marks.length ? ' — ' + marks.join(', ') : ''),
    });
  }
  return opts;
});

const progressPct = computed(() => {
  const j = createJob.value;
  if (!j) return 5;
  if (!j.running) return 100;
  if (!j.steps.length) return 5;
  return Math.max(5, Math.round((j.step / j.steps.length) * 100));
});
const currentStepText = computed(() => {
  const j = createJob.value;
  if (!j) return 'Запускаем задачу…';
  return j.message || 'Выполняется…';
});

async function loadOptions(): Promise<void> {
  let vers: Record<string, string[]> = {}, eng: any[] = [], ipd: any = null;
  try {
    const res = await Promise.all([
      api('/api/php').catch(() => ({ versions: {} })),
      api('/api/db').then((x: any) => x.engines || []).catch(() => []),
      api('/api/ips').catch(() => null)]);
    vers = res[0].versions || {}; eng = res[1]; ipd = res[2];
  } catch (e) { vers = {}; eng = []; ipd = null; }
  phpVersions.value = Object.keys(vers).sort().reverse();
  engines.value = (eng || []).filter((e) => e.available);
  php.value = phpVersions.value[0] || '';
  dbEng.value = engines.value[0] ? engines.value[0].id : 'mysql';
  ipRows.value = (ipd && ipd.ips) || [];
  defaultIp.value = (ipd && ipd.default) || '';
  siteIp.value = defaultIp.value;
}

function stopTimers(): void {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; }
}

function resetForm(): void {
  stopTimers();
  createGen++;
  creating.value = false;
  createJob.value = null;
  createError.value = '';
  elapsed.value = 0;
  domain.value = ''; www.value = false; ws.value = 'nginx';
  siteIp.value = defaultIp.value;
  sslKind.value = 'none'; email.value = ''; createDb.value = true;
  nodeV.value = '20'; nodeP.value = 3000; nodeS.value = 'app.js';
  createdOpen.value = false;
  createdWarnings.value = [];
  createdHttps.value = false;
  void loadOptions();
}

function createFailed(message: string): void {
  stopTimers();
  creating.value = false;
  createError.value = message || 'не удалось создать сайт';
}

/** Поллинг фоновой задачи: шаги и итог приходят с сервера. */
async function pollJob(jobId: number, gen: number): Promise<void> {
  let failures = 0;
  const tick = async (): Promise<void> => {
    if (!alive || gen !== createGen || !creating.value) return;
    try {
      const d = await api('/api/jobs/' + jobId);
      if (!alive || gen !== createGen) return;
      failures = 0;
      const j = d.job as CreateJob;
      createJob.value = j;
      if (j.running) {
        pollTimer = setTimeout(() => { void tick(); }, 700);
        return;
      }
      stopTimers();
      creating.value = false;
      if (!j.ok) {
        createError.value = j.error || 'не удалось создать сайт';
        return;
      }
      const r = j.result || {};
      createdDomain.value = r.domain || domain.value.trim();
      createdSiteId.value = r.site_id || 0;
      createdDb.value = r.db || null;
      createdWarnings.value = Array.isArray(r.warnings) ? r.warnings : [];
      createdHttps.value = sslKind.value !== 'none' &&
        !createdWarnings.value.some((w) => /SSL/i.test(w));
      createdOpen.value = true;
      emit('created', createdSiteId.value, createdDomain.value);
    } catch (e: any) {
      if (!alive || gen !== createGen || !creating.value) return;
      // 404 = задача потерялась (маловероятно), сетевые сбои — повторяем
      if (e && e.message && /не найдена/.test(e.message)) {
        createFailed('Задача создания сайта не найдена — обновите страницу и проверьте список сайтов.');
        return;
      }
      if (++failures >= 5) {
        createFailed('Не удалось получить статус создания: ' + ((e && e.message) || e));
        return;
      }
      pollTimer = setTimeout(() => { void tick(); }, 1200);
    }
  };
  await tick();
}

async function create(): Promise<void> {
  if (creating.value) return;
  const dom = domain.value.trim();
  if (!dom) {
    createError.value = 'Укажите домен сайта — например, mysite.ru';
    return;
  }
  createError.value = '';
  const body = {
    domain: dom,
    webserver: ws.value,
    www: www.value,
    ip: siteIp.value,
    php: php.value,
    ssl_kind: sslKind.value,
    email: email.value,
    create_db: createDb.value,
    db_engine: dbEng.value || (engines.value[0] ? engines.value[0].id : 'mysql'),
    node_version: nodeV.value,
    node_port: Number(nodeP.value) || 3000,
    node_script: nodeS.value,
  };
  const gen = ++createGen;
  creating.value = true;
  createJob.value = null;
  elapsed.value = 0;
  elapsedTimer = setInterval(() => { elapsed.value++; }, 1000);
  let r: any;
  try {
    r = await api('/api/sites/create-bg', { method: 'POST', body });
  } catch (e) {
    if (gen !== createGen) return;
    creating.value = false;
    stopTimers();
    createError.value = (e as Error).message || String(e);
    toastErr(e);
    return;
  }
  if (!r || !r.job_id) {
    createFailed('Сервер не вернул идентификатор задачи — попробуйте ещё раз.');
    return;
  }
  await pollJob(Number(r.job_id), gen);
}

function closeCreated(): void {
  createdOpen.value = false;
  emit('close');
}

watch(() => props.open, (v) => { if (v) resetForm(); });
onBeforeUnmount(() => { alive = false; stopTimers(); });
</script>

<template>
  <AppModal :open="open && !createdOpen" title="Новый сайт" wide
            :locked="creating" @close="emit('close')">
    <!-- пока создаётся — только прогресс, без полей (их нельзя менять) -->
    <template v-if="creating">
      <div class="create-progress">
        <div class="cp-head">
          <span class="cp-spin"></span>
          <b>{{ currentStepText }}</b>
          <span class="spacer"></span>
          <span class="faint">{{ elapsed }} с</span>
        </div>
        <div class="progress"><i :style="{ width: progressPct + '%' }"></i></div>
        <div class="cp-steps">
          <div v-for="s in (createJob ? createJob.steps : [])" :key="s.key"
               class="cp-step" :class="s.state">
            <span class="cp-ico">
              <UiIcon v-if="s.state === 'done'" name="check" :size="13" />
              <span v-else-if="s.state === 'current'" class="cp-dot"></span>
              <span v-else class="cp-dot pending"></span>
            </span>
            <span>{{ s.title }}</span>
          </div>
        </div>
        <div class="faint" style="font-size:12px;margin-top:10px">
          Обычно создание занимает 5–30 секунд. Если выбран Let’s Encrypt —
          до минуты (проверка домена). Не закрывайте окно: сайт появится
          в списке сразу после завершения.
        </div>
      </div>
    </template>

    <template v-else>
      <div v-if="createError" class="notice err" style="margin-bottom:12px">
        <b>Не удалось создать сайт.</b><br>{{ createError }}
      </div>
      <div class="field">
        <label>Домен (адрес сайта)</label>
        <input v-model="domain" type="text" placeholder="например, mysite.ru" autofocus
               @keydown.enter.prevent="create()">
      </div>
      <UiCheckbox v-model="www"> Обслуживать также адрес с www
        (www.домен войдёт в server_name и в сертификат SSL)</UiCheckbox>
      <div class="field">
        <label>IP-адрес сайта</label>
        <UiSelect v-model="siteIp" :options="ipOptions" />
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          К какому адресу сервера привязать сайт (listen nginx). По умолчанию —
          адрес из раздела «IP-адреса»; для NAT-адреса привязка не создаётся.
        </div>
      </div>
      <div class="field">
        <label>На чём работает сайт</label>
        <UiSelect v-model="ws" :options="WEBSERVERS.map(w => ({ value: w[0], label: w[1] }))" />
        <div class="faint" style="font-size:11.5px;margin-top:4px">Если не знаете, что выбрать — оставьте как есть.</div>
      </div>
      <div v-if="phpBlock" class="field">
        <label>Версия PHP</label>
        <UiSelect v-model="php" :options="phpVersions.map(v => ({ value: v, label: 'PHP ' + v }))" />
      </div>
      <div v-if="nodeBlock">
        <div class="row">
          <div class="field" style="flex:1"><label>Версия Node.js</label>
            <UiSelect v-model="nodeV"
                      :options="[{ value: '20', label: '20' }, { value: '18', label: '18' }, { value: '22', label: '22' }]" /></div>
          <div class="field" style="flex:1"><label>Порт приложения</label>
            <input v-model.number="nodeP" type="number"></div>
          <div class="field" style="flex:1"><label>Файл запуска</label>
            <input v-model="nodeS" type="text"></div>
        </div>
      </div>
      <div class="field">
        <label>Защита соединения (SSL)</label>
        <UiSelect v-model="sslKind"
                  :options="[{ value: 'none', label: 'Пока без SSL — можно включить позже' },
                    { value: 'letsencrypt', label: 'Бесплатный сертификат Let\'s Encrypt (нужен работающий домен)' },
                    { value: 'selfsigned', label: 'Самоподписанный (для тестов)' }]" />
      </div>
      <div v-if="sslKind === 'letsencrypt'" class="field">
        <label>E-mail для сертификата</label>
        <input v-model="email" type="email" placeholder="admin@example.ru">
      </div>
      <UiCheckbox v-model="createDb">
        Создать базу данных (нужна для WordPress, магазинов и т.п.)</UiCheckbox>
      <div v-if="engBlock" class="field">
        <label>Тип базы</label>
        <UiSelect v-model="dbEng" :options="engines.map(e => ({ value: e.id, label: e.name }))" />
        <div class="faint" style="font-size:11.5px;margin-top:4px">MariaDB подходит большинству сайтов (WordPress, Opencart); PostgreSQL — если приложение требует именно её.</div>
      </div>
      <div class="notice info">Всё остальное — папка сайта, настройки веб-сервера — создастся автоматически.</div>
    </template>

    <template #footer>
      <button v-if="!creating" class="btn primary" @click="create()">
        <UiIcon name="check" :size="15" /> {{ createError ? 'Повторить' : 'Создать сайт' }}</button>
      <span v-else class="faint" style="font-size:12.5px">Создаём сайт — это может занять до минуты…</span>
      <button v-if="!creating" class="btn" @click="emit('close')">Отмена</button>
    </template>
  </AppModal>

  <!-- сайт создан -->
  <AppModal :open="createdOpen" :title="'Сайт «' + createdDomain + '» создан'" wide
            @close="closeCreated">
    <div class="notice ok">Сайт готов и уже работает. Что можно сделать дальше:</div>
    <div v-for="(w, i) in createdWarnings" :key="i" class="notice warn"
         style="margin-top:8px">{{ w }}</div>
    <template v-if="createdDb">
      <div class="notice ok" style="margin-top:8px">Вместе с сайтом создана база данных — сохраните реквизиты:</div>
      <CredRow k="СУБД" :v="createdDb.engine === 'pg' ? 'PostgreSQL' : 'MariaDB / MySQL'" />
      <CredRow k="Название базы" :v="String(createdDb.name)" />
      <CredRow k="Пользователь" :v="String(createdDb.user)" />
      <CredRow k="Пароль" :v="String(createdDb.password)" />
      <div class="faint" style="font-size:12px;margin:4px 0 10px">Сервер (хост): <b class="mono">localhost</b></div>
    </template>
    <div class="kv" style="margin:8px 0 4px">
      <b>Файлы сайта</b><span>раздел «Файловый менеджер» — загрузите туда файлы вашего сайта</span>
      <b>Защита (SSL)</b><span>в настройках сайта включите бесплатный сертификат — тогда сайт будет открываться по https://</span>
      <b>Домен</b><span>настройте у регистратора A-запись домена на IP этого сервера</span>
    </div>
    <template #footer>
      <button class="btn primary" @click="closeCreated(); openSiteUrl(createdDomain, createdHttps)">
        <UiIcon name="ext" :size="15" /> Открыть сайт</button>
      <button class="btn" @click="closeCreated(); router.push('/files')">Загрузить файлы</button>
      <button v-if="createdSiteId" class="btn"
              @click="closeCreated(); router.push('/sites/' + createdSiteId)">Настройки сайта</button>
      <button class="btn" @click="closeCreated()">Готово</button>
    </template>
  </AppModal>
</template>

<style scoped>
.create-progress { padding: 6px 0 2px; }
.cp-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.cp-spin {
  width: 16px; height: 16px; flex-shrink: 0; border-radius: 50%;
  border: 2px solid var(--border); border-top-color: var(--primary);
  animation: cp-rotate .8s linear infinite;
}
@keyframes cp-rotate { to { transform: rotate(360deg); } }
.cp-steps { margin-top: 14px; display: flex; flex-direction: column; gap: 8px; }
.cp-step { display: flex; align-items: center; gap: 9px; font-size: 13.5px; color: var(--muted); }
.cp-step.current { color: var(--text); font-weight: 600; }
.cp-step.done { color: var(--muted); }
.cp-step.error { color: var(--err); font-weight: 600; }
.cp-ico { width: 16px; display: inline-flex; justify-content: center; }
.cp-dot {
  width: 8px; height: 8px; border-radius: 50%; background: var(--primary);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--primary) 18%, transparent);
}
.cp-dot.pending { background: var(--border); box-shadow: none; }
</style>
