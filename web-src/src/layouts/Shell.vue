<script setup lang="ts">
/* Оболочка панели: сайдбар с группами, топбар с глобальным поиском,
   колокольчиком уведомлений, темой и выходом. */
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NAV, navVisible, navPath, routeLoading } from '../router';
import { me } from '../stores';
import { api } from '../api/client';
import { busy } from '../lib/busy';
import { toggleTheme, currentTheme } from '../lib/theme';
import UiIcon from '../components/UiIcon.vue';
import BackupWidget from '../components/BackupWidget.vue';

const emit = defineEmits<{ logout: [] }>();

const route = useRoute();
const router = useRouter();
const theme = ref(currentTheme());
const navOpen = ref(false);
const sidebar = ref<HTMLElement | null>(null);

/** Доступная новая версия панели (проверяется один раз при входе). */
const newVersion = ref('');
async function checkUpdate(): Promise<void> {
  try {
    const d = await api('/api/panel/update');
    if (d && d.update_available) newVersion.value = d.latest;
  } catch (e) { /* демо без сети и прочие ошибки — тихо */ }
}

const cur = computed(() => {
  const n = NAV.find((x) => x.path === route.path);
  return { t: n ? n.t : (route.meta.t || 'Обзор'), d: n ? n.d : (route.meta.d || '') };
});

/** Видимые пункты с флагом «первый в своей группе» — для заголовков. */
const navItems = computed(() => {
  const vis = navVisible();
  return vis.map((n, i) => ({
    ...n,
    firstInGroup: i === 0 || vis[i - 1].g !== n.g,
  }));
});

watch(() => route.path, () => { navOpen.value = false; });

/* ---- индикаторы загрузки ----
   Тонкая полоса сверху — любой API-запрос; центральная плашка —
   только если переход по разделу действительно задерживается. */
const busyVisible = ref(false);
let busyTimer: ReturnType<typeof setTimeout> | null = null;
watch(() => busy.count, (n) => {
  if (n > 0) {
    if (!busyTimer) {
      busyTimer = setTimeout(() => {
        busyTimer = null;
        busyVisible.value = busy.count > 0;
      }, 300);
    }
  } else {
    if (busyTimer) { clearTimeout(busyTimer); busyTimer = null; }
    busyVisible.value = false;
  }
});

const navSlow = ref(false);
let navTimer: ReturnType<typeof setTimeout> | null = null;
watch(routeLoading, (v) => {
  if (v) {
    if (!navTimer) {
      navTimer = setTimeout(() => { navTimer = null; navSlow.value = true; }, 350);
    }
  } else {
    if (navTimer) { clearTimeout(navTimer); navTimer = null; }
    navSlow.value = false;
  }
});

/* ---- колокольчик ---- */
const unread = ref(0);
const bellTotal = ref(0);
const bellOpen = ref(false);
const bellList = ref<any[]>([]);
const bellListEl = ref<HTMLElement | null>(null);
/* набор прочитанных уведомлений (ключ ts+text) + старый порог по времени
   для совместимости с прежней версией */
const readKeys = reactive(new Set<string>());
const legacyRead = ref(0);
let bellScrollRaf = 0;

function notifTs(n: any): number {
  return new Date(String(n && n.ts || '').replace(' ', 'T')).getTime() || 0;
}

function notifKey(n: any): string {
  return String((n && n.ts) || '') + '|' + String((n && n.text) || '');
}

function loadReadState(): void {
  legacyRead.value = 0;
  readKeys.clear();
  try {
    const v = +(localStorage.getItem('hp_last_read') || 0);
    // часы сервера/браузера могут расходиться — «будущее» не считаем
    if (v && v <= Date.now() + 5 * 60 * 1000) legacyRead.value = v;
    const raw = localStorage.getItem('hp_read_keys');
    if (raw) {
      const arr = JSON.parse(raw);
      if (Array.isArray(arr)) {
        for (const k of arr.slice(-2000)) readKeys.add(String(k));
      }
    }
  } catch (e) { /* localStorage может быть недоступен */ }
}

function saveReadState(): void {
  try {
    localStorage.setItem('hp_read_keys',
      JSON.stringify([...readKeys].slice(-2000)));
  } catch (e) { /* noop */ }
}

function isRead(n: any): boolean {
  return notifTs(n) <= legacyRead.value || readKeys.has(notifKey(n));
}

