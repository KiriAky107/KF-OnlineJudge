<script setup lang="ts">
import RequestState from '../components/RequestState.vue'
import { computed, onScopeDispose, ref, shallowRef, useTemplateRef, watch } from 'vue'
import { useRoute } from 'vue-router'
import { auditActionLabels } from './presentation'
import { api } from '../api/client'
import type { components, operations } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import { locale, t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import type { Message } from '../i18n/messages'
import { displayTime } from '../lib/presentation'
import TokenUsageChart from './TokenUsageChart.vue'

type LogQuery = NonNullable<
  operations['logs_api_v1_admin_observability_logs_get']['parameters']['query']
>
type Logs = components['schemas']['ApplicationLogs'] | components['schemas']['AuditLogs']
type Level = NonNullable<LogQuery['level']>

const days = ref(7)
const autoRefresh = ref(false)
const followTail = ref(true)
const logScroll = useTemplateRef('logScroll')
const account = useRoute().query.account
const initial = typeof account === 'string' ? account.slice(0, 160) : ''
const action = ref<LogQuery['action']>()
const pages = ref<string[]>([])
const source = ref<'app' | 'audit'>(initial ? 'audit' : 'app')
const level = ref<Level>('ALL')
const levels: Level[] = ['ALL', 'INFO', 'WARNING', 'ERROR']
const search = ref(initial)
const keyword = ref(initial)

function useQuery<T>(fetch: (signal: AbortSignal) => Promise<T>) {
  const data = shallowRef<T>()
  const updated = ref('')
  const loading = ref(false)
  const error = useFeedback()
  let request: AbortController | undefined
  async function load(reset = false) {
    if (loading.value && !reset) return
    request?.abort()
    request = new AbortController()
    const { signal } = request
    if (reset) {
      updated.value = ''
      data.value = undefined
      error.value = ''
    }
    loading.value = true
    try {
      const result = await fetch(signal)
      if (!signal.aborted) {
        data.value = result
        updated.value = displayTime(new Date().toISOString())
        error.value = ''
      }
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    } finally {
      if (!signal.aborted) loading.value = false
    }
  }
  onScopeDispose(() => request?.abort())
  return { data, updated, loading, error, load }
}

const {
  data: usage,
  updated: usageAt,
  loading: usageLoading,
  error: usageError,
  load: loadUsage,
} = useQuery((signal) =>
  api
    .GET('/api/v1/admin/observability/tokens', { params: { query: { days: days.value } }, signal })
    .then(unwrap),
)
const {
  data: cache,
  updated: cacheAt,
  loading: cacheLoading,
  error: cacheError,
  load: loadCache,
} = useQuery((signal) => api.GET('/api/v1/admin/observability/cache', { signal }).then(unwrap))
const {
  data: logs,
  updated: logsAt,
  loading: logsLoading,
  error: logsError,
  load: loadLogs,
} = useQuery<Logs>((signal) =>
  api
    .GET('/api/v1/admin/observability/logs', {
      params: {
        query: {
          source: source.value,
          action: source.value === 'audit' ? action.value : undefined,
          before: source.value === 'audit' ? pages.value.at(-1) : undefined,
          level: source.value === 'app' ? level.value : undefined,
          q: keyword.value || undefined,
          limit: 100,
        },
      },
      signal,
    })
    .then(unwrap),
)
const errorCount = ref<number>()
watch(logs, (value) => {
  if (value) errorCount.value = value.error_count_24h
})
const appRows = computed(() => {
  if (logs.value?.source !== 'app') return []
  const duplicates = new Map<string, number>()
  return logs.value.entries
    .map((entry) => {
      const identity = JSON.stringify([entry.timestamp, entry.level, entry.logger, entry.message])
      const ordinal = (duplicates.get(identity) ?? 0) + 1
      duplicates.set(identity, ordinal)
      return { ...entry, key: `${identity}:${ordinal}` }
    })
    .reverse()
})
const auditRows = computed(() =>
  logs.value?.source === 'audit' ? [...logs.value.entries].reverse() : [],
)
const tailKey = computed(() => appRows.value.at(-1)?.key ?? auditRows.value.at(-1)?.id)
let scrollingToTail = false
let previousScrollTop = 0

function scrollToTail(smooth: boolean) {
  const container = logScroll.value
  if (!container) return
  const bottom = container.scrollHeight - container.clientHeight
  previousScrollTop = container.scrollTop
  scrollingToTail =
    smooth &&
    !window.matchMedia('(prefers-reduced-motion: reduce)').matches &&
    bottom - previousScrollTop > 1
  container.scrollTo({ top: bottom, behavior: scrollingToTail ? 'smooth' : 'instant' })
}

function pauseFollow() {
  followTail.value = false
  const container = logScroll.value
  if (container && scrollingToTail)
    container.scrollTo({ top: container.scrollTop, behavior: 'instant' })
  scrollingToTail = false
}

function onLogScroll(event: Event) {
  const container = event.currentTarget as HTMLElement
  const top = container.scrollTop
  const atTail = container.scrollHeight - container.clientHeight - top <= 8
  if (atTail) scrollingToTail = false
  else if (followTail.value && (!scrollingToTail || top < previousScrollTop)) pauseFollow()
  previousScrollTop = top
}

function toggleFollow() {
  if (followTail.value) pauseFollow()
  else {
    followTail.value = true
    scrollToTail(true)
  }
}

watch(
  [logScroll, tailKey],
  ([container], [previousContainer]) => {
    if (container && followTail.value) scrollToTail(container === previousContainer)
  },
  { flush: 'post' },
)

function refresh() {
  void loadUsage()
  void loadCache()
  void loadLogs()
}

watch(days, () => loadUsage(true), { immediate: true })
watch([source, level, keyword, action], () => {
  pages.value = []
})
watch(pages, () => loadLogs(true), { immediate: true })
void loadCache()
watch(autoRefresh, (enabled, _, cleanup) => {
  if (!enabled) return
  const timer = window.setInterval(() => {
    if (!document.hidden) refresh()
  }, 10_000)
  cleanup(() => window.clearInterval(timer))
})

function inspectLogs(target: 'app' | 'audit') {
  source.value = target
  if (target === 'app') {
    level.value = 'ERROR'
    search.value = keyword.value = ''
  }

  document.getElementById('log-heading')?.scrollIntoView({ block: 'start' })
}
function searchLogs() {
  const value = search.value.trim()
  if (keyword.value === value) void loadLogs()
  else keyword.value = value
}

const numbers = computed(() => new Intl.NumberFormat(locale.value))
const percentages = computed(
  () => new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }),
)
const number = (value: number | null | undefined) =>
  value == null ? '—' : numbers.value.format(value)
