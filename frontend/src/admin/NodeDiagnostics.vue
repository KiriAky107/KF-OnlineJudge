<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import { useSession } from '../composables/useSession'
import { diagnosticPoll } from './diagnosticPoll'
import { commandJournal, reconcileCommand } from './nodeCommand'
import type { components } from '../api/generated/schema'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { displayTime } from '../lib/presentation'

type Models = components['schemas']
type Request = Models['RequestCommand']
type Probe = Exclude<Request['action'], 'force_cleanup'>
type Reservation = Models['ReservationView']
const props = defineProps<{ nodeId: string }>()
const emit = defineEmits<{ close: [] }>()
const snapshot = ref<Models['NodeSnapshot']>()
const node = computed(() => snapshot.value?.nodes[0])
const audit = ref<Models['AuditEntry'][]>([])
const reason = ref('')
const filter = ref('')
const offset = ref(0)
const faultOffset = ref(0)
const sending = ref(false)
const problem = ref('')
const snapshotError = ref('')
const auditError = ref('')
const auditUpdated = ref('')
const validUntil = ref(0)
const now = ref(performance.now())
const unavailable = computed(() => !!snapshotError.value || now.value >= validUntil.value)
function fresh() {
  now.value = performance.now()
  return current() && !document.hidden && !unavailable.value
}
const confirm = ref<Request>()
const { user } = useSession()
const owner = user.value?.id
const unresolved = ref<Request>()
const journal = () => commandJournal(owner ?? '', props.nodeId, sessionStorage)
const commands = new AbortController()
const current = () => !!owner && user.value?.id === owner && !commands.signal.aborted
const language = ref<Request['language']>()
const languages = computed(() => {
  const policy = node.value?.capabilities.admission
  if (!policy) return []
  const multi =
    'multi_runtime' in policy ? policy.multi_runtime : 'capabilities' in policy ? policy : null
  return multi?.capabilities.map((c) => c.language) ?? []
})
watch(languages, (options) => {
  if (!language.value || !options.includes(language.value)) language.value = options[0]
})
const actions = computed(() => ({
  config_summary: t('拉取脱敏配置'),
  factory_health: t('检查 factory 连通性'),
  runtime_mount: t('校验镜像挂载'),
  sandbox_smoke: t('编译运行冒烟'),
}))
const states = computed(() => ({
  accepted: t('已受理'),
  delivered: t('已送达'),
  running: t('执行中'),
  succeeded: t('成功'),
  failed: t('失败'),
  rejected: t('已拒绝'),
  expired: t('已过期'),
  unknown: t('结果未知'),
}))
const pending = computed(() =>
  snapshot.value?.commands.some(
    (c) =>
      c.command.session_epoch === node.value?.session_epoch &&
      ['accepted', 'delivered', 'running'].includes(c.status),
  ),
)
const stale = computed(
  () =>
    !node.value ||
    node.value.heartbeat_age_ms === null ||
    now.value + node.value.heartbeat_age_ms >= validUntil.value ||
    node.value.status === 'offline',
)
function blocked(action: Probe) {
  const n = node.value
  if (!n?.capabilities.supported_actions?.includes(action)) return t('不支持')
  if (stale.value) return t('心跳已过期')
  if (n.desired_mode === 'disabled') return t('已禁用')
  if (n.telemetry?.applied_policy_revision !== n.policy_revision) return t('等待心跳或策略确认')
  if (action === 'runtime_mount' || action === 'sandbox_smoke') {
    if (!language.value) return t('不支持')
    if (n.diagnostic_id) return t('等待清理证明')
    if (
      n.desired_mode !== 'maintenance' ||
      n.reservations ||
      n.telemetry.active_jobs ||
      !n.telemetry.ready ||
      n.telemetry.local_draining
    )
      return t('需维护策略已生效、就绪且排空')
  }
  return ''
}

