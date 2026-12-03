<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import { learningFailure } from '../lib/learningFailures'
import DisclosureHeading from './DisclosureHeading.vue'

type Run = components['schemas']['AgentRunView']
type Step = components['schemas']['AgentTraceStep']
const props = defineProps<{ runId: string; chatRun?: Run }>()
const trace = ref<components['schemas']['AgentRunTrace'] | null>(null)
const error = useFeedback()
const loading = ref(false)
let request: AbortController | undefined
let lastRefresh = 0

const names = computed<Record<string, string>>(() => ({
  submission_history: t('本人提交记录'),
  source_evidence: t('本人代码证据'),
  training_candidates: t('训练候选题'),
  'responses-concept-verdict': t('结合评测类别的模型提示'),
  'responses-review-evidence-focus': t('模型选择复核线索'),
  'responses-review-control-flow': t('模型复盘代码结构'),
  'responses-review-control-flow-focus': t('模型复盘代码结构并选择线索'),
  'responses-review-comparison-cases': t('模型复盘比较条件'),
  'responses-review-mcp': t('模型结合站内资料复盘'),
  'responses-source-excerpt': t('本机模型分析源码片段'),
  'responses-plan-explanation': t('模型训练说明'),
  'responses-guided-chat': t('生成答复'),
}))
const states = computed(() => ({
  running: t('执行中'),
  succeeded: t('成功'),
  failed: t('失败'),
  cancelled: t('已取消'),
}))

const phases = computed<Record<Run['state'], string>>(() => ({
  queued: t('正在排队'),
  running: t('正在处理'),
  retry_wait: t('等待重试'),
  cancel_requested: t('正在停止'),
  cancelled: t('已停止'),
  succeeded: t('处理完成'),
  failed: t('处理未完成'),
}))
function active(state: Run['state']) {
  return state === 'running' || state === 'cancel_requested'
}
function stepTitle(step: Step) {
  return (
    names.value[step.invocation_version.replace(/-v\d+$/, '')] ??
    (step.kind === 'model' ? t('生成答复') : t('调用工具'))
  )
}
const liveStep = computed(() => {
  const latest = trace.value?.steps.at(-1)
  return latest?.state === 'running' ? latest : undefined
})
const activity = computed(() => {
  const state = props.chatRun?.state
  if (!state) return ''
  if (state === 'running' && liveStep.value) return stepTitle(liveStep.value) + t('中')
  return phases.value[state]
})
const resourceLabels = computed(() => ({
  problem: t('公开题面'),
  evaluations: t('评测统计'),
  code: t('代码改动摘要'),
  batch_diagnostics: t('批量诊断'),
  recent_practice: t('近期做题概览'),
}))
const consultedResources = computed(() => props.chatRun?.result?.model_hint?.review_resources ?? [])
const inProgress = computed(() => {
  const state = props.chatRun?.state
  return state === 'queued' || state === 'retry_wait' || (state !== undefined && active(state))
})

