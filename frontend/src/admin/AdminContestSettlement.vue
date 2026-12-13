<script setup lang="ts">
import { useContestPage } from '../composables/useContestPage'
import { t } from '../i18n'
import ContestRatingChanges from '../components/ContestRatingChanges.vue'
import DisclosureHeading from '../components/DisclosureHeading.vue'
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
import { csrfHeaders, unwrap } from '../api/transport'

const key = ref('')
const title = ref('')
const ended = ref('')
const standings = ref('')
const result = ref<components['schemas']['ContestSettlement']>()
const busy = ref(false)
const now = useContestClock()
const activeAction = ref('')
const expanded = ref('')
const failed = ref('')
const status = ref<'' | 'upcoming' | 'running' | 'ended'>('')
const page = ref(1)
const search = ref('')
watch([status, search], () => {
  page.value = 1
})
const { contests, total, loading, error, refresh } = useContestPage(() => ({
  status: status.value || undefined,
  search: search.value.trim() || undefined,
  page: page.value,
}))
watch(contests, () => {
  if (!contests.value.some((row) => row.key === expanded.value)) expanded.value = ''
})
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

function scheduleStatus(row: ContestSchedule) {
  if (now.value >= Date.parse(row.ends_at)) return t('已结束')
  return now.value >= Date.parse(row.starts_at) ? t('进行中') : t('未开始')
}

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
      row.settled_at = settled.settled_at
      failed.value = ''
      expanded.value = row.key
      refresh()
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
    if (cause !== 'cancel' && cause !== 'close' && !controller.signal.aborted) {
      if (action === 'settle') failed.value = row.key
      showActionError(cause)
    }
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
        <h2>{{ t('站内比赛') }}</h2>
        <RouterLink class="admin-link-button" to="/contests/new">{{ t('新建比赛') }}</RouterLink>
      </div>
      <div class="admin-real-toolbar">
        <label for="contest-status">{{ t('比赛状态') }}</label>
        <select id="contest-status" v-model="status">
          <option value="">{{ t('全部状态') }}</option>
          <option value="upcoming">{{ t('未开始') }}</option>
          <option value="running">{{ t('进行中') }}</option>
          <option value="ended">{{ t('已结束') }}</option>
        </select>
        <input
          v-model="search"
          maxlength="120"
          :placeholder="t('搜索比赛名称或编号')"
          :aria-label="t('搜索比赛')"
        />
        <el-button :disabled="loading || page === 1" @click="page--">{{ t('上一页') }}</el-button>
        <span>{{ t('第 {0} 页', page) }}</span>
        <el-button :disabled="loading || page * 20 >= total" @click="page++">{{
          t('下一页')
        }}</el-button>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="loading">{{ t('正在读取赛程…') }}</p>
      <div v-else-if="contests.length" class="admin-table-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ t('比赛') }}</th>
              <th>{{ t('赛制') }}</th>
              <th>{{ t('比赛状态') }}</th>
              <th>{{ t('封榜状态') }}</th>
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
                <div class="contest-format">
                  <el-tag size="small" effect="plain">{{
                    row.format?.toUpperCase() ?? row.contest_format
                  }}</el-tag>
                  <span>{{ row.participation_mode === 'team' ? t('团队赛') : t('个人赛') }}</span>
                  <el-tag v-if="row.is_rated" size="small" type="success" effect="plain"
                    >Rated</el-tag
                  >
                </div>
              </td>
              <td>
                {{ scheduleStatus(row) }}
                <small v-if="row.is_rated">{{
                  row.settled_at
                    ? t('已结算')
                    : failed === row.key
                      ? t('结算异常')
                      : Date.parse(row.ends_at) > now
                        ? t('暂不可结算')
                        : t('待结算')
                }}</small>
              </td>
              <td>
                <el-tag v-if="contestFrozen(row, now)" size="small" type="warning" effect="plain">
                  {{ t('封榜中') }}
                </el-tag>
                <template v-else-if="row.unfrozen_at">
                  <el-tag size="small" type="success" effect="plain">{{ t('已解封') }}</el-tag>
                  <small>{{ displayTime(row.unfrozen_at) }}</small>
                </template>
                <span v-else>{{ row.freeze_minutes ? t('待封榜') : t('未设置封榜') }}</span>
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
                    v-if="row.settled_at"
                    link
                    type="primary"
                    @click="expanded = expanded === row.key ? '' : row.key"
                    >{{ t('评分变化') }}</el-button
                  >
                  <el-button
                    v-else-if="row.is_rated && Date.parse(row.ends_at) <= now"
                    link
                    type="primary"
                    :disabled="Boolean(activeAction)"
                    :loading="activeAction === row.key + 'settle'"
                    @click="manage(row, 'settle')"
                    >{{ t('结算 CF 评分') }}</el-button
                  >
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else>{{ t('该状态下暂无比赛。') }}</p>
      <ContestRatingChanges v-if="expanded" :contest-key="expanded" all-entries />
    </section>
    <details>
      <DisclosureHeading>
        {{ t('高级 · 站外比赛手工导入结算') }}
      </DisclosureHeading>
      <form class="native-form stack settlement-form" @submit.prevent="settle">
        <p class="admin-muted">
          {{ t('录入已结束站外比赛的本站用户名和最终名次。并列名次使用 1、2、2、4 的格式。') }}
        </p>
        <div class="settlement-fields">
          <label>
            {{ t('赛事编号') }}
            <input v-model="key" required maxlength="80" pattern="[a-z0-9][a-z0-9_\-]{0,79}" />
          </label>
          <label>
            {{ t('比赛名称') }}
            <input v-model="title" required maxlength="120" />
          </label>
          <label>
            {{ t('结束时间（设备时区）') }}
            <input v-model="ended" type="datetime-local" required />
          </label>
        </div>
        <label>
          {{ t('最终名次（每行「用户名, 名次」）') }}
          <textarea v-model="standings" required rows="7" maxlength="20000" />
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
      <ContestRatingChanges v-if="result" :contest-key="result.key" all-entries />
    </details>
  </div>
</template>

<style scoped>
.admin-table-scroll {
  width: 100%;
}
.admin-table-scroll table {
  min-width: 840px;
}
.settlement-form {
  padding: 8px 4px 4px;
}
.settlement-form p {
  margin: 0;
}
.settlement-fields {
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr));
}
.settlement-form label {
  display: grid;
  gap: 6px;
}
.contest-format,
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
