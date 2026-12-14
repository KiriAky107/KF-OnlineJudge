<script setup lang="ts">
import { ElCheckbox, ElRadioButton, ElRadioGroup } from 'element-plus'
import 'element-plus/es/components/checkbox/style/css'
import { useListQuery } from '../composables/useListQuery'
import { useContestPage } from '../composables/useContestPage'
import { t } from '../i18n'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

import PanelCard from '../components/PanelCard.vue'
import PageHeading from '../components/PageHeading.vue'
import { displayTime } from '../lib/presentation'

type Contest = components['schemas']['ContestSchedule']
const statuses = { all: '全部', running: '进行中', upcoming: '即将开始', ended: '已结束' } as const
const formats = [
  { value: 'all', label: '全部赛制' },
  { value: 'acm', label: 'ACM/ICPC' },
  { value: 'oi', label: 'OI' },
] as const
const modes = [
  { value: 'all', label: '全部形式' },
  { value: 'individual', label: '个人赛' },
  { value: 'team', label: '团队赛' },
] as const

const { field, flag, choice, go, pageNumber, update } = useListQuery()
const status = choice('status', ['running', 'upcoming', 'ended'] as const)
const formatFilter = choice('format', ['acm', 'oi'] as const)
const modeFilter = choice('mode', ['individual', 'team'] as const)
const ratedOnly = flag('rated')
const query = field('search')
const { contests, total, error, loading, now, refresh } = useContestPage(() => ({
  status: status.value,
  format: formatFilter.value,
  mode: modeFilter.value,
  rated: ratedOnly.value || undefined,
  search: query.value.trim() || undefined,
  page: pageNumber.value,
}))

function contestStatus(contest: Contest) {
  if (Date.parse(contest.ends_at) <= now.value) return '已结束'
  return Date.parse(contest.starts_at) <= now.value ? '进行中' : '即将开始'
}

function formatDuration(startsAt: string, endsAt: string) {
  const diffMin = Math.max(0, Math.round((Date.parse(endsAt) - Date.parse(startsAt)) / 60000))
  const days = Math.floor(diffMin / 1440)
  const hours = Math.floor((diffMin % 1440) / 60)
  const mins = diffMin % 60
  if (days > 0) return hours > 0 ? t('{0} 天 {1} 小时', days, hours) : t('{0} 天', days)
  if (hours > 0) return mins > 0 ? t('{0} 小时 {1} 分', hours, mins) : t('{0} 小时', hours)
  return t('{0} 分钟', mins)
}

function registrationLabel(mode: Contest['registration_mode']) {
  if (mode === 'password') return t('密码赛')
  if (mode === 'contest_accounts_only') return t('专用账号')
  return t('公开')
}

const items = computed(() => {
  return contests.value.map((contest) => {
    const currentStatus = contestStatus(contest)
    return {
      ...contest,
      status: currentStatus,
      label: t(currentStatus),
      duration: formatDuration(contest.starts_at, contest.ends_at),
      accessLabel: registrationLabel(contest.registration_mode),
    }
  })
})
</script>

