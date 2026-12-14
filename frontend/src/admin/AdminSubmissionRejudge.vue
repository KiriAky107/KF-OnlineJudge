<script setup lang="ts">
import ContestPicker from '../components/ContestPicker.vue'
import { ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import { useSession } from '../composables/useSession'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { displayTime } from '../lib/presentation'
import { sha256Fingerprint } from '../lib/requestCrypto'
import { loadIntent, mutationIntent, saveIntent, type MutationIntent } from './intents'

import { verdictLabels } from '../lib/judgementStatus'

type Schemas = components['schemas']
type Job = Schemas['RejudgeJobView']
type Filters = Schemas['RejudgeFilters']
type Verdict = Schemas['Verdict']
const root = '/api/v1/admin/submissions/rejudge-jobs'
const settingsPath = '/api/v1/admin/submissions/rejudge-settings'
const { user } = useSession()
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i
const triggers = {
  manual_single: '人工单条',
  manual_batch: '人工批量',
  auto_problem_version: '题目版本发布',
  auto_system_error: '系统错误补偿',
} as const
const states = {
  queued: '待入队',
  running: '进行中',
  completed: '已完成',
  cancelled: '已取消',
} as const

const problem = ref('')
const contest = ref('')
const verdicts = ref<Verdict[]>([])
const from = ref('')
const before = ref('')
const reason = ref('')
const problemOptions = ref<Schemas['MaintainedProblem'][]>([])

const searching = ref(false)
const preview = ref<{ filters: Filters; result: Schemas['RejudgePreview'] }>()
const submissionId = ref('')
const singleReason = ref('')
const jobs = ref<Job[]>([])
const nextPage = ref<string | null>(null)
const pages = ref<(string | undefined)[]>([undefined])
const pageAnchor = computed(() => pages.value.at(-1))
const loadedJobs = ref(false)
const settings = ref<Schemas['SystemErrorRejudgeSettings']>()
const busy = ref(false)
const batchBusy = ref(false)
const settingsBusy = ref(false)
const cancelling = ref('')
const batchError = useFeedback()
const singleError = useFeedback()
const jobsError = useFeedback()
const settingsError = useFeedback()
const batchNotice = useFeedback()
const singleNotice = useFeedback()
let request = new AbortController()
let searchRequest: AbortController | undefined
let timer: number | undefined
let listGeneration = 0
let singleIntent = loadIntent<MutationIntent>('rejudge')
let batchIntent = loadIntent<MutationIntent>('rejudge-batch')

watch([problem, contest, verdicts, from, before], () => {
  preview.value = undefined
  batchError.value = batchNotice.value = ''
})

function validateId(value: string) {
  return uuid.test(value)
}

async function searchProblems(search = '') {
  searchRequest?.abort()
  const controller = new AbortController()
  searchRequest = controller
  searching.value = true
  try {
    const result = unwrap(
      await api.GET('/api/v1/admin/problems', {
        params: { query: { search: search.trim() || undefined, limit: 20 } },
        signal: controller.signal,
      }),
    )
    if (controller.signal.aborted) return
    const selected = problemOptions.value.find(({ id }) => id === problem.value)
    problemOptions.value =
      selected && !result.items.some(({ id }) => id === selected.id)
        ? [selected, ...result.items]
        : result.items
  } catch (cause) {
    if (!controller.signal.aborted) batchError.value = () => errorText(cause)
  } finally {
    if (!controller.signal.aborted) searching.value = false
  }
}

async function loadJobs(anchors = pages.value) {
  const { signal } = request
  window.clearTimeout(timer)
  const generation = ++listGeneration
  try {
    const result = unwrap(
      await api.GET(root, {
        params: { query: { before: anchors.at(-1) } },
        signal,
      }),
    )
    if (signal.aborted || generation !== listGeneration) return
    jobs.value = result.items
    nextPage.value = result.next_before
    pages.value = anchors
    loadedJobs.value = true
    jobsError.value = ''
  } catch (cause) {
    if (!signal.aborted && generation === listGeneration) jobsError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted && generation === listGeneration && !pageAnchor.value) schedule(signal)
  }
}

function schedule(signal: AbortSignal) {
  timer = window.setTimeout(() => {
    if (signal.aborted) return
    if (document.hidden || cancelling.value) schedule(signal)
    else void loadJobs()
  }, 4000)
}

