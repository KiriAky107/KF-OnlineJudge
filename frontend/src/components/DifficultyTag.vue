<script setup lang="ts">
import { difficultyName } from '../lib/presentation'
import { t } from '../i18n'
import type { components } from '../api/generated/schema'
defineProps<{
  value: string
  level?: components['schemas']['DifficultyLevel'] | null
}>()
</script>
<template>
  <span
    class="difficulty"
    :style="level ? { '--difficulty-color': level.color } : undefined"
    :data-custom="level ? true : undefined"
    :class="{
      'difficulty-easy': value === t('入门') || value === t('简单'),
      'difficulty-medium': value === t('中等'),
      'difficulty-hard': value === t('困难'),
    }"
    >{{ level ? difficultyName(level) : value }}</span
  >
</template>

<style scoped>
.difficulty[data-custom] {
  display: inline-flex;
  align-items: center;
  border: 1px solid color-mix(in srgb, var(--difficulty-color) 55%, var(--surface));
  border-inline-start: 3px solid var(--difficulty-color);
  background: color-mix(in srgb, var(--difficulty-color) 15%, var(--surface));
  color: var(--strong-ink);
}
</style>
