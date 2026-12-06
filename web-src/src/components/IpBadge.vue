<script setup lang="ts">
/* IP + страна (флаг), Cloudflare и пометка поискового робота. */
import { computed } from 'vue';
import type { IpInfo } from '../lib/geo';
import { ipInfoTitle } from '../lib/geo';
import CountryFlag from './CountryFlag.vue';

const props = withDefaults(defineProps<{
  ip: string;
  info?: IpInfo | null;
  compact?: boolean;
  flagOnly?: boolean;
  showIp?: boolean;
}>(), { info: null, compact: false, flagOnly: false, showIp: true });

const title = computed(() => ipInfoTitle(props.ip, props.info));
const cc = computed(() => (props.info?.country_code || '').toUpperCase());
</script>

<template>
  <span class="ipbadge" :title="title">
    <span v-if="showIp" class="mono ipaddr">{{ ip }}</span>
    <span v-if="info?.cloudflare" class="pill info ipb-pill"
          :class="{ 'ipb-mini': flagOnly }"
          title="Cloudflare edge-сервер — банить нельзя">
      {{ flagOnly ? 'CF' : 'Cloudflare' }}</span>
    <template v-else-if="cc">
      <CountryFlag :code="cc" />
      <span v-if="!flagOnly" class="ipcc">{{ compact ? cc : (info?.country_name || cc) }}</span>
    </template>
    <span v-if="info?.bot" class="pill warn ipb-pill"
          :class="{ 'ipb-mini': flagOnly }"
          :title="'Поисковый робот: ' + info.bot">
      {{ flagOnly ? '🤖' : info.bot }}</span>
  </span>
</template>

<style scoped>
.ipbadge{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.ipaddr{font-family:var(--mono)}
.ipcc{font-size:11px;color:var(--faint);letter-spacing:.02em}
.ipb-pill{font-size:10px;padding:1px 5px;line-height:1.5}
.ipb-mini{font-size:10px;padding:0 4px;border-radius:4px}
</style>
