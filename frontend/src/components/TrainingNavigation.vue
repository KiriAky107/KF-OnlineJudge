<script setup lang="ts">
import { t } from '../i18n'

defineProps<{ section: 'mine' | 'public' }>()
</script>

<template>
  <nav class="panel training-navigation" :aria-label="t('训练集')">
    <RouterLink to="/trainings" :aria-current="section === 'mine' ? 'page' : undefined">
      {{ t('训练集列表') }}
    </RouterLink>
    <RouterLink to="/trainings/public" :aria-current="section === 'public' ? 'page' : undefined">
      {{ t('公开训练集') }}
    </RouterLink>
  </nav>
</template>

<style scoped>
.training-navigation {
  display: flex;
  gap: 0.5rem;
  margin-block: 0 1rem;
  padding: 0.35rem;
}
.training-navigation a {
  padding: 0.5rem 0.85rem;
  border-radius: 6px;
}
.training-navigation a[aria-current='page'] {
  color: var(--accent-ink);
  background: var(--accent-bg);
  font-weight: 600;
}
</style>