async function refreshBell(): Promise<void> {
  try {
    const d = await api('/api/notifications');
    const list = d.notifications || [];
    bellList.value = list;
    bellTotal.value = Number(d.total != null ? d.total : list.length);
    loadReadState();
    recalcUnread();
    if (bellOpen.value) {
      await nextTick();
      markVisibleRead();
      // высота списка окончательно устанавливается после раскладки
      requestAnimationFrame(() => markVisibleRead());
    }
  } catch (e) { /* сессия могла истечь */ }
}

function recalcUnread(): void {
  unread.value = bellList.value.filter((n: any) => !isRead(n)).length;
}

/** Отметить прочитанным один элемент. */
function markNoticeRead(n: any): void {
  if (isRead(n)) return;
  readKeys.add(notifKey(n));
  saveReadState();
  recalcUnread();
}

/** Отметить прочитанными уведомления, которые уже были в зоне видимости.
    Список идёт от новых к старым, поэтому отмечаем весь префикс до
    последнего видимого элемента: прокрученные строки тоже прочитаны. */
function markVisibleRead(): void {
  const box = bellListEl.value;
  if (!box || !bellList.value.length) return;
  const br = box.getBoundingClientRect();
  const items = Array.from(box.querySelectorAll<HTMLElement>('.bell-item'));
  let lastIdx = -1;
  for (const el of items) {
    const r = el.getBoundingClientRect();
    if (r.bottom <= br.top || r.top >= br.bottom) continue;
    const idx = Number(el.dataset.idx);
    if (Number.isInteger(idx)) lastIdx = Math.max(lastIdx, idx);
  }
  if (lastIdx < 0) return;
  let changed = false;
  const upto = Math.min(lastIdx, bellList.value.length - 1);
  for (let i = 0; i <= upto; i++) {
    const n = bellList.value[i];
    if (isRead(n)) continue;
    readKeys.add(notifKey(n));
    changed = true;
  }
  if (changed) {
    saveReadState();
    recalcUnread();
  }
}

function onBellScroll(): void {
  if (bellScrollRaf) return;
  bellScrollRaf = requestAnimationFrame(() => {
    bellScrollRaf = 0;
    markVisibleRead();
  });
}

const bellBtn = ref<HTMLElement | null>(null);
const bellStyle = ref<Record<string, string>>({});

async function openBell(): Promise<void> {
  if (bellOpen.value) { bellOpen.value = false; return; }
  await refreshBell();
  bellOpen.value = true;
  await nextTick();
  // позиционируем панель от кнопки (fixed без координат уезжал за экран)
  const el = bellBtn.value;
  if (el) {
    const r = el.getBoundingClientRect();
    bellStyle.value = {
      position: 'fixed',
      top: Math.min(r.bottom + 8, window.innerHeight - 200) + 'px',
      right: (window.innerWidth - r.right) + 'px',
    };
  }
  markVisibleRead();
  // после финальной раскладки (max-height/scroll) проверяем ещё раз
  requestAnimationFrame(() => markVisibleRead());
}

/** Куда ведёт уведомление — по ключевым словам текста. */
function notifLink(n: any): string {
  const t = String(n && n.text || '').toLowerCase();
  // сертификат самой панели и ошибки certbot/venv — в Настройки → Безопасность
  if (/https панели|certbot|venv|185\.\d+\.\d+\.\d+/.test(t)) {
    return '/settings?tab=security';
  }
  if (/ssl|сертификат|letsencrypt|acme/.test(t)) return '/certificates';
  if (/недоступен|живучест|uptime|инцидент/.test(t)) return '/health';
  if (/баз[аеу]|бд|mysql|mariadb|postgres/.test(t)) return '/databases';
  if (/почт|ящик|dovecot|postfix|dkim|spf/.test(t)) return '/mail';
  if (/резерв|бэкап|backup|копия/.test(t)) return '/backups';
  if (/cron|расписан|планировщик/.test(t)) return '/cron';
  if (/php|ioncube|geoip|пакет|установ/.test(t)) return '/software';
  if (/fail2ban|автобан|блокиров/.test(t)) return '/fail2ban';
  if (/firewall|брандмауэр|вход/.test(t)) return '/firewall';
  if (/обновлен|панел|пароль|2fa|сесси/.test(t)) return '/settings';
  if (/сайт|домен|поддомен/.test(t)) return '/sites';
  return '/';
}

function notifOpen(n: any): void {
  const to = notifLink(n);
  markNoticeRead(n);
  bellOpen.value = false;
  router.push(to);
}

