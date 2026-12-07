<script setup lang="ts">
/* ============ Вкладка «PHP и FPM» карточки сайта ============
   Модули: включённые в PHP (из php -m, с пилюлей) + доступные в apt.
   Кнопка установки появляется только при выборе новых модулей.
   Пул FPM: человеческие подписи и пояснения к каждому параметру. */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import UiIcon from '../../components/UiIcon.vue';
import UiSelect from '../../components/ui/UiSelect.vue';
import UiCheckbox from '../../components/ui/UiCheckbox.vue';
import { siteState } from './siteShared';

const router = useRouter();

const installedSet = ref<Set<string>>(new Set());
const aptAvailable = ref<string[]>([]);
const selectedNew = ref<string[]>([]);
const installing = ref(false);
const installLog = ref<string[]>([]);

const PM_MODES: Record<string, string> = {
  dynamic: 'Процессы создаются и убираются под нагрузкой — подходит большинству сайтов (рекомендуется).',
  static: 'Постоянно держать заданное число процессов. Стабильная скорость на мощных серверах с ровным трафиком.',
  ondemand: 'Процесс запускается только при обращении. Экономно для редко посещаемых сайтов.',
};

/* Счётчик запросов модулей: при быстрой смене версии PHP устаревший
   ответ не должен перетирать список свежей версии. */
let modulesGen = 0;

async function loadModules(version: string): Promise<void> {
  if (!version) return;
  const gen = ++modulesGen;
  try {
    const p = await api('/api/php');
    const list = ((p.versions || {})[version] || []) as string[];
    if (gen !== modulesGen) return;
    siteState.modAvail = list;
  } catch (e) { /* тихо */ }
  try {
    const m = await api('/api/php/modules?version=' + encodeURIComponent(version));
    if (gen !== modulesGen) return;
    installedSet.value = new Set<string>(m.installed || []);
    aptAvailable.value = (m.available || []) as string[];
  } catch (e) { /* тихо */ }
}

/* смена версии PHP — список модулей обновляется, галочки сбрасываются
   (как stPhpChanged в оригинале); сброс — ДО await, чтобы на время
   загрузки не остались отмеченными модули чужой версии */
let phpWatchFirst = true;
watch(() => siteState.f_php, async (v) => {
  if (phpWatchFirst) {
    // первый запуск при открытии вкладки: НЕ очищаем сохранённые модули —
    // иначе обычное «Сохранить» записывало пустой список
    phpWatchFirst = false;
    await loadModules(v);
    return;
  }
  selectedNew.value = [];
  installLog.value = [];
  siteState.f_php_modules = [];
  await loadModules(v); // внутри — свой gen-счётчик против гонки версий
}, { immediate: true });

/** Доступные в apt пакеты, ещё не установленные (без префикса phpX.Y-). */
const newModules = computed(() => {
  const prefix = 'php' + siteState.f_php + '-';
  return aptAvailable.value
    .filter((p: string) => !installedSet.value.has(p))
    .map((p: string) => p.startsWith(prefix) ? p.slice(prefix.length) : p)
    .filter((m) => m && !siteState.modAvail.includes(m));
});

const newSelectedCount = computed(() =>
  selectedNew.value.length);

function toggleNew(m: string, checked: boolean): void {
  const i = selectedNew.value.indexOf(m);
  if (checked && i < 0) selectedNew.value.push(m);
  if (!checked && i >= 0) selectedNew.value.splice(i, 1);
}

/* Опрос фоновой задачи: после размонтирования вкладки цикл останавливается. */
let phpUnmounted = false;
onBeforeUnmount(() => { phpUnmounted = true; });

async function pollTask(): Promise<void> {
  for (let i = 0; i < 150; i++) {
    if (phpUnmounted) return;
    try {
      const t = await api('/api/packages/task');
      if (!t.running) return;
    } catch (e) { return; }
    if (phpUnmounted) return;
    await new Promise((r) => setTimeout(r, 2000));
  }
}

async function installSelected(): Promise<void> {
  const version = siteState.f_php;
  if (!version || !selectedNew.value.length || installing.value) return;
  installing.value = true;
  installLog.value = [];
  let failed = 0;
  const mods = [...selectedNew.value];
  for (const m of mods) {
    installLog.value.push('php' + version + '-' + m + ' — запускаю установку…');
    try {
      await api('/api/php/install_module', {
        method: 'POST', body: { version, module: m },
      });
      await pollTask();
      // проверяем фактическую установку: apt-задача могла упасть, а
      // «running» всё равно станет false
      const chk = await api('/api/php/modules?version=' +
        encodeURIComponent(version)).catch(() => null);
      if (chk && !(chk.installed || []).includes(m)) {
        throw new Error('модуль не появился в PHP — смотрите журнал операций');
      }
      installLog.value.push('php' + version + '-' + m + ' — установлен');
      toast('Модуль php' + version + '-' + m + ' установлен');
    } catch (e: any) {
      failed++;
      installLog.value.push('php' + version + '-' + m + ' — ОШИБКА: ' +
        (e.message || String(e)).slice(0, 120));
      toastErr(e);
    }
  }
  selectedNew.value = [];
  await loadModules(version);
  installing.value = false;
  if (failed) toast('Установлено не всё: ошибок — ' + failed +
    '. Отметьте успешно установленные модули и нажмите «Сохранить»', 'err');
  else toast('Готово. Отметьте модули для сайта и нажмите «Сохранить»');
}

