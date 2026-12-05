<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { displayTime } from '../lib/presentation'
import { showActionError } from '../lib/actionError'
import { onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  contestFrozen,
  unfreezeContest,
  useContestClock,
  type ContestSchedule,
} from '../lib/contest'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'

const key = ref('')
const title = ref('')
const ended = ref('')
const standings = ref('')
const result = ref<components['schemas']['ContestSettlement']>()
const busy = ref(false)
const now = useContestClock()
const activeAction = ref('')
const status = ref<'' | 'upcoming' | 'running' | 'ended'>('')
const contests = ref<ContestSchedule[]>([])
const loading = ref(false),
  error = useFeedback()
watch(
  status,
  async (value, _, cleanup) => {
    const req = new AbortController()
    cleanup(() => req.abort())
    loading.value = true
    error.value = ''
    try {
      contests.value = unwrap(
        await api.GET('/api/v1/contests', {
          params: { query: { status: value || undefined } },
          signal: req.signal,
        }),
      )
    } catch (cause) {
      if (!req.signal.aborted) error.value = () => errorText(cause)
    } finally {
      if (!req.signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

async function manage(row: ContestSchedule, action: 'unfreeze' | 'settle') {
  activeAction.value = row.key + action
  try {
    await ElMessageBox.confirm(
      action === 'unfreeze' ? t('确认公开完整榜单？') : t('确认按本场正式榜单结算 CF 评分？'),
      row.title,
      { type: 'warning', confirmButtonText: t('确认'), cancelButtonText: t('取消') },
    )
    if (action === 'unfreeze') {
      const { unfrozen_at } = await unfreezeContest(row.key, controller.signal)
      row.unfrozen_at = unfrozen_at
      ElMessage.success(t('榜单已解封。'))
    } else {
      const settled = unwrap(
        await api.POST('/api/v1/admin/contest-settlements', {
          body: { key: row.key, title: row.title, ended_at: row.ends_at },
          headers: csrfHeaders(),
          signal: controller.signal,
        }),
      )
      ElMessage.success(
        settled.teams
          ? t(
              '「{0}」已结算 {1} 支队伍和 {2} 位选手。',
              settled.title,
              settled.teams,
              settled.participants,
            )
          : t('「{0}」已结算 {1} 位选手。', settled.title, settled.participants),
      )
    }
  } catch (cause) {
    if (cause !== 'cancel' && cause !== 'close' && !controller.signal.aborted)
      showActionError(cause)
  } finally {
    activeAction.value = ''
  }
}

async function settle() {
  if (busy.value) return
  result.value = undefined
  busy.value = true
  try {
    const rows = standings.value
      .trim()
      .split(/\r?\n/)
      .filter((line) => line.trim())
    const entrants = rows.map((line) => {
      const match = /^\s*([a-z0-9_]{3,24})\s*[,，\t ]\s*([1-9]\d{0,2})\s*$/.exec(line)
      if (!match) throw new Error(t('每行填写本站用户名和最终名次，例如 team_member, 1。'))
      return { username: match[1]!, rank: Number(match[2]) }
    })
    result.value = unwrap(
      await api.POST('/api/v1/admin/contest-settlements', {
        body: {
          key: key.value.trim(),
          title: title.value.trim(),
          ended_at: new Date(ended.value).toISOString(),
          standings: entrants,
        },
        headers: csrfHeaders(),
        signal: controller.signal,
      }),
    )
  } catch (cause) {
    if (!controller.signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ t('比赛管理') }}</h1>
    </header>
    <section class="admin-real-panel">
      <div class="panel-title">
        <h2>{{ t('比赛列表') }}</h2>
        <RouterLink class="admin-link-button" to="/contests/new">{{ t('新建比赛') }}</RouterLink>
      </div>
      <label
        >{{ t('比赛状态')
        }}<select v-model="status">
          <option value="">{{ t('全部状态') }}</option>
          <option value="upcoming">{{ t('未开始') }}</option>
          <option value="running">{{ t('进行中') }}</option>
          <option value="ended">{{ t('已结束') }}</option>
        </select></label
      >
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="loading">{{ t('正在读取赛程…') }}</p>
      <div v-else-if="contests.length" class="admin-table-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ t('比赛') }}</th>
              <th>{{ t('赛制') }}</th>
              <th>{{ t('开始时间') }}</th>
              <th>{{ t('结束时间') }}</th>
              <th>{{ t('操作') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in contests" :key="row.key">
              <td>
                {{ row.title }}<small>{{ row.key }}</small>
              </td>
              <td>
                {{ row.contest_format }}
                <el-tag v-if="row.is_rated" size="small" effect="plain">Rated</el-tag>
              </td>
              <td>{{ displayTime(row.starts_at) }}</td>
              <td>{{ displayTime(row.ends_at) }}</td>
              <td>
                <div class="contest-row-actions">
                  <RouterLink :to="'/contests/' + row.key + '/edit'">{{
                    t('管理比赛')
                  }}</RouterLink>
                  <template v-if="contestFrozen(row, now)">
                    <el-button
                      link
                      type="primary"
                      :disabled="Boolean(activeAction)"
                      :loading="activeAction === row.key + 'unfreeze'"
                      @click="manage(row, 'unfreeze')"
                      >{{ t('解封榜单') }}</el-button
                    >
                    <a
                      v-if="Date.parse(row.ends_at) <= now"
                      :href="'/contests/' + row.key + '?tab=standings&resolver=1'"
                    >
                      {{ t('进入滚榜') }}
                    </a>
                  </template>
                  <el-button
                    v-if="row.is_rated && Date.parse(row.ends_at) <= now"
                    link
                    type="primary"
                    :disabled="Boolean(activeAction)"
                    :loading="activeAction === row.key + 'settle'"
                    @click="manage(row, 'settle')"
                    >{{ t('触发 CF 结算') }}</el-button
                  >
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else>{{ t('该状态下暂无比赛。') }}</p>
    </section>
    <form class="admin-real-panel native-form stack" @submit.prevent="settle">
      <h2>{{ t('比赛评分结算') }}</h2>
      <p>{{ t('录入本站已结束正式计分赛的最终名次。并列名次使用 1、2、2、4 的格式。') }}</p>
      <label
        >{{ t('赛事编号') }}
        <input v-model="key" required maxlength="80" pattern="[a-z0-9][a-z0-9_-]{0,79}"
      /></label>
      <label>{{ t('比赛名称') }} <input v-model="title" required maxlength="120" /></label>
      <label
        >{{ t('结束时间（设备时区）') }}<input v-model="ended" type="datetime-local" required
      /></label>
      <label
        >{{ t('最终名次（每行「用户名, 名次」）')
        }}<textarea v-model="standings" required rows="7" maxlength="20000" />
      </label>
      <div>
        <el-button type="primary" native-type="submit" :loading="busy">{{
          t('结算比赛评分')
        }}</el-button>
      </div>
      <p v-if="result" role="status">
        {{ t('「{0}」已结算 {1} 位选手。', result.title, result.participants) }}
      </p>
    </form>
  </div>
</template>

<style scoped>
form label {
  display: grid;
  gap: 0.4rem;
  max-width: 40rem;
}
.contest-row-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.4rem 0.75rem;
}
.contest-row-actions .el-button + .el-button {
  margin: 0;
}
</style>
