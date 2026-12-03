<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'
import { judgingFailure } from '../lib/judgingFailures'
import { hasMaintenance } from './intents'

type Status = components['schemas']['JudgeStatus']
const { user } = useSession()
const status = ref<Status>()
const reload = ref(0)
const loading = ref(false)
const error = ref('')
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
      if (!request.signal.aborted) error.value = errorText(cause)
    } finally {
      if (!request.signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)

function count({ count_capped, truncated }: { count_capped: number; truncated: boolean }) {
  return truncated ? count_capped + '+' : count_capped
}
const states: Record<Status['recent_retries'][number]['evaluation_state'], string> = {
  queued: '排队中',
  claimed: '已领取',
  compiling: '编译中',
  running: '运行中',
  cancelling: '正在取消',
  cancelled: '已取消',
  finished: '已完成',
  failed: '失败',
}
function observedTime(milliseconds: number) {
  const date = new Date(milliseconds)
  return Number.isNaN(date.getTime()) ? '时间记录无效' : displayTime(date.toISOString())
}
</script>
<template>
  <div class="admin-management">
    <PageHeading title="判题节点">
      <el-button :loading="loading" @click="reload++">刷新观测</el-button>
    </PageHeading>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="loading" role="status">正在读取协调器记录…</p>
    <template v-else-if="status">
      <section class="admin-real-panel">
        <h2>任务积压</h2>
        <p class="admin-muted">观测于 {{ observedTime(status.counters.database_clock_unix_ms) }}</p>
        <dl class="judge-counts">
          <div>
            <dt>排队中</dt>
            <dd>{{ count(status.counters.queued) }}</dd>
          </div>
          <div>
            <dt>执行中</dt>
            <dd>{{ count(status.counters.in_flight) }}</dd>
          </div>
          <div>
            <dt>清理待确认</dt>
            <dd>{{ count(status.counters.cleanup_unconfirmed) }}</dd>
          </div>
        </dl>
        <p class="admin-muted">
          单项计数上限为 128，超过上限显示为 128+。清理待确认可与执行中重叠。
        </p>
      </section>
      <section class="admin-real-panel">
        <h2>已配置节点（{{ status.workers.length }}）</h2>
        <p class="admin-muted">
          全局并发上限 {{ status.max_concurrent_jobs }}，租约 {{ status.lease_seconds }} 秒。{{
            status.consumer_ready ? '有判题节点就绪' : '暂无就绪节点'
          }}。最近领取时间取自实际任务记录。
        </p>
        <div v-if="status.workers.length" class="admin-table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">节点</th>
                <th scope="col">执行位</th>
                <th scope="col">每任务 CPU</th>
                <th scope="col">节点资源预算</th>
                <th scope="col">清理待确认的尝试</th>
                <th scope="col">最近领取</th>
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
                    <small
                      >{{ worker.resource_budget.memory_bytes.toLocaleString('zh-CN') }} 字节</small
                    ></template
                  ><template v-else>未配置</template>
                </td>
                <td>{{ count(worker.outstanding) }}</td>
                <td>
                  {{
                    worker.last_claimed_at_unix_ms === null
                      ? '暂无领取记录'
                      : observedTime(worker.last_claimed_at_unix_ms)
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="admin-empty">协调器未配置判题节点。</p>
      </section>
      <section class="admin-real-panel">
        <h2>最近重试</h2>
        <p v-if="status.retries_truncated" class="admin-muted">
          仅显示最近 20 次已重新领取的尝试，更早还有记录。
        </p>
        <div v-if="status.recent_retries.length" class="admin-table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">领取时间</th>
                <th scope="col">第几次尝试</th>
                <th scope="col">上一节点</th>
                <th scope="col">本次节点</th>
                <th scope="col">前次失败原因</th>
                <th scope="col">当前评测状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(attempt, index) in status.recent_retries" :key="index">
                <td>{{ observedTime(attempt.claimed_at_unix_ms) }}</td>
                <td>{{ attempt.attempt_number }}</td>
                <td>{{ attempt.previous_worker_id }}</td>
                <td>{{ attempt.worker_id }}</td>
                <td>{{ attempt.reason ? judgingFailure(attempt.reason) : '无可核实的记录' }}</td>
                <td>{{ states[attempt.evaluation_state] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="admin-empty">暂无重新领取的尝试。</p>
      </section>
    </template>
  </div>
</template>
<style scoped>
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
