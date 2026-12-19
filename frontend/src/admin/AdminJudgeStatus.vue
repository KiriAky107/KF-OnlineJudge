<script setup lang="ts">
import {
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElInputNumber,
  ElRadioButton,
  ElRadioGroup,
} from 'element-plus'
import 'element-plus/es/components/dropdown/style/css'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import admissionExample from '../../../deploy/judge.admission.example.json'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'
import UiIcon from '../components/UiIcon.vue'
import { useSession } from '../composables/useSession'
import { locale, t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { displayTime } from '../lib/presentation'
import NodeDiagnostics from './NodeDiagnostics.vue'
import { canOpenSection } from './roles'

type Cluster = components['schemas']['JudgeClusterView']
type JudgeNode = components['schemas']['JudgeNodeView']
type Token = components['schemas']['JudgeNodeToken']
type Action = components['schemas']['JudgeNodeAction']['action'] | 'delete'

const { user } = useSession()
const cluster = ref<Cluster>()
type ShadowNode = components['schemas']['ShadowNode']
const shadow = ref<components['schemas']['ShadowCluster']>()
const inspecting = ref<string>()
const shadowUnavailable = ref(false)
const reasons = computed(() => ({
  circuit_open: t('已熔断'),
  diagnostic_busy: t('独占诊断，等待停止证明'),
  probe_busy: t('等待试单或清理完成'),
  shadow: t('只读观测，不参与派单'),
  stale: t('心跳已过期'),
  unconfigured: t('未配置资源模板'),
  disabled: t('已禁用'),
  maintenance: t('维护中'),
  drain: t('排空中'),
  unconfirmed: t('等待心跳或策略确认'),
  not_ready: t('节点尚未就绪'),
  cleanup_pending: t('等待清理证明'),
  invalidated: t('会话已失效'),
}))
const faultLabels = computed(() => ({
  interrupted: t('执行中断'),
  retry_scheduled: t('已安排重试'),
  revoked: t('租约已撤销'),
  lease_expired: t('租约已过期'),
}))

function runtimeLimits(node: ShadowNode) {
  const policy = node.capabilities.admission
  const legacy = 'legacy' in policy ? policy.legacy : 'toolchain' in policy ? policy : null
  const multi =
    'multi_runtime' in policy ? policy.multi_runtime : 'capabilities' in policy ? policy : null
  return [
    ...(legacy ? [{ name: 'v1 · C17 / C++20', ...legacy }] : []),
    ...(multi?.capabilities.map((cap) => ({ name: 'v2 · ' + cap.language, ...cap })) ?? []),
  ]
}

async function refreshShadow(signal: AbortSignal) {
  try {
    const result = unwrap(await api.GET('/api/v1/admin/judge-nodes/v2', { signal }))
    if (!signal.aborted) {
      shadow.value = result
      shadowUnavailable.value = false
    }
  } catch {
    if (!signal.aborted) shadowUnavailable.value = true
  }
}

type PolicyChange = components['schemas']['UpdateNodePolicy']
const editing = ref<{ node: ShadowNode; change: PolicyChange }>()
const policyError = useFeedback()
const confirming = ref(false)
const dynamic = computed(() => shadow.value?.mode === 'dynamic')
const strategies = computed(() => ({
  observe: t('只记录排序，公平轮转'),
  score: t('动态评分'),
  fair: t('公平轮转'),
  immediate: t('即时拉取'),
}))
const circuits = computed(() => ({ open: t('已熔断'), half_open: t('半开'), closed: t('未熔断') }))
type Strategy = components['schemas']['UpdateStrategy']['strategy']
const routing = ref<{
  node?: ShadowNode
  strategy: Strategy
  revision: number
  reason: string
  id: string
}>()
const routingError = useFeedback()
function configureRouting(node?: ShadowNode) {
  if (!shadow.value) return
  routingError.value = ''
  routing.value = {
    node,
    strategy: shadow.value.strategy,
    revision: shadow.value.router_revision,
    reason: '',
    id: crypto.randomUUID(),
  }
}
async function applyRouting() {
  const target = routing.value
  if (!target || saving.value || !target.reason.trim()) return
  const node = target.node
  const body = { request_id: target.id, reason: target.reason.trim() }
  saving.value = true
  try {
    if (node) {
      assertResponse(
        await api.POST('/api/v1/admin/judge-nodes/{node_id}/reset-circuit', {
          headers: csrfHeaders(),
          params: { path: { node_id: node.worker_id } },
          body: {
            ...body,
            session_epoch: node.session_epoch,
            policy_revision: node.policy_revision,
            health_revision: node.health_revision,
          },
        }),
      )
    } else {
      assertResponse(
        await api.PATCH('/api/v1/admin/judge-router/strategy', {
          headers: csrfHeaders(),
          body: { ...body, expected_revision: target.revision, strategy: target.strategy },
        }),
      )
    }
    if (routing.value === target) routing.value = undefined
  } catch (cause) {
    if (routing.value === target)
      routingError.value =
        cause instanceof ApiError && cause.status === 409
          ? () => t('状态已变化，请关闭后重新确认。')
          : () => errorText(cause)
  } finally {
    saving.value = false
    void refresh(true)
  }
}
const workloads = computed(() => ({
  any: t('全部任务'),
  daily_only: t('仅日常'),
  contest_only: t('仅比赛'),
}))
function editPolicy(node: ShadowNode) {
  confirming.value = false
  policyError.value = ''
  editing.value = {
    node,
    change: {
      request_id: crypto.randomUUID(),
      session_epoch: node.session_epoch,
      expected_revision: node.policy_revision,
      reason: '',
      weight: node.weight,
      max_concurrency: Math.min(node.max_concurrency, node.safe_slots),
      desired_mode: node.desired_mode === 'drain' ? 'draining' : node.desired_mode,
      allowed_languages: [...node.allowed_languages],
      tags: [...node.tags],
      workload: node.workload,
    },
  }
}

async function savePolicy() {
  const target = editing.value
  if (!target || saving.value || !target.change.reason.trim()) return
  if (!confirming.value) {
    confirming.value = true
    return
  }
  saving.value = true
  try {
    unwrap(
      await api.PATCH('/api/v1/admin/judge-nodes/{node_id}/policy', {
        headers: csrfHeaders(),
        params: { path: { node_id: target.node.worker_id } },
        body: target.change,
      }),
    )
    if (editing.value === target) editing.value = undefined
    void refresh(true)
  } catch (cause) {
    if (editing.value !== target) return
    confirming.value = false
    if (cause instanceof ApiError && cause.status === 409) {
      policyError.value = () => t('策略或会话已变化，请关闭后重新编辑。')
      void refresh(true)
    } else policyError.value = () => errorText(cause)
  } finally {
    saving.value = false
  }
}

const loading = ref(false)
const error = useFeedback()
const dialogError = useFeedback()
const registration = ref(false)
const issued = ref<Token>()
const slots = ref(4)
const name = ref('')
const saving = ref(false)
const connectivity = ref({
  platform_url: '',
  coordinator_url: '',
  amqp_url: '',
  allow_insecure_http: false,
})
const brokerExample = 'amqps://worker:REPLACE_PASSWORD@rabbitmq.example:5671/%2f'
const launchMode = ref<'json' | 'docker' | 'systemd' | 'installer'>('json')
const copied = ref<'token' | 'launch'>()
const copyFeedback = useFeedback()
const launchPreview = ref<HTMLPreElement>()
const confirmation = ref<{ node: JudgeNode; action: Action }>()
const busyNode = ref<string>()
const endpoint = '/api/v1/admin/judge-nodes'
let refreshTimer: ReturnType<typeof setInterval> | undefined
let request: AbortController | undefined

const queue = computed(() => cluster.value?.queue_depth)
const queued = computed(() =>
  queue.value ? Object.values(queue.value).reduce((a, b) => a + b, 0) : 0,
)
const lanes = [
  { priority: 'P0', name: '在线自测', key: 'realtime' },
  { priority: 'P1', name: '比赛提交', key: 'contest' },
  { priority: 'P2', name: '普通提交', key: 'normal' },
  { priority: 'P3', name: '重评', key: 'rejudge' },
] as const

function milliseconds(value: number | null): string {
  return value === null
    ? '—'
    : new Intl.NumberFormat(locale.value, { style: 'unit', unit: 'millisecond' }).format(value)
}

function retryPercentage(value: number | null): string {
  return value === null
    ? '—'
    : new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format(
        value,
      )
}

const statusLabel = computed(() => ({
  maintenance: t('维护中'),
  online: t('在线'),
  draining: t('排空中'),
  offline: t('离线'),
  disabled: t('已禁用'),
}))
const actionLabel = computed(() => ({
  drain: t('排空'),
  enable: t('恢复接单'),
  disable: t('禁用'),
  rotate: t('轮换 Token'),
  delete: t('删除'),
}))
const configPath = '/etc/kf-oj/worker.json'
const factoryDirectory = '/run/kf-oj'
const staging = '/var/lib/kf-oj/worker/staging'
const compose = [
  'services:',
  '  judge-worker:',
  '    image: "${KF_WORKER_IMAGE:?Set KF_WORKER_IMAGE}"',
  '    command: ["kf-worker", "serve", "--config", "' + configPath + '"]',
  '    volumes:',
  '      - ./worker.json:' + configPath + ':ro',
  '      - ' + factoryDirectory + ':' + factoryDirectory + ':ro',
  '      - ./staging:' + staging,
].join('\n')
const httpsOrigin = /^https:\/\/(\[[0-9a-f:]+\]|[a-z0-9.-]+)(:\d+)?\/?$/i
const launch = computed(() => {
  if (!issued.value) return ''
  if (launchMode.value === 'docker') return compose
  if (launchMode.value === 'systemd') {
    return '[Service]\nExecStart=/usr/local/bin/kf-worker serve --config ' + configPath
  }
  const urls = connectivity.value
  if (launchMode.value === 'installer') {
    const platform = urls.platform_url.trim()
    const coordinator = urls.coordinator_url.trim()
    if (!httpsOrigin.test(platform) || !httpsOrigin.test(coordinator)) return ''
    return [
      'sudo deploy/install-judge-node.sh --image "${KF_JUDGE_IMAGE:?Set KF_JUDGE_IMAGE}"',
      '--node-id ' + issued.value.node_id,
      `--platform-url '${platform}'`,
      `--coordinator-url '${coordinator}'`,
    ].join(' ')
  }
  return JSON.stringify(
    {
      node_id: issued.value.node_id,
      node_token: issued.value.node_token,
      platform_url: urls.platform_url.trim(),
      coordinator_url: urls.coordinator_url.trim(),
      amqp_url: urls.amqp_url.trim() || brokerExample,
      allow_insecure_http: urls.allow_insecure_http,
      max_concurrency: slots.value,
      socket: factoryDirectory + '/factory.sock',
      staging,
      admission: {
        ...admissionExample.legacy,
        max_concurrent_jobs: slots.value,
        prefetch: slots.value,
      },
    },
    null,
    2,
  )
})
watch(
  [launchMode, connectivity],
  () => {
    copied.value = undefined
    copyFeedback.value = ''
  },
  { deep: true },
)

async function refresh(force = false) {
  if (!canOpenSection(user.value?.role, 'judges')) return
  if (loading.value && !force) return
  request?.abort()
  const current = new AbortController()
  request = current
  const projection = refreshShadow(current.signal)
  loading.value = true
  try {
    const result = unwrap(await api.GET(endpoint, { signal: current.signal }))
    if (!current.signal.aborted) {
      cluster.value = result
      error.value = ''
    }
  } catch (cause) {
    if (!current.signal.aborted) error.value = () => errorText(cause)
  } finally {
    await projection
    if (!current.signal.aborted) loading.value = false
  }
}

watch(
  [() => user.value?.id, () => user.value?.role],
  () => {
    request?.abort()
    cluster.value = undefined
    editing.value = undefined
    inspecting.value = undefined
    routing.value = undefined
    shadow.value = undefined
    shadowUnavailable.value = false
    closeRegistration()
    confirmation.value = undefined
    error.value = ''
    void refresh(true)
  },
  { immediate: true },
)
onMounted(() => {
  refreshTimer = setInterval(() => {
    if (!document.hidden) void refresh()
  }, 5000)
})
onBeforeUnmount(() => {
  clearInterval(refreshTimer)
  request?.abort()
})

function openRegistration() {
  name.value = ''
  slots.value = 4
  resetConnectivity()
  dialogError.value = ''
  registration.value = true
}

async function register() {
  if (issued.value || !name.value.trim() || !slots.value || saving.value) return
  saving.value = true
  dialogError.value = ''
  const owner = user.value?.id
  try {
    const token = unwrap(
      await api.POST(endpoint, {
        headers: csrfHeaders(),
        body: { display_name: name.value.trim(), max_concurrency: slots.value },
      }),
    )
    if (owner !== user.value?.id || !registration.value) return
    showToken(token)
    void refresh(true)
  } catch (cause) {
    dialogError.value = () => errorText(cause)
  } finally {
    saving.value = false
  }
}

function resetConnectivity() {
  const coordinator = new URL(window.location.origin)
  coordinator.port = '8100'
  connectivity.value = {
    platform_url: window.location.origin,
    coordinator_url: coordinator.origin,
    amqp_url: '',
    allow_insecure_http: false,
  }
}

function showToken(token: Token) {
  copied.value = undefined
  copyFeedback.value = ''
  launchMode.value = 'json'
  issued.value = token
  registration.value = true
}

function closeRegistration() {
  registration.value = false
  issued.value = undefined
  connectivity.value.amqp_url = ''
}

async function copy(kind: 'token' | 'launch') {
  const issuedToken = issued.value
  if (!issuedToken) return
  copied.value = undefined
  copyFeedback.value = ''
  try {
    await navigator.clipboard.writeText(kind === 'token' ? issuedToken.node_token : launch.value)
  } catch {
    if (issued.value !== issuedToken) return
    const field = document.getElementById('judge-node-token')
    if (kind === 'token' && field instanceof HTMLInputElement) {
      field.focus()
      field.select()
    } else if (launchPreview.value) {
      const range = document.createRange()
      range.selectNodeContents(launchPreview.value)
      const selection = window.getSelection()
      selection?.removeAllRanges()
      selection?.addRange(range)
    }
    if (!document.execCommand('copy')) {
      copyFeedback.value = () => t('已选中文本，请手动复制。')
      return
    }
  }
  if (issued.value === issuedToken) copied.value = kind
}

async function change(node: JudgeNode, action: Action) {
  if (busyNode.value) return
  busyNode.value = node.node_id
  dialogError.value = ''
  const owner = user.value?.id
  const params = { path: { node_id: node.node_id } }
  try {
    if (action === 'delete') {
      const result = await api.DELETE('/api/v1/admin/judge-nodes/{node_id}', {
        params,
        headers: csrfHeaders(),
      })
      const detail = (result.error as { detail?: { pending_cleanup?: number } } | undefined)?.detail
      if (result.response.status === 409 && detail?.pending_cleanup) {
        dialogError.value = () =>
          t('还有 {0} 个预留等待停止证明，请先恢复原节点完成清理。', detail.pending_cleanup)
        return
      }
      assertResponse(result)
    } else {
      const result = unwrap(
        await api.POST('/api/v1/admin/judge-nodes/{node_id}/actions', {
          params,
          headers: csrfHeaders(),
          body: { action },
        }),
      )
      if (result && owner === user.value?.id) {
        slots.value = node.max_concurrency
        resetConnectivity()
        showToken(result)
      }
    }
    confirmation.value = undefined
    void refresh(true)
  } catch (cause) {
    if (confirmation.value) dialogError.value = () => errorText(cause)
    else error.value = () => errorText(cause)
  } finally {
    busyNode.value = undefined
  }
}

function percentage(used: number | null, total: number | null) {
  return used === null || !total ? 0 : Math.min(100, (100 * used) / total)
}

function memory(node: JudgeNode) {
  const { memory_used_mb: used, memory_total_mb: total } = node
  if (used == null || total == null) return '—'
  return `${(used / 1024).toFixed(1)} / ${(total / 1024).toFixed(1)} GiB`
}
</script>

<template>
  <div class="admin-management judge-cluster">
    <PageHeading :title="t('判题节点')" :description="t('查看节点心跳、评测容量和队列积压。')">
      <el-button :loading="loading" @click="refresh(true)">{{ t('刷新观测') }}</el-button>
      <el-button v-if="!dynamic" type="primary" @click="openRegistration">{{
        t('注册新节点')
      }}</el-button>
    </PageHeading>

    <p v-if="error" role="alert" class="admin-muted">{{ error }}</p>
    <p v-if="loading && !cluster" role="status">{{ t('正在读取协调器记录…') }}</p>

    <p v-if="shadowUnavailable" class="admin-muted" role="status">
      {{ t('调度数据暂不可用') }}
      <span v-if="shadow">{{ t('上次采样') }} {{ displayTime(shadow.sampled_at) }}</span>
    </p>
    <section
      v-else-if="shadow && (dynamic || shadow.nodes.length)"
      class="admin-real-panel queue-panel"
      aria-labelledby="shadow-title"
    >
      <header class="nodes-header">
        <h2 id="shadow-title">{{ dynamic ? t('动态容量') : t('影子容量') }}</h2>
        <span
          >{{ shadow.mode }} ·
          <template v-if="!dynamic">{{ t('只读观测，不参与派单') }} · </template>
          {{ displayTime(shadow.sampled_at) }}</span
        >
      </header>
      <div v-if="dynamic" class="nodes-header">
        <span>{{ t('调度策略') }} · {{ strategies[shadow.strategy] }}</span>
        <el-button size="small" :disabled="saving" @click="configureRouting()">{{
          t('切换调度策略')
        }}</el-button>
      </div>
      <p v-if="dynamic && shadow.ready_slots === 0" role="status">{{ t('暂无可接单节点') }}</p>
      <details v-if="dynamic && shadow.groups.length">
        <summary>{{ t('各组排队情况') }}</summary>
        <p v-for="group in shadow.groups" :key="group.group ?? ''" class="admin-muted">
          {{ group.group ?? t('通用队列') }} · {{ t('排队任务') }} {{ group.queued }} ·
          {{ t('最长等待') }} {{ group.oldest_wait_seconds }} s
        </p>
      </details>
      <dl class="dispatch-metrics">
        <div>
          <dt>{{ t('会话节点') }}</dt>
          <dd>{{ shadow.nodes.length }}</dd>
        </div>
        <div>
          <dt>{{ t('就绪槽位') }}</dt>
          <dd>{{ shadow.ready_slots }}</dd>
        </div>
        <div>
          <dt>{{ t('空槽上界') }}</dt>
          <dd>{{ shadow.free_slots }}</dd>
        </div>
      </dl>
      <div class="admin-table-scroll">
        <table class="node-table">
          <thead>
            <tr>
              <th>{{ t('节点名称') }}</th>
              <th>{{ t('状态') }}</th>
              <th>{{ t('申报 / 管理 / 有效槽位') }}</th>
              <th>{{ t('遥测忙碌 / 在途 / 未清理') }}</th>
              <th>{{ t('心跳年龄 / 往返耗时') }}</th>
              <th>{{ t('预算余量') }}</th>
              <th>{{ t('节点策略') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="node in shadow.nodes" :key="node.worker_id">
              <td>
                <details>
                  <summary>{{ node.display_name }} · {{ node.region }}</summary>
                  <small>{{ node.hostname }} · {{ node.worker_version }}</small>
                  <small>{{ node.worker_id }}</small>
                  <small
                    >{{ t('会话代次') }} {{ node.session_epoch }} · {{ node.instance_id }}</small
                  >
                  <small
                    >{{ t('策略版本') }} {{ node.telemetry?.applied_policy_revision ?? '—' }} /
                    {{ node.policy_revision }} · {{ node.desired_mode }}</small
                  >
                  <small
                    >{{ t('节点权重') }} {{ node.weight }} ·
                    {{ node.tags.join(', ') || '—' }}</small
                  >
                  <small
                    >{{ t('能力摘要') }} <code>{{ node.capability_digest }}</code></small
                  >
                  <small>{{ t('编译 / 运行内存上限') }}</small>
                  <small v-for="cap in runtimeLimits(node)" :key="cap.name">
                    {{ cap.name }} · {{ cap.toolchain.toolchain_id }} ·
                    {{ cap.compile_ceiling.memory_bytes / 1048576 }} /
                    {{ cap.run_ceiling.memory_bytes / 1048576 }} MiB
                  </small>
                  <small
                    >{{ node.capabilities.checker_modes.join(', ') || '—' }} ·
                    {{ node.capabilities.file_io ? t('支持文件 IO') : 'stdio' }}</small
                  >
                </details>
              </td>
              <td>
                <span class="node-status" :class="node.status">{{
                  node.desired_mode === 'maintenance'
                    ? statusLabel.maintenance
                    : statusLabel[node.status]
                }}</span>
                <small>{{
                  node.blocked_by ? reasons[node.blocked_by] : dynamic ? t('就绪') : t('观测就绪')
                }}</small>
              </td>
              <td>
                {{ node.capacity_slots }} / {{ node.max_concurrency }} / {{ node.ready_slots }}
                <small
                  >{{ t('空槽上界') }} {{ node.free_slots }} · {{ t('安全上限') }}
                  {{ node.safe_slots }}</small
                >
                <small v-if="node.reservations > node.max_concurrency">{{ t('缩容中') }}</small>
              </td>
              <td>
                {{ node.telemetry?.active_jobs ?? '—' }} / {{ node.inflight }} /
                {{ node.reservations }}
                <small v-if="node.telemetry"
                  >CPU {{ node.telemetry.cpu_usage_pct ?? '—' }}% ·
                  {{ node.telemetry.memory_used_mb ?? '—' }} /
                  {{ node.telemetry.memory_total_mb ?? '—' }} MiB</small
                >
              </td>
              <td>
                {{ milliseconds(node.heartbeat_age_ms) }} /
                {{ milliseconds(node.telemetry?.heartbeat_rtt_ms ?? null) }}
                <small v-if="node.heartbeat_at"
                  >{{ displayTime(node.heartbeat_at) }} · #{{
                    node.telemetry?.heartbeat_seq
                  }}</small
                >
              </td>
              <td>
                {{ node.free_cpu_millicores === null ? '—' : node.free_cpu_millicores + 'm' }} /
                {{
                  node.free_memory_bytes === null
                    ? '—'
                    : Math.floor(node.free_memory_bytes / 1048576) + ' MiB'
                }}
                <small>helper · {{ node.free_helpers ?? '—' }}</small>
              </td>
              <td>
                <small
                  >{{ workloads[node.workload] }} ·
                  {{ node.allowed_languages.join(', ') || t('不限语言') }}</small
                >
                <small
                  >{{ t('策略版本') }} {{ node.telemetry?.applied_policy_revision ?? '—' }} /
                  {{ node.policy_revision }}</small
                >
                <small
                  >{{ t('节点权重') }} {{ node.weight }} · {{ t('健康分') }}
                  {{ node.health_score }} / 100</small
                >
                <small
                  >{{ circuits[node.circuit] }} · {{ t('连续故障') }} {{ node.failures }}</small
                >
                <small v-if="node.circuit === 'open' && node.open_until"
                  >{{ t('冷却至') }} {{ displayTime(node.open_until) }}</small
                >
                <small v-if="node.probe_busy">{{ t('试单执行中') }}</small>
                <el-button
                  v-if="node.circuit === 'open'"
                  size="small"
                  :disabled="saving"
                  @click="configureRouting(node)"
                  >{{ t('复位熔断') }}</el-button
                >
                <el-button
                  size="small"
                  :disabled="!node.safe_slots || saving"
                  @click="editPolicy(node)"
                  >{{ t('编辑策略') }}</el-button
                >
                <el-button size="small" @click="inspecting = node.worker_id">{{
                  t('远程诊断')
                }}</el-button>
                <small v-if="!node.capabilities.supported_actions?.length"
                  >{{ t('远程自检') }} · {{ t('不支持') }}</small
                >
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <details v-if="shadow.recent_faults.length">
        <summary>{{ t('近期故障') }}</summary>
        <p v-for="fault in shadow.recent_faults" :key="fault.attempt_id" class="admin-muted">
          {{ displayTime(fault.observed_at) }} · {{ fault.worker_id }} ·
          {{ faultLabels[fault.event] }} · {{ fault.stage ?? '—' }} · {{ fault.attempt_id }} ·
          {{ fault.cleanup_complete ? t('清理已确认') : t('等待清理证明') }}
        </p>
      </details>
    </section>
    <template v-if="cluster">
      <dl class="cluster-metrics" :aria-label="t('集群概览')">
        <div>
          <dt>{{ t('在线节点') }}</dt>
          <dd>
            {{
              shadowUnavailable
                ? '—'
                : dynamic
                  ? shadow?.nodes.filter((n) => n.status === 'online').length
                  : cluster.online_nodes
            }}
          </dd>
        </div>
        <div>
          <dt>{{ t('总并发槽位') }}</dt>
          <dd>
            {{ shadowUnavailable ? '—' : dynamic ? shadow?.ready_slots : cluster.total_slots }}
          </dd>
        </div>
        <div>
          <dt>{{ t('在途评测') }}</dt>
          <dd>{{ cluster.active_jobs }}</dd>
        </div>
        <div>
          <dt>{{ t('队列积压') }}</dt>
          <dd>{{ queued }}</dd>
        </div>
      </dl>

      <section
        v-if="queue && cluster.dispatch"
        class="admin-real-panel queue-panel"
        aria-labelledby="queue-title"
      >
        <header class="nodes-header">
          <h2 id="queue-title">{{ t('队列与调度监控') }}</h2>
          <span class="queue-state" :class="{ throttled: cluster.dispatch.rejudge_throttled }">
            {{ cluster.dispatch.rejudge_throttled ? t('P3 重评限流中') : t('常规派发') }}
          </span>
        </header>
        <dl class="queue-counts">
          <div v-for="lane in lanes" :key="lane.key" :data-priority="lane.priority">
            <dt>
              <b>{{ lane.priority }}</b> {{ t(lane.name) }}
            </dt>
            <dd>{{ queue[lane.key] }}</dd>
          </div>
        </dl>
        <dl class="dispatch-metrics">
          <div>
            <dt>{{ t('退避等待') }}</dt>
            <dd>{{ cluster.dispatch.waiting_for_retry }}</dd>
          </div>
          <div>
            <dt>{{ t('近 1 小时重试') }}</dt>
            <dd>{{ cluster.dispatch.retries_last_hour }}</dd>
          </div>
          <div>
            <dt>{{ t('近 1 小时死信') }}</dt>
            <dd>{{ cluster.dispatch.dead_letters_last_hour }}</dd>
          </div>
          <div>
            <dt>{{ t('近 1 小时等待 P50 / P95') }}</dt>
            <dd>
              {{ milliseconds(cluster.dispatch.wait_p50_ms) }} /
              {{ milliseconds(cluster.dispatch.wait_p95_ms) }}
            </dd>
          </div>
          <div>
            <dt>{{ t('近 1 小时平均评测耗时') }}</dt>
            <dd>{{ milliseconds(cluster.dispatch.mean_judge_ms) }}</dd>
          </div>
          <div>
            <dt>{{ t('近 1 小时重试率') }}</dt>
            <dd>{{ retryPercentage(cluster.dispatch.retry_rate) }}</dd>
          </div>
        </dl>
      </section>

      <section v-if="!dynamic" class="admin-real-panel" aria-labelledby="node-list-title">
        <header class="nodes-header">
          <h2 id="node-list-title">{{ t('节点列表') }}</h2>
          <span class="admin-muted">{{ t('每 5 秒刷新') }}</span>
        </header>
        <div v-if="cluster.nodes.length" class="admin-table-scroll">
          <table class="node-table">
            <thead>
              <tr>
                <th scope="col">{{ t('节点名称') }}</th>
                <th scope="col">{{ t('状态') }}</th>
                <th scope="col">{{ t('资源使用') }}</th>
                <th scope="col">{{ t('能力') }}</th>
                <th scope="col">{{ t('最近心跳') }}</th>
                <th scope="col">{{ t('操作') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="node in cluster.nodes" :key="node.node_id">
                <td>
                  <strong>{{ node.display_name }}</strong>
                  <small>{{ t('远程自检') }} · {{ t('不支持') }}</small>
                  <small class="node-id" :title="node.node_id"
                    >{{ node.node_id.slice(0, 8)
                    }}<template v-if="node.version"> · v{{ node.version }}</template></small
                  >
                </td>
                <td>
                  <span class="node-status" :class="node.status">{{
                    statusLabel[node.status]
                  }}</span>
                  <small v-if="node.status === 'online' && !node.capabilities.ready">
                    {{ t('沙箱未就绪') }}
                  </small>
                  <small v-if="node.status === 'draining' && node.active_jobs === 0">{{
                    t('已排空')
                  }}</small>
                </td>
                <td>
                  <div class="resource">
                    <span>{{ t('槽位') }}</span
                    ><b>{{ node.active_jobs }} / {{ node.max_concurrency }}</b>
                    <progress
                      :aria-label="t('槽位')"
                      max="100"
                      :value="percentage(node.active_jobs, node.max_concurrency)"
                    />
                  </div>
                  <div class="resource">
                    <span>CPU</span
                    ><b>{{
                      node.cpu_usage_pct == null ? '—' : `${node.cpu_usage_pct.toFixed(1)}%`
                    }}</b>
                    <progress aria-label="CPU" max="100" :value="node.cpu_usage_pct ?? 0" />
                  </div>
                  <div class="resource">
                    <span>{{ t('内存') }}</span
                    ><b>{{ memory(node) }}</b>
                    <progress
                      :aria-label="t('内存')"
                      max="100"
                      :value="percentage(node.memory_used_mb ?? null, node.memory_total_mb ?? null)"
                    />
                  </div>
                </td>
                <td>
                  <div class="node-tags">
                    <span v-for="language in node.supported_languages" :key="language">{{
                      language
                    }}</span>
                    <span v-if="node.supports_spj">SPJ</span>
                    <span v-if="node.supports_interactive">Interactive</span>
                    <span v-if="node.capabilities.file_io">File I/O</span>
                    <span v-for="tag in node.capabilities.tags" :key="`tag-${tag}`">{{ tag }}</span>
                    <span v-if="!node.last_heartbeat_at">—</span>
                  </div>
                </td>
                <td class="node-heartbeat">
                  {{ node.last_heartbeat_at ? displayTime(node.last_heartbeat_at) : '—' }}
                </td>
                <td>
                  <div class="node-actions">
                    <el-button
                      v-if="node.status === 'online'"
                      size="small"
                      :disabled="!!busyNode"
                      @click="change(node, 'drain')"
                      >{{ actionLabel.drain }}</el-button
                    >
                    <el-button
                      v-if="node.status === 'draining' || node.status === 'disabled'"
                      size="small"
                      :disabled="!!busyNode"
                      @click="change(node, 'enable')"
                      >{{ node.status === 'disabled' ? t('启用') : actionLabel.enable }}</el-button
                    >
                    <el-dropdown
                      trigger="click"
                      @command="
                        (action: Action) => {
                          dialogError = ''
                          confirmation = { node, action }
                        }
                      "
                    >
                      <el-button size="small" :aria-label="t('更多操作')" :disabled="!!busyNode"
                        ><UiIcon name="down"
                      /></el-button>
                      <template #dropdown
                        ><el-dropdown-menu>
                          <el-dropdown-item command="rotate">{{
                            actionLabel.rotate
                          }}</el-dropdown-item>
                          <el-dropdown-item v-if="node.status !== 'disabled'" command="disable">{{
                            actionLabel.disable
                          }}</el-dropdown-item>
                          <el-dropdown-item
                            v-if="node.status === 'offline'"
                            divided
                            command="delete"
                            >{{ actionLabel.delete }}</el-dropdown-item
                          >
                        </el-dropdown-menu></template
                      >
                    </el-dropdown>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="admin-empty">
          {{ shadow?.nodes.length ? t('暂无兼容模式节点。') : t('还没有注册判题节点。') }}
        </p>
      </section>
    </template>

    <NodeDiagnostics
      v-if="inspecting"
      :key="inspecting"
      :node-id="inspecting"
      @close="inspecting = undefined"
    />
    <el-dialog
      :model-value="!!routing"
      :title="routing?.node ? t('复位熔断') : t('切换调度策略')"
      width="min(480px, calc(100vw - 32px))"
      :close-on-click-modal="false"
      :show-close="!saving"
      :close-on-press-escape="!saving"
      @update:model-value="
        (open) => {
          if (!open) routing = undefined
        }
      "
    >
      <form v-if="routing" class="registration-form" @submit.prevent="applyRouting">
        <template v-if="routing.node">
          <strong
            >{{ routing.node.display_name }} · {{ t('会话代次') }}
            {{ routing.node.session_epoch }} · {{ t('健康版本') }}
            {{ routing.node.health_revision }}</strong
          >
          <p>{{ t('复位后仅允许一次真实试单，排空和清理限制仍生效。') }}</p>
        </template>
        <label v-else class="registration-field"
          >{{ t('调度策略') }}
          <el-select v-model="routing.strategy" :disabled="saving">
            <el-option v-for="(label, key) in strategies" :key="key" :value="key" :label="label" />
          </el-select>
        </label>
        <label class="registration-field"
          >{{ t('变更原因') }}
          <el-input v-model="routing.reason" :disabled="saving" maxlength="200" show-word-limit />
        </label>
        <p v-if="routingError" role="alert">{{ routingError }}</p>
        <div class="dialog-actions">
          <el-button :disabled="saving" @click="routing = undefined">{{ t('取消') }}</el-button>
          <el-button
            native-type="submit"
            type="primary"
            :loading="saving"
            :disabled="
              !routing.reason.trim() || (!routing.node && routing.strategy === shadow?.strategy)
            "
            >{{ routing.node ? t('确认复位') : t('确认保存策略') }}</el-button
          >
        </div>
      </form>
    </el-dialog>
    <el-dialog
      :model-value="!!editing"
      :title="t('节点策略')"
      width="min(580px, calc(100vw - 32px))"
      :close-on-click-modal="false"
      :show-close="!saving"
      :close-on-press-escape="!saving"
      @update:model-value="
        (open) => {
          if (!open) editing = undefined
        }
      "
    >
      <form v-if="editing" class="registration-form" @submit.prevent="savePolicy">
        <strong
          >{{ editing.node.display_name }} · {{ t('会话代次') }}
          {{ editing.change.session_epoch }} · {{ t('策略版本') }}
          {{ editing.change.expected_revision }}</strong
        >
        <div class="registration-fields">
          <label class="registration-field"
            >{{ t('状态') }}
            <el-select v-model="editing.change.desired_mode" :disabled="confirming">
              <el-option
                v-for="mode in ['online', 'draining', 'maintenance', 'disabled'] as const"
                :key="mode"
                :label="statusLabel[mode]"
                :value="mode"
              />
            </el-select>
          </label>
          <label class="registration-field"
            >{{ t('安全上限') }} {{ editing.node.safe_slots }}
            <el-input-number
              v-model="editing.change.max_concurrency"
              :disabled="confirming"
              :min="1"
              :max="editing.node.safe_slots"
              :precision="0"
            />
          </label>
          <label class="registration-field"
            >{{ t('节点权重') }} ({{ editing.node.min_weight }}–{{ editing.node.max_weight }})
            <el-input-number
              v-model="editing.change.weight"
              :min="editing.node.min_weight"
              :max="editing.node.max_weight"
              :precision="0"
              :disabled="confirming || editing.node.min_weight === editing.node.max_weight"
            />
            <small v-if="!dynamic || shadow?.strategy !== 'score'">{{
              t('权重仅在动态评分时生效。')
            }}</small>
          </label>
          <label class="registration-field"
            >{{ t('任务亲和性') }}
            <el-select v-model="editing.change.workload" :disabled="confirming">
              <el-option v-for="(label, key) in workloads" :key="key" :label="label" :value="key" />
            </el-select>
          </label>
          <label class="registration-field"
            >{{ t('路由标签') }}
            <el-select v-model="editing.change.tags" multiple :disabled="confirming">
              <el-option
                v-for="tag in editing.node.approved_tags"
                :key="tag"
                :value="tag"
                :label="tag"
              />
            </el-select>
          </label>
        </div>
        <label class="registration-field"
          >{{ t('允许语言') }}
          <el-select
            v-model="editing.change.allowed_languages"
            multiple
            :placeholder="t('不限语言')"
            :disabled="confirming"
          >
            <el-option
              v-for="language in editing.node.capabilities.supported_languages"
              :key="language"
              :value="language"
              :label="language"
            />
          </el-select>
        </label>
        <label class="registration-field"
          >{{ t('变更原因') }}
          <el-input
            v-model="editing.change.reason"
            :disabled="confirming"
            maxlength="200"
            show-word-limit
          />
        </label>
        <p v-if="confirming" class="admin-muted">
          {{ t('限制立即生效。在途任务继续执行，恢复接单需节点确认。') }}
        </p>
        <p v-if="policyError" role="alert">{{ policyError }}</p>
        <div class="dialog-actions">
          <el-button
            :disabled="saving"
            @click="confirming ? (confirming = false) : (editing = undefined)"
            >{{ t('取消') }}</el-button
          >
          <el-button
            type="primary"
            native-type="submit"
            :loading="saving"
            :disabled="
              !editing.change.reason.trim() ||
              !editing.change.max_concurrency ||
              !editing.change.weight
            "
            >{{ confirming ? t('确认保存策略') : t('保存策略') }}</el-button
          >
        </div>
      </form>
    </el-dialog>

    <el-dialog
      :model-value="registration"
      :title="issued ? t('节点接入凭据') : t('注册新节点')"
      width="min(680px, calc(100vw - 32px))"
      :close-on-click-modal="!saving && !issued"
      :close-on-press-escape="!saving"
      :show-close="!saving"
      @update:model-value="
        (open) => {
          if (!open) closeRegistration()
        }
      "
    >
      <form class="registration-form" @submit.prevent="register">
        <template v-if="!issued">
          <p class="admin-muted">
            {{ t('为 Worker 设置名称和并发上限。创建后会签发接入 Token。') }}
          </p>
          <div class="registration-fields">
            <div class="registration-field">
              <label for="judge-node-name">{{ t('节点名称') }}</label>
              <el-input
                id="judge-node-name"
                v-model="name"
                :disabled="saving"
                :maxlength="80"
                :placeholder="t('例如：华东判题节点')"
              />
            </div>
            <div class="registration-field">
              <label for="judge-node-slots">{{ t('最大并发槽位') }}</label>
              <el-input-number
                id="judge-node-slots"
                v-model="slots"
                :disabled="saving"
                :min="1"
                :max="64"
                :step-strict="true"
              />
            </div>
          </div>
        </template>
        <template v-else>
          <p class="admin-muted">{{ t('Token 仅展示一次。请复制并保存到 Worker 的私有配置。') }}</p>
          <div class="registration-fields">
            <div class="registration-field">
              <label for="judge-node-id">Node ID</label>
              <el-input id="judge-node-id" :model-value="issued.node_id" readonly />
            </div>
            <div class="registration-field">
              <label for="judge-node-token">Token</label>
              <el-input id="judge-node-token" :model-value="issued.node_token" readonly>
                <template #append>
                  <el-button @click="copy('token')">{{
                    copied === 'token' ? t('已复制') : t('复制 Token')
                  }}</el-button>
                </template>
              </el-input>
            </div>
          </div>
        </template>
        <div class="registration-fields">
          <div class="registration-field">
            <label for="judge-platform-url">{{ t('平台地址') }}</label>
            <el-input
              id="judge-platform-url"
              v-model="connectivity.platform_url"
              autocomplete="off"
            />
          </div>
          <div class="registration-field">
            <label for="judge-coordinator-url">{{ t('Coordinator 地址') }}</label>
            <el-input
              id="judge-coordinator-url"
              v-model="connectivity.coordinator_url"
              autocomplete="off"
            />
          </div>
          <div class="registration-field broker-address">
            <label for="judge-amqp-url">{{ t('RabbitMQ 地址') }}</label>
            <el-input
              id="judge-amqp-url"
              v-model="connectivity.amqp_url"
              :placeholder="brokerExample"
              autocomplete="off"
            />
          </div>
        </div>
        <div class="registration-switch">
          <el-switch
            v-model="connectivity.allow_insecure_http"
            :aria-label="t('允许非回环地址使用明文 HTTP / AMQP')"
          />
          <span aria-hidden="true">{{ t('允许非回环地址使用明文 HTTP / AMQP') }}</span>
        </div>
        <p class="admin-muted">
          {{ t('Token 注册节点通过 Coordinator 领取任务。RabbitMQ 地址供静态 Worker 使用。') }}
        </p>

        <template v-if="issued">
          <p v-if="launchMode === 'json'" class="admin-muted">
            {{
              t('将 worker.json 保存为 0600，并按节点实际部署调整工厂套接字、暂存目录和准入配置。')
            }}
          </p>
          <div class="launch-toolbar">
            <el-radio-group v-model="launchMode" :aria-label="t('接入配置格式')">
              <el-radio-button value="json">worker.json</el-radio-button>
              <el-radio-button value="installer">{{ t('生产安装命令') }}</el-radio-button>
              <el-radio-button value="docker">Docker Compose</el-radio-button>
              <el-radio-button value="systemd">systemd</el-radio-button>
            </el-radio-group>
            <el-button size="small" :disabled="!launch" @click="copy('launch')">{{
              copied === 'launch' ? t('已复制') : t('复制配置')
            }}</el-button>
          </div>
          <pre v-if="launch" ref="launchPreview" class="launch-config" tabindex="0">{{
            launch
          }}</pre>
          <p v-if="launchMode === 'installer'" class="admin-muted">
            {{
              launch
                ? t('在判题主机设置 KF_JUDGE_IMAGE 后运行命令，并在提示时粘贴 Token。')
                : t('填写平台与协调器的 HTTPS 地址后即可复制生产安装命令。')
            }}
          </p>
          <p v-if="launchMode === 'docker'" class="admin-muted">
            {{
              t(
                '将此示例保存为 compose.yaml，与 worker.json 放在同一目录。设置 KF_WORKER_IMAGE 后运行 docker compose up -d。',
              )
            }}
          </p>
          <p v-if="copyFeedback" role="status">{{ copyFeedback }}</p>
        </template>
        <template v-else>
          <p v-if="dialogError" role="alert">{{ dialogError }}</p>
          <div class="dialog-actions">
            <el-button :disabled="saving" @click="closeRegistration">{{ t('取消') }}</el-button>
            <el-button
              native-type="submit"
              type="primary"
              :loading="saving"
              :disabled="!name.trim() || !slots"
              >{{ t('创建节点') }}</el-button
            >
          </div>
        </template>
      </form>
    </el-dialog>

    <el-dialog
      :model-value="!!confirmation"
      :title="confirmation ? actionLabel[confirmation.action] : ''"
      width="min(480px, calc(100vw - 32px))"
      @update:model-value="
        (open) => {
          if (!open) confirmation = undefined
        }
      "
    >
      <template v-if="confirmation">
        <p>{{ confirmation.node.display_name }}</p>
        <p v-if="confirmation.action === 'rotate'" class="admin-muted">
          {{ t('轮换后请更新 Worker 配置，原 Token 会立即失效。') }}
        </p>
        <p v-if="dialogError" role="alert">{{ dialogError }}</p>
        <div class="dialog-actions">
          <el-button :disabled="!!busyNode" @click="confirmation = undefined">{{
            t('取消')
          }}</el-button>
          <el-button
            type="primary"
            :loading="!!busyNode"
            @click="change(confirmation.node, confirmation.action)"
            >{{ t('确认') }}</el-button
          >
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.cluster-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin: 0;
}
.cluster-metrics > div {
  padding: 15px 17px;
  border: 1px solid var(--accent-border);
  border-radius: 8px;
  background: var(--accent-bg);
}
.cluster-metrics dt,
.queue-counts dt,
.nodes-header span,
.node-table small,
.resource span {
  color: var(--secondary-ink);
}
.cluster-metrics dd {
  margin: 6px 0 0;
  color: var(--strong-ink);
  font-size: 28px;
  font-weight: 650;
}
.queue-panel {
  justify-items: stretch;
  gap: 16px;
}
.queue-state {
  padding: 3px 9px;
  border-radius: 4px;
  background: var(--accent-bg);
  font-size: 13px;
}
.queue-state.throttled {
  color: var(--strong-ink);
  box-shadow: inset 0 0 0 1px var(--accent-border);
}
.queue-counts,
.dispatch-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
  gap: 10px;
  margin: 0;
}
.queue-counts > div {
  padding: 10px 12px;
  border: 1px solid var(--accent-border);
  border-radius: 6px;
}
.queue-counts b {
  margin-inline-end: 6px;
  color: var(--strong-ink);
}
.queue-counts dd {
  margin: 2px 0 0;
  font-size: 24px;
  font-weight: 650;
}
.dispatch-metrics dt {
  color: var(--secondary-ink);
  font-size: 12px;
}
.dispatch-metrics dd {
  margin: 3px 0 0;
  font-weight: 600;
}
.nodes-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 12px;
}
.nodes-header h2 {
  margin: 0;
}
.node-table {
  min-width: 840px;
}
summary {
  cursor: pointer;
}
details {
  overflow-wrap: anywhere;
}
.node-table details {
  max-width: 330px;
}
.node-table td {
  vertical-align: top;
}
.node-table small {
  display: block;
  margin-top: 5px;
}
.node-id,
.node-heartbeat {
  font-variant-numeric: tabular-nums;
}
.node-status {
  white-space: nowrap;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 8px;
  border: 1px solid currentColor;
  border-radius: 4px;
  color: var(--secondary-ink);
  font-size: 12px;
  font-weight: 650;
}
.node-status::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
.node-status.online {
  color: var(--el-color-success);
}
.node-status.draining {
  color: var(--el-color-warning);
}
.node-status.disabled {
  color: var(--el-color-danger);
}
.resource {
  display: grid;
  grid-template-columns: 1fr auto;
  align-items: center;
  gap: 3px 8px;
  min-width: 120px;
  margin-bottom: 5px;
  font-size: 11px;
}
.resource b {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.resource progress {
  grid-column: 1 / -1;
  width: 100%;
  height: 5px;
  accent-color: var(--el-color-primary);
}
.node-tags,
.node-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.node-tags span {
  padding: 2px 5px;
  border: 1px solid var(--accent-border);
  border-radius: 4px;
  color: var(--accent-ink);
  font-size: 11px;
}
.registration-form {
  display: grid;
  gap: 10px;
}
.registration-form p {
  margin: 0;
}
.registration-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr));
  gap: 10px 12px;
}
.registration-field {
  display: grid;
  gap: 5px;
  min-width: 0;
}
.broker-address {
  grid-column: 1 / -1;
}
.registration-switch,
.launch-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.launch-toolbar {
  justify-content: space-between;
}
.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}
.dialog-actions .el-button + .el-button {
  margin-left: 0;
}
.launch-config {
  margin: 0;
  max-height: 280px;
  padding: 12px;
  overflow: auto;
  border: 1px solid var(--accent-border);
  border-radius: 7px;
  background: var(--surface-soft);
  font-size: 12px;
  line-height: 1.5;
}
@media (max-width: 680px) {
  .cluster-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
