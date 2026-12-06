<script setup lang="ts">
/* Брандмауэр: правила ufw — добавление, редактирование, удаление,
   протокол/направление/источник (IP или CIDR, IPv4/IPv6). */
import { ref, onMounted } from 'vue';
import { api } from '../api/client';
import { toast, toastErr } from '../lib/toast';
import { confirmDlg } from '../lib/confirm';
import UiIcon from '../components/UiIcon.vue';
import AppModal from '../components/AppModal.vue';
import UiSelect from '../components/ui/UiSelect.vue';
import IpBadge from '../components/IpBadge.vue';

interface FwRule {
  number: number;
  port: string;
  proto: string;
  action: string;
  direction: string;
  source: string;
  from: string;
  comment: string;
  source_info?: {
    country_code?: string; country_name?: string;
    cloudflare?: boolean; private?: boolean;
  };
}

const active = ref(false);
const backend = ref('');
const rules = ref<FwRule[]>([]);
const banned = ref<string[]>([]);
const loaded = ref(false);
const loadError = ref('');

const dlg = ref(false);
const editNumber = ref(0);
const port = ref('');
const act = ref('allow');
const proto = ref('tcp');
const direction = ref('in');
const source = ref('');
const comment = ref('');
const saving = ref(false);

const ACTION_OPTIONS = [
  { value: 'allow', label: 'Разрешить' },
  { value: 'deny', label: 'Запретить' },
  { value: 'reject', label: 'Отклонить (reject)' },
  { value: 'limit', label: 'Ограничить частоту (limit)' },
];
const PROTO_OPTIONS = [
  { value: 'tcp', label: 'TCP' },
  { value: 'udp', label: 'UDP' },
  { value: 'both', label: 'TCP + UDP' },
];
const DIR_OPTIONS = [
  { value: 'in', label: 'Входящее (in)' },
  { value: 'out', label: 'Исходящее (out)' },
];

function actionCls(a: string): string {
  if (a === 'allow') return 'ok';
  if (a === 'limit') return 'warn';
  return 'err';
}

function actionText(a: string): string {
  return ({ allow: 'разрешено', deny: 'запрещено',
            reject: 'отклонено', limit: 'ограничено' } as any)[a] || a;
}

function dirText(d: string): string {
  return d === 'out' ? 'исходящее' : 'входящее';
}

async function load(): Promise<void> {
  loadError.value = '';
  try {
    const d = await api('/api/firewall');
    active.value = !!d.active;
    backend.value = d.backend || '';
    rules.value = d.rules || [];
    banned.value = d.banned || [];
    loaded.value = true;
  } catch (e) {
    loadError.value = (e as Error).message || String(e);
    toastErr(e);
  }
}

function openAdd(): void {
  editNumber.value = 0;
  port.value = '';
  act.value = 'allow';
  proto.value = 'tcp';
  direction.value = 'in';
  source.value = '';
  comment.value = '';
  dlg.value = true;
}

function openEdit(r: FwRule): void {
  editNumber.value = r.number;
  port.value = r.port;
  act.value = r.action;
  proto.value = r.proto || 'tcp';
  direction.value = r.direction || 'in';
  source.value = r.source || '';
  comment.value = r.comment || '';
  dlg.value = true;
}

async function saveRule(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  try {
    const body = {
      port: port.value.trim(),
      action: act.value,
      proto: proto.value,
      direction: direction.value,
      source: source.value.trim(),
      comment: comment.value.trim(),
    };
    const r = editNumber.value
      ? await api('/api/firewall/update', { method: 'POST',
          body: { ...body, number: editNumber.value } })
      : await api('/api/firewall/add', { method: 'POST', body });
    toast(r.message);
    dlg.value = false;
    await load();
  } catch (e) {
    toastErr(e);
  } finally { saving.value = false; }
}

function delRule(r: FwRule): void {
  confirmDlg('Удалить правило брандмауэра?',
    'Порт ' + r.port + '/' + r.proto + ' · ' + actionText(r.action) +
    ' · ' + r.from + '. Правило будет удалено из ufw.',
    async () => {
      try {
        const res = await api('/api/firewall/delete', { method: 'POST',
          body: { number: r.number } });
        toast(res.message);
        await load();
      } catch (e) { toastErr(e); }
    });
}

onMounted(load);
</script>

