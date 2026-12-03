<script setup lang="ts">
import { t } from '../i18n'
import { ArrowLeft, ArrowRight } from '@element-plus/icons-vue'
defineProps<{ offset: number; next: number | null }>()
defineEmits<{ change: [offset: number] }>()
</script>
<template>
  <nav v-if="offset > 0 || next !== null" class="discussion-pager" :aria-label="t('分页')">
    <el-button
      size="small"
      :icon="ArrowLeft"
      :aria-label="t('上一页')"
      :title="t('上一页')"
      :disabled="offset === 0"
      @click="$emit('change', Math.max(0, offset - 20))"
    />
    <span>{{ t('第 {0} 页', Math.floor(offset / 20) + 1) }}</span>
    <el-button
      size="small"
      :icon="ArrowRight"
      :aria-label="t('下一页')"
      :title="t('下一页')"
      :disabled="next === null"
      @click="next !== null && $emit('change', next)"
    />
  </nav>
</template>
<style scoped>
.discussion-pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 16px;
}
</style>
