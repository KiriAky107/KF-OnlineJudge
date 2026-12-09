<script setup lang="ts">
import { Lock } from '@element-plus/icons-vue'
import { t } from '../i18n'

defineProps<{ owner?: boolean }>()
</script>

<template>
  <span class="profile-lock muted small" :class="{ 'profile-lock--message': !owner }">
    <el-icon aria-hidden="true"><Lock /></el-icon>
    {{ owner ? t('仅自己可见') : t('该用户未公开此内容') }}
  </span>
</template>

<style scoped>
.profile-lock {
  display: inline-flex;
  gap: 0.4rem;
  align-items: center;
}
.profile-lock--message {
  padding: 0.75rem;
  background: var(--surface-soft);
  border-radius: 6px;
}
</style>
