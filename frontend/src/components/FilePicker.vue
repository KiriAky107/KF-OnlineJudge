<script setup lang="ts">
defineProps<{ label: string; accept: string; disabled?: boolean }>()
defineEmits<{ change: [event: Event] }>()
</script>

<template>
  <label class="file-picker">
    <input type="file" :accept="accept" :disabled="disabled" @change="$emit('change', $event)" />
    <span>{{ label }}</span>
  </label>
</template>

<style scoped>
.file-picker {
  display: inline-flex;
  position: relative;
  width: fit-content;
  align-items: center;
  padding: 0.45rem 0.8rem;
  border: 1px solid var(--el-border-color);
  border-radius: var(--el-border-radius-base);
  background: var(--el-fill-color-blank);
  color: var(--el-text-color-regular);
  cursor: pointer;
}
.file-picker input {
  position: absolute;
  width: 1px;
  height: 1px;
  clip-path: inset(50%);
}
.file-picker:focus-within {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}
.file-picker:has(:disabled) {
  color: var(--el-text-color-disabled);
  cursor: not-allowed;
}
</style>
