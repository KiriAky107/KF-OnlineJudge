<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, type FormInstance, type FormRules, type InputInstance } from 'element-plus'
import { api } from '../api/client'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { showActionError } from '../lib/actionError'
import AccountCodeField from './AccountCodeField.vue'

const props = defineProps<{ email?: string | null }>()
const { refresh } = useSession()
const controller = new AbortController()
const required = ref<boolean>()
const error = useFeedback()
const busy = ref(false)
const emailForm = ref<FormInstance>()
const emailInput = ref<InputInstance>()
const passwordForm = ref<FormInstance>()
const binding = reactive({ email: '', current_password: '', code: '' })
const passwords = reactive({ old_password: '', new_password: '', code: '' })
const codeField = computed(() => ({
  required: true,
  pattern: /^[0-9]{6}$/,
  message: t('请输入邮件中的六位验证码'),
}))
const emailRules = computed<FormRules<typeof binding>>(() => ({
  email: [{ required: true, type: 'email', message: t('请输入有效的邮箱地址') }],
  current_password: [{ required: true, message: t('请输入当前密码') }],
  code: required.value ? [codeField.value] : [],
}))
const passwordRules = computed<FormRules<typeof passwords>>(() => ({
  old_password: required.value ? [] : [{ required: true, message: t('请输入当前密码') }],
  new_password: [{ required: true, min: 8, max: 128, message: t('请输入 8 至 128 位密码') }],
  code: required.value ? [codeField.value] : [],
}))

watch(
  () => binding.email,
  () => {
    binding.code = ''
  },
)
watch(
  () => props.email,
  () => {
    passwords.code = ''
  },
)

async function loadPolicy() {
  error.value = ''
  try {
    const policy = unwrap(
      await api.GET('/api/v1/auth/me/security-policy', { signal: controller.signal }),
    )
    required.value = policy.email_verification_required
  } catch (cause) {
    if (!controller.signal.aborted) error.value = () => errorText(cause)
  }
}

onMounted(loadPolicy)
onBeforeUnmount(() => controller.abort())

function requestEmailCode(signal: AbortSignal) {
  return api.POST('/api/v1/auth/me/email/code', {
    headers: csrfHeaders(),
    body: { email: binding.email },
    signal,
  })
}
function requestPasswordCode(signal: AbortSignal) {
  return api.POST('/api/v1/auth/me/password/code', { headers: csrfHeaders(), signal })
}

async function save(form: FormInstance | undefined, action: () => Promise<void>, message: string) {
  if (busy.value || !form || !(await form.validate().catch(() => false))) return
  busy.value = true
  try {
    await action()
    form.resetFields()
    await refresh()
    ElMessage.success(message)
  } catch (cause) {
    showActionError(cause)
    if (cause instanceof ApiError && (cause.status === 403 || cause.status === 422))
      await loadPolicy()
  } finally {
    busy.value = false
  }
}

function bindEmail() {
  return save(
    emailForm.value,
    async () => {
      unwrap(
        await api.PUT('/api/v1/auth/me/email', {
          headers: csrfHeaders(),
          body: {
            email: binding.email,
            current_password: binding.current_password,
            code: required.value ? binding.code : undefined,
          },
        }),
      )
    },
    t('邮箱已保存'),
  )
}

function changePassword() {
  return save(
    passwordForm.value,
    async () => {
      unwrap(
        await api.PUT('/api/v1/auth/me/password', {
          headers: csrfHeaders(),
          body: {
            new_password: passwords.new_password,
            ...(required.value
              ? { code: passwords.code }
              : { old_password: passwords.old_password }),
          },
        }),
      )
    },
    t('密码已修改，当前会话已刷新'),
  )
}
</script>

<template>
  <p v-if="error" class="security-section" role="alert">
    {{ error }} <el-button text @click="loadPolicy">{{ t('重试') }}</el-button>
  </p>
  <p v-else-if="required === undefined" class="security-section muted" role="status">
    {{ t('正在读取账户安全设置…') }}
  </p>
  <template v-else>
    <section id="account-email" class="security-section">
      <h3>{{ t('绑定／更换邮箱') }}</h3>
      <p class="muted">
        {{ email ? t('已绑定邮箱 {0}', email) : t('尚未绑定邮箱。') }}
      </p>
      <el-form
        ref="emailForm"
        :model="binding"
        :rules="emailRules"
        :disabled="busy"
        :validate-on-rule-change="false"
        label-position="top"
        @submit.prevent="bindEmail"
      >
        <el-form-item :label="t('新邮箱')" prop="email">
          <el-input
            ref="emailInput"
            v-model.trim="binding.email"
            :aria-label="t('新邮箱')"
            type="email"
            maxlength="254"
            autocomplete="email"
          />
        </el-form-item>
        <el-form-item :label="t('当前密码')" prop="current_password">
          <el-input
            v-model="binding.current_password"
            :aria-label="t('当前密码')"
            type="password"
            autocomplete="current-password"
            maxlength="128"
            :validate-event="false"
            @input="emailForm?.clearValidate('current_password')"
          />
        </el-form-item>
        <AccountCodeField
          v-if="required"
          v-model="binding.code"
          :recipient="binding.email"
          :request-code="requestEmailCode"
        />
        <el-button type="primary" native-type="submit">{{ t('保存邮箱') }}</el-button>
      </el-form>
    </section>
    <section class="security-section">
      <h3>{{ t('修改密码') }}</h3>
      <p v-if="required && !email">
        {{ t('本站已开启邮箱验证。请先绑定邮箱，再修改密码。') }}
        <a class="text-link" href="#account-email" @click.prevent="emailInput?.focus()">
          {{ t('前往绑定邮箱') }}
        </a>
      </p>
      <el-form
        v-else
        ref="passwordForm"
        :model="passwords"
        :rules="passwordRules"
        :disabled="busy"
        :validate-on-rule-change="false"
        label-position="top"
        @submit.prevent="changePassword"
      >
        <AccountCodeField
          v-if="required && email"
          :key="email"
          v-model="passwords.code"
          :recipient="email"
          :request-code="requestPasswordCode"
        />
        <el-form-item v-else :label="t('当前密码')" prop="old_password">
          <el-input
            v-model="passwords.old_password"
            :aria-label="t('当前密码')"
            type="password"
            autocomplete="current-password"
            maxlength="128"
            :validate-event="false"
            @input="passwordForm?.clearValidate('old_password')"
          />
        </el-form-item>
        <el-form-item :label="t('新密码')" prop="new_password">
          <el-input
            v-model="passwords.new_password"
            :aria-label="t('新密码')"
            type="password"
            autocomplete="new-password"
            maxlength="128"
            :placeholder="t('8 至 128 个字符')"
            :validate-event="false"
            @input="passwordForm?.clearValidate('new_password')"
          />
        </el-form-item>
        <el-button type="primary" native-type="submit">{{ t('保存新密码') }}</el-button>
      </el-form>
    </section>
  </template>
</template>

<style scoped>
.security-section {
  border-top: 1px solid var(--el-border-color);
  margin-top: clamp(20px, 2vw, 28px);
  padding-top: clamp(20px, 2vw, 28px);
}
.security-section h3 {
  margin: 0 0 12px;
  font-size: var(--el-font-size-base);
  font-weight: 650;
}
.security-section p {
  margin: 0 0 12px;
  overflow-wrap: anywhere;
}
</style>
