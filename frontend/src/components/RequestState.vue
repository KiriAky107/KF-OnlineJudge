<script setup lang="ts">
import { t } from '../i18n'
defineProps<{
  kind: 'loading' | 'refresh' | 'empty' | 'error' | 'success'
  message: string
  retry?: () => void
}>()
</script>
<template>
  <div class="request-state" :data-kind="kind" :role="kind === 'error' ? 'alert' : 'status'">
    <span>{{ message }}</span>
    <el-button v-if="retry" size="small" @click="retry()">{{ t('重试') }}</el-button>
    <slot />
    <div v-if="kind === 'loading'" class="skeleton" aria-hidden="true"><i /><i /><i /></div>
  </div>
</template>
<style scoped>
.request-state {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
  padding: 0.8rem;
  color: var(--secondary-ink);
  overflow-wrap: anywhere;
  border-radius: 6px;
}
.request-state[data-kind='empty'] {
  justify-content: center;
  min-height: 6rem;
}
.request-state[data-kind='error'] {
  color: var(--danger-ink);
  background: var(--danger-soft);
}
.request-state[data-kind='success'] {
  color: var(--success-ink);
  background: var(--success-soft);
}
.skeleton {
  width: 100%;
  display: grid;
  gap: 0.5rem;
}
.skeleton i {
  height: 1rem;
  background: var(--surface-raised);
  border-radius: 4px;
}
.skeleton i:nth-child(2) {
  width: 85%;
}
.skeleton i:last-child {
  width: 65%;
}
</style>
