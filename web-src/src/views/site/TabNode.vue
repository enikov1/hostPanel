<script setup lang="ts">
/* ============ Вкладка «Node.js» карточки сайта ============ */
import { onMounted, ref } from 'vue';
import { api } from '../../api/client';
import { toast, toastErr } from '../../lib/toast';
import UiIcon from '../../components/UiIcon.vue';
import AppModal from '../../components/AppModal.vue';
import UiSelect from '../../components/ui/UiSelect.vue';
import UiCheckbox from '../../components/ui/UiCheckbox.vue';
import { siteState } from './siteShared';

/* Устанавливаем только реально доступные версии Node.js: иначе сайт
   «на 20» молча работал на системном 18. */
const nodeVersions = ref<string[]>([]);
const nodeDefault = ref('');
onMounted(async () => {
  try {
    const d = await api('/api/nodejs');
    const vs = (d.versions || []).map((v: any) => String(v));
    if (vs.length) nodeVersions.value = vs;
    nodeDefault.value = String(d.default || '');
    const fn = siteState.f_node;
    if (vs.length && fn && !vs.includes(String(fn.version))) {
      fn.version = nodeDefault.value || vs[0];
    }
  } catch (e) { /* оставляем текущее значение */ }
});

/* действия над приложением: restart | npm */
const nodeBusy = ref('');
const nodeErr = ref('');

async function nodeAct(action: string): Promise<void> {
  const s = siteState.site;
  if (!s || nodeBusy.value) return;
  nodeBusy.value = action;
  nodeErr.value = '';
  const call = action === 'npm' ? '/api/sites/npm' : '/api/sites/node';
  try {
    const r = await api(call, { method: 'POST', body: { id: s.id, action } });
    toast(r.message);
  } catch (e: any) {
    nodeErr.value = (e && e.message) || String(e);
    toastErr(e);
  }
  nodeBusy.value = '';
}

/* журнал приложения Node.js */
const logsOpen = ref(false);
const logsDomain = ref('');
const logsLines = ref<string[]>([]);

async function nodeLogsDlg(): Promise<void> {
  const s = siteState.site;
  if (!s) return;
  logsDomain.value = s.domain;
  logsLines.value = [];
  logsOpen.value = true;
  try {
    const d = await api('/api/site/' + s.id + '/node_logs');
    logsLines.value = d.lines || [];
  } catch (e) { logsOpen.value = false; toastErr(e); }
}
</script>

<template>
  <div v-if="siteState.site">
    <template v-if="siteState.site.node && siteState.f_node">
      <UiCheckbox v-model="siteState.f_node.enabled">
        Приложение Node.js включено (systemd-юнит)</UiCheckbox>
      <div class="row">
        <div class="field" style="flex:1">
          <label>Версия</label>
          <UiSelect v-model="siteState.f_node.version"
                    :options="nodeVersions.map(v => ({ value: v, label: v }))" />
          <div class="faint" style="font-size:11.5px;margin-top:4px">
            {{ nodeVersions.length ? 'Установлены: ' + nodeVersions.join(', ')
               : 'Версии Node.js не найдены' }}
          </div>
        </div>
        <div class="field" style="flex:1">
          <label>Порт</label>
          <input v-model.number="siteState.f_node.port" type="number">
        </div>
        <div class="field" style="flex:1">
          <label>Файл запуска</label>
          <input v-model="siteState.f_node.script" type="text">
        </div>
      </div>
      <div v-if="nodeBusy" class="notice info" style="display:flex;align-items:center;gap:10px">
        <span class="spinner"></span>
        <span>{{ nodeBusy === 'npm' ? 'Выполняю npm install — это может занять несколько минут…' : 'Перезапускаю приложение…' }}</span>
      </div>
      <div v-else-if="nodeErr" class="notice err">{{ nodeErr }}</div>
      <div class="row">
        <button class="btn" :disabled="!!nodeBusy" @click="nodeAct('restart')">
          <UiIcon name="refresh" :size="15" /> Перезапустить</button>
        <button class="btn" :disabled="!!nodeBusy" @click="nodeAct('npm')">
          <UiIcon name="down" :size="15" /> npm install</button>
        <button class="btn" @click="nodeLogsDlg()">
          <UiIcon name="file" :size="15" /> Журнал приложения</button>
      </div>
    </template>
    <div v-else class="notice warn">Node.js недоступен для этого сайта</div>

    <AppModal :open="logsOpen" :title="'Журнал Node.js: ' + logsDomain" wide @close="logsOpen = false">
      <div class="logbox"><span class="mono" style="white-space:pre-wrap">{{ logsLines.join('\n') }}</span></div>
      <template #footer>
        <button class="btn" @click="logsOpen = false">Закрыть</button>
      </template>
    </AppModal>
  </div>
</template>