<template>
  <div v-table>
    <div v-if="loadError" class="notice err" style="margin-bottom:10px">
      Не удалось загрузить брандмауэр: {{ loadError }}
      <button class="btn sm" style="margin-left:8px" @click="load()">Повторить</button>
    </div>
    <div v-else-if="!loaded" class="notice info" style="margin-bottom:10px">
      Проверяю правила брандмауэра…
    </div>
    <div class="toolbar">
      <span class="pill" :class="!loaded ? 'gray' : active ? 'ok' : 'warn'"><span class="dot"></span>{{ loadError ? 'неизвестно' : !loaded ? 'проверка…' : active ? 'активен' : 'неактивен' }}</span>
      <span class="muted">backend: {{ backend }}</span>
      <span class="spacer"></span>
      <router-link to="/fail2ban" class="btn sm">
        <UiIcon name="shield" :size="14" /> Автобан</router-link>
      <button class="btn sm" title="Обновить список" @click="load()">
        <UiIcon name="refresh" :size="14" /></button>
      <button class="btn primary" @click="openAdd()"><UiIcon name="plus" :size="15" /> Правило</button>
    </div>
    <div class="card" style="padding:6px 10px">
      <div class="twrap">
        <table>
          <thead><tr>
            <th>№</th><th>Порт</th><th>Протокол</th><th>Действие</th>
            <th>Направление</th><th>Источник</th><th>Комментарий</th><th></th>
          </tr></thead>
          <tbody>
            <tr v-for="r in rules" :key="r.number">
              <td class="mono faint">{{ r.number }}</td>
              <td class="mono"><b>{{ r.port }}</b></td>
              <td><span class="pill gray">{{ (r.proto || 'tcp').toUpperCase() }}</span></td>
              <td><span class="pill" :class="actionCls(r.action)">{{ actionText(r.action) }}</span></td>
              <td class="muted">{{ dirText(r.direction) }}</td>
              <td class="mono">
                <IpBadge v-if="r.source_info && (r.source_info.country_code || r.source_info.cloudflare)"
                         :ip="r.source" :info="r.source_info" compact />
                <template v-else>{{ r.from }}</template>
              </td>
              <td class="muted">{{ r.comment || '' }}</td>
              <td>
                <div class="actions-cell">
                  <button class="btn sm" title="Изменить правило" @click="openEdit(r)">
                    <UiIcon name="edit" :size="13" /></button>
                  <button class="btn sm icon danger" title="Удалить правило"
                          @click="delRule(r)">
                    <UiIcon name="trash" :size="13" /></button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-if="!rules.length" class="empty">правил нет</div>
      </div>
      <div class="faint" style="font-size:11.5px;padding:8px 4px">
        Правила ufw применяются сразу. Редактирование заменяет правило
        (сначала удаляется старое, затем добавляется новое; при ошибке
        панель попробует вернуть прежнее).
      </div>
    </div>
    <div v-if="banned.length" class="card">
      <div class="card-h"><span class="card-t">Заблокированные IP (fail2ban)</span></div>
      <span v-for="ip in banned" :key="ip" class="pill err mono" style="margin:3px">{{ ip }}</span>
    </div>

    <AppModal :open="dlg" :title="editNumber ? 'Изменить правило' : 'Новое правило'"
              @close="dlg = false">
      <div class="row">
        <div class="field" style="flex:1">
          <label>Порт</label>
          <input v-model="port" type="text" placeholder="8080, 3000:3010, 60000/udp">
        </div>
        <div class="field" style="flex:1">
          <label>Протокол</label>
          <UiSelect v-model="proto" :options="PROTO_OPTIONS" />
        </div>
      </div>
      <div class="row">
        <div class="field" style="flex:1">
          <label>Действие</label>
          <UiSelect v-model="act" :options="ACTION_OPTIONS" />
        </div>
        <div class="field" style="flex:1">
          <label>Направление</label>
          <UiSelect v-model="direction" :options="DIR_OPTIONS" />
        </div>
      </div>
      <div class="field">
        <label>Источник (IP или подсеть, пусто — любой адрес)</label>
        <input v-model="source" type="text" class="mono"
               placeholder="1.2.3.4 / 10.0.0.0/8 / 2001:db8::/32">
        <div class="faint" style="font-size:11.5px;margin-top:4px">
          Пусто — правило для любого источника. IPv6-адреса и подсети
          поддерживаются. Пример: разрешить панель только с 10.0.0.0/8.
        </div>
      </div>
      <div class="field">
        <label>Комментарий (необязательно)</label>
        <input v-model="comment" type="text" maxlength="100"
               placeholder="например: панель управления">
      </div>
      <template #footer>
        <button class="btn primary" :disabled="saving" @click="saveRule()">
          {{ saving ? 'Сохраняю…' : (editNumber ? 'Сохранить' : 'Добавить') }}</button>
        <button class="btn" :disabled="saving" @click="dlg = false">Отмена</button>
      </template>
    </AppModal>
  </div>
</template>
