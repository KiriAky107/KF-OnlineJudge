<script setup lang="ts">
defineProps<{ username: string; nickname?: string | null }>()
</script>
<template>
  <span class="identity-name"
    >{{ nickname ?? username }}<small v-if="nickname"> @{{ username }}</small></span
  >
</template>
<style scoped>
.identity-name {
  overflow-wrap: anywhere;
}
small {
  color: var(--secondary-ink);
  font-size: 0.8em;
  font-weight: 400;
}
</style>
