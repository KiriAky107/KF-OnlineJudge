<script setup lang="ts">
import { t } from '../i18n'
import { navigating } from '../router/progress'
</script>
<template>
  <div
    v-if="navigating"
    class="route-progress"
    role="progressbar"
    :aria-label="t('正在切换页面')"
  ></div>
</template>
<style scoped>
.route-progress {
  position: fixed;
  z-index: 4000;
  inset: 0 auto auto 0;
  width: 100%;
  height: 2px;
  background: var(--el-color-primary, #2878cf);
  transform-origin: left;
  animation: route-load 2s cubic-bezier(0.1, 0.65, 0.2, 1) both;
  pointer-events: none;
}
@keyframes route-load {
  from {
    transform: scaleX(0.04);
  }
  to {
    transform: scaleX(0.94);
  }
}
@media (prefers-reduced-motion: reduce) {
  .route-progress {
    animation: none;
  }
}
</style>
