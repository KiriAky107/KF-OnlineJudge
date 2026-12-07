<script setup lang="ts">
defineProps<{ text: string }>()
</script>

<template>
  <pre class="preserved-text" :class="{ 'ends-in-newline': /[\r\n]$/.test(text) }" v-text="text" />
</template>

<style scoped>
.preserved-text {
  white-space: break-spaces;
  overflow-wrap: anywhere;
}
.ends-in-newline::after {
  /* Give the final empty line a line box while leaving the text untouched. */
  content: '';
  display: inline-block;
  inline-size: 0;
  block-size: 1em;
}
</style>
