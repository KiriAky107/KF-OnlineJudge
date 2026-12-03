<script setup lang="ts">
import { computed } from 'vue'
import { useSession } from '../composables/useSession'
const apiOrigin = import.meta.env.VITE_API_BASE_URL || ''
const props = defineProps<{
  username: string
  nickname?: string | null
  avatarId?: string | null
}>()
const { user } = useSession()
const account = computed(() => (user.value?.username === props.username ? user.value : undefined))
const image = computed(() => account.value?.avatar_id ?? props.avatarId)
const initial = computed(() =>
  (account.value?.nickname ?? props.nickname ?? props.username)[0]?.toUpperCase(),
)
</script>
<template>
  <span class="account-avatar" aria-hidden="true">
    <img v-if="image" :src="apiOrigin + '/api/v1/auth/avatars/' + image" alt="" />
    <template v-else>{{ initial }}</template>
  </span>
</template>
<style scoped>
.account-avatar {
  display: inline-grid;
  width: var(--avatar-size, 2rem);
  height: var(--avatar-size, 2rem);
  flex: none;
  place-items: center;
  overflow: hidden;
  border-radius: 50%;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-weight: 700;
  vertical-align: middle;
}
.account-avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
</style>
