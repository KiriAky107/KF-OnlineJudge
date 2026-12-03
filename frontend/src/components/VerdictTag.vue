<script setup lang="ts">
import { t } from '../i18n'
import { verdictLabels, type Verdict } from '../lib/submissionTable'
defineProps<{ value: Verdict; full?: boolean }>()
</script>
<template>
  <span class="verdict" :class="`verdict-${value.toLowerCase()}`">{{
    full ? verdictLabels[value] : value === 'Pending' ? t('等待评测') : value
  }}</span>
</template>
