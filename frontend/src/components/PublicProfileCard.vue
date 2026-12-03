<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, errorText, unwrap } from '../api/transport'
const props = defineProps<{ username: string }>()
const profile = ref<components['schemas']['PublicProfile']>()
const error = ref('')
watch(
  () => props.username,
  async (username, _, cleanup) => {
    const controller = new AbortController()
    cleanup(() => controller.abort())
    profile.value = undefined
    error.value = ''
    try {
      const result = unwrap(
        await api.GET('/api/v1/auth/users/{username}', {
          params: { path: { username } },
          signal: controller.signal,
        }),
      )
      if (!controller.signal.aborted) profile.value = result
    } catch (cause) {
      if (!controller.signal.aborted)
        error.value =
          cause instanceof ApiError && cause.status === 404
            ? '该用户的公开资料不可用。'
            : errorText(cause)
    }
  },
  { immediate: true },
)
</script>
<template>
  <section class="panel public-profile">
    <p class="muted">公开个人资料</p>
    <template v-if="profile"
      ><h1>{{ profile.nickname ?? profile.username }}</h1>
      <p>@{{ profile.username }}</p></template
    >
    <p v-else-if="error" role="alert">{{ error }}</p>
    <p v-else role="status">正在读取个人资料…</p>
  </section>
</template>
<style scoped>
.public-profile {
  padding: clamp(24px, 4vw, 54px);
  overflow-wrap: anywhere;
}
.public-profile h1 {
  margin: 10px 0;
}
</style>
