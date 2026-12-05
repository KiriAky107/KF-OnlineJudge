<script setup lang="ts">
import { computed } from 'vue'
import type { components } from '../api/generated/schema'
import { t } from '../i18n'

type Resources = NonNullable<components['schemas']['ModelHint']['review_resources']>
defineProps<{ resources: Resources }>()

const labels = computed<Record<Resources[number], string>>(() => ({
  problem: t('已读取公开题面'),
  evaluations: t('已读取评测统计'),
  code: t('已读取代码改动摘要'),
  batch_diagnostics: t('已读取批量诊断'),
  recent_practice: t('已读取近期做题概览'),
  latest_submissions: t('已读取最新提交'),
  submission_detail: t('已读取提交详情'),
  problem_detail: t('已读取题目信息'),
  problem_samples: t('已读取公开样例'),
  problem_note: t('已读取个人笔记'),
  training_progress: t('已读取训练进度'),
}))
</script>

<template>
  <ul v-if="resources.length" class="resource-badges" :aria-label="t('已读取的资料')">
    <li v-for="resource in resources" :key="resource">{{ labels[resource] }}</li>
  </ul>
</template>

<style scoped>
.resource-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
  list-style: none;
  margin: 0 0 0.5rem;
  padding: 0;
}
.resource-badges li {
  border: 1px solid var(--line);
  border-radius: 1rem;
  color: var(--secondary-ink);
  font-size: 0.8rem;
  padding: 0.12rem 0.55rem;
}
</style>
