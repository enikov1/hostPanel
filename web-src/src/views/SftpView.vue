<script setup lang="ts">
/* ============ SFTP: аккаунты с chroot в папку сайта ============ */
import { computed, onMounted, reactive, ref } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PageLoader from '../components/PageLoader.vue';
import PwField from '../components/PwField.vue';
import UiSelect from '../components/ui/UiSelect.vue';

interface SiteOpt { id: number; domain: string; home: string }
interface Acc {
  id: string; login: string; system_login: string; site_id: number;
  domain: string; path: string; created: string;
}

const loaded = ref(false);
const loadErr = ref('');
const accounts = ref<Acc[]>([]);
const sites = ref<SiteOpt[]>([]);
const status = ref<any>({});

const siteOptions = computed(() => sites.value.map((s) => ({
  value: s.id, label: s.domain + ' — ' + s.home,
})));

async function load(): Promise<void> {
  loadErr.value = '';
  try {
    const d = await api('/api/sftp');
    accounts.value = d.accounts || [];
    sites.value = d.sites || [];
    status.value = d.status || {};
    loaded.value = true;
  } catch (e: any) {
    loadErr.value = (e && e.message) || String(e);
    loaded.value = true;
    toastErr(e);
  }
}

const dlg = ref(false);
const editId = ref('');
const formErr = ref('');
const saving = ref(false);
const form = reactive({ site_id: 0, login: '', password: '' });

function openCreate(): void {
  editId.value = '';
  formErr.value = '';
  form.site_id = sites.value.length ? sites.value[0].id : 0;
  form.login = '';
  form.password = '';
  dlg.value = true;
}

function openPassword(a: Acc): void {
  editId.value = a.id;
  formErr.value = '';
  form.site_id = a.site_id;
  form.login = a.login;
  form.password = '';
  dlg.value = true;
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  formErr.value = '';
  try {
    const r = await api('/api/sftp/accounts/save', { method: 'POST', body: {
      id: editId.value || undefined,
      site_id: form.site_id,
      login: form.login.trim().toLowerCase(),
      password: form.password,
    } });
    toast(r.message);
    dlg.value = false;
    await load();
  } catch (e: any) {
    formErr.value = (e && e.message) || String(e);
  }
  saving.value = false;
}

function remove(a: Acc): void {
  confirmDlg('Удалить SFTP-аккаунт?',
    'Пользователь ' + a.system_login + ' будет удалён. Файлы сайта останутся.',
    async () => {
      try {
        const r = await api('/api/sftp/accounts/delete', { method: 'POST',
          body: { id: a.id } });
        toast(r.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

onMounted(load);
</script>

<template>
  <div v-table>
    <div v-if="loadErr && !accounts.length" class="notice err">
      Не удалось загрузить SFTP-аккаунты: {{ loadErr }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <PageLoader v-else-if="!loaded" text="Загружаем SFTP-аккаунты…" />

    <template v-else>
      <div class="toolbar">
        <button class="btn primary" :disabled="!sites.length" @click="openCreate">
          <UiIcon name="plus" :size="15" /> Создать аккаунт</button>
        <span class="spacer"></span>
        <span v-if="status.installed" class="pill" :class="status.active ? 'ok' : 'warn'">
          <span class="dot"></span>SSH {{ status.active ? 'работает' : 'не запущен' }}</span>
        <span v-else class="pill err">SSH не установлен</span>
        <button class="btn sm" title="Обновить" @click="load()">
          <UiIcon name="refresh" :size="14" /></button>
      </div>

      <div class="notice info" style="margin-bottom:14px">
        Вход по SFTP: <b class="mono">sftp {{ (accounts[0] && accounts[0].system_login) || 'hp_логин' }}@сервер</b>,
        порт 22. Аккаунт видит только папку своего сайта (chroot) и пишет
        в <b class="mono">public_html</b>. Обычный SSH-root не затрагивается:
        в sshd добавляется отдельный Match-блок для группы
        <b class="mono">hostpanel-sftp</b>, перед reload выполняется
        <b class="mono">sshd -t</b> с откатом.
      </div>

      <div class="card" style="padding:6px 10px">
        <div class="twrap">
          <table>
            <thead><tr><th>Логин SFTP</th><th>Сайт</th><th>Папка</th>
              <th>Создан</th><th></th></tr></thead>
            <tbody>
              <tr v-for="a in accounts" :key="a.id">
                <td><b class="mono">{{ a.system_login }}</b>
                  <div class="faint" style="font-size:11px">вы указали: {{ a.login }}</div></td>
                <td>{{ a.domain }}</td>
                <td class="mono faint" style="overflow-wrap:anywhere">{{ a.path }}</td>
                <td class="faint">{{ a.created || '—' }}</td>
                <td>
                  <div class="actions-cell">
                    <button class="btn sm" @click="openPassword(a)">Пароль</button>
                    <button class="btn sm danger" @click="remove(a)">
                      <UiIcon name="trash" :size="13" /></button>
                  </div>
                </td>
              </tr>
              <tr v-if="!accounts.length">
                <td colspan="5" class="empty">
                  SFTP-аккаунтов пока нет. Создайте первый — он будет привязан к папке сайта.
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div v-if="!sites.length" class="notice warn" style="margin-top:12px">
        Нет сайтов с папкой public_html — сначала создайте сайт.
      </div>
    </template>

    <AppModal :open="dlg" :title="editId ? 'Новый пароль SFTP' : 'Новый SFTP-аккаунт'"
              @close="dlg = false">
      <div v-if="formErr" class="notice err">{{ formErr }}</div>
      <div v-if="!editId" class="field">
        <label>Сайт</label>
        <UiSelect v-model="form.site_id" :options="siteOptions" />
      </div>
      <div class="field">
        <label>Логин</label>
        <input v-model="form.login" type="text" class="mono"
               :disabled="!!editId" autocomplete="off" placeholder="site_admin">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Вход будет под именем <b class="mono">hp_{{ form.login || 'логин' }}</b>.
        </div>
      </div>
      <PwField v-model="form.password" :label="editId ? 'Новый пароль' : 'Пароль'"
               hint="Минимум 8 символов." />
      <template #footer>
        <button class="btn primary" :disabled="saving || !form.login.trim() || form.password.length < 8"
                @click="save()">
          <UiIcon name="check" :size="15" /> {{ saving ? 'Сохраняю…' : 'Сохранить' }}</button>
        <button class="btn" @click="dlg = false">Отмена</button>
      </template>
    </AppModal>
  </div>
</template>
