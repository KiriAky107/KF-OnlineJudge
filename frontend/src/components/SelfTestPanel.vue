<script setup lang="ts">
import { ElCheckbox, ElRadioButton, ElRadioGroup } from 'element-plus'
import 'element-plus/es/components/checkbox/style/css'
import InteractionTimeline from './InteractionTimeline.vue'
import { useFeedback } from '../i18n/feedback'
import { locale, t } from '../i18n'
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import { showActionError } from '../lib/actionError'
import { judgingFailure } from '../lib/judgingFailures'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { activeJudgementPolling, boundedPoll } from '../api/polling'
import { useSession } from '../composables/useSession'
import type { components } from '../api/generated/schema'
import { decodeSample, sample, sampleBytes } from '../lib/publicSample'
import {
  firstDifference,
  compareSelfTestOutput,
  outputPreview,
  presentationDifference,
} from '../lib/selfTestOutput'
import { newRequestId } from '../lib/requestCrypto'
import DisclosureHeading from './DisclosureHeading.vue'
import JudgementStatus from './JudgementStatus.vue'
import UiIcon from './UiIcon.vue'
import PreservedText from './PreservedText.vue'
import SelfTestOutputDiff from './SelfTestOutputDiff.vue'
const props = defineProps<{
  problem: components['schemas']['ProblemDetail']
  language: components['schemas']['SubmissionSummary']['language'] | null
  source: string
  executionUnavailable: boolean
  requestedSample?: number | null
  requestedDiagnostic?: string
  contestKey?: string
}>()
const emit = defineEmits<{
  run: []
  accepted: []
  rejected: [cause: unknown]
  sampleConsumed: [index: number]
}>()
const session = useSession()
const router = useRouter()
const route = useRoute()
const tab = ref('input')
const input = ref('')
const byteLimit = 65536
const encoder = new TextEncoder()
const inputBytes = computed(() => encoder.encode(input.value).length)
const sampleIndex = ref<number | null>(null)
const sampleDiagnostic = ref<string>()
const interactive = computed(() => props.problem.judge_mode === 'interactive')
const inputLabel = computed(() => t(interactive.value ? '交互器输入数据（case.in）' : '自测输入'))
const inputId = useId()
const customExpected = ref('')
const compareCustom = ref(false)
const localOutput = computed(() =>
  !interactive.value && sampleIndex.value === null && compareCustom.value
    ? customExpected.value
    : null,
)
const expected = computed(() =>
  interactive.value || sampleIndex.value === null
    ? null
    : props.problem.samples[sampleIndex.value]?.output,
)
const result = ref<components['schemas']['SelfTestDetail'] | null>(null)
const running = ref(false)
const error = useFeedback()
const notice = useFeedback()
const snapshot = ref<{
  source: string
  stdin: string
  language: string
  expected: string | null
  localOutput: string | null
  sampleIndex: number | null
} | null>(null)
const changed = computed(
  () =>
    snapshot.value &&
    (snapshot.value.source !== props.source ||
      snapshot.value.stdin !== input.value ||
      snapshot.value.language !== props.language ||
      snapshot.value.localOutput !== localOutput.value ||
      snapshot.value.sampleIndex !== sampleIndex.value),
)
let request = new AbortController()
let generation = 0
let poll: ReturnType<typeof boundedPoll<components['schemas']['SelfTestDetail']>> | undefined
let intent: { fingerprint: string; key: string } | undefined
const terminal = (value: components['schemas']['SelfTestDetail']) =>
  ['finished', 'failed', 'cancelled'].includes(value.state)
