<script setup lang="ts">
/* Настоящий SVG-флаг страны (flag-icons), а не эмодзи: на Windows и
   Linux без эмодзи-шрифта региональные индикаторы рисуются как «DE». */
import { computed } from 'vue';

const props = defineProps<{ code?: string }>();
const cc = computed(() => (props.code || '').toLowerCase());
const valid = computed(() => /^[a-z]{2}$/.test(cc.value));
</script>

<template>
  <span v-if="valid" class="cflag fi" :class="'fi-' + cc"
        :title="cc.toUpperCase()"></span>
</template>

<style scoped>
.cflag{display:inline-block;width:18px;height:13px;border-radius:2px;
  background-size:cover;background-position:center;flex:0 0 auto;
  box-shadow:0 0 0 1px rgba(0,0,0,.14);vertical-align:-2px}
.cflag.fi{background-size:cover}
</style>
