<script setup lang="ts">
/* ============ Карточка сайта: отдельная страница /sites/:id ============
   Слева — сгруппированная навигация по вкладкам, справа — содержимое.
   Вкладки сохраняются в query ?tab=, «Сохранить» собирает поля всех
   вкладок (как раньше). */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { me } from '../stores';
import UiIcon from '../components/UiIcon.vue';
import IpBadge from '../components/IpBadge.vue';
import TabOverview from './site/TabOverview.vue';
import TabEngine from './site/TabEngine.vue';
import TabPhp from './site/TabPhp.vue';
import TabNode from './site/TabNode.vue';
import TabSsl from './site/TabSsl.vue';
import TabSecurity from './site/TabSecurity.vue';
import TabExtras from './site/TabExtras.vue';
import TabConf from './site/TabConf.vue';
import TabStats from './site/TabStats.vue';
import TabLoad from './site/TabLoad.vue';
import TabHealth from './site/TabHealth.vue';
import TabAv from './site/TabAv.vue';
import TabLogs from './site/TabLogs.vue';
import TabBackup from './site/TabBackup.vue';
import {
  fillSiteState, buildSaveBody, siteState, sslActive, type Site,
} from './site/siteShared';

const route = useRoute();
const router = useRouter();

const loaded = ref(false);
const loadErr = ref('');

interface SiteTab {
  id: string;
  t: string;
  d: string;
  ic: string;
  g: string;
  expert?: boolean;
}

const TABS: SiteTab[] = [
  { id: 'main', t: 'Основное', d: 'Домен, IP, CDN и статус', ic: 'gear', g: 'Основное' },
  { id: 'engine', t: 'Движок', d: 'CMS и автодвижки', ic: 'pkg', g: 'Основное' },
  { id: 'php', t: 'PHP и FPM', d: 'Версия, модули, пул', ic: 'pkg', g: 'Основное' },
  { id: 'node', t: 'Node.js', d: 'Приложение и порт', ic: 'server', g: 'Основное' },
  { id: 'ssl', t: 'SSL', d: 'Сертификат и HTTPS', ic: 'lock', g: 'Доступ и защита' },
  { id: 'sec', t: 'Фильтры', d: 'Гео, IP, WAF, боты', ic: 'shield', g: 'Доступ и защита' },
  { id: 'extras', t: 'Дополнительно', d: 'Алиасы, редиректы, ошибки', ic: 'plus', g: 'Доступ и защита' },
  { id: 'stats', t: 'Статистика', d: 'Посещения и трафик', ic: 'stat', g: 'Мониторинг' },
  { id: 'load', t: 'Нагрузка', d: 'CPU и память сайта', ic: 'activity', g: 'Мониторинг' },
  { id: 'health', t: 'Живучесть', d: 'Доступность и инциденты', ic: 'shield', g: 'Мониторинг' },
  { id: 'av', t: 'Антивирус', d: 'Проверка файлов ClamAV', ic: 'shield', g: 'Мониторинг' },
  { id: 'logs', t: 'Логи', d: 'Журналы nginx и PHP', ic: 'file', g: 'Мониторинг' },
  { id: 'backup', t: 'Резервные копии', d: 'Расписание и хранение', ic: 'archive', g: 'Данные' },
  { id: 'conf', t: 'Конфиги', d: 'nginx, Apache, FPM', ic: 'file', g: 'Экспертам', expert: true },
];

const visibleTabs = computed(() => TABS.filter((t) => !t.expert || me.expert));

/** Группы в порядке TABS: «Основное», «Доступ и защита», … */
const tabGroups = computed(() => {
  const out: { name: string; tabs: SiteTab[] }[] = [];
  for (const t of visibleTabs.value) {
    let g = out.find((x) => x.name === t.g);
    if (!g) { g = { name: t.g, tabs: [] }; out.push(g); }
    g.tabs.push(t);
  }
  return out;
});

const activeTab = ref('main');

function setTab(t: string): void {
  activeTab.value = t;
  void router.replace({ query: { ...route.query, tab: t } });
}

const siteId = computed(() => Number(route.params.id));
// номер последней загрузки: поздний ответ после ухода со страницы не
// должен перетирать состояние и уводить на /sites
let loadGen = 0;

function applyQueryTab(): void {
  const q = route.query.tab;
  if (typeof q === 'string' && visibleTabs.value.some((t) => t.id === q)) {
    activeTab.value = q;
  } else if (!visibleTabs.value.some((t) => t.id === activeTab.value)) {
    activeTab.value = 'main';
  }
}