function duration(value: number | null) {
  if (value === null) return t('暂无记录')
  return value < 1000 ? t('{0} 毫秒', value) : t('{0} 秒', (value / 1000).toFixed(1))
}
function invocation(value: string) {
  const suffix = value.lastIndexOf('-')
  const name = value.slice(0, suffix)
  return names.value[name] ? `${names.value[name]} · ${value.slice(suffix + 1)}` : value
}
async function load() {
  request?.abort()
  request = new AbortController()
  const { signal } = request
  lastRefresh = Date.now()
  loading.value = true
  error.value = ''
  try {
    const data = unwrap(
      await api.GET('/api/v1/learning/agent/runs/{run_id}/trace', {
        params: { path: { run_id: props.runId } },
        signal,
      }),
    )
    if (!signal.aborted) trace.value = data
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}
function toggle(event: Event) {
  if (
    event.currentTarget instanceof HTMLDetailsElement &&
    event.currentTarget.open &&
    (!props.chatRun || !trace.value) &&
    !loading.value
  ) {
    void load()
  }
}
watch(
  () => props.chatRun,
  (run, previous) => {
    if (!run || document.hidden) return
    if (
      run.state !== previous?.state &&
      (active(run.state) || previous?.state === 'running' || previous?.state === 'cancel_requested')
    ) {
      void load()
    } else if (
      active(run.state) &&
      !loading.value &&
      !error.value &&
      Date.now() - lastRefresh >= 2400
    ) {
      void load()
    }
  },
  { immediate: true },
)
watch(
  () => props.runId,
  () => {
    request?.abort()
    trace.value = null
    loading.value = false
    error.value = ''
  },
)
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <details v-if="chatRun" class="chat-activity" @toggle="toggle">
    <DisclosureHeading>
      <template #indicator>
        <span class="activity-indicator" :class="{ pulsing: inProgress }" aria-hidden="true" />
      </template>
      <span role="status">{{ t('执行记录 · {0}', activity) }}</span>
      <span v-if="!inProgress && trace?.duration_ms != null" class="muted">
        · {{ duration(trace.duration_ms) }}
      </span>
    </DisclosureHeading>
    <div class="activity-details">
      <p v-if="error" class="small muted" role="alert">
        {{ error }}
        <button type="button" class="text-link" @click="load">{{ t('重试') }}</button>
      </p>
      <ol v-else-if="trace?.steps.length" class="activity-steps">
        <li v-for="step in trace.steps" :key="step.sequence" :data-state="step.state">
          <span>{{ stepTitle(step) }}</span>
          <small>{{
            step.error_code ? learningFailure(step.error_code) : states[step.state]
          }}</small>
        </li>
      </ol>
      <p v-else class="small muted">
        {{ inProgress || loading ? t('等待可显示的处理步骤…') : t('暂无可显示的处理步骤。') }}
      </p>
      <p v-if="trace?.truncated" class="small muted">{{ t('仅展示最近 12 步。') }}</p>
      <p v-if="consultedResources.length" class="small muted">
        {{
          t(
            '模型查阅了{0}。',
            consultedResources.map((resource) => resourceLabels[resource]).join('、'),
          )
        }}
      </p>
    </div>
  </details>
  <details v-else class="run-trace" @toggle="toggle">
    <DisclosureHeading icon="clock" tone="accent">{{ t('查看执行步骤') }}</DisclosureHeading>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="loading" role="status">{{ t('正在读取执行步骤…') }}</p>
    <div v-if="trace" class="stack">
      <dl class="details-list">
        <div>
          <dt>{{ t('领取次数') }}</dt>
          <dd>{{ trace.attempts }}</dd>
        </div>
        <div>
          <dt>{{ t('首次排队') }}</dt>
          <dd>{{ duration(trace.queue_ms) }}</dd>
        </div>
        <div>
          <dt>{{ t('运行总时长') }}</dt>
          <dd>{{ duration(trace.duration_ms) }}</dd>
        </div>
        <div>
          <dt>{{ t('工具调用') }}</dt>
          <dd>{{ t('{0} / {1} 次已结束', trace.finished_tool_calls, trace.tool_calls) }}</dd>
        </div>
        <div>
          <dt>{{ t('已结束的工具累计耗时') }}</dt>
          <dd>{{ duration(trace.tool_elapsed_ms) }}</dd>
        </div>
        <div v-if="trace.model_elapsed_ms != null">
          <dt>{{ t('已结束的模型步骤耗时') }}</dt>
          <dd>{{ duration(trace.model_elapsed_ms) }}</dd>
        </div>
        <div v-if="trace.model_usage">
          <dt>{{ t('模型服务报告的用量') }}</dt>
          <dd>
            {{
              t(
                '输入 {0} · 输出 {1} · 合计 {2} token',
                trace.model_usage.input_tokens,
                trace.model_usage.output_tokens,
                trace.model_usage.total_tokens,
              )
            }}
          </dd>
        </div>
      </dl>
      <ul v-if="trace.steps.length">
        <li v-for="step in trace.steps" :key="step.sequence">
          {{ step.sequence }}. {{ invocation(step.invocation_version) }} · {{ states[step.state] }}
          <span v-if="step.error_code" class="small muted">
            · {{ learningFailure(step.error_code) }}
          </span>
        </li>
      </ul>
      <p v-else class="small muted">{{ t('暂无执行步骤。') }}</p>
      <p v-if="trace.truncated" class="small muted">{{ t('仅展示最近 12 步。') }}</p>
    </div>
    <el-button v-if="trace || error" :disabled="loading" @click="load">{{
      t('刷新执行步骤')
    }}</el-button>
  </details>
</template>

<style scoped>
.chat-activity {
  margin-block: 0.2rem 0.6rem;
  color: var(--secondary-ink);
  font-size: 0.86rem;
}
.activity-indicator,
.activity-steps li::before {
  width: 0.42rem;
  height: 0.42rem;
  flex: none;
  border-radius: 50%;
  background: var(--el-color-primary);
}
.activity-indicator.pulsing,
.activity-steps li[data-state='running']::before {
  animation: activity-pulse 1.45s ease-in-out infinite;
}
@keyframes activity-pulse {
  50% {
    opacity: 0.35;
  }
}
@media (prefers-reduced-motion: reduce) {
  .activity-indicator.pulsing,
  .activity-steps li[data-state='running']::before {
    animation: none;
  }
}
.activity-details {
  margin: 0.4rem 0 0 0.2rem;
  padding: 0.15rem 0 0.15rem 0.75rem;
  border-inline-start: 1px solid var(--line);
}
.activity-details p {
  margin: 0.15rem 0;
}
.activity-steps {
  display: grid;
  gap: 0.3rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
.activity-steps li {
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
}
.activity-steps li::before {
  content: '';
  align-self: center;
}
.activity-steps li[data-state='failed']::before {
  background: var(--el-color-danger);
}
.activity-steps li[data-state='cancelled']::before {
  background: var(--el-text-color-secondary);
}
.activity-steps small {
  color: var(--el-text-color-secondary);
}

.run-trace {
  border-top: 1px solid var(--line);
  padding-top: 0.75rem;
}
.run-trace > summary {
  cursor: pointer;
  margin-bottom: 0.6rem;
}
.run-trace > button {
  margin-top: 0.5rem;
}
ul {
  margin: 0;
  padding-left: 1.25rem;
}
</style>
