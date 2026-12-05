<script setup lang="ts">
/* Универсальная заглушка загрузки: спиннер + подпись.
   Используется вместо простого текста «Загрузка…», чтобы переход
   по разделам не выглядел зависшим. */
withDefaults(defineProps<{ text?: string }>(), {
  text: 'Загрузка…',
});
</script>

<template>
  <div class="page-loader">
    <span class="spinner"></span>
    <span>{{ text }}</span>
  </div>
</template>

<style scoped>
.page-loader {
  display: flex; align-items: center; justify-content: center; gap: 10px;
  padding: 56px 10px; color: var(--muted); font-size: 13.5px;
}
.page-loader .spinner { width: 18px; height: 18px; }
</style>