async function load(silent = false): Promise<void> {
  // silent=true (после «Сохранить») не размонтирует вкладки и не показывает
  // «Загрузка…» — иначе локальное состояние вкладок терялось
  const gen = ++loadGen;
  const wantId = siteId.value;
  if (!silent) loaded.value = false;
  loadErr.value = '';
  let d: any;
  try {
    d = await api('/api/sites');
  } catch (e) {
    if (gen !== loadGen) return;
    loadErr.value = (e as Error).message || String(e);
    toastErr(e);
    return;
  }
  if (gen !== loadGen) return;
  // метаданные PHP не критичны для карточки: их сбой не должен скрывать сайт
  const phpData = await api('/api/php').catch(() => ({ versions: {} }));
  if (gen !== loadGen) return;
  const found = (d.sites || []).find((s: Site) => s.id === wantId);
  if (!found) {
    // карточку закрыли/перешли в другой раздел — не редиректим пользователя
    if (route.name !== 'site' || siteId.value !== wantId) return;
    toast('Сайт не найден — обновите список сайтов', 'warn');
    void router.replace('/sites');
    return;
  }
  fillSiteState(found, phpData);
  loaded.value = true;
}

/* сохранение: собирает поля всех вкладок, как прежний siteSave */
const saving = ref(false);
const saveError = ref('');
const savedFlash = ref(false);
let flashTimer: ReturnType<typeof setTimeout> | null = null;

async function siteSave(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  saveError.value = '';
  try {
    const r = await api('/api/sites/update', { method: 'POST', body: buildSaveBody() });
    toast(r.message);
    savedFlash.value = true;
    if (flashTimer) clearTimeout(flashTimer);
    flashTimer = setTimeout(() => { savedFlash.value = false; }, 3000);
    await load(true);
  } catch (e: any) {
    // ошибка должна остаться на экране: тост исчезает, а пользователь
    // иначе не понимает, почему галочки «вернулись» после перезагрузки
    saveError.value = (e && e.message) || String(e);
    toastErr(e);
  }
  saving.value = false;
}

onMounted(() => {
  applyQueryTab();
  load();
});

/* переход между карточками сайтов (/sites/1 → /sites/2) */
watch(() => route.params.id, (v, old) => {
  if (v && v !== old && route.name === 'site') {
    applyQueryTab();
    load();
  }
});

onBeforeUnmount(() => {
  loadGen++;  // поздние ответы load() больше не применяются
  if (flashTimer) clearTimeout(flashTimer);
});
</script>