/* подбор лимитов FPM под сервер */
async function stFpmReco(): Promise<void> {
  const s = siteState.site;
  if (!s) return;
  try {
    const r = await api('/api/site/' + s.id + '/fpm_reco');
    siteState.f_fpm.max_children = r.max_children;
    siteState.f_fpm.start_servers = r.start_servers;
    siteState.fpmReco = 'Рекомендация: max_children ' + r.max_children;
    toast('Рекомендация: max_children = ' + r.max_children + ' (' + r.note + ')');
  } catch (e) { toastErr(e); }
}
</script>

<template>
  <div v-if="siteState.site">
    <div class="field">
      <label>Версия PHP</label>
      <UiSelect v-model="siteState.f_php"
                :options="siteState.phpVersions.map(v => ({ value: v, label: 'PHP ' + v }))" />
      <div class="faint" style="font-size:11.5px;margin-top:4px">
        В списке — только реально установленные FPM-версии.
        <router-link to="/software">Установить ещё версию PHP →</router-link>
      </div>
    </div>

    <div class="g-title">Модули PHP (для версии {{ siteState.f_php || '—' }})</div>
    <div class="faint" style="font-size:12px;margin:0 0 8px">
      Галочки отмечают, какие модули доступны сайту. Модули, уже включённые
      в PHP, помечены зелёным — их отключать здесь не нужно.
    </div>
    <div style="max-height:220px;overflow:auto;border:1px solid var(--border);border-radius:10px;padding:10px">
      <UiCheckbox v-for="m in siteState.modAvail" :key="'en-' + m" style="margin:4px 0"
                  :model-value="true" :disabled="true">
        {{ m }} <span class="pill ok" style="margin-left:6px">включён</span>
        <span v-if="siteState.moduleNames[m]" class="faint">— {{ siteState.moduleNames[m] }}</span>
      </UiCheckbox>
      <UiCheckbox v-for="m in newModules" :key="'new-' + m" style="margin:4px 0"
                  :model-value="selectedNew.includes(m)" :disabled="installing"
                  @update:model-value="(v) => toggleNew(m, v)">
        {{ m }} <span class="pill gray" style="margin-left:6px">не установлен</span>
        <span v-if="siteState.moduleNames[m]" class="faint">— {{ siteState.moduleNames[m] }}</span>
      </UiCheckbox>
      <div v-if="!siteState.modAvail.length && !newModules.length" class="empty">
        Список модулей недоступен
      </div>
    </div>

    <!-- установка появляется только при выборе новых модулей -->
    <div v-if="newSelectedCount > 0 || installing || installLog.length"
         class="card" style="margin:10px 0 0;padding:10px 14px">
      <div v-if="installing" class="notice info" style="margin:0 0 8px">
        Устанавливаю модули — не закрывайте страницу. Обычно 1–2 модуля занимают около минуты.
      </div>
      <div v-if="installLog.length" class="logbox" style="max-height:140px">{{ installLog.join('\n') }}</div>
      <div v-if="newSelectedCount > 0 && !installing" class="row"
           style="margin:8px 0 0;align-items:center;gap:10px">
        <span>Выбрано новых модулей: <b>{{ newSelectedCount }}</b></span>
        <button class="btn primary sm" @click="installSelected()">
          <UiIcon name="down" :size="14" /> Установить через apt</button>
        <button class="btn sm" @click="selectedNew = []">Отменить выбор</button>
      </div>
    </div>
    <div v-else class="faint" style="font-size:11.5px;margin-top:8px">
      Нужен модуль, которого нет в списке? Отметьте его ниже списка «не установлен» — и появится кнопка установки.
    </div>

    <div class="g-title">Настройки пула PHP-FPM</div>
    <div class="faint" style="font-size:12px;margin:0 0 8px">
      Пул — это «рабочие» процессы PHP, которые обрабатывают запросы к сайту.
    </div>
    <div class="row">
      <div class="field" style="flex:1">
        <label>Режим работы</label>
        <UiSelect v-model="siteState.f_fpm.pm"
                  :options="['dynamic', 'static', 'ondemand'].map(m => ({ value: m, label: m }))" />
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          {{ PM_MODES[siteState.f_fpm.pm] || '' }}
        </div>
      </div>
      <div class="field" style="flex:1">
        <label>Максимум процессов (max_children)</label>
        <input v-model.number="siteState.f_fpm.max_children" type="number">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Сколько запросов к PHP сайт обрабатывает одновременно. Больше — быстрее
          под нагрузкой, но выше расход памяти.
        </div>
      </div>
      <div class="field" style="flex:1">
        <label>Стартовых процессов (start_servers)</label>
        <input v-model.number="siteState.f_fpm.start_servers" type="number">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Сколько процессов держать готовыми сразу (используется в режиме dynamic).
        </div>
      </div>
    </div>
    <div class="row" style="margin-top:8px;align-items:center">
      <button class="btn sm" @click="stFpmReco()">
        <UiIcon name="zap" :size="14" /> Подобрать под сервер</button>
      <span class="faint" style="font-size:11.5px">{{ siteState.fpmReco }}</span>
    </div>

    <div class="g-title">Изоляция сайта</div>
    <UiCheckbox v-model="siteState.f_isolation">
      Ограничить PHP папкой сайта (open_basedir)
    </UiCheckbox>
    <div class="faint" style="font-size:11.5px;margin-top:4px">
      PHP не сможет читать файлы соседних сайтов в /var/www. Включайте,
      если сайту не нужны общие файлы вне его папки; после сохранения
      пул PHP-FPM перезапустится.
    </div>
  </div>
</template>
