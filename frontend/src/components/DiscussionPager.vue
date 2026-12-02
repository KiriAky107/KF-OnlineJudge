<script setup lang="ts">
import { ArrowLeft, ArrowRight } from '@element-plus/icons-vue'
defineProps<{ offset: number; next: number | null }>()
defineEmits<{ change: [offset: number] }>()
</script>
<template>
  <nav v-if="offset > 0 || next !== null" class="discussion-pager" aria-label="分页">
    <el-button
      size="small"
      :icon="ArrowLeft"
      aria-label="上一页"
      title="上一页"
      :disabled="offset === 0"
      @click="$emit('change', Math.max(0, offset - 20))"
    />
    <span>第 {{ Math.floor(offset / 20) + 1 }} 页</span>
    <el-button
      size="small"
      :icon="ArrowRight"
      aria-label="下一页"
      title="下一页"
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