<template>
  <PageHeading :title="t('比赛')" />
  <PanelCard :data-list-loading="loading || undefined" :title="t('比赛列表')" icon="contests">
    <template #actions>
      <span class="muted small" aria-live="polite">{{ t('共 {0} 场', total) }}</span>
    </template>
    <div class="contest-filters">
      <div class="filter-group">
        <el-radio-group
          :model-value="status ?? 'all'"
          @update:model-value="
            (value) => update('status', value === 'all' ? undefined : String(value))
          "
        >
          <el-radio-button v-for="(item, key) in statuses" :key="key" :value="key">
            {{ t(item) }}
          </el-radio-button>
        </el-radio-group>
        <el-radio-group
          :model-value="formatFilter ?? 'all'"
          @update:model-value="
            (value) => update('format', value === 'all' ? undefined : String(value))
          "
        >
          <el-radio-button v-for="item in formats" :key="item.value" :value="item.value">
            {{ t(item.label) }}
          </el-radio-button>
        </el-radio-group>
        <el-radio-group
          :model-value="modeFilter ?? 'all'"
          @update:model-value="
            (value) => update('mode', value === 'all' ? undefined : String(value))
          "
        >
          <el-radio-button v-for="item in modes" :key="item.value" :value="item.value">
            {{ t(item.label) }}
          </el-radio-button>
        </el-radio-group>
      </div>
      <div class="filter-group filter-tail">
        <el-checkbox v-model="ratedOnly" border>{{ t('仅看 Rated') }}</el-checkbox>
        <el-input
          v-model="query"
          class="contest-search"
          :maxlength="120"
          :placeholder="t('搜索比赛名称或编号')"
          :aria-label="t('搜索比赛')"
          clearable
        />
      </div>
    </div>
    <p v-if="error" role="alert">
      {{ error }} <el-button @click="refresh">{{ t('重试') }}</el-button>
    </p>
    <p v-else-if="loading" role="status">{{ t('正在读取赛程…') }}</p>
    <el-table v-else :data="items" stripe :empty-text="t('没有符合条件的比赛')">
      <el-table-column :label="t('比赛名称')" min-width="280">
        <template #default="{ row }">
          <div class="contest-title-cell">
            <RouterLink class="table-link" :to="'/contests/' + row.key">{{ row.title }}</RouterLink>
            <div class="contest-badges">
              <span class="contest-badge" :class="'format-' + row.format">
                {{ row.format === 'oi' ? 'OI' : 'ACM' }}
              </span>
              <span v-if="row.is_rated" class="contest-badge rated">Rated</span>
              <span v-if="row.participation_mode === 'team'" class="contest-badge team">
                {{ t('团队赛') }}
              </span>
              <span v-if="row.registration_mode !== 'open'" class="contest-badge access">
                {{ row.accessLabel }}
              </span>
            </div>
          </div>
        </template>
      </el-table-column>
      <el-table-column :label="t('状态')" width="116">
        <template #default="{ row }">
          <span
            class="status-pill"
            :class="{
              running: row.status === '进行中',
              upcoming: row.status === '即将开始',
              ended: row.status === '已结束',
            }"
          >
            <span v-if="row.status === '进行中'" class="status-dot" />
            {{ row.label }}
          </span>
        </template>
      </el-table-column>
      <el-table-column :label="t('开始时间')" min-width="168">
        <template #default="{ row }">{{ displayTime(row.starts_at) }}</template>
      </el-table-column>
      <el-table-column :label="t('时长')" width="120">
        <template #default="{ row }">
          <span class="muted">{{ row.duration }}</span>
        </template>
      </el-table-column>
      <el-table-column :label="t('权限')" width="104">
        <template #default="{ row }">
          <span class="muted">{{ row.accessLabel }}</span>
        </template>
      </el-table-column>
    </el-table>
    <div class="pagination-row">
      <span>{{ t('第 {0} 页', pageNumber) }}</span>
      <el-button :disabled="loading || pageNumber === 1" @click="go(pageNumber - 1)">{{
        t('上一页')
      }}</el-button>
      <el-button :disabled="loading || pageNumber * 20 >= total" @click="go(pageNumber + 1)">{{
        t('下一页')
      }}</el-button>
    </div>
  </PanelCard>
</template>

<style scoped>
.contest-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem 1rem;
  margin-block-end: 1rem;
}
.filter-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.65rem;
}
.filter-tail {
  flex: 1 1 260px;
  justify-content: flex-end;
}
.contest-search {
  max-width: 240px;
}
.contest-title-cell {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem 0.6rem;
}
.contest-badges {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem;
}
.contest-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
  border: 1px solid transparent;
}
.contest-badge.format-acm {
  color: var(--accent-ink);
  background: var(--accent-bg);
  border-color: color-mix(in srgb, currentColor 25%, transparent);
}
.contest-badge.format-oi {
  color: var(--violet-ink);
  background: var(--violet-soft);
  border-color: color-mix(in srgb, currentColor 25%, transparent);
}
.contest-badge.rated {
  color: var(--warn-ink);
  background: var(--warn-soft);
  border-color: color-mix(in srgb, currentColor 25%, transparent);
}
.contest-badge.team {
  color: var(--success-ink);
  background: var(--success-soft);
  border-color: color-mix(in srgb, currentColor 25%, transparent);
}
.contest-badge.access {
  color: var(--muted);
  background: var(--accent-bg);
  border-color: var(--line);
}
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
}
.status-pill.running {
  color: var(--success-ink);
  background: rgba(52, 211, 153, 0.14);
}
.status-pill.upcoming {
  color: var(--accent-ink);
  background: rgba(88, 166, 255, 0.14);
}
.status-pill.ended {
  color: var(--muted);
  background: var(--accent-bg);
}
.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
</style>
