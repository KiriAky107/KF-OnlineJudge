<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import FilePicker from '../components/FilePicker.vue'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { visibilityNames, type Visibility } from './problemSettings'
import { showActionError } from '../lib/actionError'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useSession } from '../composables/useSession'
import {
  adminProblems as api,
  type ImportDetail,
  type ManagedProblem,
  type Version,
  type AuditEvent,
} from '../api/adminProblems'
import type { components } from '../api/generated/schema'
import { api as platform } from '../api/client'
import { ApiError, errorText, csrfHeaders, unwrap } from '../api/transport'
import { boundedPoll } from '../api/polling'
import { auditActionLabels, importFailureLabels, importStateLabels } from './presentation'
import StatementMarkdown from '../components/StatementMarkdown.vue'
import ProblemAuthoringReview from './ProblemAuthoringReview.vue'
import ProblemExchangeDialog from './ProblemExchangeDialog.vue'
import StatementFileAuthor from './StatementFileAuthor.vue'
import { decodeAuthoringSample } from '../lib/problemAuthoringReview'
import { difficultyName, displayRuntimeVersion, displayTime } from '../lib/presentation'
import { sha256Fingerprint } from '../lib/requestCrypto'
import {
  importIntent,
  mutationIntent,
  loadIntent,
  saveIntent,
  hasMaintenance,
  type ImportIntent,
  type MutationIntent,
} from './intents'
const session = useSession()
const levels = ref<components['schemas']['DifficultyLevel'][]>([])
const metadata = ref<Awaited<ReturnType<typeof api.learningMetadata>> | null>(null)
const metadataVersion = ref<number | null>(null)
const metadataTags = ref('')
const prerequisiteTags = ref('')
const metadataDifficulty = ref<'' | 'easy' | 'medium' | 'hard'>('')
function learningTags(value: string) {
  return [
    ...new Set(
      value
        .split(/[,，]/)
        .map((tag) => tag.trim())
        .filter(Boolean),
    ),
  ]
}
async function editMetadata(version: Version) {
  await run(async () => {
    const current = generation
    metadata.value = null
    const value = await request((s) => api.learningMetadata(version.version_id, s))
    if (current !== generation) return
    metadata.value = value
    metadataVersion.value = version.revision
    metadataTags.value = value.tags.join(', ')
    prerequisiteTags.value = (value.prerequisite_tags ?? []).join(', ')
    metadataDifficulty.value = value.difficulty ?? ''
  })
}
async function saveMetadata() {
  await run(async () => {
    if (!metadata.value) return
    const current = generation
    const value = await request((s) =>
      api.updateLearningMetadata(
        metadata.value!.problem_version_id,
        {
          tags: learningTags(metadataTags.value),
          prerequisite_tags: learningTags(prerequisiteTags.value),
          difficulty: metadataDifficulty.value || null,
        },
        s,
      ),
    )
    if (current !== generation) return
    metadata.value = value
    info.value = () => t('学习元数据已保存；未修改已发布题目或已有训练计划。')
    await loadAudit()
  })
}
const problems = ref<ManagedProblem[]>([]),
  problemAfter = ref<string | null>(null)
const selected = ref<ManagedProblem | null>(null),
  versions = ref<Version[]>([]),
  versionBefore = ref<number | null>(null)
const imports = ref<Awaited<ReturnType<typeof api.imports>>['items']>([]),
  importAfter = ref<string | null>(null),
  task = ref<ImportDetail | null>(null)
const audits = ref<AuditEvent[]>([]),
  auditBefore = ref<string | null>(null)
const file = ref<File | null>(null),
  fileName = ref(''),
  busy = ref(false),
  loading = ref(true),
  error = useFeedback(),
  info = useFeedback()
const route = useRoute()
const router = useRouter()
function queryValue(name: string) {
  const value = route.query[name]
  return typeof value === 'string' ? value : ''
}
const search = ref(queryValue('q').slice(0, 80))
const judgeMode = ref(queryValue('mode') as 'standard' | 'spj' | 'interactive' | '')
const history = ref(
  queryValue('after')
    .split(',')
    .filter((v) => /^[a-z0-9][a-z0-9_.-]{0,63}$/.test(v)),
)
const percent = ref<number>()
const targetReady = ref(false)
const uploadAvailable = ref(false),
  importHistoryAvailable = ref(true),
  filterVisibility = ref<Visibility | ''>((queryValue('visibility') as Visibility) || ''),
  filterDifficulty = ref(queryValue('difficulty')),
  enabledFilter = ref(queryValue('enabled') || 'all'),
  publicationTarget = ref<ManagedProblem | null>(null)
