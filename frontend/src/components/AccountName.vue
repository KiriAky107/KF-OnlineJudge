<script setup lang="ts">
import { RouterLink } from 'vue-router'

defineProps<{ username?: string | null; nickname?: string | null; disabled?: boolean }>()
</script>

<template>
  <component
    :is="username && !disabled ? RouterLink : 'span'"
    v-bind="username && !disabled ? { to: { name: 'profile', params: { username } } } : {}"
    class="identity-name"
  >
    {{ nickname || username }}<small v-if="nickname && username"> @{{ username }}</small>
  </component>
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
