<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '../api/client'
import { judgingFailure } from '../lib/judgingFailures'
import type { components } from '../api/generated/schema'
import { boundedPoll } from '../api/polling'
import { ApiError, assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import { newRequestId } from '../lib/requestCrypto'
import DisclosureHeading from './DisclosureHeading.vue'

type Batch = components['schemas']['BatchDiagnosticOption']
type Receipt = components['schemas']['BatchDiagnosticView']
type Outcome = components['schemas']['BatchDiagnosticSummary']['outcome']
const props = defineProps<{
  accountId: string
  submissionId: string
  disabled: boolean
  reviewRunId: string
  reviewSessionId: string
  suggested?: boolean
}>()
const lifetime = new AbortController()
const options = ref<Batch[]>([])
const loadingOptions = ref(false)
const optionsError = useFeedback()
const version = ref('')
const selected = ref('')
const requestId = ref('')
const receiptReview = ref<string>()
const receipt = ref<Receipt>()
const expanded = ref(false)
const sending = ref(false)
const monitoring = ref(false)
const message = useFeedback()
const key = `kf-oj:batch-diagnostic:${props.accountId}:${props.reviewSessionId}:${props.submissionId}`
watch(
  () => props.suggested,
  (suggested) => {
    if (suggested) expanded.value = true
  },
  { immediate: true },
)
const terminal = (item: Receipt) => !['queued', 'running', 'cancel_pending'].includes(item.state)
const active = computed(() => receipt.value && !terminal(receipt.value))
const selectedOffer = computed(() =>
  options.value.some((option) => option.manifest_sha256 === selected.value),
)
const states = computed<Record<Receipt['state'], string>>(() => ({
  queued: t('等待诊断'),
  running: t('正在诊断'),
  cancel_pending: t('正在取消，等待清理'),
  cancelled: t('已取消'),
  expired: t('诊断已超时'),
  unavailable: t('此批次暂不可用'),
  observed: t('诊断完成'),
  failed: t('诊断运行失败'),
}))
const outcomes = computed<Record<Outcome, string>>(() => ({
  reference_pending: t('参考解及其给出的预期输出待核对'),
  input_not_verified: t('输入校验未通过'),
  reduction_verified: t('较小输入稳定复现差异'),
  reduction_unverified: t('较小输入未稳定复现差异'),
  accepted: t('对拍结果一致'),
  completed: t('边界测量运行完成'),
  compilation_error: t('编译错误'),
  wrong_answer: t('对拍结果不一致'),
  runtime_error: t('运行错误'),
  resource_limit: t('达到资源上限'),
}))

function remember(id: string) {
  requestId.value = id
  if (!id) {
    receiptReview.value = undefined
    if (!selectedOffer.value) selected.value = options.value[0]?.manifest_sha256 ?? ''
  }
  try {
    if (id)
      sessionStorage.setItem(
        key,
        JSON.stringify({ id, manifest: selected.value, reviewId: receiptReview.value }),
      )
    else sessionStorage.removeItem(key)
  } catch {
    // A blocked storage API only prevents restoring the receipt after a reload.
  }
}

function setStatus(item: Receipt) {
  receipt.value = item
  if (terminal(item)) monitoring.value = false
}

const path = '/api/v1/learning/agent/diagnostic-batches/{request_id}' as const
const poll = boundedPoll({
  load: async (signal) =>
    unwrap(await api.GET(path, { params: { path: { request_id: requestId.value } }, signal })),
  terminal,
  result: setStatus,
  error: (cause) => {
    monitoring.value = false
    if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
      receipt.value = undefined
      if (cause.status === 404) remember('')
    }
    message.value = () => errorText(cause)
  },
  exhausted: () => {
    monitoring.value = false
    message.value = () => t('等待时间已到，可以手动刷新状态。')
  },
  interval: 2000,
  maxTime: 200_000,
})

function refresh() {
  if (!requestId.value) return
  message.value = ''
  monitoring.value = true
  poll.start()
}

async function start() {
  if (!selectedOffer.value || props.disabled || sending.value || active.value || monitoring.value)
    return
  const { signal } = lifetime
  sending.value = true
  message.value = ''
  try {
    const id = requestId.value || newRequestId()
    if (!requestId.value) receiptReview.value = props.reviewRunId
    remember(id)
    const item = unwrap(
      await api.PUT(path, {
        params: { path: { request_id: id } },
        headers: csrfHeaders(),
        body: {
          submission_id: props.submissionId,
          problem_version_id: version.value,
          manifest_sha256: selected.value,
          source_execution_confirmed: true,
          review_run_id: receiptReview.value,
        },
        signal,
      }),
    )
    if (signal.aborted) return
    setStatus(item)
    if (!terminal(item)) refresh()
  } catch (cause) {
    if (signal.aborted) return
    if (cause instanceof ApiError && cause.status !== 409 && cause.status < 500) remember('')
    showActionError(cause)
  } finally {
    sending.value = false
  }
}

async function cancel() {
  const id = requestId.value
  if (!id || sending.value || !active.value) return
  const { signal } = lifetime
  sending.value = true
  try {
    const response = await api.POST(`${path}/cancel`, {
      params: { path: { request_id: id } },
      headers: csrfHeaders(),
      signal,
    })
    if (signal.aborted || requestId.value !== id || !active.value) return
    assertResponse(response)
    refresh()
  } catch (cause) {
    if (!signal.aborted && requestId.value === id && active.value) showActionError(cause)
  } finally {
    sending.value = false
  }
}

