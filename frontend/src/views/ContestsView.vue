<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import PanelCard from '../components/PanelCard.vue'
import PageHeading from '../components/PageHeading.vue'
import { displayTime } from '../lib/presentation'

type Contest = components['schemas']['ContestSchedule']
const contests = ref<Contest[]>([])
const statuses = ['全部', '进行中', '即将开始', '已结束'] as const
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

const status = ref<(typeof statuses)[number]>('全部')
const formatFilter = ref<(typeof formats)[number]['value']>('all')
const modeFilter = ref<(typeof modes)[number]['value']>('all')
const ratedOnly = ref(false)
const query = ref('')
const error = useFeedback()
const loading = ref(true)
const controller = new AbortController()
const now = ref(Date.now())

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
  const needle = query.value.trim().toLowerCase()
  return contests.value
    .map((contest) => {
      const currentStatus = contestStatus(contest)
      return {
        ...contest,
        status: currentStatus,
        label: t(currentStatus),
        duration: formatDuration(contest.starts_at, contest.ends_at),
        accessLabel: registrationLabel(contest.registration_mode),
      }
    })
    .filter((contest) => {
      if (status.value !== '全部' && contest.status !== status.value) return false
      if (formatFilter.value !== 'all' && contest.format !== formatFilter.value) return false
      if (modeFilter.value !== 'all' && contest.participation_mode !== modeFilter.value)
        return false
      if (ratedOnly.value && !contest.is_rated) return false
      if (
        needle &&
        !contest.title.toLowerCase().includes(needle) &&
        !contest.key.toLowerCase().includes(needle)
      ) {
        return false
      }
      return true
    })
})

onMounted(async () => {
  try {
    contests.value = unwrap(await api.GET('/api/v1/contests', { signal: controller.signal }))
  } catch (cause) {
    if (!controller.signal.aborted) error.value = () => errorText(cause)
  } finally {
    loading.value = false
  }
})
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <PageHeading :title="t('比赛')" />
  <PanelCard :title="t('比赛列表')" icon="contests">
    <template #actions>
      <span class="muted small" aria-live="polite">{{ t('共 {0} 场', items.length) }}</span>
    </template>
    <div class="contest-filters">
      <div class="filter-group">
        <el-radio-group v-model="status">
          <el-radio-button v-for="item in statuses" :key="item" :value="item">
            {{ t(item) }}
          </el-radio-button>
        </el-radio-group>
        <el-radio-group v-model="formatFilter">
          <el-radio-button v-for="item in formats" :key="item.value" :value="item.value">
            {{ t(item.label) }}
          </el-radio-button>
        </el-radio-group>
        <el-radio-group v-model="modeFilter">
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
          :placeholder="t('搜索比赛名称或编号')"
          :aria-label="t('搜索比赛')"
          clearable
        />
      </div>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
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
              <span
                v-if="row.registration_mode !== 'open'"
                class="contest-badge access"
              >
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
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
  border: 1px solid transparent;
}
.contest-badge.format-acm {
  color: #58a6ff;
  background: rgba(88, 166, 255, 0.12);
  border-color: rgba(88, 166, 255, 0.28);
}
.contest-badge.format-oi {
  color: #c084fc;
  background: rgba(192, 132, 252, 0.12);
  border-color: rgba(192, 132, 252, 0.28);
}
.contest-badge.rated {
  color: #f59e0b;
  background: rgba(245, 158, 11, 0.12);
  border-color: rgba(245, 158, 11, 0.3);
}
.contest-badge.team {
  color: #34d399;
  background: rgba(52, 211, 153, 0.12);
  border-color: rgba(52, 211, 153, 0.28);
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
  color: #34d399;
  background: rgba(52, 211, 153, 0.14);
}
.status-pill.upcoming {
  color: #58a6ff;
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