const path = { node_id: props.nodeId }
const snapshots = diagnosticPoll(
  async (signal) =>
    unwrap(
      await api.GET('/api/v1/admin/judge-nodes/{node_id}/snapshot', {
        params: { path, query: { fault_offset: faultOffset.value } },
        signal,
      }),
    ),
  (result, started) => {
    if (!current()) return
    snapshot.value = result
    snapshotError.value = ''
    // Include time spent waiting on the request. Force cleanup also works on offline nodes.
    now.value = performance.now()
    validUntil.value = started + 15000
    const target = confirm.value
    if (
      target &&
      (node.value?.session_epoch !== target.session_epoch ||
        node.value.policy_revision !== target.expected_revision ||
        node.value.desired_mode === 'online' ||
        !result.outstanding.some(
          (row) =>
            row.target.binding.attempt_id === target.cleanup?.binding.attempt_id &&
            row.expires_at === target.expected_expiry,
        ))
    ) {
      confirm.value = undefined
      problem.value = t('状态已变化，请关闭后重新确认。')
    }
    const existing = result.commands.find(
      (row) => row.command.command_id === unresolved.value?.request_id,
    )
    if (existing && !sending.value) settle(existing)
  },
  (cause) => (snapshotError.value = errorText(cause)),
)
const audits = diagnosticPoll(
  async (signal) =>
    unwrap(
      await api.GET('/api/v1/admin/judge-nodes/{node_id}/audit', {
        params: { path, query: { offset: offset.value, request_id: filter.value || undefined } },
        signal,
      }),
    ),
  (result) => {
    if (!current()) return
    audit.value = result
    auditUpdated.value = new Date().toISOString()
    auditError.value = ''
  },
  (cause) => (auditError.value = errorText(cause)),
)
watch([filter, offset], () => {
  audit.value = []
  auditUpdated.value = auditError.value = ''
  if (!document.hidden && current()) void audits.refresh()
})
watch(faultOffset, () => {
  if (!document.hidden && current()) void snapshots.refresh()
})
function visible() {
  validUntil.value = 0
  if (document.hidden || !current()) {
    snapshots.pause()
    audits.pause()
  } else {
    void snapshots.refresh()
    void audits.refresh()
  }
}
watch(
  () => user.value?.id,
  () => {
    if (!current()) {
      commands.abort()
      visible()
      emit('close')
    }
  },
)
let clock: ReturnType<typeof setInterval>
onMounted(() => {
  try {
    unresolved.value = journal().read()
    if (unresolved.value) selectAudit(unresolved.value.request_id)
  } catch {
    problem.value = t('无法读取或保存指令，请检查浏览器会话存储。')
  }
  visible()
  clock = setInterval(() => (now.value = performance.now()), 1000)
  document.addEventListener('visibilitychange', visible)
})
onBeforeUnmount(() => {
  commands.abort()
  clearInterval(clock)
  snapshots.pause()
  audits.pause()
  document.removeEventListener('visibilitychange', visible)
})

function selectAudit(id: string) {
  filter.value = id
  offset.value = 0
}
function request(action: Request['action'], row?: Reservation) {
  const n = node.value
  if (!n || unresolved.value || !fresh() || pending.value) return
  if (action !== 'force_cleanup' && blocked(action)) return
  const body: Request = {
    action,
    reason: reason.value.trim(),
    request_id: crypto.randomUUID(),
    session_epoch: n.session_epoch,
    expected_revision: n.policy_revision,
  }
  if (row) {
    confirm.value = {
      ...body,
      cleanup: row.target,
      expected_expiry: row.expires_at,
      confirm_cleanup: true,
    }
    return
  }
  if (action === 'runtime_mount' || action === 'sandbox_smoke') body.language = language.value
  void send(body)
}
function forget() {
  if (unresolved.value && current()) journal().clear(unresolved.value.request_id)
  unresolved.value = confirm.value = undefined
  problem.value = reason.value = ''
}
function settle(view: Models['CommandView']) {
  if (!current() || view.command.command_id !== unresolved.value?.request_id) return
  if (['succeeded', 'failed', 'expired', 'rejected'].includes(view.status)) forget()
}
async function lookup(command_id: string) {
  const result = await api.GET('/api/v1/admin/judge-nodes/{node_id}/commands/{command_id}', {
    params: { path: { ...path, command_id } },
    signal: commands.signal,
  })
  if (result.response.status === 404) return
  return unwrap(result)
}
async function post(body: Request) {
  if (!fresh() || journal().read()?.request_id !== body.request_id)
    throw new Error(t('状态已变化，请关闭后重新确认。'))
  return unwrap(
    await api.POST('/api/v1/admin/judge-nodes/{node_id}/commands', {
      params: { path },
      headers: csrfHeaders(),
      body,
      signal: commands.signal,
    }),
  )
}
async function send(body: Request, retry = false) {
  if (sending.value || !body.reason || !fresh()) return
  problem.value = ''
  sending.value = true
  try {
    if (!retry) {
      journal().save(body)
      unresolved.value = body
      confirm.value = undefined
      selectAudit(body.request_id)
    }
    const result = retry ? await reconcileCommand(body, lookup, post) : await post(body)
    if (!current()) return
    settle(result)
    reason.value = ''
  } catch (cause) {
    if (!current()) return
    problem.value =
      cause instanceof ApiError && cause.status === 409
        ? t('状态已变化或指令仍在处理，请刷新后核对。')
        : cause instanceof DOMException
          ? t('无法读取或保存指令，请检查浏览器会话存储。')
          : errorText(cause)
    if (unresolved.value && !retry) {
      const view = await lookup(body.request_id).catch(() => undefined)
      if (view) settle(view)
    }
  } finally {
    sending.value = false
    if (current() && !document.hidden) visible()
  }
}
</script>

