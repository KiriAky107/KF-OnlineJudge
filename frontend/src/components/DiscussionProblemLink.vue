<script setup lang="ts">
import { t } from '../i18n'
import UiIcon from './UiIcon.vue'

defineProps<{ versionId: string }>()
</script>

<template>
  <RouterLink
    class="el-button el-button--primary el-button--small is-plain discussion-problem-link"
    :to="{ name: 'problem-workspace', params: { id: versionId } }"
  >
    <UiIcon name="reading" />{{ t('前往题目') }}
  </RouterLink>
</template>

<style scoped>
.discussion-problem-link {
  gap: 5px;
}
</style>
