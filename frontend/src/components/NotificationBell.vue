<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useNotificationCounts } from '../composables/useNotificationCounts'
import { t } from '../i18n'
import { notificationCategories } from '../lib/notificationCategories'
import UiIcon from './UiIcon.vue'

const { counts, refresh } = useNotificationCounts()
const route = useRoute()
const menu = ref<HTMLDetailsElement>()
const button = ref<HTMLElement>()
const total = computed(() => counts.value?.total ?? 0)
let timer: number

function close() {
  if (menu.value) menu.value.open = false
}
function escape() {
  close()
  button.value?.focus()
}
function closeOutside(event: PointerEvent) {
  if (!event.composedPath().includes(menu.value!)) close()
}
function refreshVisible() {
  if (!document.hidden) void refresh()
}
watch(() => route.fullPath, close)
onMounted(() => {
  refreshVisible()
  timer = window.setInterval(refreshVisible, 30_000)
  window.addEventListener('focus', refreshVisible)
  document.addEventListener('visibilitychange', refreshVisible)
  document.addEventListener('pointerdown', closeOutside)
})
onUnmounted(() => {
  window.clearInterval(timer)
  window.removeEventListener('focus', refreshVisible)
  document.removeEventListener('visibilitychange', refreshVisible)
  document.removeEventListener('pointerdown', closeOutside)
})
</script>

<template>
  <details
    ref="menu"
    class="notification-bell"
    @toggle="menu?.open && refreshVisible()"
    @keydown.esc.prevent="escape"
  >
    <summary
      ref="button"
      :aria-label="total ? t('通知，{0} 条未读', total) : t('通知')"
      :title="t('通知')"
    >
      <UiIcon name="bell" />
      <span v-if="total" class="unread-badge bell-count" aria-hidden="true">{{ total }}</span>
    </summary>
    <nav class="notification-menu" :aria-label="t('通知分类')">
      <RouterLink
        v-for="category in notificationCategories"
        :key="category.id"
        :to="{ name: 'notifications', params: { category: category.id } }"
        @click="close"
      >
        <UiIcon :name="category.icon" />
        <span>{{ t(category.label) }}</span>
        <span v-if="counts?.[category.id]" class="unread-badge category-count">{{
          counts[category.id]
        }}</span>
      </RouterLink>
    </nav>
  </details>
</template>

<style scoped>
.notification-bell {
  position: relative;
  flex: none;
}
summary {
  position: relative;
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  list-style: none;
  color: var(--secondary-ink);
  border-radius: 8px;
  cursor: pointer;
  font-size: 19px;
}
summary::-webkit-details-marker {
  display: none;
}
summary:hover,
details[open] summary,
.notification-menu a:hover,
.notification-menu a[aria-current='page'] {
  color: var(--accent-ink);
  background: var(--accent-bg);
}
summary:focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 2px;
}
.notification-menu {
  position: absolute;
  inset-inline-end: 0;
  top: calc(100% + 8px);
  z-index: 102;
  width: max-content;
  min-width: 10.5rem;
  padding: 6px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  box-shadow: 0 8px 24px #263d5d24;
}
.notification-menu a {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 11px;
  border-radius: 6px;
  color: var(--strong-ink);
  font-size: 13px;
}
.unread-badge {
  display: inline-grid;
  place-items: center;
  min-width: 18px;
  height: 18px;
  padding-inline: 4px;
  border-radius: 99px;
  background: #bf242c;
  color: #fff;
  font-size: 11px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.bell-count {
  position: absolute;
  top: -1px;
  inset-inline-end: -3px;
  box-shadow: 0 0 0 2px var(--surface);
}
.category-count {
  margin-inline-start: auto;
}
</style>