/** Длинные ошибки в списке показываем коротко; полный текст — в title. */
function notifText(n: any): string {
  const t = String(n && n.text || '').replace(/\s+/g, ' ').trim();
  return t.length > 180 ? t.slice(0, 180) + '…' : t;
}

function isNewNotice(n: any): boolean {
  return !isRead(n);
}

const newInView = computed(() =>
  bellList.value.filter((n) => isNewNotice(n)).length);

async function bellClear(): Promise<void> {
  try { await api('/api/notifications/read', { method: 'POST', body: {} }); } catch (e) { /* noop */ }
  bellOpen.value = false;
  bellList.value = [];
  bellTotal.value = 0;
  unread.value = 0;
  readKeys.clear();
  legacyRead.value = 0;
  try {
    localStorage.removeItem('hp_last_read');
    localStorage.removeItem('hp_read_keys');
  } catch (e) { /* noop */ }
  refreshBell();
}

/* ---- глобальный поиск ---- */
const q = ref('');
const gsItems = ref<any[]>([]);
const gsOpen = ref(false);
let gsTimer: ReturnType<typeof setTimeout> | null = null;
let searchGen = 0; // устаревший ответ не должен перетирать свежий

/** Debounce 300 мс: запрос уходит не на каждый символ. */
function searchGo(): void {
  if (gsTimer) clearTimeout(gsTimer);
  gsTimer = setTimeout(() => { gsTimer = null; searchGoNow(); }, 300);
}

async function searchGoNow(): Promise<void> {
  const gen = ++searchGen;
  const query = q.value.trim();
  if (query.length < 2) { gsOpen.value = false; return; }
  try {
    const d = await api('/api/search?q=' + encodeURIComponent(query));
    if (gen !== searchGen) return; // пока ждали — запрос уже изменился
    gsItems.value = d.results || [];
    gsOpen.value = gsItems.value.length > 0;
  } catch (e) { if (gen === searchGen) gsOpen.value = false; }
}

function gsPick(r: any): void {
  q.value = '';
  gsOpen.value = false;
  if (r.type === 'site') router.push('/sites/' + r.site_id);
  else if (r.path) router.push(r.path);
  else router.push(navPath(String(r.page || '')));
}

function gsHide(): void { setTimeout(() => { gsOpen.value = false; }, 150); }

function onTheme(): void { theme.value = toggleTheme(); }

function clickOutside(e: MouseEvent): void {
  const t = e.target as HTMLElement;
  if (!t.closest('.bell-wrap')) bellOpen.value = false;
  if (!t.closest('.gs-wrap')) gsOpen.value = false;
}

const bellTimer = ref<ReturnType<typeof setInterval> | null>(null);

function onNoticesCleared(): void { void refreshBell(); }

onMounted(() => {
  refreshBell();
  bellTimer.value = setInterval(refreshBell, 60000);
  checkUpdate();
  document.addEventListener('click', clickOutside);
  window.addEventListener('hp-notifications-cleared', onNoticesCleared);
});
onBeforeUnmount(() => {
  document.removeEventListener('click', clickOutside);
  window.removeEventListener('hp-notifications-cleared', onNoticesCleared);
  if (bellTimer.value) clearInterval(bellTimer.value);
  if (bellScrollRaf) { cancelAnimationFrame(bellScrollRaf); bellScrollRaf = 0; }
  if (gsTimer) { clearTimeout(gsTimer); gsTimer = null; }
  if (busyTimer) { clearTimeout(busyTimer); busyTimer = null; }
  if (navTimer) { clearTimeout(navTimer); navTimer = null; }
});
</script>

