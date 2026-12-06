<script setup lang="ts">
/* ============ Страница «IP-адреса» ============
   Адреса интерфейсов сервера + ручные записи (NAT/пулы). Здесь же
   назначается IP по умолчанию для новых сайтов и видно, какие сайты
   используют каждый адрес. */
import { computed, onMounted, reactive, ref } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import PageLoader from '../components/PageLoader.vue';
import UiSelect from '../components/ui/UiSelect.vue';
import UiCheckbox from '../components/ui/UiCheckbox.vue';
import IpBadge from '../components/IpBadge.vue';

interface IpRow {
  ip: string;
  iface: string;
  prefix: number;
  detected: boolean;
  ip_info?: {
    country_code?: string; country_name?: string;
    cloudflare?: boolean; private?: boolean;
  };
  role: 'shared' | 'dedicated';
  owner: string;
  nat: boolean;
  pool: string;
  note: string;
  default: boolean;
  usage: number;
  sites: string[];
}

const loaded = ref(false);
const loadErr = ref('');
const ips = ref<IpRow[]>([]);
const defaultIp = ref('');
const pools = ref<{ name: string; count: number }[]>([]);
const unbound = ref<string[]>([]);

type Filter = 'all' | 'default' | 'used' | 'nat';
const filter = ref<Filter>('all');

const counts = computed(() => ({
  all: ips.value.length,
  used: ips.value.filter((x) => x.usage > 0).length,
  nat: ips.value.filter((x) => x.nat).length,
}));

const visible = computed(() => {
  switch (filter.value) {
    case 'default': return ips.value.filter((x) => x.default);
    case 'used': return ips.value.filter((x) => x.usage > 0);
    case 'nat': return ips.value.filter((x) => x.nat);
    default: return ips.value;
  }
});

async function load(): Promise<void> {
  loadErr.value = '';
  try {
    const d = await api('/api/ips');
    ips.value = d.ips || [];
    defaultIp.value = d.default || '';
    pools.value = d.pools || [];
    unbound.value = d.unbound || [];
    loaded.value = true;
  } catch (e: any) {
    loadErr.value = (e && e.message) || String(e);
    loaded.value = true;
    toastErr(e);
  }
}

function roleText(r: IpRow): string {
  return r.role === 'dedicated' ? 'Выделенный' : 'Общий';
}

function ownerText(r: IpRow): string {
  return r.owner || 'Без владельца';
}

/** «1 сайт / 2 сайта / 5 сайтов». */
function sitesWord(n: number): string {
  const abs = Math.abs(n) % 100;
  const last = abs % 10;
  if (abs > 10 && abs < 20) return 'сайтов';
  if (last === 1) return 'сайт';
  if (last >= 2 && last <= 4) return 'сайта';
  return 'сайтов';
}

/* ---------- создание / редактирование ---------- */
const editOpen = ref(false);
const editIsNew = ref(false);
const saving = ref(false);
const formErr = ref('');
const form = reactive({
  ip: '',
  role: 'shared',
  owner: '',
  nat: false,
  pool: 'default',
  note: '',
});

function openCreate(): void {
  editIsNew.value = true;
  formErr.value = '';
  form.ip = '';
  form.role = 'shared';
  form.owner = '';
  form.nat = false;
  form.pool = 'default';
  form.note = '';
  editOpen.value = true;
}

function openEdit(r: IpRow): void {
  editIsNew.value = false;
  formErr.value = '';
  form.ip = r.ip;
  form.role = r.role;
  form.owner = r.owner || '';
  form.nat = r.nat;
  form.pool = r.pool || 'default';
  form.note = r.note || '';
  editOpen.value = true;
}

async function saveForm(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  formErr.value = '';
  try {
    const r = await api('/api/ips/save', {
      method: 'POST',
      body: {
        ip: form.ip.trim(),
        role: form.role,
        owner: form.owner,
        nat: form.nat,
        pool: form.pool,
        note: form.note,
      },
    });
    toast(r.message);
    editOpen.value = false;
    await load();
  } catch (e: any) {
    formErr.value = (e && e.message) || String(e);
  }
  saving.value = false;
}

async function makeDefault(r: IpRow): Promise<void> {
  if (r.default) return;
  try {
    const res = await api('/api/ips/default', { method: 'POST', body: { ip: r.ip } });
    toast(res.message);
    await load();
  } catch (e) { toastErr(e); }
}

