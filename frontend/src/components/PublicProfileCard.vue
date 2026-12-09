<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import AccountAvatar from './AccountAvatar.vue'
import ProfileSections from './ProfileSections.vue'
import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
const { user } = useSession()
const router = useRouter()
const props = defineProps<{ username: string }>()
const profile = ref<components['schemas']['ProfileDetails']>()
const error = useFeedback()
watch(
  [() => props.username, () => user.value?.id],
  async ([username], _, cleanup) => {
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
      if (controller.signal.aborted) return
      if (
        cause instanceof ApiError &&
        cause.status === 403 &&
        cause.reason === 'profile is private'
      ) {
        ElMessage.warning(errorText(cause))
        const sameOriginReferrer =
          document.referrer && new URL(document.referrer).origin === window.location.origin
        if (
          router.options.history.state.back ||
          (sameOriginReferrer && window.history.length > 1)
        ) {
          router.back()
        } else {
          void router.replace({ name: 'home' })
        }
        return
      }
      error.value = () =>
        cause instanceof ApiError && cause.status === 404
          ? t('该用户的公开资料不可用。')
          : errorText(cause)
    }
  },
  { immediate: true },
)
</script>
<template>
  <div class="public-profile-shell">
    <section class="panel public-profile">
      <p v-if="profile" class="muted">{{ t('个人资料') }}</p>
      <template v-if="profile"
        ><AccountAvatar
          :username="profile.username"
          :nickname="profile.nickname"
          :avatar-id="profile.avatar_id"
        />
        <h1>{{ profile.nickname ?? profile.username }}</h1>
        <p>@{{ profile.username }}</p>
        <p v-if="profile.signature" class="muted">{{ profile.signature }}</p>
      </template>
      <p v-else-if="error" role="alert">{{ error }}</p>
      <p v-else role="status">{{ t('正在读取个人资料…') }}</p>
    </section>
    <ProfileSections v-if="profile" :profile="profile" />
  </div>
</template>
<style scoped>
.public-profile-shell {
  display: grid;
  gap: 0.85rem;
  max-width: 72rem;
  margin-inline: auto;
}
.public-profile {
  padding: clamp(24px, 4vw, 54px);
  overflow-wrap: anywhere;
}
.public-profile h1 {
  margin: 10px 0;
}
</style>