<template>
  <!-- id="app": каркас из app.css (display:flex) — как в исходной вёрстке -->
  <div id="app">
    <aside id="sidebar" ref="sidebar" :class="{ open: navOpen }">
      <div class="sb-head">
        <span class="logo-ico sm"><UiIcon name="zap" :size="18" /></span>
        <div><div class="sb-name">HostPanel</div></div>
        <span class="sb-ver">{{ 'v' + me.version }}</span>
      </div>
      <nav class="sb-nav" id="nav">
        <template v-for="n in navItems" :key="n.path">
          <div v-if="n.firstInGroup" class="sb-group">{{ n.g }}</div>
          <router-link class="sb-item" :to="n.path"
                       :class="{ active: route.path === n.path }" :title="n.d || n.t">
            <UiIcon :name="n.ic" :size="16" /><span>{{ n.t }}</span>
          </router-link>
        </template>
      </nav>
      <div class="sb-foot">
        Сервер работает<br>Версия панели: {{ me.version }}
        <router-link v-if="newVersion" to="/settings" class="sb-upd"
                     title="Доступна новая версия панели — откроются Настройки">
          ⬆ доступна v{{ newVersion }}
        </router-link>
      </div>
    </aside>
    <div id="nav-back" :class="{ on: navOpen }" @click="navOpen = false"></div>
    <div id="main">
      <!-- полоса активности API и ожидание загрузки раздела -->
      <div class="hp-progress" :class="{ on: busyVisible }" :title="busy.label">
        <i></i>
      </div>
      <div v-if="navSlow" class="route-wait">
        <span class="spinner"></span> Загрузка раздела…
      </div>
      <header id="topbar">
        <button class="btn icon" title="Меню" @click="navOpen = !navOpen">
          <UiIcon name="menu" :size="17" />
        </button>
        <div>
          <div id="tb-title">{{ cur.t }}</div>
          <div id="tb-sub">{{ cur.d }}</div>
        </div>
        <div class="tb-spacer"></div>
        <div class="gs-wrap">
          <input v-model="q" type="text" placeholder="Поиск: сайт, база, настройка…"
                 autocomplete="off" @input="searchGo" @focus="searchGo"
                 @keydown.enter.prevent="gsItems.length && gsPick(gsItems[0])"
                 @keydown.escape="q = ''; gsOpen = false" @blur="gsHide">
          <div v-if="gsOpen" class="gs-drop">
            <div v-for="(r, i) in gsItems" :key="i" class="gs-item"
                 @mousedown.prevent="gsPick(r)">
              <span class="pill gray">{{ r.hint }}</span> {{ r.title }}
            </div>
          </div>
        </div>
        <button class="btn icon" title="Тема" @click="onTheme">
          <UiIcon :name="theme === 'dark' ? 'sun' : 'moon'" :size="17" />
        </button>
        <div class="bell-wrap" style="position:relative">
          <button ref="bellBtn" class="btn icon"
                  :title="'Уведомления: ' + bellTotal + ' (новых: ' + unread + ')'"
                  @click="openBell">
            <UiIcon name="bell" :size="17" />
          </button>
          <span v-if="bellTotal" class="bell-badge" :class="{ stale: unread === 0 }">
            {{ (unread || bellTotal) > 9 ? '9+' : (unread || bellTotal) }}
          </span>
          <div v-if="bellOpen" class="bell-drop" :style="bellStyle">
            <div class="bd-h">
              <b>Уведомления</b>
              <span class="pill" :class="newInView ? 'ok' : 'gray'">{{ bellTotal }}</span>
              <span v-if="newInView" class="faint" style="font-size:11.5px">
                новых: {{ newInView }}</span>
              <span style="flex:1"></span>
              <button class="btn sm icon" title="Обновить список"
                      @click="refreshBell">
                <UiIcon name="refresh" :size="14" />
              </button>
              <button class="btn sm" title="Удалить все уведомления"
                      @click="bellClear">
                <UiIcon name="trash" :size="13" /> Очистить</button>
            </div>
            <div v-if="bellList.length" ref="bellListEl" class="bell-list"
                 @scroll.passive="onBellScroll">
              <button v-for="(n, i) in bellList" :key="(n.ts || '') + i"
                      type="button" class="bell-item" :data-idx="i"
                      :class="[n.level || 'info', { unread: isNewNotice(n) }]"
                      :title="n.text || ('Открыть: ' + notifLink(n))"
                      @click="notifOpen(n)">
                <span class="be-dot"></span>
                <span class="be-body">
                  <span class="be-text">{{ notifText(n) }}</span>
                  <span class="be-meta">{{ (n.ts || '').slice(5, 16) }}
                    <span v-if="isNewNotice(n)" class="pill ok be-new">новое</span>
                  </span>
                </span>
                <span class="be-go">›</span>
              </button>
            </div>
            <div v-else class="bell-empty">
              <UiIcon name="bell" :size="22" />
              <div>Уведомлений пока нет</div>
              <div class="faint" style="font-size:11.5px">
                Здесь появятся результаты установок, SSL, бэкапов и события сайтов.
              </div>
            </div>
          </div>
        </div>
        <button class="btn" title="Выход" @click="emit('logout')">Выход</button>
      </header>
      <main id="content" class="page">
        <slot />
      </main>
    </div>
    <BackupWidget />
  </div>