const percent = (value: number | null | undefined) =>
  value == null ? '—' : percentages.value.format(value)
const modelCacheCounts = (usage?: { cached_input_tokens: number; input_tokens: number }) =>
  t('缓存 {0} / 输入 {1}', number(usage?.cached_input_tokens), number(usage?.input_tokens))
function memory(value: number | null | undefined) {
  if (value == null) return '—'
  const unit = Math.min(3, Math.floor(Math.log(Math.max(value, 1)) / Math.log(1024)))
  const amount = new Intl.NumberFormat(locale.value, { maximumFractionDigits: 1 })
  return `${amount.format(value / 1024 ** unit)} ${['B', 'KiB', 'MiB', 'GiB'][unit]}`
}
const successRate = computed(() => {
  const summary = usage.value?.summary
  if (!summary) return null
  const completed = summary.succeeded_count + summary.failed_count
  return completed ? summary.succeeded_count / completed : null
})
const memoryRate = computed(() => {
  const value = cache.value
  return value?.maxmemory_bytes && value.used_memory_bytes != null
    ? value.used_memory_bytes / value.maxmemory_bytes
    : null
})
const memoryLimit = computed(() =>
  cache.value?.maxmemory_bytes === 0 ? t('无上限') : memory(cache.value?.maxmemory_bytes),
)
const cacheStatus = computed(() =>
  cache.value?.status === 'disabled' ? t('未启用') : t('Redis 指标不可用'),
)
const cacheDetails = computed(() => [
  [t('命中'), number(cache.value?.keyspace_hits)],
  [t('未命中'), number(cache.value?.keyspace_misses)],
  [t('命中率'), percent(cache.value?.hit_rate)],
  [t('已用内存 / 上限'), `${memory(cache.value?.used_memory_bytes)} / ${memoryLimit.value}`],
  [t('驱逐键数'), number(cache.value?.evicted_keys)],
  [t('连接客户端'), number(cache.value?.connected_clients)],
  [
    t('运行时长'),
    cache.value?.uptime_seconds == null ? '—' : t('{0} 秒', number(cache.value.uptime_seconds)),
  ],
])
const breakdowns = computed(() => [
  { id: 'purpose', title: t('按用途'), rows: usage.value?.by_purpose },
  { id: 'model', title: t('按模型'), rows: usage.value?.by_model },
])
const purposes: Record<string, Message> = {
  submission_review: '提交复盘',
  guided_help: '渐进答疑',
  focused_training: '专项训练',
  periodic_review: '阶段复习',
}
const statuses: Record<string, Message> = {
  succeeded: '成功',
  failed: '失败',
  cancelled: '已取消',
  cancel_requested: '取消中',
  retry_wait: '等待重试',
  queued: '排队中',
  running: '执行中',
}
const label = (names: Record<string, Message>, value: string) =>
  Object.hasOwn(names, value) ? t(names[value]!) : value
