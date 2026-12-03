<script setup lang="ts">
import { t } from '../i18n'
import type { components } from '../api/generated/schema'

defineProps<{ coverage: components['schemas']['TrainingGoalCoverage'] }>()
</script>

<template>
  <div class="small">
    <p v-if="coverage.covered.length">{{ t('这组题目覆盖 {0}', coverage.covered.join('、')) }}</p>
    <p v-if="coverage.missing.length" class="muted">
      {{ t('还需安排 {0}', coverage.missing.join('、')) }}
    </p>
  </div>
</template>
