<script setup lang="ts">
/* Виджет фонового резервного копирования (левый нижний угол). */
import { computed, onMounted } from 'vue';
import { backupTask, dismissBackupTask, refreshBackupTask } from '../lib/backupTask';
import { fmtSize } from '../lib/format';
import UiIcon from './UiIcon.vue';

const visible = computed(() =>
  backupTask.visible && (backupTask.running || backupTask.done || !!backupTask.error));

const title = computed(() => {
  if (backupTask.running) return 'Создаётся резервная копия';
  if (backupTask.error) return 'Резервная копия не создана';
  return 'Резервная копия готова';
});

const subtitle = computed(() => {
  if (backupTask.scope) {
    return backupTask.scope.replace(/^(?:mysql|pg):/, '');
  }
  if (backupTask.backup?.sites?.length) return backupTask.backup.sites.join(', ');
  if (backupTask.backup?.dbs?.length) {
    return backupTask.backup.dbs.map((x) => x.split(':').slice(-1)[0]).join(', ');
  }
  return 'все сайты и базы';
});

const logTail = computed(() => (backupTask.log || []).slice(-5));
const pct = computed(() => Math.max(0, Math.min(100, Number(backupTask.progress) || 0)));

onMounted(() => { void refreshBackupTask(true, false); });
</script>

<template>
  <div v-if="visible" class="bk-widget" role="status" aria-live="polite">
    <div class="bk-h">
      <span class="bk-ico" :class="{ err: !!backupTask.error, ok: !backupTask.running && !backupTask.error }">
        <UiIcon :name="backupTask.error ? 'x' : (backupTask.running ? 'archive' : 'check')" :size="15" />
      </span>
      <div class="bk-title">
        <b>{{ title }}</b>
        <span class="faint">{{ subtitle }}</span>
      </div>
      <button v-if="!backupTask.running" class="bk-x" type="button"
              title="Закрыть" @click="dismissBackupTask()">×</button>
    </div>

    <template v-if="backupTask.running">
      <div class="bk-phase">
        <span>{{ backupTask.phase || 'подготовка' }}</span>
        <b class="mono">{{ pct }}%</b>
      </div>
      <div class="bk-bar"><i :style="{ width: pct + '%' }"></i></div>
    </template>
    <div v-else-if="backupTask.error" class="bk-err">{{ backupTask.error }}</div>
    <div v-else-if="backupTask.backup" class="bk-done">
      {{ fmtSize(backupTask.backup.size) }} ·
      {{ backupTask.backup.remote === 'ok'
        ? 'удалённо: ' + (backupTask.backup.remote_target || 'хранилище')
        : 'локально' }}
    </div>

    <div v-if="backupTask.running && logTail.length" class="bk-log">
      <div v-for="(l, i) in logTail" :key="i">{{ l }}</div>
    </div>
  </div>
</template>

<style scoped>
.bk-widget {
  position: fixed; left: 18px; bottom: 18px; z-index: 1200;
  width: 360px; max-width: calc(100vw - 36px);
  background: var(--panel); border: 1px solid var(--border);
  border-radius: 12px; box-shadow: 0 12px 34px rgba(0, 0, 0, .22);
  padding: 12px 14px; font-size: 12.5px;
}
.bk-h { display: flex; align-items: flex-start; gap: 9px; }
.bk-ico {
  width: 26px; height: 26px; border-radius: 8px; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center;
  background: var(--hover); color: var(--muted);
}
.bk-ico.ok { color: var(--ok); }
.bk-ico.err { color: var(--err); }
.bk-title { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.bk-title b { font-size: 13px; }
.bk-title .faint { font-size: 11.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bk-x {
  background: none; border: 0; color: var(--faint); font-size: 19px;
  line-height: 1; cursor: pointer; padding: 0 2px;
}
.bk-x:hover { color: var(--text); }
.bk-phase { display: flex; justify-content: space-between; margin: 10px 0 5px; color: var(--muted); }
.bk-bar { height: 7px; border-radius: 5px; background: var(--hover); overflow: hidden; }
.bk-bar i { display: block; height: 100%; background: var(--primary); transition: width .3s; }
.bk-log {
  margin-top: 8px; max-height: 88px; overflow: hidden;
  font-family: ui-monospace, monospace; font-size: 10.5px;
  color: var(--faint); line-height: 1.45;
}
.bk-err { margin-top: 9px; color: var(--err); font-size: 12px; word-break: break-word; }
.bk-done { margin-top: 9px; color: var(--muted); }
</style>
