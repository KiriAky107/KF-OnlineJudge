<script setup lang="ts">
import type { DiscussionSort } from '../api/community'
import { t } from '../i18n'
import UiIcon from './UiIcon.vue'

defineProps<{ label: string }>()
const sort = defineModel<DiscussionSort>({ required: true })
</script>

<template>
  <el-button-group role="group" :aria-label="label">
    <el-button
      :type="sort === 'latest' ? 'primary' : 'default'"
      :aria-pressed="sort === 'latest'"
      @click="sort = 'latest'"
    >
      <span class="sort-label"><UiIcon name="clock" />{{ t('按时间') }}</span>
    </el-button>
    <el-button
      :type="sort === 'likes' ? 'primary' : 'default'"
      :aria-pressed="sort === 'likes'"
      @click="sort = 'likes'"
    >
      <span class="sort-label"><UiIcon name="heart" />{{ t('按点赞量') }}</span>
    </el-button>
  </el-button-group>
</template>

<style scoped>
.sort-label {
  display: inline-flex;
  align-items: center;
  gap: 0.35em;
}
</style>
