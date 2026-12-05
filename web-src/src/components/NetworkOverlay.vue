<script setup lang="ts">
/* Глобальное окно «нет связи»: вместо ошибок в каждом разделе.
   Панель сама опрашивает сервер и закрывает окно после восстановления. */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { netState, checkNow } from '../lib/network';
import { updateState } from '../lib/updateState';
import UiIcon from './UiIcon.vue';

const visible = computed(() => netState.down && !updateState.active);
const now = ref(Date.now());
let ticker: ReturnType<typeof setInterval> | null = null;

const elapsed = computed(() => {
  const sec = Math.max(0, Math.round((now.value - netState.since) / 1000));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m ? m + ' мин ' + String(s).padStart(2, '0') + ' с' : s + ' с';
});

const title = computed(() => netState.offline
  ? 'Интернет на устройстве отключён'
  : 'Нет связи с панелью');

function reloadPage(): void {
  window.location.reload();
}

onMounted(() => { ticker = setInterval(() => { now.value = Date.now(); }, 1000); });
onBeforeUnmount(() => { if (ticker) clearInterval(ticker); });
</script>

<template>
  <Teleport to="body">
    <div v-if="visible" class="net-overlay">
      <div class="net-card">
        <div class="net-top">
          <span class="net-ico"><UiIcon name="network" :size="24" /></span>
          <div style="flex:1;min-width:0">
            <div class="net-title">{{ title }}</div>
            <div class="net-sub">Пытаемся переподключиться автоматически…</div>
          </div>
          <span class="net-elapsed">{{ elapsed }}</span>
        </div>

        <div class="net-bar"><i></i></div>

        <div class="net-text">
          <template v-if="netState.offline">
            Проверьте Wi-Fi/кабель или VPN на этом устройстве. Как только
            интернет вернётся, панель подключится сама.
          </template>
          <template v-else>
            Сервер временно не отвечает — возможно, перезапускается панель
            или пропала связь с сервером. Не закрывайте страницу: данные
            обновятся автоматически.
          </template>
        </div>

        <div class="net-meta">
          <span class="pill warn">
            <span class="dot"></span>
            {{ netState.checking ? 'проверяю…' : 'попыток: ' + netState.attempts }}
          </span>
          <span class="faint" style="font-size:12px">
            Проверка каждые 2 секунды
          </span>
        </div>

        <div class="row" style="margin-top:16px;gap:8px">
          <button class="btn primary" :disabled="netState.checking" @click="checkNow()">
            <UiIcon name="refresh" :size="15" />
            {{ netState.checking ? 'Проверяю…' : 'Проверить сейчас' }}</button>
          <button class="btn" @click="reloadPage()">Обновить страницу</button>
        </div>

        <div class="net-hint">
          Неудачные операции не повторяются во избежание дублей: после
          восстановления связи нажмите действие ещё раз, если оно не
          выполнилось. Список данных обновится сам.
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style>
.net-overlay {
  position: fixed; inset: 0; z-index: 480;
  background: rgba(12, 20, 32, .68); backdrop-filter: blur(4px);
  display: flex; align-items: center; justify-content: center;
  padding: 20px;
}
.net-card {
  width: min(560px, 96vw); background: var(--panel);
  border: 1px solid var(--border); border-radius: 16px;
  box-shadow: 0 24px 70px rgba(0, 0, 0, .45);
  padding: 24px 24px 20px;
}
.net-top { display: flex; align-items: center; gap: 14px; }
.net-ico {
  width: 38px; height: 38px; flex-shrink: 0; border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  background: var(--warn-s); color: var(--warn);
}
.net-title { font-size: 17px; font-weight: 700; color: var(--text); }
.net-sub { font-size: 12.5px; color: var(--muted); margin-top: 3px; }
.net-elapsed { font-size: 12.5px; color: var(--faint); flex-shrink: 0; }
.net-bar {
  margin-top: 20px; height: 6px; border-radius: 3px;
  background: var(--sel); overflow: hidden;
}
.net-bar i {
  display: block; width: 42%; height: 100%; border-radius: 3px;
  background: var(--warn);
  animation: net-run 1.25s ease-in-out infinite;
}
@keyframes net-run {
  0% { transform: translateX(-110%); }
  100% { transform: translateX(340%); }
}
.net-text { margin-top: 14px; font-size: 13.5px; line-height: 1.55; color: var(--text); }
.net-meta { margin-top: 12px; display: flex; align-items: center; gap: 10px; }
.net-hint { margin-top: 14px; font-size: 12px; color: var(--faint); line-height: 1.55; }
</style>