</script>

<template>
  <div class="admin-management telemetry">
    <header class="admin-page-heading heading">
      <h1>{{ t('数据与日志') }}</h1>
      <div class="admin-actions controls">
        <select v-model="days" :aria-label="t('Token 统计范围')">
          <option :value="1">{{ t('最近 24 小时') }}</option>
          <option :value="7">{{ t('最近 7 天') }}</option>
          <option :value="30">{{ t('最近 30 天') }}</option>
        </select>
        <button type="button" class="admin-link-button" @click="refresh">
          {{ t('刷新') }}
        </button>
        <label class="refresh-toggle">
          <input v-model="autoRefresh" type="checkbox" />
          {{ t('每 10 秒刷新') }}
        </label>
      </div>
    </header>

    <nav class="admin-actions">
      <RouterLink to="/judges">{{ t('判题节点与队列') }}</RouterLink>
      <RouterLink to="/submissions">{{ t('重评任务') }}</RouterLink>
      <button @click="inspectLogs('app')">{{ t('排查应用错误') }}</button>
      <button @click="inspectLogs('audit')">{{ t('管理审计') }}</button>
    </nav>
    <div class="kpis">
      <section class="admin-real-panel kpi">
        <h2>{{ t('Token 总量') }}</h2>
        <strong>{{ number(usage?.summary.total_tokens) }}</strong>
        <p class="admin-muted">
          {{
            t(
              '输入 {0} · 输出 {1}',
              number(usage?.summary.input_tokens),
              number(usage?.summary.output_tokens),
            )
          }}
        </p>
      </section>
      <section class="admin-real-panel kpi">
        <h2>{{ t('模型运行') }}</h2>
        <strong>{{ number(usage?.summary.run_count) }}</strong>
        <p>{{ t('服务商请求') }} · {{ number(usage?.summary.provider_request_count) }}</p>
        <p class="admin-muted">{{ t('运行成功率 {0}', percent(successRate)) }}</p>
      </section>
      <section class="admin-real-panel kpi">
        <h2>{{ t('模型缓存命中率') }}</h2>
        <strong>{{ percent(usage?.summary.cache_hit_rate) }}</strong>
        <p class="admin-muted">{{ modelCacheCounts(usage?.summary) }}</p>
      </section>
      <section class="admin-real-panel kpi">
        <h2>{{ t('Redis 缓存命中率') }}</h2>
        <strong :class="{ 'kpi-status': cache && !cache.connected }">
          {{ cache && !cache.connected ? cacheStatus : percent(cache?.hit_rate) }}
        </strong>
        <template v-if="cache?.connected">
          <p class="admin-muted">
            {{
              t('命中 {0} · 未命中 {1}', number(cache.keyspace_hits), number(cache.keyspace_misses))
            }}
          </p>
          <p class="admin-muted">{{ memory(cache.used_memory_bytes) }} / {{ memoryLimit }}</p>
          <progress
            v-if="memoryRate !== null"
            :value="Math.min(memoryRate, 1)"
            :aria-label="t('Redis 内存使用率')"
            :title="percent(memoryRate)"
          />
        </template>
      </section>
      <section class="admin-real-panel kpi">
        <h2>{{ t('当前进程保留日志中的近 24 小时错误数') }}</h2>
        <strong :class="{ 'error-value': errorCount }">{{ number(errorCount) }}</strong>
        <p class="admin-muted">
          {{ t('内存环形缓冲最多 500 条，重启或覆盖会丢失，不代表全站持久化总数。') }}
        </p>
      </section>
    </div>

    <section
      class="admin-real-panel panel"
      :aria-busy="usageLoading"
      aria-labelledby="token-heading"
    >
      <h2 id="token-heading">{{ t('Token 用量') }}</h2>
      <small v-if="usageAt">{{ t('最近更新于 {0}', usageAt) }}</small>
      <RequestState
        v-if="usageLoading"
        :kind="usage ? 'refresh' : 'loading'"
        :message="usage ? t('刷新中…') : t('读取中')"
      />
      <RequestState
        v-else-if="usageError"
        kind="error"
        :message="usageError"
        :retry="() => loadUsage()"
      />
      <template v-if="usage">
        <p class="admin-muted">
          {{
            t(
              '按 UTC 统计有模型请求的运行，{0} / {1} 条包含服务商用量。成功率按成功和失败的运行计算。',
              number(usage.summary.reported_run_count),
              number(usage.summary.run_count),
            )
          }}
        </p>
        <p>{{ t('一次模型运行可触发多次服务商请求，含重试。') }}</p>
        <h3>{{ t('每日趋势') }}</h3>
        <TokenUsageChart :days="usage.daily" />
        <div class="usage-grid">
          <div v-for="group in breakdowns" :key="group.id" class="subsection">
            <h3>{{ group.title }}</h3>
            <div v-if="group.rows?.length" class="table-scroll breakdown">
              <table class="telemetry-table" :aria-label="group.title">
                <thead>
                  <tr>
                    <th scope="col">{{ group.title }}</th>
                    <th scope="col">{{ t('Token 总量') }}</th>
                    <th scope="col">{{ t('模型缓存命中率') }}</th>
                    <th scope="col">{{ t('模型运行') }}</th>
                    <th>{{ t('服务商请求') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in group.rows" :key="row.name ?? ''">
                    <th scope="row">
                      {{
                        row.name === null
                          ? t('未知模型')
                          : group.id === 'purpose'
                            ? label(purposes, row.name)
                            : row.name
                      }}
                    </th>
                    <td>{{ number(row.total_tokens) }}</td>
                    <td>
                      {{ percent(row.cache_hit_rate) }}
                      <small class="admin-muted cache-counts">{{ modelCacheCounts(row) }}</small>
                    </td>
                    <td>{{ number(row.run_count) }}</td>
                    <td>{{ number(row.provider_request_count) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="admin-muted">{{ t('暂无记录') }}</p>
          </div>
        </div>
        <h3>{{ t('最近 20 次运行') }}</h3>
        <div v-if="usage.recent_runs.length" class="table-scroll">
          <table class="telemetry-table" :aria-label="t('最近 20 次运行')">
            <thead>
              <tr>
                <th scope="col">{{ t('时间') }}</th>
                <th scope="col">{{ t('账号 ID') }}</th>
                <th scope="col">{{ t('用途') }}</th>
                <th scope="col">{{ t('输入 Token') }}</th>
                <th scope="col">{{ t('输出 Token') }}</th>
                <th scope="col">{{ t('总量') }}</th>
                <th>{{ t('服务商请求') }}</th>
                <th scope="col">{{ t('状态') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="run in usage.recent_runs" :key="run.id">
                <td>
                  <time :datetime="run.created_at">{{ displayTime(run.created_at) }}</time>
                </td>
                <td class="mono">{{ run.account_id }}</td>
                <td>{{ label(purposes, run.purpose) }}</td>
                <td>{{ number(run.input_tokens) }}</td>
                <td>{{ number(run.output_tokens) }}</td>
                <td>{{ number(run.total_tokens) }}</td>
                <td>{{ number(run.provider_request_count) }}</td>
                <td>
                  <span class="badge" :data-level="run.status">{{
                    label(statuses, run.status)
                  }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="admin-muted">{{ t('暂无记录') }}</p>
      </template>
    </section>

    <section
      class="admin-real-panel panel"
      :aria-busy="cacheLoading"
      aria-labelledby="cache-heading"
    >
      <h2 id="cache-heading">{{ t('缓存详情') }}</h2>
      <small v-if="cacheAt">{{ t('最近更新于 {0}', cacheAt) }}</small>
      <RequestState
        v-if="cacheLoading"
        :kind="cache ? 'refresh' : 'loading'"
        :message="cache ? t('刷新中…') : t('读取中')"
      />
      <RequestState
        v-else-if="cacheError"
        kind="error"
        :message="cacheError"
        :retry="() => loadCache()"
      />
      <dl v-if="cache?.connected" class="cache-details">
        <div v-for="[name, value] in cacheDetails" :key="name">
          <dt>{{ name }}</dt>
          <dd>{{ value }}</dd>
        </div>
      </dl>
      <p v-else-if="cache" class="admin-muted">{{ cacheStatus }}</p>
    </section>

    <section class="admin-real-panel panel" :aria-busy="logsLoading" aria-labelledby="log-heading">
      <h2 id="log-heading">{{ t('日志查看器') }}</h2>
      <p class="admin-muted">
        {{
          t(
            '应用日志最多返回 100 条。审计记录持久保存，可按操作、操作者或目标 ID 检索。自动滚动只控制视图。',
          )
        }}
      </p>
      <div class="log-controls">
        <template v-if="source === 'audit'">
          <select v-model="action" :aria-label="t('操作')">
            <option :value="undefined">{{ t('全部') }}</option>
            <option v-for="(name, id) in auditActionLabels" :key="id" :value="id">
              {{ name }}
            </option>
          </select>
          <button :disabled="!pages.length" @click="pages = pages.slice(0, -1)">
            {{ t('上一页') }}
          </button>
          <button
            :disabled="logs?.source !== 'audit' || !logs.next_before"
            @click="
              logs?.source === 'audit' && logs.next_before && (pages = [...pages, logs.next_before])
            "
          >
            {{ t('下一页') }}
          </button>
        </template>
        <div class="pill-group" role="group" :aria-label="t('日志来源')">
          <button type="button" :aria-pressed="source === 'app'" @click="source = 'app'">
            {{ t('应用日志') }}
          </button>
          <button type="button" :aria-pressed="source === 'audit'" @click="source = 'audit'">
            {{ t('审计日志') }}
          </button>
        </div>
        <div v-if="source === 'app'" class="pill-group" role="group" :aria-label="t('日志级别')">
          <button
            v-for="option in levels"
            :key="option"
            type="button"
            :aria-pressed="level === option"
            @click="level = option"
          >
            {{ option }}
          </button>
        </div>
        <div class="pill-group">
          <button type="button" :aria-pressed="followTail" @click="toggleFollow">
            {{ t('自动滚动') }}
          </button>
        </div>
        <form class="log-search" @submit.prevent="searchLogs">
          <input
            v-model="search"
            type="search"
            maxlength="160"
            :aria-label="t('日志关键词')"
            :placeholder="t('日志关键词')"
          />
          <button type="submit">{{ t('搜索') }}</button>
        </form>
      </div>
      <small v-if="logsAt">{{ t('最近更新于 {0}', logsAt) }}</small>
      <RequestState
        v-if="logsLoading"
        :kind="logs ? 'refresh' : 'loading'"
        :message="logs ? t('刷新中…') : t('读取中')"
      />
      <RequestState
        v-else-if="logsError"
        kind="error"
        :message="logsError"
        :retry="() => loadLogs()"
      />
      <div
        v-if="logs?.entries.length"
        ref="logScroll"
        class="table-scroll log-scroll"
        tabindex="0"
        role="region"
        :aria-label="t('日志查看器')"
        @scroll.passive="onLogScroll"
        @wheel.passive="scrollingToTail && $event.deltaY < 0 && pauseFollow()"
      >
        <table
          v-if="logs.source === 'app'"
          class="telemetry-table mono"
          :aria-label="t('应用日志')"
        >
          <thead>
            <tr>
              <th scope="col">{{ t('时间') }}</th>
              <th scope="col">{{ t('级别') }}</th>
              <th scope="col">{{ t('记录器') }}</th>
              <th scope="col">{{ t('事件') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="entry in appRows" :key="entry.key">
              <td>
                <time :datetime="entry.timestamp">{{ displayTime(entry.timestamp) }}</time>
              </td>
              <td>
                <span class="badge" :data-level="entry.level">{{ entry.level }}</span>
              </td>
              <td>{{ entry.logger }}</td>
              <td class="event">{{ entry.message }}</td>
            </tr>
          </tbody>
        </table>
        <table v-else class="telemetry-table mono" :aria-label="t('审计日志')">
          <thead>
            <tr>
              <th scope="col">{{ t('时间') }}</th>
              <th scope="col">{{ t('操作') }}</th>
              <th scope="col">{{ t('操作者') }}</th>
              <th scope="col">{{ t('操作 ID') }}</th>
              <th scope="col">{{ t('目标 ID') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="entry in auditRows" :key="entry.id">
              <td>
                <time :datetime="entry.created_at">{{ displayTime(entry.created_at) }}</time>
              </td>
              <td>{{ entry.action }}</td>
              <td>{{ entry.operator_name ?? entry.actor_id ?? '—' }}</td>
              <td>{{ entry.operation_id }}</td>
              <td>{{ entry.target_id ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else-if="logs" class="admin-muted">{{ t('暂无匹配日志') }}</p>
    </section>
  </div>
</template>

<style scoped>
.telemetry {
  gap: 18px;
}
.heading,
.controls,
.log-controls,
.pill-group,
.log-search,
.refresh-toggle {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.heading {
  justify-content: space-between;
}
.heading h1 {
  margin: 0;
}
.controls {
  gap: 12px;
}
.refresh-toggle {
  color: var(--secondary-ink);
}
.kpis,
.usage-grid,
.cache-details {
  display: grid;
  gap: 12px;
}
.kpis {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 175px), 1fr));
}
.kpi,
.panel {
  gap: 12px;
  padding: clamp(14px, 1.6vw, 24px);
}
.kpi {
  gap: 6px;
}
.kpi h2 {
  font-size: 13px;
  color: var(--secondary-ink);
}
.kpi strong {
  color: var(--strong-ink);
  font-size: clamp(22px, 2.4vw, 32px);
  font-variant-numeric: tabular-nums;
}
.kpi strong.kpi-status {
  font-size: 20px;
}
.error-value,
.kpi strong.error-value {
  color: var(--danger-ink);
}
.panel {
  justify-items: stretch;
}
.usage-grid {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
}
.subsection {
  display: grid;
  align-content: start;
  gap: 8px;
  min-width: 0;
}
.table-scroll {
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.log-scroll {
  max-height: 360px;
}
.breakdown {
  max-height: 230px;
}
.telemetry-table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-variant-numeric: tabular-nums;
}
.telemetry-table :is(th, td) {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  white-space: nowrap;
}
.telemetry-table thead th {
  position: sticky;
  top: 0;
  color: var(--secondary-ink);
  background: var(--surface-soft);
  font-size: 12px;
}
.telemetry-table tbody th {
  font-weight: 500;
}
.telemetry-table tbody tr:last-child > * {
  border-bottom: 0;
}
.telemetry-table .event {
  white-space: normal;
  overflow-wrap: anywhere;
}
.cache-counts {
  display: block;
}
progress {
  display: block;
  width: 100%;
  height: 5px;
  margin-top: 3px;
  accent-color: var(--accent-ink);
}
.cache-details {
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
}
.cache-details > div {
  padding: 10px 12px;
  background: var(--surface-soft);
  border-radius: 8px;
}
.cache-details dt {
  color: var(--secondary-ink);
  font-size: 12px;
}
.cache-details dd {
  margin: 3px 0 0;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.log-controls {
  gap: 10px 16px;
}
.log-search {
  margin-inline-start: auto;
}
.pill-group button {
  min-height: 32px;
  padding: 4px 9px;
  border-radius: 999px;
  font-size: 12px;
}
.pill-group button[aria-pressed='true'] {
  border-color: var(--accent-border);
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
}
.badge {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--surface-soft);
  color: var(--secondary-ink);
  font-size: 12px;
}
.badge[data-level='INFO'] {
  color: var(--accent-ink);
  background: var(--accent-bg);
}
.badge[data-level='WARNING'] {
  color: var(--warn-ink);
  background: var(--warn-soft);
}
.badge:is([data-level='ERROR'], [data-level='CRITICAL'], [data-level='failed']) {
  color: var(--danger-ink);
  background: var(--danger-soft);
}
.badge[data-level='succeeded'] {
  color: var(--success-ink);
  background: var(--success-soft);
}
@media (max-width: 1120px) {
  .usage-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .log-search {
    margin-inline-start: 0;
  }
}
@media (max-width: 460px) {
  .log-search {
    flex-wrap: nowrap;
  }
}
</style>
