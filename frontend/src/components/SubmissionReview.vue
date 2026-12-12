<script setup lang="ts">
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import { judgingFailure } from '../lib/judgingFailures'
import { useFeedback } from '../i18n/feedback'
import { errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import type { components } from '../api/generated/schema'
import { defaultReviewCandidate, reviewCandidates, reviewNotice } from '../lib/submissionReview'
import { judgementLabel } from '../lib/judgementStatus'
import { displayTime } from '../lib/presentation'
const CodeDiff = defineAsyncComponent(() => import('./SubmissionCodeDiff.vue'))
const props = defineProps<{ submission: components['schemas']['SubmissionDetail'] }>()
const session = useSession()
const opened = ref(false)
const candidateError = useFeedback()
const candidates = ref<components['schemas']['SubmissionSummary'][]>([])
const otherId = ref('')
const nextAfter = ref<string | null>()
const quick = ref<'previous' | 'accepted' | 'language'>()
const quickChoices = {
  previous: '上一次提交',
  accepted: '最近一次 AC',
  language: '最近同语言',
} as const
const result = ref<components['schemas']['SubmissionComparison'] | null>(null)
const busy = ref(false)
let request = new AbortController()
let generation = 0
const notice = computed(() =>
  result.value
    ? reviewNotice(
        result.value.same_version,
        result.value.left.language === result.value.right.language,
      )
    : '',
)
function reset() {
  generation++
  request.abort()
  request = new AbortController()
  opened.value = false
  candidateError.value = ''
  candidates.value = []
  nextAfter.value = null
  quick.value = undefined
  otherId.value = ''
  result.value = null
  busy.value = false
}
async function open(mode?: keyof typeof quickChoices, after?: string) {
  if (busy.value) return
  quick.value = mode
  opened.value = true
  candidateError.value = ''
  busy.value = true
  const current = generation
  try {
    const page = unwrap(
      await api.GET('/api/v1/submissions', {
        params: {
          query: {
            problem_version_id: props.submission.problem_version_id,
            after,
            limit: 20,
            submitted_before: mode === 'previous' ? props.submission.created_at : undefined,
            verdict: mode === 'accepted' ? 'accepted' : undefined,
            language: mode === 'language' ? props.submission.language : undefined,
          },
        },
        signal: request.signal,
      }),
    )
    if (current !== generation) return
    nextAfter.value = page.next_after
    const matches = reviewCandidates(page.items, props.submission)
    candidates.value = after ? [...candidates.value, ...matches] : matches
    if (!after)
      otherId.value = mode
        ? (matches[0]?.submission_id ?? '')
        : defaultReviewCandidate(matches, props.submission)
  } catch (cause) {
    if (current === generation) candidateError.value = () => errorText(cause)
  } finally {
    if (current === generation) busy.value = false
  }
}
async function compare() {
  if (busy.value || !otherId.value.trim()) return
  const current = generation
  busy.value = true
  result.value = null
  try {
    const value = unwrap(
      await api.GET('/api/v1/submissions/{submission_id}/compare/{other_id}', {
        params: {
          path: { submission_id: props.submission.submission_id, other_id: otherId.value.trim() },
        },
        signal: request.signal,
      }),
    )
    if (current === generation) result.value = value
  } catch (cause) {
    if (current === generation) showActionError(cause)
  } finally {
    if (current === generation) busy.value = false
  }
}
watch([() => props.submission.submission_id, () => session.user.value?.id], reset, {
  flush: 'sync',
})
watch(otherId, () => {
  result.value = null
})
onBeforeUnmount(() => {
  generation++
  request.abort()
})
</script>
<template>
  <section class="review-section">
    <h2>{{ t('同题提交复盘') }}</h2>
    <el-button v-if="!opened" @click="open()">{{ t('选择我的另一条提交') }}</el-button>
    <p v-else-if="candidateError" role="alert">
      {{ candidateError }} <el-button size="small" @click="open(quick)">{{ t('重试') }}</el-button>
    </p>
    <template v-else>
      <div class="filters">
        <el-button :disabled="busy" :type="!quick ? 'primary' : 'default'" @click="open()">{{
          t('全部')
        }}</el-button>
        <el-button
          v-for="(label, key) in quickChoices"
          :key="key"
          :disabled="busy"
          :type="quick === key ? 'primary' : 'default'"
          @click="open(key)"
          >{{ t(label) }}</el-button
        >
        <el-button v-if="nextAfter" :disabled="busy" @click="open(quick, nextAfter)">{{
          t('加载更多')
        }}</el-button>
      </div>
      <div class="filters">
        <el-select
          v-model="otherId"
          :disabled="busy"
          :placeholder="t('选择近期提交')"
          :aria-label="t('选择近期提交')"
        >
          <el-option
            v-for="item in candidates"
            :key="item.submission_id"
            :value="item.submission_id"
            :label="`${displayTime(item.created_at)} · ${item.result_hidden ? t('结果已隐藏') : judgementLabel(item.state, item.verdict)} · ${item.language}`"
          />
        </el-select>
        <el-input
          v-model="otherId"
          :disabled="busy"
          :placeholder="t('或输入本人同题提交 ID')"
          :aria-label="t('历史提交 ID')"
        />
        <el-button :loading="busy" :disabled="!otherId.trim()" @click="compare">{{
          t('比较')
        }}</el-button>
      </div>
      <p v-if="!busy && !candidates.length">{{ t('近期没有其他同版本提交。') }}</p>
      <template v-if="result">
        <p role="note">{{ notice }}</p>
        <p v-if="!result.same_version">{{ t('题目版本不同，无法逐测试点比较。') }}</p>
        <div class="review-summary">
          <div v-for="(item, index) in [result.right, result.left]" :key="index">
            <h3>{{ index === 0 ? t('对比提交（左）') : t('当前提交（右）') }}</h3>
            <RouterLink :to="'/submissions/' + item.submission_id">{{
              item.submission_id
            }}</RouterLink>
            <p>
              {{ displayTime(item.created_at) }} · {{ item.language }} ·
              {{ item.result_hidden ? t('结果已隐藏') : judgementLabel(item.state, item.verdict) }}
            </p>
            <p>{{ t('题目版本：{0}', item.problem_version_id) }}</p>
            <p v-if="item.failure_code">{{ judgingFailure(item.failure_code) }}</p>
            <pre v-if="item.result?.diagnostics" class="sample-block">{{
              item.result.diagnostics
            }}</pre>
          </div>
        </div>
        <p v-if="result.left_source === result.right_source">{{ t('两次源码完全一致。') }}</p>
        <CodeDiff
          :key="result.left.submission_id + result.right.submission_id"
          :before="result.right_source"
          :after="result.left_source"
          :before-language="result.right.language"
          :after-language="result.left.language"
        />
      </template>
    </template>
  </section>
</template>
<style scoped>
.review-section {
  margin-top: 2rem;
}
.review-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr));
  gap: 1rem;
}
.review-summary > div {
  min-width: 0;
  overflow-wrap: anywhere;
}
.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-block: 0.65rem;
}
.filters .el-button {
  margin: 0;
}
.filters .el-input,
.filters .el-select {
  max-width: 28rem;
}
</style>
