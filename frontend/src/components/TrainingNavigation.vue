<script setup lang="ts">
import { t } from '../i18n'

defineProps<{ section: 'mine' | 'public' | 'official' | 'all' }>()
</script>

<template>
  <nav class="panel training-navigation" :aria-label="t('训练集')">
    <RouterLink to="/trainings?source=mine" :aria-current="section === 'mine' ? 'page' : undefined">
      {{ t('我的训练') }}
    </RouterLink>
    <RouterLink
      to="/trainings?source=official"
      :aria-current="section === 'official' ? 'page' : undefined"
      >{{ t('官方训练') }}</RouterLink
    >
    <RouterLink to="/trainings/public" :aria-current="section === 'public' ? 'page' : undefined">
      {{ t('公开训练广场') }}
    </RouterLink>
  </nav>
  <p class="muted">
    {{
      section === 'official'
        ? t('按课程或阶段选题，开始后在我的训练查看进度。')
        : section === 'public'
          ? t('搜索他人分享的训练，保存后独立练习。')
          : t('继续练习、跟踪进度或复盘已完成的训练。')
    }}
  </p>
</template>

<style scoped>
.training-navigation {
  display: flex;
  flex-wrap: wrap;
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
