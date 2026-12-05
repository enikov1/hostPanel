<script setup lang="ts">
/* ============ Вкладка «Дополнительно»: алиасы доменов, редиректы,
   свои страницы ошибок, защита от hotlink ============
   Всё применяется кнопкой «Сохранить» в шапке карточки; конфиг сайта
   проверяется nginx -t, при ошибке панель откатывает изменения. */
import { computed, reactive, ref } from 'vue';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import { confirmDlg } from '../../lib/confirm';
import UiIcon from '../../components/UiIcon.vue';
import AppModal from '../../components/AppModal.vue';
import PwField from '../../components/PwField.vue';
import UiCheckbox from '../../components/ui/UiCheckbox.vue';
import UiSelect from '../../components/ui/UiSelect.vue';
import { siteState } from './siteShared';

const aliasInput = ref('');
const aliasErr = ref('');

function addAlias(): void {
  aliasErr.value = '';
  const a = aliasInput.value.trim().toLowerCase()
    .replace(/^https?:\/\//, '').replace(/\/.*$/, '');
  if (!a) return;
  if (!/^[a-z0-9.-]+\.[a-z]{2,}$/.test(a)) {
    aliasErr.value = 'Некорректный домен: ' + a;
    return;
  }
  if (a === siteState.site?.domain) {
    aliasErr.value = 'Это основной домен сайта';
    return;
  }
  if (!siteState.f_aliases.includes(a)) siteState.f_aliases.push(a);
  aliasInput.value = '';
}

function removeAlias(a: string): void {
  siteState.f_aliases = siteState.f_aliases.filter((x) => x !== a);
}

/* ---------- редиректы ---------- */
const redirOpen = ref(false);
const redirIndex = ref(-1);
const redirErr = ref('');
const redir = reactive({ from: '', to: '', code: 301 });

const redirOptions = [
  { value: 301, label: '301 — постоянный' },
  { value: 302, label: '302 — временный' },
];

function redirAdd(): void {
  redirIndex.value = -1;
  redir.from = '';
  redir.to = '';
  redir.code = 301;
  redirErr.value = '';
  redirOpen.value = true;
}

function redirEdit(i: number): void {
  const r = siteState.f_redirects[i];
  redirIndex.value = i;
  redir.from = r.from;
  redir.to = r.to;
  redir.code = r.code || 301;
  redirErr.value = '';
  redirOpen.value = true;
}

function redirSave(): void {
  redirErr.value = '';
  const from = redir.from.trim();
  const to = redir.to.trim();
  if (!from.startsWith('/')) {
    redirErr.value = 'Старый путь должен начинаться с «/»';
    return;
  }
  if (!to) {
    redirErr.value = 'Укажите новый адрес';
    return;
  }
  if (!/^\//.test(to) && !/^https?:\/\//i.test(to)) {
    redirErr.value = 'Новый адрес — путь «/...» или ссылка http(s)://';
    return;
  }
  const item = { from, to, code: Number(redir.code) || 301 };
  if (redirIndex.value >= 0) siteState.f_redirects[redirIndex.value] = item;
  else siteState.f_redirects.push(item);
  redirOpen.value = false;
}

function redirDel(i: number): void {
  siteState.f_redirects.splice(i, 1);
}

/* ---------- страницы ошибок ---------- */
const ERROR_CODES = [403, 404, 500, 502, 503];
const errorRows = computed(() => ERROR_CODES.map((c) => ({
  code: c,
  value: siteState.f_error_pages[String(c)] || '',
})));

function setError(c: number, v: string): void {
  siteState.f_error_pages[String(c)] = v;
}

function onErrInput(c: number, ev: Event): void {
  setError(c, (ev.target as HTMLInputElement).value);
}

/* ---------- защита каталогов паролем ---------- */
const authOpen = ref(false);
const authDirId = ref('');
const authPath = ref('');
const authLogin = ref('');
const authPass = ref('');
const authErr = ref('');
const authBusy = ref(false);

async function refreshSite(): Promise<void> {
  const id = siteState.site?.id;
  if (!id) return;
  try {
    const d = await api('/api/sites');
    const found = (d.sites || []).find((x: any) => x.id === id);
    if (found) siteState.site = found;
  } catch (e) { /* тихо */ }
}

function authAddDir(): void {
  authDirId.value = '';
  authPath.value = '';
  authLogin.value = '';
  authPass.value = '';
  authErr.value = '';
  authOpen.value = true;
}

function authAddUser(d: any): void {
  authDirId.value = d.id;
  authPath.value = d.path;
  authLogin.value = '';
  authPass.value = '';
  authErr.value = '';
  authOpen.value = true;
}

async function authSave(): Promise<void> {
  if (!siteState.site || authBusy.value) return;
  authBusy.value = true;
  authErr.value = '';
  try {
    const r = await api('/api/site/' + siteState.site.id + '/authdir/save',
      { method: 'POST', body: {
        dir_id: authDirId.value || undefined,
        path: authPath.value,
        login: authLogin.value.trim(),
        password: authPass.value,
      } });
    toast(r.message);
    authOpen.value = false;
    await refreshSite();
  } catch (e: any) {
    authErr.value = (e && e.message) || String(e);
  }
  authBusy.value = false;
}

function authDelUser(d: any, login: string): void {
  confirmDlg('Удалить пользователя?',
    'Пользователь ' + login + ' потеряет доступ к ' + d.path + '.',
    async () => {
      try {
        const r = await api('/api/site/' + siteState.site!.id +
          '/authdir/user_delete', { method: 'POST',
          body: { dir_id: d.id, login } });
        toast(r.message);
        await refreshSite();
      } catch (e) { toastErr(e); }
    });
}

function authDelDir(d: any): void {
  confirmDlg('Снять защиту каталога?',
    'Каталог ' + d.path + ' станет открытым, все его пользователи будут удалены.',
    async () => {
      try {
        const r = await api('/api/site/' + siteState.site!.id +
          '/authdir/delete', { method: 'POST', body: { dir_id: d.id } });
        toast(r.message);
        await refreshSite();
      } catch (e) { toastErr(e); }
    });
}
</script>

<template>
  <div v-if="siteState.site">
    <div class="split">
      <!-- Алиасы -->
      <div class="card" style="margin:0">
        <div class="card-h"><span class="card-t">Домены-алиасы</span></div>
        <div class="faint" style="font-size:12px;margin-bottom:8px">
          Дополнительные домены, которые открывают этот же сайт. Для HTTPS
          на алиасы нужен сертификат, включающий эти имена (загрузите свой
          во вкладке «SSL»; Let's Encrypt по HTTP-01 выдаётся только на
          основной домен и www).
        </div>
        <div class="row" style="gap:8px">
          <input v-model="aliasInput" type="text" class="mono" style="flex:1"
                 placeholder="например, old-site.ru"
                 @keydown.enter.prevent="addAlias()">
          <button class="btn" @click="addAlias()">
            <UiIcon name="plus" :size="14" /> Добавить</button>
        </div>
        <div v-if="aliasErr" class="notice err" style="margin-top:8px">{{ aliasErr }}</div>
        <div v-if="siteState.f_aliases.length" class="chips" style="margin-top:10px">
          <span v-for="a in siteState.f_aliases" :key="a" class="chip mono">
            {{ a }}<button title="Убрать" @click="removeAlias(a)">×</button>
          </span>
        </div>
        <div v-else class="faint" style="font-size:12px;margin-top:8px">
          Алиасов нет — сайт отвечает только на основной домен<template v-if="siteState.site.www"> и www</template>.
        </div>
      </div>

      <!-- hotlink -->
      <div class="card" style="margin:0">
        <div class="card-h"><span class="card-t">Защита от hotlink</span></div>
        <UiCheckbox v-model="siteState.f_hotlink">
          <b>Запрещать встраивание картинок и файлов с чужих сайтов</b>
          <span class="faint" style="display:block;font-size:12px;margin-top:2px">
            Браузер посетителя с чужого домена получит 403 на
            jpg/png/gif/webp/svg/css/js. Прямые переходы и поисковики
            не затрагиваются.</span>
        </UiCheckbox>
        <div class="faint" style="font-size:11.5px;margin-top:8px">
          Включайте осторожно, если сайт отдаёт файлы через CDN или
          поддомены: они должны быть в server_name (добавьте их алиасами).
        </div>
      </div>
    </div>

    <!-- Редиректы -->
    <div class="card" style="margin-top:12px">
      <div class="card-h">
        <span class="card-t">Редиректы</span><span class="card-spacer"></span>
        <button class="btn sm primary" @click="redirAdd()">
          <UiIcon name="plus" :size="13" /> Добавить</button>
      </div>
      <div class="twrap">
        <table>
          <thead><tr><th>Старый путь</th><th>Новый адрес</th><th>Код</th><th></th></tr></thead>
          <tbody>
            <tr v-for="(r, i) in siteState.f_redirects" :key="i">
              <td class="mono">{{ r.from }}</td>
              <td class="mono" style="overflow-wrap:anywhere">{{ r.to }}</td>
              <td><span class="pill gray">{{ r.code }}</span></td>
              <td>
                <div class="actions-cell">
                  <button class="btn sm" title="Изменить" @click="redirEdit(i)">
                    <UiIcon name="edit" :size="13" /></button>
                  <button class="btn sm" title="Удалить" @click="redirDel(i)">
                    <UiIcon name="trash" :size="13" /></button>
                </div>
              </td>
            </tr>
            <tr v-if="!siteState.f_redirects.length">
              <td colspan="4" class="empty">Редиректов нет.</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Защита каталогов паролем -->
    <div class="card" style="margin-top:12px">
      <div class="card-h">
        <span class="card-t">Защита каталогов паролем</span>
        <span class="card-spacer"></span>
        <button class="btn sm primary" @click="authAddDir()">
          <UiIcon name="lock" :size="13" /> Защитить каталог</button>
      </div>
      <div v-if="!(siteState.site.auth_dirs || []).length" class="empty">
        Каталогов под паролем нет. Например, можно закрыть <b class="mono">/admin/</b>
        или <b class="mono">/downloads/</b> — посетитель увидит запрос логина и пароля.
      </div>
      <div v-for="d in siteState.site.auth_dirs || []" :key="d.id"
           class="auth-dir">
        <div class="row" style="align-items:center;gap:8px;flex-wrap:wrap">
          <span class="mono"><b>{{ d.path }}</b></span>
          <span class="pill gray">{{ (d.users || []).length }} польз.</span>
          <span class="spacer"></span>
          <button class="btn sm" @click="authAddUser(d)">
            <UiIcon name="plus" :size="13" /> Пользователь</button>
          <button class="btn sm danger" @click="authDelDir(d)">
            <UiIcon name="trash" :size="13" /> Снять защиту</button>
        </div>
        <div class="chips" style="margin-top:7px">
          <span v-for="u in d.users" :key="u.login" class="chip mono">
            {{ u.login }}<button title="Удалить пользователя"
                                 @click="authDelUser(d, u.login)">×</button>
          </span>
        </div>
      </div>
      <div class="faint" style="font-size:11.5px;margin-top:8px">
        Используется basic auth nginx. Пароли хранятся только в виде
        apr1-хэшей. Защищённый каталог исключается из общего доступа, пока
        не введены логин и пароль.
      </div>
    </div>

    <!-- Страницы ошибок -->
    <div class="card" style="margin-top:12px">
      <div class="card-h"><span class="card-t">Свои страницы ошибок</span></div>
      <div class="faint" style="font-size:12px;margin-bottom:10px">
        Путь внутри сайта, например <b class="mono">/404.html</b>. Файл
        загрузите через «Файловый менеджер». Пусто — стандартная страница nginx.
      </div>
      <div class="err-grid">
        <div v-for="row in errorRows" :key="row.code" class="field">
          <label>{{ row.code }}</label>
          <input :value="row.value" type="text" class="mono"
                 placeholder="—"
                 @input="onErrInput(row.code, $event)">
        </div>
      </div>
    </div>

    <div class="notice info" style="margin-top:12px">
      Настройки вкладки применяются кнопкой «Сохранить» в шапке карточки:
      панель перегенерирует конфиг nginx и проверит его (<b>nginx -t</b>),
      при ошибке изменения откатятся.
    </div>

    <!-- защита каталога -->
    <AppModal :open="authOpen"
              :title="authDirId ? 'Пользователь каталога' : 'Защита каталога паролем'"
              @close="authOpen = false">
      <div v-if="authErr" class="notice err">{{ authErr }}</div>
      <div class="notice info">
        Посетитель откроет каталог только после ввода логина и пароля
        (HTTP Basic Auth). Пароль хранится в виде apr1-хэша.
      </div>
      <div class="field">
        <label>Каталог (с / на концах)</label>
        <input v-model="authPath" type="text" class="mono"
               :disabled="!!authDirId" placeholder="/admin/">
      </div>
      <div class="field">
        <label>Логин</label>
        <input v-model="authLogin" type="text" class="mono"
               autocomplete="off" placeholder="admin">
      </div>
      <PwField v-model="authPass" label="Пароль" />
      <template #footer>
        <button class="btn primary" :disabled="authBusy || !authPath.trim() || !authLogin.trim() || !authPass"
                @click="authSave()">
          <UiIcon name="check" :size="15" /> {{ authBusy ? 'Сохраняю…' : 'Защитить' }}</button>
        <button class="btn" @click="authOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- редирект -->
    <AppModal :open="redirOpen" :title="redirIndex >= 0 ? 'Изменить редирект' : 'Новый редирект'"
              @close="redirOpen = false">
      <div v-if="redirErr" class="notice err">{{ redirErr }}</div>
      <div class="field">
        <label>Старый путь (начинается с /)</label>
        <input v-model="redir.from" type="text" class="mono" placeholder="/old-page">
      </div>
      <div class="field">
        <label>Новый адрес</label>
        <input v-model="redir.to" type="text" class="mono"
               placeholder="/new-page или https://example.ru/new">
      </div>
      <div class="field">
        <label>Код</label>
        <UiSelect v-model="redir.code" :options="redirOptions" />
      </div>
      <template #footer>
        <button class="btn primary" @click="redirSave()">
          <UiIcon name="check" :size="15" /> Сохранить</button>
        <button class="btn" @click="redirOpen = false">Отмена</button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.auth-dir {
  padding: 10px 0; border-bottom: 1px solid var(--border-2);
}
.auth-dir:last-of-type { border-bottom: 0; }
.err-grid {
  display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 760px) {
  .err-grid { grid-template-columns: repeat(2, 1fr); }
}
</style>
