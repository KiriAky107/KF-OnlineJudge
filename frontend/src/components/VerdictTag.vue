<script setup lang="ts">
import { submissionVerdicts, type Verdict } from '../lib/submissionTable'
import JudgementStatus from './JudgementStatus.vue'
defineProps<{ value: Verdict }>()
</script>
<template>
  <JudgementStatus
    :state="value === 'Pending' ? 'queued' : 'finished'"
    :verdict="submissionVerdicts[value]"
  />
</template>
