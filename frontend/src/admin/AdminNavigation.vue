<script setup lang="ts">
import UiIcon from '../components/UiIcon.vue'
import { t } from '../i18n'
import type { adminGroups } from './navigation'

defineProps<{ groups: typeof adminGroups.value; sectionId: string }>()
const emit = defineEmits<{ select: [] }>()
</script>

<template>
  <nav class="admin-app-nav" :aria-label="t('管理导航')">
    <section v-for="group in groups" :key="group.title" :aria-label="group.title">
      <h2>{{ group.title }}</h2>
      <RouterLink
        v-for="link in group.sections"
        :key="link.id"
        :to="link.id === 'overview' ? '/' : '/' + link.id"
        :class="{ active: sectionId === link.id }"
        @click="emit('select')"
      >
        <UiIcon :name="link.icon" /><span>{{ link.title }}</span>
      </RouterLink>
    </section>
  </nav>
</template>