let intent = loadIntent<ImportIntent>('import'),
  mutation = loadIntent<MutationIntent>('mutation')
let generation = 0,
  poll: ReturnType<typeof boundedPoll<ImportDetail>> | undefined
const controllers = new Set<AbortController>()
const candidate = computed(() => task.value?.candidate ?? null)
const reviewSamples = computed(() =>
  (candidate.value?.samples ?? []).map(({ input, output }) => ({
    input: decodeAuthoringSample(input),
    output: decodeAuthoringSample(output),
  })),
)
const permitted = computed(() => hasMaintenance(session.user.value))
const canExchange = computed(() =>
  ['admin', 'super_admin'].some((role) => session.user.value?.role === role),
)
const importDialog = ref(false)
const exportDialog = ref<string[]>()
const exportSelection = ref<string[]>([])
function exchangeImported(count: number) {
  void run(async () => {
    info.value = () => t('已导入 {0} 道题。', count)
    await loadProblems()
  })
}
function closeExchange() {
  importDialog.value = false
  exportDialog.value = undefined
}
function fence() {
  generation++
  closeExchange()
  exportSelection.value = []
  for (const c of controllers) c.abort()
  controllers.clear()
  poll?.dispose()
  poll = undefined
  busy.value = false
}
async function request<T>(call: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const c = new AbortController()
  controllers.add(c)
  try {
    return await call(c.signal)
  } finally {
    controllers.delete(c)
  }
}
async function run(action: () => Promise<void>) {
  if (busy.value || !permitted.value) return
  const current = generation
  busy.value = true
  error.value = ''
  info.value = ''
  try {
    await action()
  } catch (e) {
    if (current === generation) {
      showActionError(e)
      if (e instanceof ApiError && [401, 403].includes(e.status)) {
        fence()
        task.value = null
        selected.value = null
        await session.refresh().catch(() => {})
      }
    }
  } finally {
    if (current === generation) busy.value = false
  }
}
async function loadProblems(cursors = history.value) {
  const current = generation
  if (search.value.trim() !== queryValue('q')) cursors = []
  const page = await request((s) =>
    api.page(
      s,
      cursors.at(-1),
      enabledFilter.value === 'all' ? undefined : enabledFilter.value === 'enabled',
      {
        search: search.value.trim() || undefined,
        judge_mode: judgeMode.value || undefined,
        visibility: filterVisibility.value || undefined,
        difficulty: filterDifficulty.value || undefined,
      },
    ),
  )
  if (current !== generation) return
  problems.value = page.items
  problemAfter.value = page.next_after
  history.value = cursors
  const focus = queryValue('focus')
  await router.replace({
    query: {
      q: search.value.trim() || undefined,
      after: cursors.join(',') || undefined,
      mode: judgeMode.value || undefined,
      visibility: filterVisibility.value || undefined,
      difficulty: filterDifficulty.value || undefined,
      enabled: enabledFilter.value === 'all' ? undefined : enabledFilter.value,
    },
  })
  if (focus && page.items.some((p) => p.slug === focus)) {
    await nextTick()
    document.getElementById('problem-' + focus)?.scrollIntoView({ block: 'center' })
  }
}
function changeVisibility(problem: ManagedProblem, event: Event) {
  const select = event.target as HTMLSelectElement
  const visibility = select.value as Visibility
  select.value = problem.visibility ?? 'public'
  void run(async () => {
    const updated = await request(async (signal) =>
      unwrap(
        await platform.PUT('/api/v1/admin/problems/{problem_id}/visibility', {
          signal,
          headers: csrfHeaders(),
          params: { path: { problem_id: problem.id } },
          body: { visibility },
        }),
      ),
    )
    if (selected.value?.id === updated.id) selected.value = updated
    await loadProblems()
  })
}
async function loadImports(append = false) {
  const current = generation
  try {
    const page = await request((s) =>
      api.imports(s, append ? (importAfter.value ?? undefined) : undefined),
    )
    if (current !== generation) return
    importHistoryAvailable.value = true
    imports.value = page.items
    importAfter.value = page.next_after
  } catch (cause) {
    if (current !== generation) return
    if (!(cause instanceof ApiError && cause.status === 503) || uploadAvailable.value) throw cause
    importHistoryAvailable.value = false
    imports.value = []
    importAfter.value = null
  }
}
async function loadAudit(append = false) {
  if (session.user.value?.role === 'problem_admin') return
  const current = generation
  const page = await request((s) =>
    api.audit(s, append ? (auditBefore.value ?? undefined) : undefined),
  )
  if (current !== generation) return
  audits.value = page.items
  auditBefore.value = page.next_before
}
async function chooseProblem(problem: ManagedProblem) {
  fence()
  selected.value = problem
  metadata.value = null
  versions.value = []
  versionBefore.value = null
  await run(async () => {
    const current = generation
    const page = await request((s) => api.versions(problem.id, s))
    if (current === generation) {
      versions.value = page.items
      versionBefore.value = page.next_before
    }
  })
}
async function moreVersions() {
  await run(async () => {
    const p = selected.value
    if (!p || !versionBefore.value) return
    const current = generation
    const page = await request((s) => api.versions(p.id, s, versionBefore.value!))
    if (current === generation) {
      versions.value = page.items
      versionBefore.value = page.next_before
    }
  })
}
async function targetFor(value: ImportDetail, current: number) {
  publicationTarget.value = null
  targetReady.value = false
  if (!value.candidate) return
  try {
    const target = await request((s) => api.bySlug(value.candidate!.slug, s))
    if (current === generation) publicationTarget.value = target
  } catch (e) {
    if (!(e instanceof ApiError && e.status === 404)) throw e
  }
  if (current === generation) targetReady.value = true
}
function startPoll(key: string) {
  poll?.dispose()
  const current = generation
  poll = boundedPoll({
    load: (signal) => api.import(key, signal),
    maxRequests: 90,
    maxTime: 180000,
    interval: 2000,
    terminal: (value) =>
      ['ready', 'published', 'failed', 'expired', 'discarded'].includes(value.state),
    result: (value) => {
      if (current !== generation) return
      task.value = value
      if (value.candidate)
        void targetFor(value, current).catch((e) => {
          if (current === generation) error.value = () => errorText(e)
        })
    },
    error: (e) => {
      if (current === generation) error.value = () => errorText(e)
    },
    exhausted: () => {
      if (current === generation)
        info.value = () => t('自动查询已停止。可手动核对原操作；不会重复创建导入。')
    },
  })
  poll.visible(!document.hidden)
  poll.start()
}
async function chooseTask(key: string) {
  fence()
  task.value = null
  publicationTarget.value = null
  await run(async () => {
    const current = generation
    const value = await request((s) => api.import(key, s))
    if (current !== generation) return
    task.value = value
    await targetFor(value, current)
    if (!['ready', 'published', 'failed', 'expired', 'discarded'].includes(value.state))
      startPoll(key)
  })
}
async function chooseFile(event: Event) {
  const picked = (event.target as HTMLInputElement).files?.[0] ?? null
  fence()
  file.value = null
  fileName.value = ''
  task.value = null
  publicationTarget.value = null
  if (!picked) return
  await run(async () => {
    const current = generation
    if (picked.size < 1 || picked.size > 67108864)
      throw new Error(t('ZIP 题包限 1 字节至 64 MiB。'))
    info.value = () => t('读取并核对 {0} 字节…', picked.size.toLocaleString())
    const digest = sha256Fingerprint(new Uint8Array(await picked.arrayBuffer()))
    if (current !== generation) return
    intent = importIntent(intent, session.user.value!.id, digest, picked.size)
    saveIntent('import', intent)
    file.value = picked
    fileName.value = picked.name
    info.value = () => t('文件已核对。重试同一文件会沿用原导入记录。')
  })
}
async function upload() {
  await run(async () => {
    if (!file.value || !intent) return
    const current = generation,
      picked = file.value,
      receipt = intent
    const created = await request((s) =>
      api.create(
        {
          schema_version: 1,
          operation_id: receipt.operation_id,
          archive_digest: receipt.archive_digest,
          archive_bytes: receipt.archive_bytes,
        },
        s,
      ),
    )
    if (current !== generation) return
    if (created.state === 'uploading') {
      percent.value = 0
      try {
        await request((s) =>
          api.upload(receipt.operation_id, picked, s, (value) => (percent.value = value)),
        )
      } finally {
        percent.value = undefined
      }
    }
    if (current !== generation) return
    const value = await request((s) => api.import(receipt.operation_id, s))
    if (current !== generation) return
    task.value = value
    await targetFor(value, current)
    await loadImports()
    startPoll(receipt.operation_id)
  })
}
async function discard() {
  await run(async () => {
    const value = task.value
    if (!value) return
    const current = generation
    await request((s) => api.discard(value.operation_id, s))
    if (current !== generation) return
    task.value = await request((s) => api.import(value.operation_id, s))
    publicationTarget.value = null
    await loadAudit()
    info.value = () => t('候选已按服务端结果丢弃。')
  })
}
async function publish() {
  await run(async () => {
    const value = task.value
    if (!value?.candidate || value.state !== 'ready' || !targetReady.value) return
    const current = generation
    const body = {
      schema_version: 1 as const,
      import_operation_id: value.operation_id,
      candidate_id: value.candidate_id!,
      expected_active_version_id: publicationTarget.value?.active_version_id ?? null,
    }
    mutation = mutationIntent(
      mutation,
      session.user.value!.id,
      JSON.stringify({ action: 'publish', ...body }),
    )
    saveIntent('mutation', mutation)
    try {
      const result = await request((s) =>
        api.publish({ ...body, operation_id: mutation!.operation_id }, s),
      )
      if (current !== generation) return
      info.value = () => t('服务端已发布 revision {0}。', result.problem.revision)
      publicationTarget.value = result.problem
      task.value = await request((s) => api.import(value.operation_id, s))
      await loadProblems()
      await loadAudit()
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        await targetFor(value, current)
        await loadProblems()
      }
      throw e
    }
  })
}
async function availability() {
  await run(async () => {
    const value = selected.value
    if (!value?.active_version_id) return
    const current = generation
    const enabled = !value.enabled
    const body = {
      schema_version: 1 as const,
      expected_active_version_id: value.active_version_id,
      expected_enabled: value.enabled,
    }
    mutation = mutationIntent(
      mutation,
      session.user.value!.id,
      JSON.stringify({ action: enabled ? 'restore' : 'disable', problem: value.id, ...body }),
    )
    saveIntent('mutation', mutation)
    try {
      const result = await request((s) =>
        api.availability(value.id, enabled, { ...body, operation_id: mutation!.operation_id }, s),
      )
      if (current !== generation) return
      selected.value = result.problem
      info.value = () =>
        enabled ? t('服务端已恢复新提交。') : t('服务端已下架；已受理任务与本人历史保留。')
      await loadProblems()
      await loadAudit()
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        const latest = await request((s) => api.detail(value.id, s))
        if (current === generation) selected.value = latest
        await loadProblems()
      }
      throw e
    }
  })
}
async function verifyMutation() {
  await run(async () => {
    if (!mutation || mutation.owner !== session.user.value?.id) return
    const current = generation
    const receipt = await request((s) => api.receipt(mutation!.operation_id, s))
    if (current !== generation) return
    info.value = () =>
      t('服务器已确认维护操作：{0} · 版本 {1}。', receipt.problem.slug, receipt.problem.revision)
    await loadProblems()
    await loadAudit()
  })
}
function restartImport() {
  if (
    busy.value ||
    !file.value ||
    !intent ||
    !task.value ||
    !['failed', 'discarded', 'expired'].includes(task.value.state)
  )
    return
  intent = importIntent(null, session.user.value!.id, intent.archive_digest, intent.archive_bytes)
  saveIntent('import', intent)
  task.value = null
  publicationTarget.value = null
  targetReady.value = false
  info.value = () => t('上次操作已终止；已创建新的本地导入凭据，请重新上传。')
}
function visibility() {
  poll?.visible(!document.hidden)
}
watch(
  () => session.user.value?.capabilities?.authorization_version,
  () => {
    fence()
    task.value = null
    selected.value = null
    metadata.value = null
    file.value = null
    audits.value = []
    problems.value = []
  },
)
onMounted(() => {
  document.addEventListener('visibilitychange', visibility)
  void run(async () => {
    const current = generation
    levels.value = await request(async (signal) =>
      unwrap(await platform.GET('/api/v1/problems/difficulty-levels', { signal })),
    )
    const caps = await request((s) => api.capabilities(s))
    if (current !== generation) return
    uploadAvailable.value = caps.uploads_available && caps.validation_available
    await loadProblems()
    await loadImports()
    await loadAudit()
    if (intent && intent.owner === session.user.value?.id)
      info.value = () => t('已保留上次导入记录；可重新选择原文件或从任务列表核对。')
  }).finally(() => (loading.value = false))
})
onUnmounted(() => {
  fence()
  document.removeEventListener('visibilitychange', visibility)
})
function sampleText(encoded: string) {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(
      Uint8Array.from(atob(encoded), (x) => x.charCodeAt(0)),
    )
  } catch {
    return t('公开样例为二进制数据。')
  }
}
</script>
<template>
  <div class="admin-management" data-testid="admin-problems">
    <header class="admin-page-heading">
      <h1>{{ t('题目维护') }}</h1>
      <RouterLink :to="{ path: '/problems/new', query: route.query }" class="admin-link-button">{{
        t('新建题目')
      }}</RouterLink>
      <p>{{ t('发布将创建新版本。下架后停止公开访问和新提交，已受理任务继续。') }}</p>
    </header>
    <p v-if="loading" class="admin-feedback" role="status">{{ t('正在读取维护服务…') }}</p>
    <p v-if="error" class="admin-feedback" role="alert">{{ error }}</p>
    <p v-if="info" class="admin-feedback" role="status">{{ info }}</p>
    <section class="admin-real-panel" aria-labelledby="managed-problems-title">
      <h2 id="managed-problems-title">{{ t('已发布题目') }}</h2>
      <div class="admin-real-toolbar">
        <button
          v-if="canExchange"
          class="admin-primary"
          :disabled="busy"
          @click="importDialog = true"
        >
          {{ t('导入题目') }}
        </button>
        <button
          v-if="canExchange"
          :disabled="busy || !exportSelection.length"
          @click="exportDialog = [...exportSelection]"
        >
          {{ t('批量导出（{0}）', exportSelection.length) }}
        </button>
        <button v-if="canExchange && exportSelection.length" @click="exportSelection = []">
          {{ t('清除勾选') }}
        </button>
        <form class="admin-actions" @submit.prevent="run(() => loadProblems([]))">
          <input
            v-model="search"
            type="search"
            maxlength="80"
            :placeholder="t('题号或标题')"
            :disabled="busy"
          />
          <select
            v-model="judgeMode"
            :aria-label="t('评测模式')"
            :disabled="busy"
            @change="run(() => loadProblems([]))"
          >
            <option value="">{{ t('全部题型') }}</option>
            <option value="standard">{{ t('标准评测') }}</option>
            <option value="spj">SPJ</option>
            <option value="interactive">{{ t('交互题') }}</option>
          </select>
          <button :disabled="busy">{{ t('搜索') }}</button>
        </form>
        <label
          >{{ t('可见性')
          }}<select
            v-model="filterVisibility"
            :disabled="busy"
            @change="run(() => loadProblems([]))"
          >
            <option value="">{{ t('全部可见性') }}</option>
            <option v-for="(label, key) in visibilityNames" :key="key" :value="key">
              {{ label }}
            </option>
          </select></label
        >
        <label
          >{{ t('难度')
          }}<select
            v-model="filterDifficulty"
            :disabled="busy"
            @change="run(() => loadProblems([]))"
          >
            <option value="">{{ t('全部难度') }}</option>
            <option v-for="level in levels" :key="level.key" :value="level.key">
              {{ difficultyName(level) }}
            </option>
          </select></label
        >
        <label
          >{{ t('状态') }}
          <select v-model="enabledFilter" :disabled="busy" @change="run(() => loadProblems([]))">
            <option value="all">{{ t('全部') }}</option>
            <option value="enabled">{{ t('已上架') }}</option>
            <option value="disabled">{{ t('已下架') }}</option>
          </select></label
        ><button :disabled="busy" @click="run(() => loadProblems())">{{ t('刷新题目') }}</button
        ><button :disabled="busy" @click="verifyMutation">{{ t('核对最近维护回执') }}</button>
      </div>
      <div class="admin-table-scroll" role="region" :aria-label="t('已发布题目列表')" tabindex="0">
        <table>
          <thead>
            <tr>
              <th v-if="canExchange" scope="col">{{ t('勾选') }}</th>
              <th>{{ t('题目') }}</th>
              <th>{{ t('当前版本') }}</th>
              <th>{{ t('可见性') }}</th>
              <th>{{ t('状态') }}</th>
              <th>{{ t('操作') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="p in problems"
              :id="'problem-' + p.slug"
              :key="p.id"
              :data-problem-slug="p.slug"
            >
              <td v-if="canExchange">
                <input
                  v-if="p.active_version_id"
                  v-model="exportSelection"
                  type="checkbox"
                  :value="p.id"
                  :aria-label="t('勾选 {0}', p.slug)"
                  :disabled="exportSelection.length >= 50 && !exportSelection.includes(p.id)"
                />
              </td>
              <td>
                <strong>{{ p.title ?? p.slug }}</strong
                ><small>{{ p.slug }}</small>
              </td>
              <td>
                {{ p.active_version_id ? t('已发布 v{0}', p.revision) : t('未发布')
                }}<small v-if="!p.enabled"> · {{ t('下架中，恢复后可发布') }}</small
                ><small
                  v-if="publicationTarget?.id === p.id && candidate && task?.state === 'ready'"
                >
                  · {{ t('待发布候选') }}</small
                >
              </td>
              <td>
                <select
                  :aria-label="t('{0} 可见性', p.slug)"
                  :value="p.visibility"
                  :disabled="busy"
                  @change="changeVisibility(p, $event)"
                >
                  <option v-for="(label, key) in visibilityNames" :key="key" :value="key">
                    {{ label }}
                  </option>
                </select>
              </td>
              <td>
                <span class="admin-status" :class="{ 'is-positive': p.enabled }">{{
                  p.enabled ? t('已上架') : t('已下架')
                }}</span>
              </td>
              <td>
                <div class="admin-actions">
                  <RouterLink
                    v-if="p.active_version_id"
                    :to="{
                      name: 'admin-problem-editor',
                      params: { id: p.id },
                      query: { ...route.query, focus: p.slug },
                    }"
                    class="text-link"
                    >{{ t('编辑题目') }}</RouterLink
                  >
                  <button
                    v-if="canExchange && p.active_version_id"
                    :disabled="busy"
                    @click="exportDialog = [p.id]"
                  >
                    {{ t('导出题目') }}
                  </button>
                  <button :disabled="busy" @click="chooseProblem(p)">{{ t('版本与状态') }}</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!loading && !problems.length" class="admin-empty">{{ t('没有符合条件的题目。') }}</p>
      <button
        :disabled="!history.length || busy"
        @click="run(() => loadProblems(history.slice(0, -1)))"
      >
        {{ t('上一页') }}
      </button>
      {{ t('第 {0} 页', history.length + 1) }}
      <button
        v-if="problemAfter"
        :disabled="busy"
        @click="run(() => loadProblems([...history, problemAfter!]))"
      >
        {{ t('下一页题目') }}
      </button>
    </section>
    <ProblemExchangeDialog
      v-if="canExchange && (importDialog || exportDialog)"
      :export-ids="exportDialog"
      @close="closeExchange"
      @imported="exchangeImported"
    />
    <section v-if="selected" class="admin-real-panel">
      <h2>{{ t('{0} 的版本历史', selected.slug) }}</h2>
      <p class="admin-muted">{{ t('当前版本 {0}', selected.revision) }}</p>
      <button
        :class="selected.enabled ? 'admin-danger' : 'admin-primary'"
        :disabled="busy"
        @click="availability"
      >
        {{ selected.enabled ? t('下架题目') : t('恢复题目') }}
      </button>
      <ul class="admin-version-list">
        <li v-for="v in versions" :key="v.version_id" :data-version-id="v.version_id">
          <div class="admin-version-heading">
            <span class="admin-status">{{ t('版本 {0}', v.revision) }}</span
            ><strong>{{ v.title }}</strong>
          </div>
          <p>{{ t('{0} · {1} 个测试', v.languages.join(' / '), v.case_count) }}</p>
          <time :datetime="v.published_at">{{ displayTime(v.published_at) }}</time>
          <button :disabled="busy" @click="editMetadata(v)">{{ t('编辑学习元数据') }}</button>
        </li>
      </ul>
      <form v-if="metadata" @submit.prevent="saveMetadata">
        <h3>{{ t('学习元数据') }}</h3>
        <p class="admin-muted">
          {{ t('题目版本') }} {{ metadataVersion }} {{ t('· 修订') }} {{ metadata.revision
          }}{{ metadata.revision === 0 ? t('（尚未标注）') : '' }}
          {{ t('。不改变题目版本与历史计划。') }}
        </p>
        <label
          >{{ t('知识点（逗号分隔，最多 16 个，每个最多 40 字）')
          }}<input v-model="metadataTags" :disabled="busy"
        /></label>
        <label
          >{{ t('先修知识点（逗号分隔，最多 8 个）')
          }}<input v-model="prerequisiteTags" :disabled="busy"
        /></label>
        <p class="admin-muted">{{ t('训练推荐会检查学员本人是否有这些知识点的通过记录。') }}</p>
        <label
          >{{ t('难度')
          }}<select v-model="metadataDifficulty" :disabled="busy">
            <option value="">{{ t('未标注') }}</option>
            <option value="easy">{{ t('简单') }}</option>
            <option value="medium">{{ t('中等') }}</option>
            <option value="hard">{{ t('困难') }}</option>
          </select></label
        >
        <button type="submit" :disabled="busy">{{ t('保存学习元数据') }}</button>
        <button type="button" :disabled="busy" @click="metadata = null">{{ t('关闭') }}</button>
      </form>
      <button v-if="versionBefore" :disabled="busy" @click="moreVersions">
        {{ t('下一页历史版本') }}
      </button>
    </section>
    <section class="admin-real-panel">
      <h2>{{ t('导入新候选') }}</h2>
      <p>
        {{ t('单层 ZIP，problem.json 清单；最大 64 MiB；不运行上传内容。修改题目请上传新包。') }}
      </p>
      <StatementFileAuthor />
      <p v-if="!importHistoryAvailable">{{ t('当前站点未启用题包导入。') }}</p>
      <p v-else-if="!uploadAvailable">{{ t('上传或校验服务尚未就绪。可查询已有任务。') }}</p>
      <p v-if="percent !== undefined" role="status">
        {{ percent === 100 ? t('等待校验') : t('正在上传 {0}%', percent) }}
        <progress :value="percent" max="100" />
      </p>
      <FilePicker
        :label="t('选择 ZIP 题包')"
        accept=".zip,application/zip"
        :disabled="busy || !uploadAvailable"
        @change="chooseFile"
      />
      <p v-if="fileName" class="admin-muted">{{ t('已选择：{0}', fileName) }}</p>
      <div class="admin-actions">
        <button class="admin-primary" :disabled="busy || !file || !uploadAvailable" @click="upload">
          {{ t('上传并校验') }}</button
        ><button :disabled="busy" @click="run(() => loadImports())">{{ t('刷新我的导入') }}</button>
      </div>
      <ul class="admin-import-list">
        <li v-for="item in imports" :key="item.operation_id">
          <button
            :data-operation-id="item.operation_id"
            :aria-pressed="task?.operation_id === item.operation_id"
            :disabled="busy"
            @click="chooseTask(item.operation_id)"
          >
            <span class="admin-status">{{ importStateLabels[item.state] }}</span>
            <time :datetime="item.created_at">{{ displayTime(item.created_at) }}</time>
            <span>{{ (item.archive_bytes / 1048576).toFixed(2) }} MiB</span>
          </button>
        </li>
      </ul>
      <p v-if="!loading && importHistoryAvailable && !imports.length" class="admin-empty">
        {{ t('暂无导入记录。') }}
      </p>
      <button v-if="importAfter" :disabled="busy" @click="run(() => loadImports(true))">
        {{ t('下一页导入') }}
      </button>
    </section>
    <section v-if="task" class="admin-real-panel">
      <h2>{{ t('导入状态：{0}', importStateLabels[task.state]) }}</h2>
      <p class="admin-muted">
        {{ t('创建于 {0} · 到期 {1}', displayTime(task.created_at), displayTime(task.expires_at)) }}
      </p>
      <p v-if="task.failure_code" role="alert">{{ importFailureLabels[task.failure_code] }}</p>
      <div class="admin-actions">
        <button :disabled="busy" @click="chooseTask(task.operation_id)">
          {{ t('核对导入状态') }}</button
        ><button
          v-if="['ready', 'failed', 'uploading', 'uploaded'].includes(task.state)"
          class="admin-danger"
          :disabled="busy"
          @click="discard"
        >
          {{ t('丢弃候选') }}
        </button>
        <button
          v-if="file && ['failed', 'discarded', 'expired'].includes(task.state)"
          :disabled="busy"
          @click="restartImport"
        >
          {{ t('用新凭据重新导入') }}
        </button>
      </div>
      <article v-if="candidate" class="admin-candidate">
        <h3>{{ candidate.title }} / {{ candidate.slug }}</h3>
        <StatementMarkdown :source="candidate.statement" />
        <p>
          {{ t('{0} · {1} 个隐藏测试', candidate.languages.join(' / '), candidate.case_count) }}
        </p>
        <p>
          {{ t('当前版本：') }}
          {{
            publicationTarget
              ? `revision ${publicationTarget.revision} · ${publicationTarget.title}`
              : t('尚未发布')
          }}
        </p>
        <ul>
          <li v-for="c in candidate.language_configurations" :key="c.language">
            {{
              t(
                '{0} / {1} / CPU {2} μs / 总内存 {3} B',
                c.language,
                displayRuntimeVersion(c.runtime_version),
                c.run_limits.cpu_time_us,
                c.run_limits.memory_bytes,
              )
            }}
          </li>
        </ul>
        <p v-if="candidate.legacy_budget">
          {{
            t(
              'C/C++ CPU {0} μs / 总内存 {1} B',
              candidate.legacy_budget.run_limits.cpu_time_us,
              candidate.legacy_budget.run_limits.memory_bytes,
            )
          }}
        </p>
        <div v-for="(s, i) in candidate.samples" :key="i">
          <h4>{{ t('公开样例 {0}', i + 1) }}</h4>
          <pre>{{ sampleText(s.input) }}</pre>
          <pre>{{ sampleText(s.output) }}</pre>
        </div>
        <ProblemAuthoringReview :statement="candidate.statement" :samples="reviewSamples" />
        <button
          v-if="task.state === 'ready'"
          class="admin-primary"
          :disabled="
            busy || !targetReady || (publicationTarget !== null && !publicationTarget.enabled)
          "
          @click="publish"
        >
          {{ t('发布新版本') }}
        </button>
        <p v-if="task.state === 'published'" class="admin-feedback" role="status">
          {{ t('此候选已发布，可在题目的版本历史中查看。') }}
        </p>
      </article>
    </section>
    <section
      v-if="session.user.value?.role !== 'problem_admin'"
      class="admin-real-panel"
      aria-labelledby="maintenance-audit-title"
    >
      <h2 id="maintenance-audit-title">{{ t('维护审计') }}</h2>
      <button :disabled="busy" @click="run(() => loadAudit())">{{ t('刷新审计') }}</button>
      <div class="admin-table-scroll" role="region" :aria-label="t('维护审计列表')" tabindex="0">
        <table>
          <thead>
            <tr>
              <th>{{ t('时间') }}</th>
              <th>{{ t('主体') }}</th>
              <th>{{ t('动作与结果') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in audits" :key="a.id">
              <td>
                <time :datetime="a.created_at">{{ displayTime(a.created_at) }}</time>
              </td>
              <td>
                {{
                  a.operator_name ?? (a.actor_kind === 'account' ? t('维护账号') : t('运维操作员'))
                }}
              </td>
              <td>
                {{ auditActionLabels[a.action] }}
                <span class="admin-status is-positive">{{ t('已完成') }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!loading && !audits.length" class="admin-empty">{{ t('暂无维护审计记录。') }}</p>
      <button v-if="auditBefore" :disabled="busy" @click="run(() => loadAudit(true))">
        {{ t('下一页审计') }}
      </button>
    </section>
  </div>
</template>