function reset() {
  if (sending.value) return
  poll.pause()
  remember('')
  receipt.value = undefined
  message.value = ''
  monitoring.value = false
}

async function loadOptions() {
  const { signal } = lifetime
  if (loadingOptions.value || signal.aborted) return
  loadingOptions.value = true
  try {
    const submission = unwrap(
      await api.GET('/api/v1/submissions/{submission_id}', {
        params: { path: { submission_id: props.submissionId } },
        signal,
      }),
    )
    if (signal.aborted) return
    if (!['c17', 'cpp20'].includes(submission.language)) {
      optionsError.value = ''
      return
    }
    const result = unwrap(
      await api.GET('/api/v1/learning/agent/diagnostic-batches/options', {
        params: {
          query: {
            submission_id: props.submissionId,
            problem_version_id: submission.problem_version_id,
          },
        },
        signal,
      }),
    )
    if (signal.aborted) return
    version.value = submission.problem_version_id
    options.value = result.options
    selected.value = result.options[0]?.manifest_sha256 ?? ''
    optionsError.value = ''
  } catch (cause) {
    if (!signal.aborted) optionsError.value = () => errorText(cause)
    return
  } finally {
    loadingOptions.value = false
  }
  try {
    const stored = JSON.parse(sessionStorage.getItem(key) ?? 'null')
    if (
      typeof stored?.id === 'string' &&
      /^[0-9a-f-]{36}$/.test(stored.id) &&
      typeof stored.manifest === 'string' &&
      /^[0-9a-f]{64}$/.test(stored.manifest)
    ) {
      selected.value = stored.manifest
      requestId.value = stored.id
      receiptReview.value = typeof stored.reviewId === 'string' ? stored.reviewId : undefined
      expanded.value = true
      refresh()
    }
  } catch {
    // The current request remains usable with storage disabled.
  }
}

const syncVisibility = () => poll.visible(!document.hidden)
onMounted(() => {
  document.addEventListener('visibilitychange', syncVisibility)
  syncVisibility()
  void loadOptions()
})
onBeforeUnmount(() => {
  lifetime.abort()
  poll.dispose()
  document.removeEventListener('visibilitychange', syncVisibility)
})
</script>

<template>
  <details
    v-if="options.length || requestId || receipt || optionsError || (loadingOptions && expanded)"
    class="public-diagnostic"
    :open="expanded || undefined"
  >
    <DisclosureHeading icon="monitor" tone="accent">{{ t('批次诊断') }}</DisclosureHeading>
    <div class="diagnostic-body">
      <p v-if="loadingOptions" class="small muted" role="status">{{ t('正在读取诊断批次…') }}</p>
      <div v-else-if="optionsError">
        <p class="small" role="alert">{{ optionsError }}</p>
        <el-button text @click="loadOptions">{{ t('重新读取批次') }}</el-button>
      </div>
      <form v-else-if="!receipt && !monitoring" class="diagnostic-form" @submit.prevent="start">
        <p>
          <RouterLink :to="'/submissions/' + submissionId" :title="submissionId">
            {{ t('提交 {0}', submissionId.slice(0, 8)) }}
          </RouterLink>
          <span class="small muted"> {{ t('· 数据来源为站内登记批次') }}</span>
        </p>
        <label v-if="selectedOffer" class="field">
          {{ t('诊断批次') }}
          <select v-model="selected" :disabled="disabled || sending || Boolean(requestId)">
            <option
              v-for="option in options"
              :key="option.manifest_sha256"
              :value="option.manifest_sha256"
            >
              {{ option.title }} · {{ option.purpose === 'boundary' ? t('边界测量') : t('对拍') }}
            </option>
          </select>
        </label>
        <p v-if="selectedOffer" class="small muted">
          {{ t('运行会把这份提交的源码交给沙箱，用所选批次诊断。') }}
        </p>
        <div class="diagnostic-actions">
          <el-button
            v-if="selectedOffer"
            native-type="submit"
            :loading="sending"
            :disabled="disabled"
          >
            {{ requestId ? t('重试请求') : t('确认运行') }}
          </el-button>
          <el-button v-if="requestId" text :disabled="sending" @click="refresh">{{
            t('刷新状态')
          }}</el-button>
        </div>
      </form>
      <p v-if="monitoring && !receipt" class="small muted" role="status">
        {{ t('正在读取诊断状态…') }}
      </p>
      <p v-if="receipt" class="small" role="status">
        {{ receipt.failure_code ? judgingFailure(receipt.failure_code) : states[receipt.state] }}
      </p>
      <section v-if="receipt?.summary" class="diagnostic-card" :aria-label="t('批次诊断结果')">
        <h3>{{ receipt.summary.purpose === 'boundary' ? t('边界测量') : t('对拍') }}</h3>
        <p>{{ outcomes[receipt.summary.outcome] }}</p>
      </section>
      <div v-if="receipt" class="diagnostic-actions">
        <el-button
          v-if="active && receipt.state !== 'cancel_pending'"
          text
          :disabled="sending"
          @click="cancel"
        >
          {{ t('取消诊断') }}
        </el-button>
        <el-button v-if="active && !monitoring" text :disabled="sending" @click="refresh">
          {{ t('刷新状态') }}
        </el-button>
        <el-button
          v-if="!active && options.length"
          text
          :disabled="disabled || sending"
          @click="reset"
        >
          {{ t('再次诊断') }}
        </el-button>
      </div>
      <p v-if="message" class="small muted" role="status">{{ message }}</p>
    </div>
  </details>
</template>

<style scoped src="./learningDiagnostic.css" />
