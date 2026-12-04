<script setup lang="ts">
/* Модальное окно: телепорт в body, слоты body/footer, ширины и блокировка.
   Закрытие: клик по фону, крестик или Escape (пока окно открыто). */
import { computed, watch, onBeforeUnmount } from 'vue';
import { newModalId, openModal, closeModal, isTopModal, modalZ } from '../lib/modal';

const props = withDefaults(defineProps<{
  open: boolean;
  title: string;
  wide?: boolean | 'xwide';
  locked?: boolean;
}>(), { wide: false, locked: false });

import UiIcon from './UiIcon.vue';

const emit = defineEmits<{ close: [] }>();

/* Стек открытых модалок: z-index и Escape считаются по общему порядку
   открытия, иначе окно, открытое позже, могло оказаться под другим. */
const uid = newModalId();
const zIndex = computed(() => modalZ(uid));

function close(): void {
  if (props.locked) return;
  emit('close');
}

/* Escape закрывает открытое окно (глобальный слушатель — окно в Teleport,
   фокус может быть где угодно). Исключение — панель поиска внутри
   редактора: там Esc закрывает только её, а не всё окно. */
function onKey(e: KeyboardEvent): void {
  if (e.key !== 'Escape' || !props.open) return;
  if (!isTopModal(uid)) return;
  const t = e.target as HTMLElement | null;
  if (t && t.closest && t.closest('.find-bar')) return;
  e.stopPropagation();
  close();
}

function closeFromBackdrop(): void {
  // клик по фону закрывает только верхнюю модалку
  if (isTopModal(uid)) close();
}

watch(() => props.open, (v) => {
  if (v) {
    openModal(uid);
    document.addEventListener('keydown', onKey, true);
  } else {
    closeModal(uid);
    document.removeEventListener('keydown', onKey, true);
  }
}, { immediate: true });

onBeforeUnmount(() => {
  closeModal(uid);
  document.removeEventListener('keydown', onKey, true);
});
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modals-root" :class="{ open: open }"
         :style="{ zIndex: zIndex }" @mousedown.self="closeFromBackdrop()">
      <div class="modal" :class="wide === 'xwide' ? 'xwide' : wide ? 'wide' : ''">
        <div class="modal-h">
          {{ title }}
          <button v-if="!locked" class="btn icon modal-x" @click="close()">
            <UiIcon name="x" :size="15" />
          </button>
        </div>
        <!-- тело в форме: браузер не ругается на парольные поля вне формы,
             Enter в поле не приводит к перезагрузке страницы -->
        <div class="modal-b">
          <form class="modal-form" @submit.prevent>
            <slot />
          </form>
        </div>
        <div v-if="$slots.footer" class="modal-f">
          <slot name="footer" />
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style>
/* корневой оверлей — тот же класс, что и в прежней вёрстке */
.modals-root { position: fixed; inset: 0; z-index: 200; display: none;
  align-items: flex-start; justify-content: center;
  background: rgba(20, 30, 45, .45); backdrop-filter: blur(2px);
  overflow-y: auto; padding: 7vh 16px 30px; }
.modals-root.open { display: flex; }
</style>
