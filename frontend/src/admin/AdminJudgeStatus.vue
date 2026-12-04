<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { locale, t } from '../i18n'
import { computed, ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'
import UiIcon from '../components/UiIcon.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'
import { judgingFailure } from '../lib/judgingFailures'
import { hasMaintenance } from './intents'

type Status = components['schemas']['JudgeStatus']
const { user } = useSession()
const status = ref<Status>()
const reload = ref(0)
const loading = ref(false)
const error = useFeedback()
watch(
  [() => user.value?.id, () => hasMaintenance(user.value), reload],
  async ([, authorized], _previous, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    status.value = undefined
    error.value = ''
    loading.value = authorized
    if (!authorized) return
    try {
      const data = unwrap(await api.GET('/api/v1/admin/judge-status', { signal: request.signal }))
      if (!request.signal.aborted) status.value = data
    } catch (cause) {
      if (!request.signal.aborted) error.value = () => errorText(cause)
    } finally {
      if (!request.signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)

function count({ count_capped, truncated }: { count_capped: number; truncated: boolean }) {
  return truncated ? count_capped + '+' : count_capped
}
const states = computed<Record<Status['recent_retries'][number]['evaluation_state'], string>>(
  () => ({
    queued: t('排队中'),
    claimed: t('已领取'),
    compiling: t('编译中'),
    running: t('运行中'),
    cancelling: t('正在取消'),
    cancelled: t('已取消'),
    finished: t('已完成'),
    failed: t('失败'),
  }),
)
function observedTime(milliseconds: number) {
  const date = new Date(milliseconds)
  return Number.isNaN(date.getTime()) ? t('时间记录无效') : displayTime(date.toISOString())
}
</script>
<template>
  <div class="admin-management">
    <PageHeading :title="t('判题节点')">
      <el-button :loading="loading" @click="reload++">{{ t('刷新观测') }}</el-button>
    </PageHeading>
    <section class="admin-real-panel cluster-plan" aria-labelledby="cluster-plan-title">
      <header>
        <h2 id="cluster-plan-title"><UiIcon name="connection" />{{ t('分布式判题调度') }}</h2>
        <el-tag effect="plain" type="info">{{ t('规划中') }}</el-tag>
      </header>
      <dl>
        <div>
          <dt>{{ t('当前部署') }}</dt>
          <dd>{{ t('单机或固定多节点，由协调器使用预先配置的判题节点。') }}</dd>
        </div>
        <div>
          <dt>{{ t('后续扩展') }}</dt>
          <dd>{{ t('预留跨主机节点发现、弹性调度与集群健康观测。') }}</dd>
        </div>
      </dl>
    </section>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="loading" role="status">{{ t('正在读取协调器记录…') }}</p>
    <template v-else-if="status">
      <section class="admin-real-panel">
        <h2>{{ t('任务积压') }}</h2>
        <p class="admin-muted">
          {{ t('观测于 {0}', observedTime(status.counters.database_clock_unix_ms)) }}
        </p>
        <dl class="judge-counts">
          <div>
            <dt>{{ t('排队中') }}</dt>
            <dd>{{ count(status.counters.queued) }}</dd>
          </div>
          <div>
            <dt>{{ t('执行中') }}</dt>
            <dd>{{ count(status.counters.in_flight) }}</dd>
          </div>
          <div>
            <dt>{{ t('清理待确认') }}</dt>
            <dd>{{ count(status.counters.cleanup_unconfirmed) }}</dd>
          </div>
        </dl>
        <p class="admin-muted">
          {{ t('单项计数上限为 128，超过上限显示为 128+。清理待确认可与执行中重叠。') }}
        </p>
      </section>
      <section class="admin-real-panel">
        <h2>{{ t('已配置节点（{0}）', status.workers.length) }}</h2>
        <p class="admin-muted">
          {{ t('全局并发上限') }} {{ status.max_concurrent_jobs }} {{ t('，租约') }}
          {{ status.lease_seconds }} {{ t('秒。') }}
          {{ status.consumer_ready ? t('有判题节点就绪') : t('暂无就绪节点') }}
          {{ t('。最近领取时间取自实际任务记录。') }}
        </p>
        <div v-if="status.workers.length" class="admin-table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">{{ t('节点') }}</th>
                <th scope="col">{{ t('执行位') }}</th>
                <th scope="col">{{ t('每任务 CPU') }}</th>
                <th scope="col">{{ t('节点资源预算') }}</th>
                <th scope="col">{{ t('清理待确认的尝试') }}</th>
                <th scope="col">{{ t('最近领取') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="worker in status.workers" :key="worker.worker_id">
                <td>{{ worker.worker_id }}</td>
                <td>{{ worker.slots }}</td>
                <td>{{ worker.task_cpu_millicores }} mCPU</td>
                <td>
                  <template v-if="worker.resource_budget"
                    >{{ worker.resource_budget.cpu_millicores }} mCPU
                    <small>{{
                      t('{0} 字节', worker.resource_budget.memory_bytes.toLocaleString(locale))
                    }}</small></template
                  ><template v-else>{{ t('未配置') }}</template>
                </td>
                <td>{{ count(worker.outstanding) }}</td>
                <td>
                  {{
                    worker.last_claimed_at_unix_ms === null
                      ? t('暂无领取记录')
                      : observedTime(worker.last_claimed_at_unix_ms)
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="admin-empty">{{ t('协调器未配置判题节点。') }}</p>
      </section>
      <section class="admin-real-panel">
        <h2>{{ t('最近重试') }}</h2>
        <p v-if="status.retries_truncated" class="admin-muted">
          {{ t('仅显示最近 20 次已重新领取的尝试，更早还有记录。') }}
        </p>
        <div v-if="status.recent_retries.length" class="admin-table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">{{ t('领取时间') }}</th>
                <th scope="col">{{ t('第几次尝试') }}</th>
                <th scope="col">{{ t('上一节点') }}</th>
                <th scope="col">{{ t('本次节点') }}</th>
                <th scope="col">{{ t('前次失败原因') }}</th>
                <th scope="col">{{ t('当前评测状态') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(attempt, index) in status.recent_retries" :key="index">
                <td>{{ observedTime(attempt.claimed_at_unix_ms) }}</td>
                <td>{{ attempt.attempt_number }}</td>
                <td>{{ attempt.previous_worker_id }}</td>
                <td>{{ attempt.worker_id }}</td>
                <td>{{ attempt.reason ? judgingFailure(attempt.reason) : t('无可核实的记录') }}</td>
                <td>{{ states[attempt.evaluation_state] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="admin-empty">{{ t('暂无重新领取的尝试。') }}</p>
      </section>
    </template>
  </div>
</template>
<style scoped>
.cluster-plan {
  gap: 14px;
  border-color: var(--accent-border);
  background: linear-gradient(110deg, var(--accent-bg), var(--surface) 75%);
}
.cluster-plan header,
.cluster-plan h2 {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.cluster-plan h2,
.cluster-plan dl,
.cluster-plan dd {
  margin: 0;
}
.cluster-plan .el-icon {
  color: var(--accent-ink);
  font-size: 22px;
}
.cluster-plan dl {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 28px;
}
.cluster-plan dt {
  margin-bottom: 4px;
  color: var(--strong-ink);
  font-weight: 650;
}
.cluster-plan dd {
  color: var(--secondary-ink);
}
@media (max-width: 600px) {
  .cluster-plan dl {
    grid-template-columns: 1fr;
  }
}
.judge-counts {
  display: flex;
  flex-wrap: wrap;
  gap: 24px 42px;
  margin: 0;
}
.judge-counts dt {
  color: var(--secondary-ink);
}
.judge-counts dd {
  margin: 4px 0 0;
  color: var(--strong-ink);
  font-size: 21px;
  font-weight: 600;
}
</style>
