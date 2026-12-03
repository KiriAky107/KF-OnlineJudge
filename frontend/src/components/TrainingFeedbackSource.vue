<script setup lang="ts">
import { t } from '../i18n'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'
import { trainingFeedbackRatingLabels } from '../api/trainingRanking'
defineProps<{ evidence: components['schemas']['TrainingFeedbackEvidence']; compact?: boolean }>()
const difficulties = computed(() => ({ easy: t('简单'), medium: t('中等'), hard: t('困难') }))
</script>

<template>
  <p class="small muted">
    {{ t('本人自评 · {0}', trainingFeedbackRatingLabels[evidence.rating]) }}
    <template v-if="!compact">
      {{ t('· 下轮建议优先练习{0}难度', difficulties[evidence.preferred_difficulty]) }}</template
    >
  </p>
</template>

<style scoped>
a {
  color: var(--el-color-primary-dark-2);
}
</style>
