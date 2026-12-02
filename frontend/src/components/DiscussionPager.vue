<script setup lang="ts">
defineProps<{ offset: number; next: number | null }>()
defineEmits<{ change: [offset: number] }>()
</script>
<template>
  <nav v-if="offset > 0 || next !== null" class="discussion-pager" aria-label="分页">
    <el-button :disabled="offset === 0" @click="$emit('change', Math.max(0, offset - 20))"
      >上一页</el-button
    >
    <span>第 {{ Math.floor(offset / 20) + 1 }} 页</span>
    <el-button :disabled="next === null" @click="next !== null && $emit('change', next)"
      >下一页</el-button
    >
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
