<script setup lang="ts">
import { t } from '../i18n'

withDefaults(defineProps<{ offset: number; more: boolean; busy: boolean; size?: number }>(), {
  size: 50,
})
defineEmits<{ change: [offset: number] }>()
</script>

<template>
  <nav v-if="offset || more" class="history-pager">
    <el-button :disabled="busy || !offset" @click="$emit('change', Math.max(0, offset - size))">{{
      t('上一页')
    }}</el-button>
    <span aria-live="polite">{{ t('第 {0} 页', 1 + offset / size) }}</span>
    <el-button :disabled="busy || !more" @click="$emit('change', offset + size)">{{
      t('下一页')
    }}</el-button>
  </nav>
</template>

<style scoped>
.history-pager {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  justify-content: center;
  margin-block: 1rem;
}
</style>