<template>
  <div v-table>
    <div v-if="loadErr" class="notice err">
      Не удалось загрузить сайт: {{ loadErr }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <div v-else-if="!loaded" class="empty loading">Загрузка…</div>

    <template v-else-if="siteState.site">
      <!-- шапка карточки: прилипает под топбаром -->
      <div class="site-head">
        <div class="sh-row">
          <router-link to="/sites" class="btn sm sh-back" title="К списку сайтов">← Сайты</router-link>
          <span class="sh-name mono">{{ siteState.site.domain }}</span>
          <span v-if="siteState.site.enabled && !siteState.site.maintenance"
                class="pill ok"><span class="dot"></span>работает</span>
          <span v-if="!siteState.site.enabled" class="pill warn">отключён</span>
          <span v-if="siteState.site.maintenance" class="pill warn">обслуживание</span>
          <span v-if="siteState.site.cdn === 'cloudflare'" class="pill info"
                title="Домен proxied через Cloudflare">Cloudflare</span>
          <span v-if="sslActive(siteState.site)" class="pill ok">HTTPS</span>
          <span class="spacer"></span>
          <span v-if="savedFlash" class="pill ok sh-saved">сохранено</span>
          <button class="btn sh-act" @click="router.push('/sites')">Закрыть</button>
          <button class="btn primary sh-act" :disabled="saving" @click="siteSave()">
            <span v-if="saving" class="spinner" style="width:14px;height:14px"></span>
            <UiIcon v-else name="check" :size="15" />
            {{ saving ? 'Сохраняю…' : 'Сохранить' }}</button>
        </div>
        <div class="sh-meta">
          <span v-if="siteState.site.ip" class="faint">IP:
            <IpBadge :ip="siteState.site.ip" :info="siteState.site.ip_info" compact /></span>
          <span v-else class="faint">IP: все адреса</span>
          <span class="faint">·</span>
          <span class="faint">{{ siteState.site.docroot }}</span>
        </div>
      </div>

      <div class="site-shell">
        <!-- навигация по вкладкам -->
        <aside class="site-nav">
          <template v-for="g in tabGroups" :key="g.name">
            <div class="sn-group">{{ g.name }}</div>
            <button v-for="t in g.tabs" :key="t.id" type="button"
                    class="sn-item" :class="{ active: activeTab === t.id }"
                    @click="setTab(t.id)">
              <span class="sn-ico"><UiIcon :name="t.ic" :size="15" /></span>
              <span class="sn-txt"><b>{{ t.t }}</b><small>{{ t.d }}</small></span>
            </button>
          </template>
        </aside>

        <!-- содержимое вкладки -->
        <section class="site-body">
          <div v-if="saveError" class="notice err site-save-err">
            <b>Настройки не сохранены.</b> {{ saveError }}
          </div>
          <TabOverview v-if="activeTab === 'main'" />
          <TabEngine v-else-if="activeTab === 'engine'" />
          <TabPhp v-else-if="activeTab === 'php'" />
          <TabNode v-else-if="activeTab === 'node'" />
          <TabSsl v-else-if="activeTab === 'ssl'" />
          <TabSecurity v-else-if="activeTab === 'sec'" />
          <TabExtras v-else-if="activeTab === 'extras'" />
          <TabConf v-else-if="activeTab === 'conf' && me.expert" />
          <TabStats v-else-if="activeTab === 'stats'" />
          <TabLoad v-else-if="activeTab === 'load'" />
          <TabHealth v-else-if="activeTab === 'health'" />
          <TabAv v-else-if="activeTab === 'av'" />
          <TabLogs v-else-if="activeTab === 'logs'" />
          <TabBackup v-else-if="activeTab === 'backup'" />
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.site-head {
  position: sticky; top: 60px; z-index: 25;
  background: var(--panel); border: 1px solid var(--border);
  border-radius: var(--r-lg); box-shadow: var(--shadow);
  padding: 12px 16px; margin-bottom: 14px;
}
.sh-row {
  display: flex; align-items: center; gap: 9px;
  flex-wrap: wrap;
}
.sh-name { font-size: 17px; font-weight: 700; letter-spacing: .01em; }
.sh-act { flex-shrink: 0; }
.sh-saved { flex-shrink: 0; }
.sh-meta {
  display: flex; align-items: center; gap: 7px; flex-wrap: wrap;
  margin-top: 7px; font-size: 12px;
  overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}
.sh-meta span { overflow: hidden; text-overflow: ellipsis; }

.site-shell {
  display: grid; grid-template-columns: 252px minmax(0, 1fr);
  gap: 16px; align-items: start;
}
.site-nav {
  position: sticky; top: 138px;
  background: var(--panel); border: 1px solid var(--border);
  border-radius: var(--r-lg); box-shadow: var(--shadow);
  padding: 8px; max-height: calc(100vh - 160px); overflow: auto;
}
.sn-group {
  font: 600 10.5px/1.3 var(--font); text-transform: uppercase;
  letter-spacing: .07em; color: var(--faint);
  padding: 10px 9px 5px;
}
.sn-group:first-child { padding-top: 4px; }
.sn-item {
  display: flex; align-items: flex-start; gap: 9px; width: 100%;
  padding: 8px 9px; border: 0; border-radius: var(--r-md);
  background: none; color: var(--text); text-align: left;
  font: inherit; cursor: pointer; transition: background .12s;
}
.sn-item:hover { background: var(--hover); }
.sn-item.active { background: var(--sel); color: var(--primary); }
.sn-ico { flex-shrink: 0; margin-top: 1px; opacity: .8; }
.sn-item.active .sn-ico { opacity: 1; }
.sn-txt { min-width: 0; }
.sn-txt b { display: block; font-size: 13px; font-weight: 600; }
.sn-txt small {
  display: block; font-size: 11px; color: var(--faint);
  line-height: 1.35; margin-top: 1px;
}
.sn-item.active .sn-txt small { color: var(--muted); }
.site-body { min-width: 0; }
.site-save-err { margin-bottom: 14px; }

@media (max-width: 1050px) {
  .site-shell { grid-template-columns: 1fr; }
  .site-nav {
    position: static; max-height: none; overflow-x: auto;
    display: flex; gap: 4px; padding: 6px;
  }
  .sn-group { display: none; }
  .sn-item {
    width: auto; flex: 0 0 auto; align-items: center;
    padding: 7px 10px; white-space: nowrap;
  }
  .sn-txt small { display: none; }
}
@media (max-width: 760px) {
  .site-head { position: static; }
  .sh-row { gap: 7px; }
  .sh-name { font-size: 15px; width: 100%; order: -1; }
  .sh-meta { font-size: 11.5px; }
}
</style>
