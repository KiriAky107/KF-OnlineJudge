<script setup lang="ts">
import { t } from '../i18n'
import type { components } from '../api/generated/schema'

defineProps<{ proofs: components['schemas']['TrainingPrerequisite'][] }>()
</script>

<template>
  <div class="small muted">
    <span>{{ t('先修依据') }}</span>
    <ul>
      <li v-for="proof in proofs" :key="proof.tag">
        <RouterLink :to="'/submissions/' + proof.evidence.submission_id">
          {{ t('{0} · 通过记录', proof.tag) }}
        </RouterLink>
      </li>
    </ul>
  </div>
</template>