const completed = computed(
  () => result.value?.state === 'finished' && result.value.verdict === 'accepted',
)
const specialJudge = computed(() => props.problem.judge_mode === 'spj')
const standard = computed(() => !specialJudge.value && !interactive.value)
const expectedBytes = computed(() => {
  if (snapshot.value?.localOutput != null) return encoder.encode(snapshot.value.localOutput)
  const encoded = snapshot.value?.expected
  return encoded == null ? null : sampleBytes(encoded)
})
const expectedText = computed(() => {
  if (!expectedBytes.value) return null
  try {
    return decodeSample(expectedBytes.value)
  } catch {
    return null
  }
})
const inputExpected = computed(() =>
  expected.value == null ? null : outputPreview(sample(expected.value)),
)
const actualOutput = computed(() =>
  result.value?.stdout == null ? null : outputPreview(result.value.stdout),
)
// An invalid byte or NUL in captured stdout is represented by a replacement character.
const stdoutTextAvailable = computed(
  () => result.value?.stdout != null && !result.value.stdout.includes('\uFFFD'),
)
const expectedOutput = computed(() => {
  if (snapshot.value?.localOutput != null) return outputPreview(snapshot.value.localOutput)
  const encoded = snapshot.value?.expected
  return encoded == null ? null : outputPreview(expectedText.value ?? sample(encoded))
})
const previewTruncated = computed(
  () => expectedOutput.value?.truncated || actualOutput.value?.truncated || false,
)
const diffAvailable = computed(
  () => standard.value && expectedText.value !== null && stdoutTextAvailable.value,
)
const comparison = computed(() => {
  const run = result.value
  if (!standard.value || !completed.value || !run || !expectedBytes.value) return null
  if (run.stdout == null || run.stdout_truncated || !stdoutTextAvailable.value) return 'unavailable'
  return compareSelfTestOutput(expectedBytes.value, run.stdout)
})
const comparisonMessage = computed(() => {
  if (comparison.value === 'unavailable') return t('输出无法逐字节核对')
  if (comparison.value !== 'presentation_error') return ''
  const diagnosis = presentationDifference(expectedText.value ?? '', result.value?.stdout ?? '')
  if (diagnosis.kind === 'missing-newline') return t('内容一致，但缺少末尾换行。')
  if (diagnosis.kind === 'extra-trailing-space') return t('第 {0} 行末尾多出空白。', diagnosis.line)
  return t('输出内容一致，但空白或换行格式不匹配。')
})
const displayVerdict = computed(() => {
  if (
    !completed.value ||
    interactive.value ||
    (specialJudge.value && result.value?.checker_message)
  ) {
    return result.value?.verdict ?? null
  }
  return comparison.value === 'unavailable' ? null : comparison.value
})
const statusTone = computed(() => {
  if (displayVerdict.value === 'accepted') return 'success'
  if (displayVerdict.value || result.value?.state === 'failed') return 'error'
  return 'info'
})
function selectSample(index: number) {
  try {
    const text = decodeSample(sampleBytes(props.problem.samples[index]!.input))
    if (
      sampleIndex.value === null &&
      (input.value || customExpected.value || compareCustom.value) &&
      !window.confirm(t('填入样例将替换自定义输入和预期输出，继续吗？'))
    )
      return false
    sampleDiagnostic.value = undefined
    compareCustom.value = false
    customExpected.value = ''
    input.value = text
    sampleIndex.value = index
    error.value = ''
    tab.value = 'input'
    return true
  } catch {
    error.value = () => t('该样例不是文本，请自行填写自测输入。')
    return false
  }
}
function clearSample() {
  sampleIndex.value = null
  sampleDiagnostic.value = undefined
}
function reset() {
  compareCustom.value = false
  customExpected.value = ''
  generation++
  request.abort()
  request = new AbortController()
  poll?.dispose()
  result.value = null
  snapshot.value = null
  tab.value = 'input'
  running.value = false
  error.value = notice.value = ''
  intent = undefined
}
function follow(id: string, current: number) {
  poll?.dispose()
  poll = boundedPoll({
    ...activeJudgementPolling,
    load: async (signal) =>
      unwrap(
        await api.GET('/api/v1/self-tests/{self_test_id}', {
          params: { path: { self_test_id: id } },
          signal,
        }),
      ),
    terminal,
    result: (value) => {
      if (current === generation) {
        result.value = value
        running.value = !terminal(value)
        if (terminal(value)) intent = undefined
      }
    },
    error: (cause) => {
      if (current === generation) {
        error.value = () => errorText(cause)
        running.value = false
      }
    },
    exhausted: () => {
      if (current === generation) {
        notice.value = () => t('自动刷新已暂停。')
        running.value = false
      }
    },
  })
  poll.start()
}
const disabled = computed(
  () =>
    running.value || props.executionUnavailable || !props.language || inputBytes.value > byteLimit,
)
async function run() {
  if (disabled.value || !props.language) return
  if (!session.user.value) {
    await router.push({ path: '/login', query: { next: route.fullPath } })
    return
  }
  const current = ++generation
  request.abort()
  request = new AbortController()
  poll?.dispose()
  error.value = notice.value = ''
  result.value = null
  running.value = true
  tab.value = 'result'
  const body = {
    problem_version_id: props.problem.version_id,
    language: props.language,
    source: props.source,
    stdin: input.value,
    contest_key: props.contestKey,
    public_sample_ordinal: sampleIndex.value ?? undefined,
    diagnostic_request_id: sampleIndex.value === null ? undefined : sampleDiagnostic.value,
  }
  snapshot.value = {
    source: body.source,
    stdin: body.stdin,
    language: body.language,
    expected: expected.value ?? null,
    localOutput: localOutput.value,
    sampleIndex: sampleIndex.value,
  }
  try {
    const fingerprint = JSON.stringify(body)
    if (intent?.fingerprint !== fingerprint) intent = { fingerprint, key: newRequestId() }
    emit('run')
    const value = unwrap(
      await api.POST('/api/v1/self-tests', {
        body: { ...body, idempotency_key: intent.key },
        headers: csrfHeaders(),
        signal: request.signal,
      }),
    )
    if (current !== generation) return
    emit('accepted')
    result.value = value
    if (terminal(value)) {
      running.value = false
      intent = undefined
    } else follow(value.self_test_id, current)
  } catch (cause) {
    if (current === generation) {
      emit('rejected', cause)
      showActionError(cause)
      tab.value = 'input'
      running.value = false
    }
  }
}
function refresh() {
  if (!result.value || terminal(result.value)) return
  error.value = notice.value = ''
  running.value = true
  follow(result.value.self_test_id, generation)
}
watch(
  () => props.problem.version_id,
  () => {
    reset()
    input.value = ''
    clearSample()
    if (props.problem.samples.length) selectSample(0)
  },
  { immediate: true, flush: 'sync' },
)
watch(
  () => session.user.value?.id,
  () => {
    reset()
    input.value = ''
    clearSample()
    if (props.problem.samples.length) selectSample(0)
  },
  { flush: 'sync' },
)
watch(
  [() => props.requestedSample, () => props.requestedDiagnostic, () => session.user.value?.id],
  ([index, diagnostic, owner]) => {
    if (index == null || (diagnostic && !owner)) return
    if (selectSample(index)) sampleDiagnostic.value = diagnostic
    emit('sampleConsumed', index)
  },
  { immediate: true, flush: 'post' },
)
onBeforeUnmount(() => {
  generation++
  request.abort()
  poll?.dispose()
})
</script>
<template>
  <section class="self-test-panel" :aria-label="t('在线自测')">
    <header class="test-toolbar">
      <el-radio-group v-model="tab" size="small" :aria-label="t('自测面板')">
        <el-radio-button value="input">{{ t('测试用例') }}</el-radio-button>
        <el-radio-button value="result">{{ t('运行结果') }}</el-radio-button>
      </el-radio-group>
      <el-button
        size="small"
        type="success"
        plain
        :loading="running"
        :disabled="disabled"
        @click="run"
      >
        {{ t('运行自测') }}
      </el-button>
    </header>

    <p v-if="executionUnavailable" role="status">
      {{ t('判题服务暂不可用，无法提交或运行自测。仍可编辑代码。') }}
    </p>
    <div v-show="tab === 'input'" class="test-body test-input">
      <div v-if="problem.samples.length" class="sample-actions">
        <el-button
          size="small"
          :type="sampleIndex === null ? 'primary' : 'default'"
          :aria-pressed="sampleIndex === null"
          @click="clearSample"
          >{{ t('自定义用例') }}</el-button
        >
        <el-button
          v-for="(_, index) in problem.samples"
          :key="index"
          size="small"
          :type="sampleIndex === index ? 'primary' : 'default'"
          :aria-pressed="sampleIndex === index"
          @click="selectSample(index)"
          >{{ t('样例 {0}', index + 1) }}</el-button
        >
      </div>
      <label v-if="interactive" class="input-label" :for="inputId">
        {{ inputLabel }}
      </label>
      <el-input
        :id="inputId"
        v-model="input"
        type="textarea"
        :rows="5"
        resize="vertical"
        :aria-label="inputLabel"
        :placeholder="interactive ? inputLabel : t('输入自测数据（可留空）')"
        @input="clearSample"
      />
      <p class="input-budget" :class="{ 'field-error': inputBytes > byteLimit }">
        {{
          t('{0} / {1} 字节', inputBytes.toLocaleString(locale), byteLimit.toLocaleString(locale))
        }}
      </p>
      <template v-if="!interactive && sampleIndex === null">
        <el-checkbox v-model="compareCustom">{{
          specialJudge ? t('参考输出（可选）') : t('预期输出（可选）')
        }}</el-checkbox>
        <el-input
          v-if="compareCustom"
          v-model="customExpected"
          type="textarea"
          :rows="4"
          :maxlength="byteLimit"
          :aria-label="specialJudge ? t('参考输出（可选）') : t('预期输出（可选）')"
        />
        <small v-if="compareCustom" class="muted">{{
          specialJudge
            ? t('仅供参考，不参与特判。')
            : t('仅在本地逐字节比较，留空表示预期为空输出。')
        }}</small>
      </template>
      <small v-if="interactive" class="muted">{{ t('交互题每次输出后需刷新缓冲区。') }}</small>
      <details v-if="inputExpected && sampleIndex != null" class="public-expectation">
        <DisclosureHeading icon="document" tone="muted">
          {{
            specialJudge
              ? t('参考输出 · 题面公开样例 {0}', sampleIndex + 1)
              : t('预期输出 · 题面公开样例 {0}', sampleIndex + 1)
          }}
        </DisclosureHeading>
        <p v-if="!specialJudge" class="small muted">
          {{ t('题面给定，运行后与实际输出核对。自测使用工作台当前代码。') }}
        </p>
        <PreservedText tabindex="0" :text="inputExpected.text" />
        <p v-if="inputExpected.truncated" class="small muted">
          {{ t('输出过长，预览最多显示每侧 8 KiB。') }}
        </p>
      </details>
      <p v-if="error" role="alert">{{ error }}</p>
    </div>

    <div v-show="tab === 'result'" class="test-body test-result">
      <div v-if="running || result" class="test-status" :data-tone="statusTone" role="status">
        <div class="test-status-title">
          <span v-if="running && !result" class="test-spinner" aria-hidden="true"></span>
          <span v-if="!result">Creating Self-test</span>
          <JudgementStatus
            v-else
            plain
            :state="result.state"
            :verdict="displayVerdict"
            :language="result.language"
          />
          <span v-if="comparison === 'accepted' && snapshot?.sampleIndex != null">{{
            t('样例 {0} 通过', snapshot.sampleIndex + 1)
          }}</span>
          <span v-if="comparisonMessage">{{ comparisonMessage }}</span>
        </div>
        <div
          v-if="result && (result.cpu_time_us != null || result.memory_peak_bytes != null)"
          class="test-metrics"
        >
          <span v-if="result.cpu_time_us != null"
            ><UiIcon name="clock" /> CPU {{ result.cpu_time_us / 1000 }} ms</span
          >
          <span v-if="result.memory_peak_bytes != null"
            ><UiIcon name="monitor" />
            {{ t('内存 {0} MiB', (result.memory_peak_bytes / 1048576).toFixed(2)) }}</span
          >
        </div>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-if="notice" role="status">{{ notice }}</p>
      <p v-if="!result && !running && !error" class="muted">{{ t('暂无自测结果') }}</p>
      <p v-if="changed" class="muted">{{ t('代码或用例已修改，以下为上次自测的结果。') }}</p>
      <template v-if="result && terminal(result)">
        <p v-if="result.failure_code" role="alert">{{ judgingFailure(result.failure_code) }}</p>
        <p v-if="specialJudge" class="special-judge-note" role="note">
          {{ t('本题为 Special Judge（特判题），因此实际输出可能与题给示例不同。') }}
        </p>
        <section v-if="snapshot" class="result-input">
          <h4>{{ inputLabel }}</h4>
          <PreservedText tabindex="0" :text="snapshot.stdin" />
        </section>
        <template v-if="!interactive">
          <p v-if="previewTruncated" class="small muted" role="note">
            {{ t('输出过长，预览最多显示每侧 8 KiB。') }}
          </p>
          <p v-if="result.stdout_truncated" class="small muted" role="note">
            {{ t('输出已截断') }}
          </p>
          <SelfTestOutputDiff
            v-if="diffAvailable && expectedOutput && actualOutput"
            :expected="expectedOutput.text"
            :actual="actualOutput.text"
            :first="firstDifference(expectedText ?? '', result.stdout ?? '')"
            :truncated="previewTruncated || result.stdout_truncated"
          />
          <div v-else-if="expectedOutput || actualOutput" class="output-pair">
            <section v-if="expectedOutput">
              <h4 v-if="specialJudge">{{ t('参考输出') }}</h4>
              <h4 v-else>{{ t('预期输出') }}</h4>
              <PreservedText tabindex="0" :text="expectedOutput.text" />
            </section>
            <section v-if="actualOutput">
              <h4>{{ t('实际输出') }}</h4>
              <PreservedText tabindex="0" :text="actualOutput.text" />
            </section>
          </div>
        </template>
        <dl
          v-if="result.checker_message || result.compile_diagnostics || result.stderr"
          class="test-output"
        >
          <div v-if="result.checker_message">
            <dt>{{ t(interactive ? '交互器反馈' : 'Checker 反馈') }}</dt>
            <dd><PreservedText tabindex="0" :text="result.checker_message" /></dd>
          </div>
          <div v-if="result.compile_diagnostics">
            <dt>{{ t('编译器返回') }}</dt>
            <dd>
              <PreservedText tabindex="0" :text="result.compile_diagnostics" />
              <small v-if="result.compile_diagnostics_truncated">{{ t('诊断已截断') }}</small>
            </dd>
          </div>
          <div v-if="result.stderr">
            <dt>{{ t('错误输出') }}</dt>
            <dd>
              <PreservedText tabindex="0" :text="result.stderr" />
              <small v-if="result.stderr_truncated">{{ t('输出已截断') }}</small>
            </dd>
          </div>
        </dl>
        <InteractionTimeline
          v-if="
            interactive && (result.interaction_transcript != null || result.transcript_truncated)
          "
          :turns="result.interaction_transcript ?? []"
          :truncated="result.transcript_truncated"
        />
      </template>
      <el-button v-if="result && !running && !terminal(result)" size="small" @click="refresh">{{
        t('刷新结果')
      }}</el-button>
    </div>
  </section>