function removeIp(r: IpRow): void {
  confirmDlg('Удалить IP из панели?',
    r.detected
      ? 'IP ' + r.ip + ' назначен на интерфейс сервера: удалится только запись панели, сам адрес останется в системе.'
      : 'IP ' + r.ip + ' будет удалён из списка. Если он используется сайтами, панель не даст удалить.',
    async () => {
      try {
        const res = await api('/api/ips/delete', { method: 'POST', body: { ip: r.ip } });
        toast(res.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

/* ---------- использование / пулы ---------- */
const usageOpen = ref(false);
const usageRow = ref<IpRow | null>(null);

function showUsage(r: IpRow): void {
  usageRow.value = r;
  usageOpen.value = true;
}

const poolsOpen = ref(false);

onMounted(() => { void load(); });
</script>

<template>
  <div v-table>
    <div v-if="loadErr && !ips.length" class="notice err">
      Не удалось загрузить IP-адреса: {{ loadErr }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <PageLoader v-else-if="!loaded" text="Получаем IP-адреса сервера…" />

    <template v-else>
      <div class="toolbar">
        <button class="btn primary" @click="openCreate">
          <UiIcon name="plus" :size="15" /> Создать</button>
        <button class="btn" :class="{ 'primary': filter === 'default' }"
                title="Показать адрес, который получают новые сайты"
                @click="filter = filter === 'default' ? 'all' : 'default'">
          <UiIcon name="check" :size="15" /> IP по умолчанию</button>
        <button class="btn" :class="{ 'primary': filter === 'used' }"
                title="Только адреса, к которым привязаны сайты"
                @click="filter = filter === 'used' ? 'all' : 'used'">
          <UiIcon name="globe" :size="15" /> Использование IP</button>
        <button class="btn" :class="{ 'primary': filter === 'nat' }"
                title="Внешние адреса с пробросом портов"
                @click="filter = filter === 'nat' ? 'all' : 'nat'">
          <UiIcon name="ext" :size="15" /> NAT</button>
        <button class="btn" @click="poolsOpen = true">
          <UiIcon name="server" :size="15" /> Пулы IP-адресов</button>
        <span class="spacer"></span>
        <span class="muted" style="font-size:13px">
          Адресов: {{ counts.all }} · используется: {{ counts.used }}
        </span>
        <button class="btn sm" title="Обновить список" @click="load()">
          <UiIcon name="refresh" :size="14" /></button>
      </div>

      <div class="notice info" style="margin-bottom:14px">
        Сайт привязывается к адресу через <b>listen</b> nginx: выберите IP в
        мастере создания сайта или во вкладке «Основное» карточки сайта.
        Для внешнего (NAT) адреса включите NAT — тогда сайты слушают все
        интерфейсы, а трафик приходит через проброс портов.
        <template v-if="unbound.length">
          <br><b>Без привязки: {{ unbound.length }}</b> —
          {{ unbound.slice(0, 4).join(', ') }}<template v-if="unbound.length > 4"> и др.</template>
          (слушают все адреса; привязку можно задать в карточке сайта).
        </template>
      </div>

      <div class="card" style="padding:6px 10px">
        <div class="twrap">
          <table>
            <thead>
              <tr>
                <th>IP-адрес</th>
                <th>Роль</th>
                <th>Владелец</th>
                <th>Использование IP</th>
                <th>IP по умолчанию</th>
                <th>Параметры</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in visible" :key="r.ip">
                <td>
                  <IpBadge :ip="r.ip" :info="r.ip_info" compact />
                  <span v-if="r.default" class="pill ok">по умолчанию</span>
                  <span v-if="r.nat" class="pill warn">NAT</span>
                  <span v-if="!r.detected && !r.nat" class="pill err">нет на сервере</span>
                  <div class="faint" style="font-size:11.5px;margin-top:3px">
                    <template v-if="r.iface">{{ r.iface }}<template v-if="r.prefix">/{{ r.prefix }}</template></template>
                    <template v-else-if="r.note">{{ r.note }}</template>
                    <template v-else>внешний адрес</template>
                    <template v-if="r.pool !== 'default'"> · пул: {{ r.pool }}</template>
                  </div>
                </td>
                <td>
                  <span class="pill" :class="r.role === 'dedicated' ? 'info' : 'gray'">
                    {{ roleText(r) }}</span>
                </td>
                <td>{{ ownerText(r) }}</td>
                <td>
                  <button class="btn sm" @click="showUsage(r)">
                    {{ r.usage }} {{ sitesWord(r.usage) }}
                  </button>
                </td>
                <td>
                  <span v-if="r.default" class="pill ok"><UiIcon name="check" :size="12" /> да</span>
                  <button v-else class="btn sm" @click="makeDefault(r)">Назначить</button>
                </td>
                <td>
                  <div class="actions-cell">
                    <button class="btn sm" title="Изменить роль, владельца, NAT и пул"
                            @click="openEdit(r)">
                      <UiIcon name="edit" :size="13" /> Изменить</button>
                    <button v-if="!r.detected" class="btn sm"
                            title="Удалить внешний IP из панели"
                            @click="removeIp(r)">
                      <UiIcon name="trash" :size="13" /></button>
                  </div>
                </td>
              </tr>
              <tr v-if="!visible.length">
                <td colspan="6" class="empty">По этому фильтру адресов нет.</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>

    <!-- создание / редактирование -->
    <AppModal :open="editOpen" :title="editIsNew ? 'Новый IP-адрес' : 'IP-адрес ' + form.ip"
              @close="editOpen = false">
      <div v-if="formErr" class="notice err">{{ formErr }}</div>
      <div class="field">
        <label>IP-адрес</label>
        <input v-model="form.ip" type="text" class="mono" :disabled="!editIsNew"
               placeholder="например, 10.130.0.13">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Если адрес уже назначен на сервер, он появился в списке автоматически.
          Здесь можно добавить внешний адрес для NAT.
        </div>
      </div>
      <div class="field">
        <label>Роль</label>
        <UiSelect v-model="form.role"
                  :options="[{ value: 'shared', label: 'Общий' },
                             { value: 'dedicated', label: 'Выделенный' }]" />
      </div>
      <div class="field">
        <label>Владелец</label>
        <input v-model="form.owner" type="text" placeholder="Без владельца">
      </div>
      <div class="field">
        <label>Пул IP-адресов</label>
        <input v-model="form.pool" type="text" class="mono" placeholder="default">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Группа адресов (например, «clients» или «dedicated-1»). Латиница,
          цифры, «-» и «_».
        </div>
      </div>
      <UiCheckbox v-model="form.nat">
        <b>NAT</b>
        <span class="faint" style="display:block;font-size:12px;margin-top:2px">
          Внешний адрес с пробросом портов: сайт слушает все интерфейсы,
          nginx не привязывается к несуществующему локально IP.</span>
      </UiCheckbox>
      <div class="field" style="margin-top:10px">
        <label>Примечание</label>
        <input v-model="form.note" type="text" placeholder="необязательно">
      </div>
      <template #footer>
        <button class="btn primary" :disabled="saving" @click="saveForm()">
          <UiIcon name="check" :size="15" /> {{ saving ? 'Сохраняем…' : 'Сохранить' }}</button>
        <button class="btn" @click="editOpen = false">Отмена</button>
      </template>
    </AppModal>

    <!-- использование IP -->
    <AppModal :open="usageOpen" :title="'Использование IP ' + (usageRow ? usageRow.ip : '')"
              @close="usageOpen = false">
      <template v-if="usageRow">
        <div class="kv" style="margin-bottom:12px">
          <b>Адрес</b><span class="mono">{{ usageRow.ip }}</span>
          <b>Роль</b><span>{{ roleText(usageRow) }}</span>
          <b>Владелец</b><span>{{ ownerText(usageRow) }}</span>
          <b>Привязано сайтов</b><span>{{ usageRow.usage }}</span>
        </div>
        <div v-if="usageRow.sites.length" class="notice info">
          <div v-for="s in usageRow.sites" :key="s" class="mono" style="padding:2px 0">· {{ s }}</div>
        </div>
        <div v-else class="empty">К этому адресу пока не привязан ни один сайт.</div>
      </template>
      <template #footer>
        <button class="btn primary" @click="usageOpen = false">Понятно</button>
      </template>
    </AppModal>

    <!-- пулы -->
    <AppModal :open="poolsOpen" title="Пулы IP-адресов" @close="poolsOpen = false">
      <div v-if="!pools.length" class="empty">Пулов пока нет.</div>
      <div v-for="p in pools" :key="p.name" class="row"
           style="justify-content:space-between;padding:9px 0;border-bottom:1px solid var(--border)">
        <span class="mono">{{ p.name }}</span>
        <span class="pill gray">{{ p.count }} IP</span>
      </div>
      <div class="faint" style="font-size:12px;margin-top:10px">
        Пул задаётся при создании или редактировании IP. Он помогает
        группировать адреса, если на сервере их несколько.
      </div>
      <template #footer>
        <button class="btn primary" @click="poolsOpen = false">Понятно</button>
      </template>
    </AppModal>
  </div>
</template>