</template>

<style>
/* каркас #app/styles приходит из app.css; здесь только добавки к нему */
#nav-back { display: none; }
@media (max-width: 900px) {
  #nav-back.on { display: block; }
}
.bell-badge {
  position: absolute; top: -5px; right: -5px; z-index: 2;
  background: var(--err, #d64545); color: #fff; font-size: 10.5px;
  font-weight: 700; min-width: 17px; height: 17px; border-radius: 9px;
  display: flex; align-items: center; justify-content: center;
  padding: 0 4px; box-shadow: 0 0 0 2px var(--panel);
}
.bell-badge.stale { background: var(--muted, #71839e); }
/* тонкая полоса активности API — не мигает на быстрых запросах */
.hp-progress {
  position: fixed; top: 0; left: 0; right: 0; height: 3px; z-index: 400;
  pointer-events: none; opacity: 0; transition: opacity .2s;
}
.hp-progress.on { opacity: 1; }
.hp-progress i {
  display: block; width: 35%; height: 100%;
  background: linear-gradient(90deg, transparent, var(--primary), transparent);
  animation: hp-bar 1.1s ease-in-out infinite;
}
@keyframes hp-bar {
  0% { transform: translateX(-110%); }
  100% { transform: translateX(390%); }
}
.route-wait {
  position: fixed; top: 72px; left: 50%; transform: translateX(-50%);
  z-index: 140; display: flex; align-items: center; gap: 9px;
  padding: 9px 16px; border-radius: 999px;
  background: var(--panel); border: 1px solid var(--border);
  box-shadow: 0 10px 30px rgba(0, 0, 0, .2);
  color: var(--text); font-size: 13px;
}
.gs-wrap { position: relative; }
.gs-drop {
  position: absolute; top: calc(100% + 6px); left: 0; z-index: 60;
  background: var(--card, #fff); border: 1px solid var(--border);
  border-radius: 10px; box-shadow: var(--shadow);
  min-width: 300px; max-height: 320px; overflow: auto;
}
.gs-item { padding: 9px 12px; cursor: pointer; font-size: 13.5px; }
.gs-item:hover { background: var(--hover, rgba(0,0,0,.04)); }
.bell-drop {
  position: fixed; top: 70px; right: 16px; z-index: 120;
  background: var(--card, #fff); border: 1px solid var(--border);
  border-radius: 12px; box-shadow: 0 14px 40px rgba(0,0,0,.28);
  width: min(420px, 94vw); max-height: min(66vh, 520px);
  display: flex; flex-direction: column; overflow: hidden;
}
.bell-drop .bd-h {
  display: flex; align-items: center; gap: 8px; padding: 10px 12px;
  border-bottom: 1px solid var(--border); background: var(--panel);
  flex-shrink: 0;
}
.bell-list { overflow: auto; }
.bell-item {
  display: flex; align-items: flex-start; gap: 9px;
  width: 100%; text-align: left; padding: 10px 12px;
  background: none; border: 0; border-bottom: 1px solid var(--border);
  color: var(--text); font: inherit; cursor: pointer; transition: background .12s;
}
.bell-item:last-child { border-bottom: none; }
.bell-item:hover { background: var(--hover); }
.be-dot {
  width: 7px; height: 7px; border-radius: 50%; margin-top: 7px;
  flex-shrink: 0; background: var(--muted);
}
.bell-item.ok .be-dot { background: var(--ok); }
.bell-item.warn .be-dot { background: var(--warn); }
.bell-item.error .be-dot { background: var(--err); }
.bell-item.info .be-dot { background: var(--info, #3393ff); }
.bell-item.unread .be-text { font-weight: 600; }
.be-body { flex: 1; min-width: 0; }
.be-text {
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical;
  font-size: 13px; line-height: 1.45; overflow: hidden;
  overflow-wrap: anywhere;
}
.be-meta {
  display: flex; align-items: center; gap: 8px;
  font-size: 11px; color: var(--faint); margin-top: 4px;
}
.be-new { font-size: 9.5px; padding: 0 6px; }
.be-go {
  color: var(--faint); font-size: 20px; line-height: 1;
  opacity: 0; transition: opacity .12s; margin-top: 1px;
}
.bell-item:hover .be-go { opacity: 1; }
.bell-empty {
  padding: 26px 20px; text-align: center; color: var(--faint);
  display: flex; flex-direction: column; align-items: center; gap: 7px;
  font-size: 13px;
}
</style>