async function loadSettings(signal: AbortSignal) {
  try {
    settings.value = unwrap(await api.GET(settingsPath, { signal }))
  } catch (cause) {
    if (!signal.aborted) settingsError.value = () => errorText(cause)
  }
}

watch(
  () => user.value?.id,
  (owner, _, cleanup) => {
    request.abort()
    searchRequest?.abort()
    if (timer !== undefined) window.clearTimeout(timer)
    request = new AbortController()
    preview.value = settings.value = undefined
    problemOptions.value = jobs.value = []
    nextPage.value = null
    pages.value = [undefined]
    problem.value = contest.value = from.value = before.value = reason.value = ''
    submissionId.value = singleReason.value = cancelling.value = ''
    verdicts.value = []
    busy.value = batchBusy.value = settingsBusy.value = loadedJobs.value = false
    batchError.value = singleError.value = jobsError.value = settingsError.value = ''
    batchNotice.value = singleNotice.value = ''
    if (!owner) return
    const { signal } = request
    void loadJobs()
    void loadSettings(signal)

    cleanup(() => {
      request.abort()
      searchRequest?.abort()
      window.clearTimeout(timer)
    })
  },
  { immediate: true },
)
onBeforeUnmount(() => request.abort())

async function runPreview() {
  const { signal } = request
  batchError.value = batchNotice.value = ''
  preview.value = undefined
  batchBusy.value = true
  try {
    if (problem.value && !validateId(problem.value)) throw new Error(t('请输入有效的题目 ID。'))
    if (contest.value && !/^[a-z0-9][a-z0-9_-]{0,79}$/.test(contest.value)) {
      throw new Error(t('请输入有效的比赛编号。'))
    }
    if (from.value && before.value && from.value >= before.value) {
      throw new Error(t('截止时间须晚于开始时间。'))
    }
    const filters: Filters = {
      problem_id: problem.value || undefined,
      contest_id: contest.value || undefined,
      verdicts: [...verdicts.value],
      submission_ids: [],
      submitted_from: from.value ? new Date(from.value).toISOString() : undefined,
      submitted_before: before.value ? new Date(before.value).toISOString() : undefined,
    }
    const result = unwrap(
      await api.POST('/api/v1/admin/submissions/rejudge-jobs/preview', {
        body: filters,
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted) preview.value = { filters, result }
  } catch (cause) {
    if (!signal.aborted) batchError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) batchBusy.value = false
  }
}

async function startBatch() {
  const current = preview.value
  const owner = user.value?.id
  if (!current || !current.result.total_count || !owner || batchBusy.value) return
  const { signal } = request
  batchBusy.value = true
  batchError.value = ''
  try {
    await ElMessageBox.confirm(
      t('将对 {0} 条匹配的提交分批发起重评。', current.result.total_count),
      t('确认批量重评'),
      { type: 'warning', confirmButtonText: t('确认发起'), cancelButtonText: t('取消') },
    )
    if (signal.aborted || current !== preview.value) return
    const body = {
      filters: current.filters,
      expected_total: current.result.total_count,
      reason: reason.value.trim(),
    }
    const fingerprint = sha256Fingerprint(new TextEncoder().encode(JSON.stringify(body)))
    batchIntent = mutationIntent(batchIntent, owner, fingerprint)
    saveIntent('rejudge-batch', batchIntent)
    const job = unwrap(
      await api.POST(root, {
        body: { ...body, operation_id: batchIntent.operation_id },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (signal.aborted) return
    batchIntent = null
    saveIntent('rejudge-batch', null)
    preview.value = undefined
    batchNotice.value = () => t('批量重评任务已创建，共 {0} 条。', job.total_count)
    await loadJobs([undefined])
  } catch (cause) {
    if (signal.aborted || cause === 'cancel' || cause === 'close') return
    if (cause instanceof ApiError && cause.reason === 'rejudge preview changed') {
      preview.value = undefined
      batchError.value = () => t('匹配数量已变化，请重新预览。')
    } else {
      batchError.value = () => errorText(cause)
    }
  } finally {
    if (!signal.aborted) batchBusy.value = false
  }
}

async function single() {
  const owner = user.value?.id
  if (busy.value || !owner) return
  const id = submissionId.value.trim().toLowerCase()
  singleError.value = singleNotice.value = ''
  if (!validateId(id)) {
    singleError.value = () => t('请输入有效的提交 ID。')
    return
  }
  const { signal } = request
  busy.value = true
  try {
    const note = singleReason.value.trim()
    const fingerprint = note
      ? sha256Fingerprint(new TextEncoder().encode(JSON.stringify([id, note])))
      : id
    singleIntent = mutationIntent(singleIntent, owner, fingerprint)
    saveIntent('rejudge', singleIntent)
    unwrap(
      await api.POST('/api/v1/admin/submissions/{submission_id}/rejudge', {
        params: { path: { submission_id: id } },
        body: { operation_id: singleIntent.operation_id, reason: note },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (signal.aborted) return
    singleIntent = null
    saveIntent('rejudge', null)
    singleNotice.value = () => t('重评请求已受理。')
    submissionId.value = singleReason.value = ''
    await loadJobs([undefined])
  } catch (cause) {
    if (!signal.aborted) singleError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

async function cancel(job: Job) {
  if (cancelling.value) return
  const { signal } = request
  cancelling.value = job.id
  try {
    await ElMessageBox.confirm(t('取消该任务尚未入队的提交？'), t('取消剩余批次'), {
      type: 'warning',
      confirmButtonText: t('取消剩余批次'),
      cancelButtonText: t('返回'),
    })
    if (signal.aborted) return
    const updated = unwrap(
      await api.POST('/api/v1/admin/submissions/rejudge-jobs/{job_id}/cancel', {
        params: { path: { job_id: job.id } },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted)
      jobs.value = jobs.value.map((row) => (row.id === updated.id ? updated : row))
  } catch (cause) {
    if (!signal.aborted && cause !== 'cancel' && cause !== 'close')
      jobsError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) cancelling.value = ''
  }
}

async function saveSettings(value: string | number | boolean) {
  const { signal } = request
  settingsError.value = ''
  settingsBusy.value = true
  try {
    const updated = unwrap(
      await api.PUT(settingsPath, {
        body: { enabled: value === true },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted) settings.value = updated
  } catch (cause) {
    if (!signal.aborted) settingsError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) settingsBusy.value = false
  }
}

function canCancel(job: Job) {
  return (
    ['queued', 'running'].includes(job.status) &&
    job.enqueued_count + job.skipped_count < job.total_count
  )
}

function describeVerdicts(values: Verdict[]) {
  return values.map((verdict) => verdictLabels[verdict]).join(' / ')
}

function progress(job: Job) {
  return job.total_count ? Math.floor((job.processed_count * 100) / job.total_count) : 100
}
</script>

<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ t('提交重评') }}</h1>
      <p>{{ t('批量筛选仅匹配当前评测已结束的提交。') }}</p>
    </header>
    <div class="rejudge-workspace">
      <section class="admin-real-panel">
        <h2>{{ t('批量重评') }}</h2>
        <form class="rejudge-form" @submit.prevent="runPreview">
          <div class="rejudge-filters">
            <el-form-item :label="t('题目')">
              <el-select
                v-model="problem"
                :aria-label="t('题目')"
                clearable
                filterable
                remote
                allow-create
                :remote-method="searchProblems"
                :loading="searching"
                :disabled="batchBusy"
                :placeholder="t('搜索题目或输入题目 ID')"
                @visible-change="(open: boolean) => open && searchProblems()"
              >
                <el-option
                  v-for="item in problemOptions"
                  :key="item.id"
                  :value="item.id"
                  :label="item.title ? item.title + ' · ' + item.slug : item.slug"
                />
              </el-select>
            </el-form-item>
            <el-form-item :label="t('比赛')">
              <ContestPicker v-model="contest" :disabled="batchBusy" />
            </el-form-item>
            <el-form-item class="verdict-filter" :label="t('原判题状态')">
              <el-select
                v-model="verdicts"
                :aria-label="t('原判题状态')"
                multiple
                clearable
                :disabled="batchBusy"
                :placeholder="t('全部状态')"
              >
                <el-option
                  v-for="(label, value) in verdictLabels"
                  :key="value"
                  :value="value"
                  :label="label"
                />
              </el-select>
            </el-form-item>
            <label
              >{{ t('提交时间起点')
              }}<input v-model="from" type="datetime-local" :disabled="batchBusy"
            /></label>
            <label
              >{{ t('提交时间截止（不含）')
              }}<input v-model="before" type="datetime-local" :disabled="batchBusy"
            /></label>
            <label class="batch-reason"
              >{{ t('原因备注（可选）')
              }}<input v-model="reason" maxlength="400" :disabled="batchBusy"
            /></label>
          </div>
          <div class="admin-actions">
            <button type="submit" :disabled="batchBusy">{{ t('预览命中') }}</button>
            <button
              v-if="preview?.result.total_count"
              class="admin-primary"
              type="button"
              :disabled="batchBusy"
              @click="startBatch"
            >
              {{ t('发起批量重评') }}
            </button>
          </div>
        </form>
        <div v-if="preview" class="preview">
          <strong role="status">{{ t('命中 {0} 条提交', preview.result.total_count) }}</strong>
          <details v-if="preview.result.samples.length">
            <DisclosureHeading>{{
              t('查看提交样本（{0} 条）', preview.result.samples.length)
            }}</DisclosureHeading>
            <ul>
              <li v-for="sample in preview.result.samples" :key="sample.submission_id">
                <code>{{ sample.submission_id }}</code>
                <span>{{ sample.verdict ? verdictLabels[sample.verdict] : '—' }}</span>
                <time :datetime="sample.submitted_at">{{ displayTime(sample.submitted_at) }}</time>
              </li>
            </ul>
          </details>
        </div>
        <p v-if="batchError" class="admin-feedback" role="alert">{{ batchError }}</p>
        <p v-if="batchNotice" class="admin-feedback" role="status">{{ batchNotice }}</p>
      </section>
      <div class="rejudge-tools">
        <form class="admin-real-panel rejudge-form" @submit.prevent="single">
          <h2>{{ t('单条提交重评') }}</h2>
          <label
            >{{ t('提交 ID')
            }}<input
              v-model="submissionId"
              required
              maxlength="36"
              spellcheck="false"
              :disabled="busy"
          /></label>
          <label
            >{{ t('原因备注（可选）')
            }}<input v-model="singleReason" maxlength="400" :disabled="busy"
          /></label>
          <div class="admin-actions">
            <button type="submit" :disabled="busy">{{ t('发起重评') }}</button>
          </div>
          <p v-if="singleError" class="admin-feedback" role="alert">{{ singleError }}</p>
          <p v-if="singleNotice" class="admin-feedback" role="status">{{ singleNotice }}</p>
        </form>
        <section class="admin-real-panel compensation">
          <div class="panel-title">
            <h2>{{ t('系统错误自动补偿') }}</h2>
            <el-switch
              :model-value="settings?.enabled ?? false"
              :disabled="!settings || settingsBusy"
              :loading="settingsBusy"
              :aria-label="t('系统错误自动补偿')"
              @change="saveSettings"
            />
          </div>
          <p>{{ t('开启后，临时系统错误耗尽重试次数时，每条提交最多自动重评一次。') }}</p>
          <p v-if="settings?.updated_at">
            <small>{{ t('最近更新于 {0}', displayTime(settings.updated_at)) }}</small>
          </p>
          <p v-if="settingsError" class="admin-feedback" role="alert">{{ settingsError }}</p>
        </section>
      </div>
    </div>
    <section class="admin-real-panel" aria-labelledby="rejudge-jobs-heading">
      <div class="panel-title">
        <h2 id="rejudge-jobs-heading">{{ t('重评任务') }}</h2>
        <button type="button" @click="loadJobs()">{{ t('刷新') }}</button>
      </div>
      <p v-if="jobsError" class="admin-feedback" role="alert">{{ jobsError }}</p>
      <p v-else-if="!loadedJobs" role="status">{{ t('正在加载…') }}</p>
      <p v-if="loadedJobs && !jobs.length">{{ t('暂无重评任务。') }}</p>
      <div v-if="jobs.length" class="job-table">
        <table>
          <thead>
            <tr>
              <th scope="col">{{ t('触发方式') }}</th>
              <th scope="col">{{ t('任务进度') }}</th>
              <th scope="col">{{ t('操作人') }}</th>
              <th scope="col">{{ t('状态') }}</th>
              <th scope="col">{{ t('创建时间') }}</th>
              <th scope="col">{{ t('操作') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="job in jobs" :key="job.id">
              <td>
                <strong>{{ t(triggers[job.trigger]) }}</strong
                ><small v-if="job.reason">{{ job.reason }}</small>
                <details>
                  <summary>{{ t('任务范围') }}</summary>
                  <small>{{ job.id }} · {{ job.scope }} {{ job.target_version_id }}</small>
                  <small v-if="job.filters.problem_id"
                    >{{ t('题目') }} · {{ job.filters.problem_id }}</small
                  >
                  <small v-if="job.filters.contest_id"
                    >{{ t('比赛') }} · {{ job.filters.contest_id }}</small
                  >
                  <small v-if="job.filters.verdicts?.length">{{
                    describeVerdicts(job.filters.verdicts)
                  }}</small>
                  <small v-if="job.filters.submitted_from || job.filters.submitted_before"
                    >{{
                      job.filters.submitted_from ? displayTime(job.filters.submitted_from) : '…'
                    }}
                    →
                    {{
                      job.filters.submitted_before ? displayTime(job.filters.submitted_before) : '…'
                    }}</small
                  >
                  <small v-if="job.filters.submission_ids?.length">{{
                    job.filters.submission_ids.join(' · ')
                  }}</small>
                </details>
              </td>
              <td class="job-progress">
                <progress
                  :value="progress(job)"
                  max="100"
                  :aria-label="t('已处理 {0} / {1}', job.processed_count, job.total_count)"
                />
                <small
                  >{{ t('已处理 {0} / {1}', job.processed_count, job.total_count) }} ·
                  {{
                    t(
                      '已重评 {0} · 跳过 {1} · 已入队 {2} · 未处理 {3}',
                      job.completed_count,
                      job.skipped_count,
                      job.enqueued_count,
                      job.total_count - job.processed_count,
                    )
                  }}</small
                >
                <small v-if="job.skipped_count">{{
                  t('跳过项计入处理进度，不产生新的评测结果。')
                }}</small>
              </td>
              <td>{{ job.operator ?? (job.created_by || t('系统')) }}</td>
              <td>
                <el-tag
                  size="small"
                  effect="plain"
                  :type="
                    job.status === 'completed'
                      ? 'success'
                      : job.status === 'running'
                        ? 'primary'
                        : 'info'
                  "
                  >{{ t(states[job.status]) }}</el-tag
                >
              </td>
              <td>
                <time :datetime="job.created_at">{{ displayTime(job.created_at) }}</time>
              </td>
              <td>
                <button
                  v-if="canCancel(job)"
                  type="button"
                  :disabled="!!cancelling"
                  @click="cancel(job)"
                >
                  {{ t('取消剩余批次') }}</button
                ><span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="pageAnchor || nextPage" class="admin-actions">
        <button type="button" :disabled="!pageAnchor" @click="loadJobs(pages.slice(0, -1))">
          {{ t('上一页') }}
        </button>
        <button
          type="button"
          :disabled="!nextPage"
          @click="nextPage && loadJobs([...pages, nextPage])"
        >
          {{ t('下一页') }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.rejudge-workspace {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr);
  gap: 16px;
  align-items: stretch;
}
.rejudge-form,
.rejudge-tools {
  display: grid;
  gap: 14px;
  align-content: start;
}
.rejudge-form,
.panel-title,
.job-table {
  width: 100%;
}
.rejudge-filters {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-items: end;
  gap: 12px;
  padding: 12px;
  border-radius: 10px;
  background: var(--surface-soft);
}
.rejudge-form label {
  display: grid;
  gap: 6px;
}
.rejudge-filters :deep(.el-select__input) {
  min-height: 0;
  padding: 0;
  background: transparent;
  border: 0;
  outline: none;
}
.rejudge-filters :deep(.el-select) {
  width: 100%;
}
.rejudge-filters :deep(.el-form-item) {
  margin: 0;
  display: block;
}
.rejudge-filters :deep(.el-form-item__label) {
  height: auto;
  line-height: 1.4;
  margin-bottom: 6px;
}
.verdict-filter,
.batch-reason {
  grid-column: 1 / -1;
}
.panel-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.compensation p {
  margin-top: 8px;
}
.preview {
  display: grid;
  justify-self: stretch;
  gap: 8px;
}
.preview ul {
  margin: 0;
  padding-inline-start: 22px;
}
.preview li {
  margin: 6px 0;
  overflow-wrap: anywhere;
}
.preview li > * + * {
  margin-inline-start: 10px;
}
.job-table {
  overflow-x: auto;
}
.job-progress {
  min-width: 180px;
}
.job-progress progress {
  display: block;
  width: 100%;
  height: 6px;
  accent-color: var(--el-color-primary);
}
.job-progress small {
  display: block;
  margin-top: 5px;
}
@media (max-width: 960px) {
  .rejudge-workspace {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 500px) {
  .rejudge-filters {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
