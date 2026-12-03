<script setup lang="ts">
import { t } from '../i18n'
</script>

<template>
  <div class="editor-skeleton" role="status" :aria-label="t('正在加载代码编辑器')">
    <span>{{ t('正在加载编辑器…') }}</span>
    <i v-for="width in [42, 24, 56, 38, 18]" :key="width" :style="{ width: width + '%' }" />
  </div>
</template>

<style scoped>
.editor-skeleton {
  padding: 1.4rem;
  color: var(--el-text-color-secondary);
  font-size: 0.82rem;
}
.editor-skeleton i {
  display: block;
  height: 0.65rem;
  margin: 1rem 0;
  border-radius: 4px;
  background: var(--el-fill-color-dark);
  animation: editor-pulse 1s ease-in-out infinite alternate;
}
@keyframes editor-pulse {
  to {
    opacity: 0.4;
  }
}
@media (prefers-reduced-motion: reduce) {
  .editor-skeleton i {
    animation: none;
  }
}
</style>
