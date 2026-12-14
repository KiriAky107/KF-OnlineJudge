<script setup lang="ts">
import { submissionDetail } from '../api/submissionDetail'
import ListReturn from './ListReturn.vue'
import AccountName from './AccountName.vue'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api/client'
import { judgingFailure } from '../lib/judgingFailures'
import { contestProblemLink } from '../lib/contest'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { activeJudgementPolling, boundedPoll, stopSubmissionPolling } from '../api/polling'
import type { components } from '../api/generated/schema'
import PanelCard from './PanelCard.vue'
import JudgementStatus from './JudgementStatus.vue'
import SubmissionPerformance from './SubmissionPerformance.vue'
import SubmissionReview from './SubmissionReview.vue'
import { editorLanguages, preparationName } from '../composables/judgingLanguage'
import { displayTime } from '../lib/presentation'
import { formatMeasurement } from '../lib/performance'
import { useSiteTheme } from '../composables/useSiteTheme'
import { editorThemePresets, savedEditorTheme, type EditorTheme } from '../lib/editorHighlighting'
import { languageLabels } from '../composables/useCodeDraft'
import { assistantPage, assistantPageContext } from '../lib/assistantNavigation'
const CodeEditor = defineAsyncComponent(() => import('./CodeEditor.vue'))
const props = defineProps<{
  submissionId: string
  evaluationId?: string
  embedded?: boolean
  tracked?: components['schemas']['SubmissionDetail']
  following?: boolean
  theme?: EditorTheme
}>()
const emit = defineEmits<{ selftest: [] }>()
const choices = savedEditorTheme()
const { theme: siteTheme } = useSiteTheme()
const sourceTheme = computed(
  () =>
    props.theme ??
    editorThemePresets[choices.preset][
      choices.appearance === 'site' ? siteTheme.value : choices.appearance
    ],
)
const compilationLabels = computed<Record<components['schemas']['CompilationStatus'], string>>(
  () => ({
    succeeded: t('成功'),
    compilation_error: t('失败'),
    compilation_limit: t('资源超限'),
    cancelled: t('已取消'),
    system_error: t('系统错误'),
  }),
)
const id = computed(() => props.submissionId)
const session = useSession()
const submission = ref<components['schemas']['SubmissionDetail'] | null>(null)
const route = useRoute()
const assistantContext = computed(() =>
  assistantPageContext(route, {
    submission_id: id.value,
    problem_version_id: submission.value?.problem_version_id,
  }),
)
const error = useFeedback()
const notice = useFeedback()
const source = ref<string | null>(null)
const sourceError = useFeedback()
const copyStatus = useFeedback()
const cancelling = ref(false)
const sourceBusy = ref(false)
let request = new AbortController()
let generation = 0
let poll: ReturnType<typeof boundedPoll<components['schemas']['SubmissionDetail']>> | undefined
const terminal = computed(
  () => !!submission.value && ['finished', 'failed', 'cancelled'].includes(submission.value.state),
)
const cases = computed(() => submission.value?.result?.cases ?? [])
const firstFailure = computed(() => cases.value.find((row) => row.verdict !== 'accepted'))
const expanded = ref(false)
const shownCases = computed(() =>
  expanded.value || cases.value.length <= 8
    ? cases.value
    : firstFailure.value
      ? [firstFailure.value]
      : [],
)
const editor = ref<InstanceType<typeof CodeEditor>>()
const sourcePane = ref<HTMLElement>()
const compilerLine = computed(() => {
  if (submission.value?.verdict !== 'compilation_error') return undefined
  const match = submission.value.result?.diagnostics?.match(
    /(?:[\w.-]+\.(?:c|cpp|cc|java):|File "[^"]+\.py", line )(\d+)/,
  )
  const line = Number(match?.[1])
  return line > 0 && line <= (source.value?.split('\n').length ?? 0) ? line : undefined
})
watch(
  editor,
  (instance) => {
    const line = Number(route.query.line)
    if (!props.embedded && instance && Number.isInteger(line) && line > 0) {
      sourcePane.value?.scrollIntoView({ block: 'center' })
      instance.revealLine(line)
    }
  },
  { flush: 'post' },
)
async function viewSource() {
  if (source.value === null) {
    await readSource()
    await nextTick()
  }
  sourcePane.value?.scrollIntoView({ block: 'center' })
  if (compilerLine.value) editor.value?.revealLine(compilerLine.value)
}
const suggestion = computed(() => {
  switch (submission.value?.verdict) {
    case 'wrong_answer':
      return t('用小样例核对边界条件和输出。')
    case 'presentation_error':
      return t('检查行尾空格、分隔符和换行。')
    case 'compilation_error':
      return t('对照提交时的源码检查编译诊断。')
    case 'runtime_error':
      return t('检查越界、除零和递归深度。')
    case 'time_limit_exceeded':
      return t('检查循环终止条件和算法复杂度。')
    case 'memory_limit_exceeded':
      return t('检查数组大小、递归栈和峰值内存。')
    case 'output_limit_exceeded':
      return t('检查输出循环和调试信息。')
    case 'system_error':
      return t('刷新任务状态，若仍异常请联系管理员。')
    default:
      return ''
  }
})
const selfTestLink = computed(() => {
  const item = submission.value!
  const target = item.contest_key
    ? contestProblemLink(item.submitted_problem_version_id, item.contest_key)
    : { path: '/problems/' + item.submitted_problem_version_id, query: {} }
  return { ...target, query: { ...target.query, panel: 'selftest' } }
})
const passedCases = computed(() => cases.value.filter((row) => row.verdict === 'accepted').length)
const sourceHeight = computed(() =>
  Math.min(520, Math.max(144, (source.value?.split('\n').length ?? 1) * 20 + 30)),
)
function cpuTime(value?: number | null) {
  return value == null ? '—' : `${formatMeasurement(value, 'cpu_microseconds')} ms`
}
function memory(value?: number | null) {
  return value == null ? '—' : `${formatMeasurement(value, 'bytes')} MiB`
}
function visibility() {
  poll?.visible(document.visibilityState === 'visible')
}
function reset() {
  expanded.value = false
  const current = ++generation
  request.abort()
  request = new AbortController()
  poll?.dispose()
  submission.value = null
  source.value = null
  error.value = ''
  notice.value = ''
  sourceError.value = ''
  copyStatus.value = ''
  cancelling.value = sourceBusy.value = false
  if (!session.user.value) {
    error.value = () => t('请登录后读取个人提交。')
    return
  }
  const submissionId = props.submissionId
  const evaluationId = props.evaluationId
  poll = boundedPoll({
    ...activeJudgementPolling,
    load: (signal) => submissionDetail(session.user.value?.id, submissionId, evaluationId, signal),
    terminal: (value) => props.following || stopSubmissionPolling(value),
    result: (s) => {
      if (current === generation) {
        const firstResult = !submission.value
        submission.value = s
        error.value = ''
        if (firstResult && !props.embedded && Number(route.query.line) > 0) void readSource()
      }
    },
    error: (cause) => {
      if (current === generation) {
        error.value = () => errorText(cause)
        if (!(cause instanceof ApiError && [401, 403, 404].includes(cause.status))) return
        submission.value = null
        if (sourceBusy.value) {
          request.abort()
          request = new AbortController()
        }
        source.value = null
        sourceError.value = ''
      }
    },
    exhausted: () => {
      if (current === generation) notice.value = () => t('自动刷新已暂停，可手动刷新状态。')
    },
  })
  visibility()
  if (props.following) submission.value = props.tracked ?? null
  else poll.start()
}
// The workbench owns its live submission. Fall back to independent
// polling if it switches submissions or stops before the final result.
watch([() => props.tracked, () => props.following], ([value, following], [, wasFollowing]) => {
  if (!session.user.value || !props.embedded) return
  if (following) poll?.pause()
  if (value && value.submission_id === props.submissionId) {
    submission.value = value
    error.value = ''
  }
  if (wasFollowing && !following && (!value || !stopSubmissionPolling(value))) poll?.start()
})
function refresh() {
  if (!poll) return
  error.value = ''
  notice.value = ''
  poll.start()
}
async function cancel() {
  if (props.evaluationId || cancelling.value || !submission.value) return
  const current = generation
  cancelling.value = true
  try {
    unwrap(
      await api.POST('/api/v1/submissions/{submission_id}/cancel', {
        params: { path: { submission_id: props.submissionId } },
        headers: csrfHeaders(),
        signal: request.signal,
      }),
    )
    if (current === generation) {
      notice.value = () => t('取消已受理，等待执行停止与清理确认。')
      poll?.start()
    }
  } catch (cause) {
    if (current === generation) showActionError(cause)
  } finally {
    if (current === generation) cancelling.value = false
  }
}
async function readSource() {
  if (sourceBusy.value || !submission.value) return
  const current = generation
  const signal = request.signal
  sourceBusy.value = true
  sourceError.value = ''
  try {
    const value = unwrap(
      await api.GET('/api/v1/submissions/{submission_id}/source', {
        params: { path: { submission_id: props.submissionId } },
        signal,
      }),
    )
    if (current === generation && !signal.aborted) source.value = value.source
  } catch (cause) {
    if (current === generation && !signal.aborted) sourceError.value = () => errorText(cause)
  } finally {
    if (current === generation) sourceBusy.value = false
  }
}
async function copySource() {
  if (source.value === null) return
  const current = generation
  try {
    await navigator.clipboard.writeText(source.value)
    if (current === generation) copyStatus.value = () => t('已复制源码。')
  } catch {
    if (current === generation) copyStatus.value = () => t('请在源码区域选中并复制。')
  }
}
watch([() => props.submissionId, () => props.evaluationId, () => session.user.value?.id], reset, {
  immediate: true,
  flush: 'sync',
})
onMounted(() => document.addEventListener('visibilitychange', visibility))
onBeforeUnmount(() => {
  generation++
  poll?.dispose()
  request.abort()
  document.removeEventListener('visibilitychange', visibility)
})
</script>
<template>
  <article class="submission-layout" :aria-label="t('提交详情')">
    <LoginPrompt v-if="!session.user.value">{{ t('登录后查看提交详情') }}</LoginPrompt>
    <p v-else-if="error" class="submission-feedback" role="alert">
      {{ error }}
      <el-button size="small" @click="refresh">{{ t('重试') }}</el-button>
    </p>
    <p v-if="notice" class="submission-feedback" role="status">{{ notice }}</p>

    <template v-if="submission">
      <section class="submission-hero" :data-verdict="submission.verdict">
        <div class="submission-hero-main">
          <div>
            <component :is="embedded ? 'h2' : 'h1'" class="submission-verdict">
              <JudgementStatus
                role="status"
                plain
                :result-hidden="submission.result_hidden"
                :state="submission.state"
                :verdict="submission.verdict"
                :language="submission.language"
              />
            </component>
            <p v-if="cases.length">
              {{ t('{0} / {1} 个已执行测试点通过', passedCases, cases.length) }}
            </p>
          </div>
          <div class="submission-actions">
            <el-button size="small" @click="refresh">{{ t('刷新状态') }}</el-button>
            <el-button
              v-if="submission.owned && !evaluationId && !terminal && !submission.result_hidden"
              size="small"
              :loading="cancelling"
              @click="cancel"
              >{{ t('取消评测') }}</el-button
            >
            <RouterLink
              v-if="embedded"
              class="el-button el-button--small"
              :to="'/submissions/' + id"
            >
              {{ t('打开完整详情') }}
            </RouterLink>
          </div>
        </div>
        <div v-if="terminal && !submission.result_hidden" class="outcome">
          <strong v-if="firstFailure"
            >{{ t('首个异常测试点 {0}', firstFailure.position + 1) }} ·
            <JudgementStatus state="finished" :verdict="firstFailure.verdict" plain />
            · CPU {{ cpuTime(firstFailure.cpu_time_us) }} ·
            {{ memory(firstFailure.memory_peak_bytes) }}
          </strong>
          <p v-if="submission.failure_code" role="alert">
            {{ judgingFailure(submission.failure_code) }}
          </p>
          <pre v-if="firstFailure?.checker_message" class="submission-diagnostics">{{
            firstFailure.checker_message
          }}</pre>
          <pre
            v-if="submission.result?.diagnostics"
            class="submission-diagnostics"
            data-testid="compiler-diagnostics"
            >{{ submission.result.diagnostics }}</pre>
          <p v-if="submission.result?.diagnostics_truncated">
            {{ t('{0}诊断已截断。', preparationName(submission.language)) }}
          </p>
          <p v-if="suggestion">{{ suggestion }}</p>
          <div class="submission-actions">
            <el-button :loading="sourceBusy" size="small" @click="viewSource">{{
              compilerLine ? t('查看源码第 {0} 行', compilerLine) : t('查看提交源码')
            }}</el-button>
            <template v-if="submission.owned && submission.verdict !== 'accepted'">
              <el-button v-if="embedded" size="small" type="primary" @click="emit('selftest')">{{
                t('返回自测')
              }}</el-button>
              <RouterLink
                v-else
                class="el-button el-button--primary el-button--small"
                :to="selfTestLink"
                >{{ t('返回自测') }}</RouterLink
              >
              <RouterLink
                v-if="!evaluationId"
                class="text-link"
                :to="assistantPage(route.query, assistantContext, 'submission_review')"
                >{{ t('诊断这次提交') }}</RouterLink
              >
            </template>
          </div>
        </div>
        <dl class="submission-facts">
          <div v-if="submission.submitter || (submission.owned && session.user.value)">
            <dt>{{ t('提交账号') }}</dt>
            <dd>
              <AccountName :username="submission.submitter ?? session.user.value?.username" />
            </dd>
          </div>
          <div>
            <dt>{{ t('语言') }}</dt>
            <dd>{{ languageLabels[editorLanguages[submission.language]] }}</dd>
          </div>
          <div>
            <dt>{{ t('运行 CPU 时间') }}</dt>
            <dd>{{ cpuTime(submission.result?.cpu_time_us) }}</dd>
          </div>
          <div>
            <dt>{{ t('运行内存峰值') }}</dt>
            <dd>{{ memory(submission.result?.memory_peak_bytes) }}</dd>
          </div>
          <div>
            <dt>{{ t('提交时间') }}</dt>
            <dd>
              <time :datetime="submission.created_at">{{
                displayTime(submission.created_at)
              }}</time>
            </dd>
          </div>
        </dl>
        <div class="submission-links">
          <RouterLink
            :to="
              submission.contest_key
                ? contestProblemLink(
                    submission.submitted_problem_version_id,
                    submission.contest_key,
                  )
                : '/problems/' + submission.submitted_problem_version_id
            "
          >
            {{
              submission.submitted_problem_version_id === submission.problem_version_id
                ? t('返回题目版本')
                : t('原提交版本')
            }}
          </RouterLink>
          <RouterLink
            v-if="submission.submitted_problem_version_id !== submission.problem_version_id"
            :to="'/problems/' + submission.problem_version_id"
            >{{ t('评测版本') }}</RouterLink
          >
          <ListReturn v-if="!embedded" to="/submissions">{{ t('个人提交') }}</ListReturn>
          <RouterLink
            v-if="submission.owned && !embedded && !evaluationId"
            :to="assistantPage(route.query, assistantContext)"
          >
            {{ t('针对这次提交答疑') }}
          </RouterLink>
          <RouterLink
            v-if="
              submission.owned && !embedded && !evaluationId && submission.verdict === 'accepted'
            "
            :to="assistantPage(route.query, assistantContext, 'submission_review')"
          >
            {{ t('复盘这次提交') }}
          </RouterLink>
        </div>
      </section>

      <p v-if="submission.result" class="submission-feedback">
        {{
          t(
            '{0}状态：{1}',
            preparationName(submission.language),
            compilationLabels[submission.result.compilation_status],
          )
        }}
        <span v-if="!submission.result.cleanup_complete" role="alert">{{
          t('资源清理未确认，服务保留该任务并隔离容量。')
        }}</span>
      </p>
      <p v-else-if="terminal && !submission.result_hidden" class="submission-feedback">
        {{ t('本次提交没有执行报告。') }}
      </p>

      <SubmissionPerformance
        v-if="!evaluationId && terminal && submission.verdict === 'accepted'"
        :submission-id="id"
      />

      <PanelCard
        v-if="cases.length"
        class="submission-section"
        :title="t('测试点详情')"
        :subtitle="t('已通过 {0} / {1}', passedCases, cases.length)"
      >
        <template v-if="cases.length > 8" #actions
          ><el-button size="small" :aria-expanded="expanded" @click="expanded = !expanded">{{
            expanded ? t('收起') : t('展开全部测试点')
          }}</el-button></template
        >
        <ol v-if="shownCases.length" class="submission-cases" data-testid="submission-cases">
          <li
            v-for="row in shownCases"
            :key="row.position"
            class="case-tile"
            :data-verdict="row.verdict"
          >
            <span class="case-number">{{ t('测试点 {0}', row.position + 1) }}</span>
            <JudgementStatus state="finished" :verdict="row.verdict" plain />
            <dl class="case-facts">
              <div>
                <dt>CPU</dt>
                <dd>{{ cpuTime(row.cpu_time_us) }}</dd>
              </div>
              <div>
                <dt>{{ t('内存') }}</dt>
                <dd>{{ memory(row.memory_peak_bytes) }}</dd>
              </div>
            </dl>
            <p v-if="row.checker_message" class="checker-message">{{ row.checker_message }}</p>
            <p v-if="row.score_ratio != null" class="checker-message">
              {{
                t(
                  '部分分：{0}',
                  new Intl.NumberFormat(undefined, {
                    style: 'percent',
                    maximumFractionDigits: 2,
                  }).format(row.score_ratio),
                )
              }}
            </p>
          </li>
        </ol>
      </PanelCard>

      <PanelCard
        class="submission-section"
        :title="t('提交源码')"
        :subtitle="languageLabels[editorLanguages[submission.language]]"
        data-testid="submission-source"
      >
        <template #actions>
          <el-button
            v-if="source === null"
            size="small"
            :loading="sourceBusy"
            @click="readSource"
            >{{ t('查看提交源码') }}</el-button
          >
          <el-button v-else size="small" @click="copySource">{{ t('复制源码') }}</el-button>
        </template>
        <p v-if="copyStatus" role="status">{{ copyStatus }}</p>
        <p v-if="sourceBusy" role="status">{{ t('正在读取源码…') }}</p>
        <p v-if="sourceError" role="alert">
          {{ sourceError }} <el-button size="small" @click="readSource">{{ t('重试') }}</el-button>
        </p>
        <SubmissionReview
          v-if="submission.owned && !evaluationId"
          class="source-review"
          :submission="submission"
        />
        <div
          v-if="source !== null"
          ref="sourcePane"
          class="submission-source-code"
          :style="{ height: sourceHeight + 'px' }"
        >
          <CodeEditor
            ref="editor"
            :model-value="source"
            :language="editorLanguages[submission.language]"
            :theme="sourceTheme"
            :font-size="14"
            read-only
          />
        </div>
      </PanelCard>
    </template>
    <p v-else-if="!error" class="submission-feedback" role="status">{{ t('正在读取提交…') }}</p>
  </article>
