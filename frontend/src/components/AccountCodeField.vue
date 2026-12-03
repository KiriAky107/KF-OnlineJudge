<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { unwrap } from '../api/transport'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'

const props = defineProps<{
  recipient: string
  requestCode: (signal: AbortSignal) => Promise<{
    response: Response
    data?: { retry_after_seconds: number }
    error?: unknown
  }>
}>()
const code = defineModel<string>({ required: true })
const controller = new AbortController()
const sending = ref(false)
const remaining = ref(0)
const sentTo = ref('')
let timer: number | undefined

function countdown(seconds: number) {
  const until = Date.now() + seconds * 1000
  remaining.value = seconds
  timer = window.setInterval(() => {
    remaining.value = Math.max(0, Math.ceil((until - Date.now()) / 1000))
    if (!remaining.value) window.clearInterval(timer)
  }, 1000)
}

async function send() {
  const recipient = props.recipient
  sending.value = true
  sentTo.value = ''
  try {
    const result = await props.requestCode(controller.signal)
    if (controller.signal.aborted) return
    if (result.response.status === 429)
      countdown(Number(result.response.headers.get('Retry-After')) || 60)
    countdown(unwrap(result).retry_after_seconds)
    sentTo.value = recipient
  } catch (cause) {
    if (!controller.signal.aborted) showActionError(cause)
  } finally {
    sending.value = false
  }
}

onBeforeUnmount(() => {
  controller.abort()
  window.clearInterval(timer)
})
</script>

<template>
  <el-form-item :label="t('邮箱验证码')" prop="code">
    <div class="code-fields">
      <el-input
        v-model="code"
        :aria-label="t('邮箱验证码')"
        :placeholder="t('六位数字')"
        inputmode="numeric"
        maxlength="6"
        autocomplete="one-time-code"
      />
      <el-button
        native-type="button"
        :loading="sending"
        :disabled="!recipient || remaining > 0"
        @click="send"
      >
        {{ remaining ? t('{0} 秒后重试', remaining) : t('获取验证码') }}
      </el-button>
    </div>
  </el-form-item>
  <p v-if="sentTo && sentTo === recipient" class="code-sent muted" role="status">
    {{ t('验证码已发送至 {0}，请检查收件箱。', sentTo) }}
  </p>
</template>

<style scoped>
.code-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  width: 100%;
  gap: 0.5rem;
}
.code-sent {
  margin: 0 0 0.75rem;
  font-size: var(--el-font-size-base);
  overflow-wrap: anywhere;
}
</style>
