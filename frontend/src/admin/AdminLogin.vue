<script setup lang="ts">
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSession } from '../composables/useSession'
import { hasMaintenance } from './intents'
import { loginReturn } from '../router/loginReturn'
const route = useRoute()
const session = useSession(),
  router = useRouter()
const username = ref(''),
  password = ref(''),
  busy = ref(false)
async function login() {
  if (busy.value) return
  busy.value = true
  try {
    await session.login(username.value, password.value)
    await router.replace(
      hasMaintenance(session.user.value) ? loginReturn(route.query.next, '/') : '/forbidden',
    )
  } catch (e) {
    showActionError(e)
  } finally {
    password.value = ''
    busy.value = false
  }
}
</script>
<template>
  <section class="admin-real-panel admin-login-panel">
    <h1>{{ t('管理员登录') }}</h1>
    <form class="admin-login-form" @submit.prevent="login">
      <label
        >{{ t('用户名') }}<input v-model="username" autocomplete="username" required maxlength="24"
      /></label>
      <label
        >{{ t('密码')
        }}<input
          v-model="password"
          type="password"
          autocomplete="current-password"
          required
          maxlength="256"
      /></label>
      <button class="admin-primary" :disabled="busy">
        {{ busy ? t('正在登录…') : t('登录') }}
      </button>
    </form>
  </section>
</template>