<template>
  <el-dialog
    :model-value="true"
    :title="t('远程诊断') + ' · ' + (node?.display_name ?? nodeId)"
    width="min(930px, calc(100vw - 32px))"
    :close-on-click-modal="false"
    @close="emit('close')"
  >
    <div class="diagnostics">
      <p v-if="snapshotError || (snapshot && unavailable)" role="alert">
        {{ t('调度数据暂不可用') }} {{ snapshotError }}
        <el-button link @click="snapshots.refresh">{{ t('刷新观测') }}</el-button>
      </p>
      <p v-if="snapshot" class="small">
        {{ t('容量采样 {0}', displayTime(snapshot.sampled_at)) }} ·
        {{ t('指令采样 {0}', displayTime(snapshot.commands_sampled_at)) }}
      </p>
      <template v-if="node && snapshot">
        <header>
          <span
            >{{ t('会话代次') }} {{ node.session_epoch }} · {{ t('策略版本') }}
            {{ node.policy_revision }} · {{ node.desired_mode }}</span
          >
          <span
            >{{ node.heartbeat_at ? displayTime(node.heartbeat_at) : '—' }} · #{{
              node.telemetry?.heartbeat_seq ?? '—'
            }}
            <strong v-if="stale">{{ t('心跳已过期') }}</strong></span
          >
        </header>
        <div class="metrics">
          <div>
            {{ t('心跳年龄 / 往返耗时')
            }}<b
              >{{ node.heartbeat_age_ms ?? '—' }} /
              {{ node.telemetry?.heartbeat_rtt_ms ?? '—' }} ms</b
            >
          </div>
          <div>
            {{ t('最近一次授权至确认') }}<b>{{ snapshot.control_rtt_ms ?? '—' }} ms</b>
          </div>
          <div>
            {{ t('遥测忙碌 / 在途 / 未清理')
            }}<b
              >{{ node.telemetry?.active_jobs ?? '—' }} / {{ node.inflight }} /
              {{ node.reservations }}</b
            >
          </div>
          <div>
            {{ t('预算余量')
            }}<b
              >{{ node.free_cpu_millicores ?? '—' }}m ·
              {{
                node.free_memory_bytes == null ? '—' : Math.floor(node.free_memory_bytes / 1048576)
              }}
              MiB</b
            >
          </div>
        </div>
        <p v-if="node.diagnostic_id" role="status">
          {{ t('独占诊断，等待停止证明') }} · {{ node.diagnostic_id }}
        </p>
        <div class="inputs">
          <el-input
            v-model="reason"
            :disabled="sending || !!confirm || !!unresolved"
            maxlength="200"
            :placeholder="t('填写操作原因，请勿输入敏感信息')"
            :aria-label="t('变更原因')"
          />
          <el-select v-if="languages.length" v-model="language" :aria-label="t('允许语言')"
            ><el-option v-for="l in languages" :key="l" :value="l" :label="l"
          /></el-select>
        </div>
        <div class="metrics actions">
          <div v-for="(label, action) in actions" :key="action">
            <el-button
              :disabled="
                !!blocked(action) ||
                unavailable ||
                sending ||
                !!confirm ||
                !!unresolved ||
                !reason.trim() ||
                pending
              "
              @click="request(action)"
              >{{ label }}</el-button
            ><small>{{ blocked(action) }}</small>
          </div>
        </div>
        <p>{{ t('健康检查不证明隔离。自检完成后仍需手动恢复接单。') }}</p>
        <p v-if="problem" role="alert">{{ problem }}</p>
        <article v-if="unresolved" role="status">
          <b>{{ t('待核对指令') }} · {{ unresolved.action }} · {{ unresolved.request_id }}</b>
          <p>
            {{ unresolved.reason }} · epoch {{ unresolved.session_epoch }} / v{{
              unresolved.expected_revision
            }}
          </p>
          <pre v-if="unresolved.cleanup"
            >{{ JSON.stringify(unresolved.cleanup, null, 2) }} · {{
              unresolved.expected_expiry
            }}</pre>
          <el-button :disabled="sending || unavailable" @click="send(unresolved, true)">{{
            t('查询并按原请求重试')
          }}</el-button>
          <el-button :disabled="sending" @click="forget">{{
            t('放弃重试，不撤销已受理指令')
          }}</el-button>
        </article>
        <section v-if="snapshot.outstanding.length || confirm">
          <h3>{{ t('活跃租约与清理') }}</h3>
          <article v-for="r in snapshot.outstanding" :key="r.target.binding.attempt_id">
            <b
              >{{ r.stage ?? '—' }} · {{ r.reserved_cpu_millicores }}m ·
              {{ r.reserved_memory_bytes / 1048576 }} MiB</b
            >
            <p>
              {{ r.target.binding.attempt_id }} · epoch {{ r.target.attempt_epoch }} · fence
              {{ r.target.binding.fencing_version }}
            </p>
            <p>
              {{ t('续租 / 到期') }} {{ r.last_renew_at ? displayTime(r.last_renew_at) : '—' }} /
              {{ displayTime(r.expires_at) }} · {{ r.revoked_at ? t('等待清理证明') : '' }}
            </p>
            <el-button
              :disabled="
                unavailable ||
                node.desired_mode === 'online' ||
                sending ||
                !!confirm ||
                !!unresolved ||
                pending ||
                !reason.trim()
              "
              @click="request('force_cleanup', r)"
              >{{ t('强制清理') }}</el-button
            >
            <small v-if="node.desired_mode === 'online'">{{ t('请先停止派单') }}</small>
          </article>
          <article v-if="confirm?.cleanup" role="alert">
            <strong>{{ t('仅撤销以下租约，可能触发重试。未证明停止前保留资源。') }}</strong>
            <pre>{{ JSON.stringify(confirm.cleanup, null, 2) }}</pre>
            <p>{{ confirm.expected_expiry }} · {{ confirm.reason }}</p>
            <el-button :disabled="sending" @click="confirm = undefined">{{ t('取消') }}</el-button>
            <el-button type="danger" :disabled="unavailable || sending" @click="send(confirm)">{{
              t('确认撤销并等待清理')
            }}</el-button>
          </article>
        </section>
        <section>
          <h3>{{ t('指令回执') }}</h3>
          <p v-if="!snapshot.commands.length">—</p>
          <article v-for="r in snapshot.commands" :key="r.command.command_id">
            <header>
              <b>{{ r.command.action }} · {{ r.command.language }} {{ states[r.status] }}</b
              ><span
                >{{ displayTime(r.updated_at) }} · epoch {{ r.command.session_epoch }} / #{{
                  r.command.command_seq
                }}</span
              >
            </header>
            <p v-if="r.diagnostic">
              {{ r.diagnostic.stage }} · {{ r.diagnostic.elapsed_ms }} ms ·
              {{ r.diagnostic.error_code ?? '—' }}
              <span v-if="r.diagnostic.image_matches !== null">
                · {{ t('镜像匹配') }} {{ r.diagnostic.image_matches }}</span
              >
              <span v-if="r.diagnostic.remaining_requests !== null">
                · {{ t('剩余请求 / 寿命') }} {{ r.diagnostic.remaining_requests }} /
                {{ r.diagnostic.remaining_lifetime_seconds }} s</span
              >
            </p>
            <p v-if="r.started_at || r.cleanup_requested_at">
              {{ r.stopped_at || r.status === 'succeeded' ? t('清理已确认') : t('等待清理证明') }}
              {{ r.stopped_at ? displayTime(r.stopped_at) : '' }}
            </p>
            <details v-if="r.configuration">
              <summary>{{ t('配置与准入摘要') }} · {{ r.worker_version }}</summary>
              <div class="comparison">
                <div v-for="(cap, index) in [r.template, r.configuration]" :key="index">
                  <b>{{ index ? t('实际配置') : t('批准模板') }}</b>
                  <p>
                    {{ cap?.supported_languages.join(' · ') }} · {{ cap?.capacity_slots }} slots ·
                    {{ cap?.resource_budget.cpu_millicores }}m ·
                    {{ (cap?.resource_budget.memory_bytes ?? 0) / 1048576 }} MiB
                  </p>
                  <pre>{{ JSON.stringify(cap?.admission, null, 2) }}</pre>
                </div>
              </div>
            </details>
            <el-button link type="primary" @click="selectAudit(r.command.command_id)"
              >{{ t('查询审计') }} · {{ r.command.command_id }}</el-button
            >
          </article>
        </section>
        <details>
          <summary>{{ t('近期故障') }}</summary>
          <p v-for="fault in snapshot.recent_faults" :key="fault.attempt_id">
            {{ displayTime(fault.observed_at) }} · {{ fault.attempt_id }} ·
            {{ fault.stage ?? '—' }} · {{ fault.health_event ?? fault.event }} ·
            {{ fault.cleanup_complete ? t('清理已确认') : t('等待清理证明') }}
          </p>
          <el-button :disabled="!faultOffset" @click="faultOffset -= 20">{{
            t('上一页')
          }}</el-button>
          <el-button
            :disabled="snapshot.recent_faults.length < 20 || faultOffset >= 10000"
            @click="faultOffset += 20"
            >{{ t('下一页') }}</el-button
          >
        </details>
      </template>
      <section>
        <header>
          <h3>{{ t('管理员审计') }}</h3>
          <el-button v-if="filter" @click="selectAudit('')">{{ t('显示全部记录') }}</el-button>
        </header>
        <small v-if="auditUpdated">{{ t('上次刷新 {0}', displayTime(auditUpdated)) }}</small>
        <p v-if="auditError" role="alert">
          {{ t('审计记录暂不可用') }} {{ auditError }}
          <el-button link @click="audits.refresh">{{ t('刷新审计') }}</el-button>
        </p>
        <small>{{ filter }}</small>
        <article v-for="(e, i) in audit" :key="i">
          <b>{{ e.action }} · {{ e.operation ?? '' }} {{ e.code ?? '' }}</b> {{ e.before ?? '' }}
          {{ e.after ? '→ ' + e.after : '' }}
          <p>
            {{ displayTime(e.created_at) }} · epoch {{ e.epoch }} / v{{ e.revision ?? '—' }} ·
            {{ t('操作人') }} {{ e.actor_id ?? '—' }}
          </p>
          <small>{{ e.request_id }} · {{ e.reason }}</small>
        </article>
        <el-button :disabled="!offset" @click="offset -= 40">{{ t('上一页') }}</el-button>
        <el-button :disabled="audit.length < 40 || offset >= 10000" @click="offset += 40">{{
          t('下一页')
        }}</el-button>
      </section>
    </div>
  </el-dialog>
</template>

<style scoped>
.diagnostics {
  display: grid;
  gap: 14px;
  overflow-wrap: anywhere;
  max-height: 70vh;
  overflow: auto;
  padding-right: 6px;
}
.diagnostics > * {
  min-width: 0;
}
header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
}
.metrics,
.comparison,
.inputs {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(165px, 100%), 1fr));
  gap: 10px;
}
.inputs {
  grid-template-columns: 3fr 1fr;
}
.metrics > div {
  background: var(--accent-bg);
  padding: 10px;
  border-radius: 6px;
}
.metrics b,
small {
  display: block;
  margin-top: 6px;
}
.actions > div {
  background: transparent;
  padding: 0;
}
.actions .el-button {
  width: 100%;
}
small,
p {
  color: var(--secondary-ink);
}
p,
h3 {
  margin: 4px 0;
}
article {
  border-top: 1px solid var(--accent-border);
  padding: 12px 0;
}
summary {
  cursor: pointer;
  color: var(--strong-ink);
}
pre {
  font-size: 12px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 340px;
  overflow: auto;
}
[role='alert'] {
  color: var(--el-color-danger);
}
</style>