</template>

<style scoped>
.outcome {
  margin-block: 1rem;
}
.outcome pre {
  max-height: 12rem;
  overflow: auto;
}
.submission-layout {
  display: grid;
  gap: 14px;
  min-width: 0;
}
.submission-hero {
  --summary-accent: var(--accent-ink);
  --summary-surface: var(--accent-bg);
  padding: 17px clamp(16px, 3vw, 28px);
  border: 1px solid color-mix(in srgb, var(--summary-accent) 23%, var(--summary-surface));
  border-radius: 14px;
  background: var(--summary-surface);
  color: var(--summary-accent);
}
.submission-hero[data-verdict='accepted'] {
  --summary-accent: var(--success-ink);
  --summary-surface: var(--success-soft);
}
.submission-hero[data-verdict='compilation_error'] {
  --summary-accent: var(--warn-ink);
  --summary-surface: var(--warn-soft);
}
.submission-hero:is(
  [data-verdict='wrong_answer'],
  [data-verdict='presentation_error'],
  [data-verdict='runtime_error'],
  [data-verdict='system_error']
) {
  --summary-accent: var(--danger-ink);
  --summary-surface: var(--danger-soft);
}
.submission-hero-main,
.submission-actions,
.submission-links {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
}
.submission-hero-main {
  justify-content: space-between;
  align-items: flex-start;
}
.submission-verdict {
  margin: 0;
  font-size: clamp(24px, 4vw, 36px);
  line-height: 1.18;
}
.submission-verdict :deep(.verdict) {
  padding: 0;
  font: inherit;
  font-weight: 750;
  white-space: normal;
}
.submission-hero-main p {
  margin-top: 5px;
  font-size: 13px;
  font-weight: 600;
}
.submission-actions :deep(.el-button) {
  margin: 0;
}
.submission-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr));
  gap: 12px;
  margin: 12px 0 9px;
  padding-top: 9px;
  border-top: 1px solid color-mix(in srgb, currentColor 24%, transparent);
}
.submission-facts dt,
.case-facts dt {
  font-size: 12px;
  opacity: 0.88;
}
.submission-facts dd,
.case-facts dd {
  margin: 2px 0 0;
  font-variant-numeric: tabular-nums;
  font-weight: 650;
}
.submission-links {
  font-size: 12px;
}
.submission-links a {
  text-decoration: underline;
  text-underline-offset: 2px;
}
.submission-feedback {
  padding: 10px 12px;
}
.submission-diagnostics {
  padding: 12px 14px;
  max-height: 16rem;
  margin: 8px 0 0;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  border-radius: 8px;
  background: var(--el-fill-color-lighter);
  color: var(--el-text-color-primary);
}
.submission-cases {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 10rem), 1fr));
  gap: 10px;
  list-style: none;
  padding: 0;
  margin: 0;
}
.case-tile {
  --case-accent: var(--danger-ink);
  --case-surface: var(--danger-soft);
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--case-accent) 26%, var(--case-surface));
  border-radius: 8px;
  background: var(--case-surface);
  color: var(--case-accent);
}
.case-tile[data-verdict='accepted'] {
  --case-accent: var(--success-ink);
  --case-surface: var(--success-soft);
}
.case-tile :deep(.verdict) {
  display: block;
  padding: 4px 0;
  font: inherit;
  font-weight: 700;
  white-space: normal;
}
.case-number,
.case-facts dd {
  font-size: 12px;
}
.case-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  margin: 5px 0 0;
}
.checker-message {
  margin: 6px 0 0;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.submission-source-code {
  overflow: hidden;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
}
.source-review {
  margin: 0 0 12px;
}
.source-review :deep(h2) {
  font-size: 14px;
}
</style>