</template>
<style scoped>
.self-test-panel {
  min-height: 100%;
  display: flex;
  flex-direction: column;
}
.test-toolbar,
.sample-actions,
.test-status-title,
.test-metrics,
.test-metrics > span {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}
.test-toolbar {
  padding: 7px 14px;
  border-bottom: 1px solid var(--el-border-color);
  background: var(--el-fill-color-lighter);
}
.test-body {
  padding: 14px 16px;
  flex: 1;
  background: var(--el-bg-color, #fff);
  font-size: 14px;
}
.test-input {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.test-input :deep(.el-textarea) {
  display: flex;
  flex: 1;
}
.test-input :deep(textarea),
.public-expectation pre,
.result-input pre,
.output-pair pre,
.test-output pre {
  font: 0.9375rem / 1.65 var(--judge-sample-font, ui-monospace, monospace);
}
.input-label {
  font-weight: 600;
}
.input-budget {
  align-self: flex-end;
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}
.test-status {
  margin-bottom: 10px;
  padding: 8px 12px;
  border-radius: 7px;
  border-inline-start: 4px solid currentColor;
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.test-status[data-tone='success'] {
  background: var(--success-soft);
  color: var(--success-ink);
}
.test-status[data-tone='error'] {
  background: var(--danger-soft);
  color: var(--danger-ink);
}
.test-status-title {
  font-size: 14px;
  font-weight: 700;
}
.test-status-title :deep(.verdict) {
  padding: 0;
  font: inherit;
}
.test-metrics {
  margin-top: 3px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.test-spinner {
  width: 13px;
  height: 13px;
  border: 2px solid currentColor;
  border-right-color: transparent;
  border-radius: 50%;
  animation: spin 0.75s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(1turn);
  }
}
@media (prefers-reduced-motion: reduce) {
  .test-spinner {
    animation: none;
  }
}
.special-judge-note {
  margin: 0 0 0.65rem;
  padding: 0.5rem 0.75rem;
  border-radius: 6px;
  background: color-mix(in srgb, var(--el-color-primary) 12%, var(--surface));
  color: var(--accent-ink);
}
.output-pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr));
  gap: 0.65rem;
}
.result-input {
  margin-bottom: 0.65rem;
}
.result-input h4,
.output-pair h4 {
  margin: 0 0 0.3rem;
  font-size: 0.8125rem;
}
.result-input pre,
.output-pair pre {
  margin: 0;
}
.test-output {
  display: grid;
  gap: 8px;
  margin: 8px 0 0;
}
.test-output > div {
  display: grid;
  grid-template-columns: minmax(5.5rem, 15%) minmax(0, 1fr);
  gap: 8px;
  align-items: start;
}
.test-output dt {
  padding-top: 6px;
  font-weight: 600;
}
.public-expectation p,
.public-expectation pre,
.test-output dd,
.test-output pre {
  margin: 0;
}
.public-expectation pre,
.result-input pre,
.output-pair pre,
.test-output pre {
  padding: 6px 9px;
  max-height: 16rem;
  overflow: auto;
  background: var(--el-fill-color-lighter);
  border: 1px solid var(--el-border-color);
  border-radius: 5px;
}
@media (max-width: 470px) {
  .test-output > div {
    grid-template-columns: minmax(0, 1fr);
    gap: 3px;
  }
}
</style>
