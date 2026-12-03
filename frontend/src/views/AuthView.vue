<script setup lang="ts">
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { type FormInstance, type FormRules } from 'element-plus'
import { useSession } from '../composables/useSession'
import { api } from '../api/client'
import { errorText, unwrap } from '../api/transport'
import { loginReturn } from '../router/loginReturn'
const route = useRoute()
const router = useRouter()
const registering = computed(() => route.path === '/register')
const form = ref<FormInstance>()
const model = reactive({ username: '', password: '', nickname: '', email: '', code: '' })
const busy = ref(false)
const registrationEnabled = ref<boolean>()
const verificationRequired = ref(false)
const sending = ref(false)
const remaining = ref(0)
const sentTo = ref('')
let timer: number | undefined
function countdown(seconds: number) {
  window.clearInterval(timer)
  const until = Date.now() + seconds * 1000
  remaining.value = seconds
  timer = window.setInterval(() => {
    remaining.value = Math.max(0, Math.ceil((until - Date.now()) / 1000))
    if (!remaining.value) window.clearInterval(timer)
  }, 1000)
}
onBeforeUnmount(() => window.clearInterval(timer))
const createdUsername = ref('')
const error = ref(route.query.unavailable ? t('无法连接登录服务。') : '')
const rules = computed<FormRules<typeof model>>(() => ({
  username: [
    {
      required: true,
      pattern: /^[a-z0-9_]{3,24}$/,
      message: t('使用 3 至 24 位小写字母、数字或下划线'),
      trigger: 'blur',
    },
  ],
  email: [{ required: true, type: 'email', message: t('请输入有效的邮箱地址'), trigger: 'blur' }],
  code: [
    {
      required: true,
      pattern: /^[0-9]{6}$/,
      message: t('请输入邮件中的六位验证码'),
      trigger: 'blur',
    },
  ],
  password: [
    { required: true, min: 8, max: 128, message: t('请输入 8 至 128 位密码'), trigger: 'blur' },
  ],
}))
onMounted(async () => {
  if (!registering.value) return
  try {
    const policy = unwrap(await api.GET('/api/v1/auth/register'))
    registrationEnabled.value = policy.enabled
    verificationRequired.value = policy.email_verification_required
  } catch (cause) {
    error.value = errorText(cause)
  }
})

async function sendCode() {
  if (sending.value || remaining.value) return
  if (!(await form.value?.validateField('email').catch(() => false))) return
  sending.value = true
  sentTo.value = error.value = ''
  const email = model.email
  try {
    const result = await api.POST('/api/v1/auth/register/code', { body: { email } })
    if (result.response.status === 429)
      countdown(Number(result.response.headers.get('Retry-After')) || 60)
    countdown(unwrap(result).retry_after_seconds)
    sentTo.value = email
  } catch (cause) {
    showActionError(cause)
  } finally {
    sending.value = false
  }
}

async function submit() {
  if (busy.value) return
  busy.value = true
  try {
    if (!(await form.value?.validate().catch(() => false))) return
    error.value = ''
    if (registering.value) {
      const account = unwrap(
        await api.POST('/api/v1/auth/register', {
          body: {
            username: model.username,
            password: model.password,
            nickname: model.nickname.trim() || null,
            ...(verificationRequired.value ? { email: model.email, code: model.code } : {}),
          },
        }),
      )
      model.password = ''
      model.code = ''
      sentTo.value = ''
      createdUsername.value = account.username
      return
    }
    await useSession().login(model.username, model.password)
    model.password = ''
    await router.replace(loginReturn(route.query.next))
  } catch (cause) {
    showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div class="auth-shell">
    <aside class="auth-art">
      <RouterLink to="/" class="brand"
        ><span class="brand-mark">KF.</span><span class="brand-name">OnlineJudge</span></RouterLink
      >
    </aside>
    <section class="auth-form">
      <h1>{{ registering ? t('创建账号') : t('登录') }}</h1>
      <p v-if="createdUsername" role="status" class="notice-strip">
        {{ t('账号 {0} 注册成功，请使用新账号登录。', createdUsername) }}
      </p>
      <p v-else-if="registering && registrationEnabled === false" class="notice-strip">
        {{ t('本站暂未开放公开注册。如需账号，请联系管理员。') }}
      </p>
      <p v-else-if="registering && registrationEnabled === undefined && !error" role="status">
        {{ t('正在读取注册设置…') }}
      </p>
      <el-form
        v-else-if="!registering || registrationEnabled"
        ref="form"
        :model="model"
        :rules="rules"
        label-position="top"
        @submit.prevent="submit"
      >
        <el-form-item :label="t('登录账号')" prop="username"
          ><el-input
            v-model="model.username"
            autocomplete="username"
            :aria-label="t('登录账号')"
            :placeholder="registering ? t('3 至 24 位小写字母、数字或下划线') : undefined"
        /></el-form-item>
        <el-form-item v-if="registering" :label="t('展示昵称（选填）')" prop="nickname"
          ><el-input
            v-model="model.nickname"
            maxlength="40"
            autocomplete="nickname"
            :placeholder="t('留空时展示登录账号')"
        /></el-form-item>
        <template v-if="registering && verificationRequired">
          <el-form-item :label="t('注册邮箱')" prop="email"
            ><el-input
              v-model.trim="model.email"
              type="email"
              maxlength="254"
              autocomplete="email"
              :aria-label="t('注册邮箱')"
          /></el-form-item>
          <el-form-item :label="t('邮箱验证码')" prop="code">
            <div class="code-fields">
              <el-input
                v-model="model.code"
                inputmode="numeric"
                maxlength="6"
                autocomplete="one-time-code"
                :aria-label="t('邮箱验证码')"
                :placeholder="t('六位数字')"
              />
              <el-button
                native-type="button"
                :disabled="sending || remaining > 0"
                @click="sendCode"
                >{{
                  remaining
                    ? t('{0} 秒后重试', remaining)
                    : sending
                      ? t('发送中…')
                      : t('获取验证码')
                }}</el-button
              >
            </div>
          </el-form-item>
          <p v-if="sentTo" role="status" class="code-sent">
            {{ t('验证码已发送至 {0}，请检查收件箱。', sentTo) }}
          </p>
        </template>
        <el-form-item :label="t('密码')" prop="password"
          ><el-input
            v-model="model.password"
            type="password"
            :autocomplete="registering ? 'new-password' : 'current-password'"
            :placeholder="registering ? t('8 至 128 个字符') : undefined"
            :aria-label="t('密码')"
        /></el-form-item>
        <el-button type="primary" native-type="submit" :loading="busy">{{
          registering ? t('注册') : t('登录')
        }}</el-button>
      </el-form>
      <p v-if="error" role="alert" class="notice-strip">{{ error }}</p>
      <div class="auth-links">
        <RouterLink to="/">{{ t('← 返回首页') }}</RouterLink
        ><RouterLink
          :to="{ path: registering ? '/login' : '/register', query: { next: route.query.next } }"
          >{{ registering ? t('已有账号？去登录') : t('还没有账号？去注册') }}</RouterLink
        >
      </div>
    </section>
  </div>
</template>

<style scoped>
.code-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  width: 100%;
  gap: 8px;
}
.code-sent {
  margin-bottom: 14px;
  color: var(--secondary-ink);
  font-size: 13px;
}
</style>
