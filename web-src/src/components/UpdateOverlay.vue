<script setup lang="ts">
/* Полноэкранная заглушка «Обновление панели»: спиннер, шаги, лог.
   Не даёт пользователю думать, что панель зависла, пока служба
   заменяет файлы и перезапускается. */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { updateState, cancelPanelUpdate } from '../lib/updateState';
import UiIcon from './UiIcon.vue';

const now = ref(Date.now());
let ticker: ReturnType<typeof setInterval> | null = null;

const elapsed = computed(() => {
  const sec = Math.max(0, Math.round((now.value - updateState.started) / 1000));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m ? m + ' мин ' + String(s).padStart(2, '0') + ' с'
           : s + ' с';
});

const title = computed(() => {
  if (updateState.phase === 'error') return 'Обновление не удалось';
  if (updateState.phase === 'ready') return 'Обновление завершено';
  return 'Обновление панели';
});

const phaseText = computed(() => {
  switch (updateState.phase) {
    case 'restart': return 'Панель перезапускается — ждём ответа сервера…';
    case 'ready': return 'Готово! Открываем обновлённую панель…';
    default: return 'Скачиваем архив, заменяем файлы и перезапускаем службу…';
  }
});

onMounted(() => {
  ticker = setInterval(() => { now.value = Date.now(); }, 1000);
});
onBeforeUnmount(() => { if (ticker) clearInterval(ticker); });
</script>

<template>
  <Teleport to="body">
    <div v-if="updateState.active" class="upd-overlay">
      <div class="upd-card">
        <div class="upd-top">
          <span v-if="updateState.phase === 'error'" class="upd-ico err">
            <UiIcon name="x" :size="24" />
          </span>
          <span v-else-if="updateState.phase === 'ready'" class="upd-ico ok">
            <UiIcon name="check" :size="24" />
          </span>
          <span v-else class="upd-spin"></span>
          <div style="flex:1;min-width:0">
            <div class="upd-title">{{ title }}</div>
            <div class="upd-sub">
              <template v-if="updateState.target">
                {{ updateState.from ? 'v' + updateState.from + ' → ' : '' }}v{{ updateState.target }}
              </template>
              <span v-else> </span>
            </div>
          </div>
          <span class="upd-elapsed">{{ elapsed }}</span>
        </div>

        <div v-if="updateState.phase !== 'error'" class="upd-bar">
          <i :class="{ ready: updateState.phase === 'ready' }"></i>
        </div>

        <div class="upd-phase" :class="updateState.phase">
          {{ updateState.phase === 'error' ? updateState.error : phaseText }}
        </div>

        <div v-if="updateState.log.length" class="upd-log">
          {{ updateState.log.join('\n') }}
        </div>

        <div class="upd-hint">
          <template v-if="updateState.phase === 'error'">
            Панель продолжает работать на прежней версии. Лог задачи — в
            Настройках, вкладка «Общие».
          </template>
          <template v-else>
            Не закрывайте страницу — она откроется сама, как только панель
            будет готова. Во время перезапуска сайты продолжают работать.
          </template>
        </div>

        <div v-if="updateState.phase === 'error'" class="row" style="margin-top:14px">
          <button class="btn primary" @click="cancelPanelUpdate()">Закрыть</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style>
.upd-overlay {
  position: fixed; inset: 0; z-index: 500;
  background: rgba(12, 20, 32, .72); backdrop-filter: blur(4px);
  display: flex; align-items: center; justify-content: center;
  padding: 20px;
}
.upd-card {
  width: min(560px, 96vw); background: var(--panel);
  border: 1px solid var(--border); border-radius: 16px;
  box-shadow: 0 24px 70px rgba(0, 0, 0, .45);
  padding: 24px 24px 20px;
}
.upd-top { display: flex; align-items: center; gap: 14px; }
.upd-title { font-size: 17px; font-weight: 700; color: var(--text); }
.upd-sub { font-size: 12.5px; color: var(--muted); margin-top: 3px; }
.upd-elapsed { font-size: 12.5px; color: var(--faint); flex-shrink: 0; }
.upd-spin {
  width: 34px; height: 34px; flex-shrink: 0; border-radius: 50%;
  border: 3px solid var(--border); border-top-color: var(--primary);
  animation: hp-rotate .8s linear infinite;
}
.upd-ico {
  width: 34px; height: 34px; flex-shrink: 0; border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
}
.upd-ico.err { background: var(--err-s); color: var(--err); }
.upd-ico.ok { background: var(--ok-s); color: var(--ok); }
.upd-bar {
  margin-top: 20px; height: 6px; border-radius: 3px;
  background: var(--sel); overflow: hidden;
}
.upd-bar i {
  display: block; width: 42%; height: 100%; border-radius: 3px;
  background: var(--primary);
  animation: upd-run 1.25s ease-in-out infinite;
}
.upd-bar i.ready { width: 100%; animation: none; background: var(--ok); }
@keyframes upd-run {
  0% { transform: translateX(-110%); }
  100% { transform: translateX(340%); }
}
.upd-phase { margin-top: 14px; font-size: 13.5px; color: var(--text); line-height: 1.5; }
.upd-phase.error { color: var(--err); }
.upd-phase.ready { color: var(--ok); }
.upd-log {
  margin-top: 14px; max-height: 170px; overflow: auto;
  background: var(--bg); border: 1px solid var(--border);
  border-radius: 10px; padding: 10px 12px;
  font: 12px/1.55 var(--mono, monospace); color: var(--muted);
  white-space: pre-wrap; overflow-wrap: anywhere;
}
.upd-hint { margin-top: 14px; font-size: 12.5px; color: var(--faint); line-height: 1.55; }
</style>
