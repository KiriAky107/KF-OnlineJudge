<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useFeedback } from '../i18n/feedback'
import { locale, t } from '../i18n'
import type { TableInstance } from 'element-plus'
import type { Message } from '../i18n/messages'
import AccountAvatar from '../components/AccountAvatar.vue'
import AccountName from '../components/AccountName.vue'
import type { components } from '../api/generated/schema'
import { getRankings, getTeamRankings } from '../api/rankings'
import { errorText } from '../api/transport'
import DiscussionPager from '../components/DiscussionPager.vue'
import PageHeading from '../components/PageHeading.vue'
import RankingPlot from '../components/RankingPlot.vue'
import UiIcon from '../components/UiIcon.vue'

type Board = 'acm' | 'oi' | 'cf'
type Entry = components['schemas']['RankingEntry']
type TeamEntry = components['schemas']['RankedTeam']
const ratingTiers = [3000, 2400, 2100, 1900, 1600, 1400, 1200]
function ratingClass(rating: number | null) {
  const tier = rating === null ? -1 : ratingTiers.findIndex((minimum) => rating >= minimum)
  return 'rating-tier-' + tier
}
const boards = {
  acm: { title: 'ACM 排名', metric: '通过题目', value: (row: Entry) => row.solved },
  oi: { title: 'OI 排名', metric: 'OI 得分', value: (row: Entry) => row.oi_score },
  cf: { title: 'CF 排名', metric: '竞赛积分', value: (row: Entry) => row.rating },
} satisfies Record<
  Board,
  { title: Message; metric: Message; value: (row: Entry) => number | null | undefined }
>
const mode = ref<'bar' | 'line'>('bar')
const order = ref<Board | 'team'>('acm')
const teamTab = computed(() => order.value === 'team')
const metric = computed(() =>
  order.value === 'team' ? '团队 CF Rating' : boards[order.value].metric,
)
const teamTable = ref<TableInstance>()
function toggleTeam(row: TeamEntry) {
  teamTable.value?.toggleRowExpansion(row)
}
const search = ref('')
const offset = ref(0)
const page = ref<components['schemas']['RankingPage']>()
const teamPage = ref<components['schemas']['TeamRankingPage']>()
const top = ref<{ name: string; value: number }[]>()
const error = useFeedback()
const chartError = useFeedback()
const number = computed(() => new Intl.NumberFormat(locale.value).format)
const percent = computed(
  () => new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format,
)

watch(
  order,
  async (board, _, cleanup) => {
    const controller = new AbortController()
    cleanup(() => controller.abort())
    top.value = undefined
    chartError.value = ''
    try {
      const points =
        board === 'team'
          ? (await getTeamRankings({ limit: 10 }, controller.signal)).items.map((row) => ({
              name: row.name,
              value: row.team_rating,
            }))
          : (await getRankings({ order: board, limit: 10 }, controller.signal)).items.flatMap(
              (row) => {
                const value = boards[board].value(row)
                return value == null ? [] : [{ name: row.username, value }]
              },
            )
      if (!controller.signal.aborted) top.value = points
    } catch (cause) {
      if (!controller.signal.aborted) chartError.value = () => errorText(cause)
    }
  },
  { immediate: true },
)

watch(
  [order, search],
  () => {
    offset.value = 0
  },
  { flush: 'sync' },
)
watch(
  [order, search, offset],
  ([order, search, offset], previous, cleanup) => {
    const controller = new AbortController()
    page.value = undefined
    teamPage.value = undefined
    error.value = ''
    async function load() {
      try {
        const query = {
          search: Array.from(search.trim())
            .slice(0, order === 'team' ? 30 : 24)
            .join(''),
          offset,
          limit: 20,
        }
        if (order === 'team') {
          const result = await getTeamRankings(query, controller.signal)
          if (!controller.signal.aborted) teamPage.value = result
        } else {
          const result = await getRankings({ ...query, order }, controller.signal)
          if (!controller.signal.aborted) page.value = result
        }
      } catch (cause) {
        if (!controller.signal.aborted) error.value = () => errorText(cause)
      }
    }
    const timer = setTimeout(load, previous.length && search !== previous[1] ? 200 : 0)
    cleanup(() => {
      clearTimeout(timer)
      controller.abort()
    })
  },
  { immediate: true },
)
</script>

<template>
  <PageHeading :title="t('总排名')" />
  <section class="panel panel-body roomy-panel" :aria-label="t('排行榜')">
    <el-radio-group v-model="order" class="rank-tabs" :aria-label="t('榜单')">
      <el-radio-button v-for="(board, key) in boards" :key="key" :value="key">
        {{ t(board.title) }}
      </el-radio-button>
      <el-radio-button value="team">{{ t('团队排行') }}</el-radio-button>
    </el-radio-group>
    <figure class="rank-chart">
      <figcaption class="chart-heading">
        <div>
          <h2>{{ t('榜单前十') }}</h2>
          <span class="muted">{{ t(metric) }}</span>
        </div>
        <el-radio-group v-model="mode" size="small" :aria-label="t('图表类型')">
          <el-radio-button value="bar">{{ t('柱状图') }}</el-radio-button>
          <el-radio-button value="line">{{ t('折线图') }}</el-radio-button>
        </el-radio-group>
      </figcaption>
      <div class="plot-frame">
        <Transition name="plot" mode="out-in">
          <RankingPlot
            v-if="top?.length"
            :key="`${order}-${mode}-${locale}`"
            :mode="mode"
            :points="top"
            :number="number"
            :label="`${t(metric)} · ${top.map((point) => `${point.name} ${number(point.value)}`).join(', ')}`"
          />
          <p v-else-if="chartError" role="alert">{{ chartError }}</p>
          <p v-else class="muted" role="status">
            {{ top ? t('暂无排名数据') : t('正在读取排名…') }}
          </p>
        </Transition>
      </div>
    </figure>
    <div class="filters rank-search">
      <el-input
        v-model="search"
        :placeholder="teamTab ? t('搜索队伍') : t('搜索用户')"
        :aria-label="teamTab ? t('搜索队伍') : t('搜索排名用户')"
        :maxlength="teamTab ? 30 : 24"
        clearable
      >
        <template #prefix><UiIcon name="search" /></template>
      </el-input>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-else-if="teamTab && teamPage">
      <el-table
        ref="teamTable"
        :data="teamPage.items"
        :empty-text="t('没有符合条件的队伍')"
        row-key="id"
        stripe
        class="team-rankings"
        @row-click="toggleTeam"
      >
        <el-table-column type="expand">
          <template #default="{ row }">
            <ul class="ranked-team-members" :aria-label="t('团队成员')">
              <li v-for="member in row.members" :key="member.username">
                <RouterLink
                  :to="'/users/' + encodeURIComponent(member.username)"
                  class="user-inline table-link"
                >
                  <AccountAvatar
                    :username="member.username"
                    :nickname="member.nickname"
                    :avatar-id="member.avatar_id"
                  />
                  <AccountName disabled :username="member.username" :nickname="member.nickname" />
                </RouterLink>
                <strong :class="ratingClass(member.cf_rating)">
                  {{ member.cf_rating ?? t('未定级') }}
                </strong>
              </li>
            </ul>
          </template>
        </el-table-column>
        <el-table-column :label="t('排名')" width="80" align="center">
          <template #default="{ row }">
            <span class="number-medal" :class="'top-' + row.rank">{{ row.rank }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('参赛队伍')" prop="name" min-width="150" />
        <el-table-column :label="t('团队 CF Rating')" min-width="135" align="right">
          <template #default="{ row }">
            <strong :class="ratingClass(row.team_rating)">{{ number(row.team_rating) }}</strong>
          </template>
        </el-table-column>
        <el-table-column :label="t('参赛场次')" prop="contests" width="100" align="right" />
        <el-table-column :label="t('通过题数')" prop="solved" width="100" align="right" />
      </el-table>
      <DiscussionPager :offset="offset" :next="teamPage.next_offset" @change="offset = $event" />
    </template>
    <p v-else-if="!page" role="status">{{ t('正在读取排名…') }}</p>
    <template v-else>
      <el-table :data="page.items" stripe :empty-text="t('没有找到用户')">
        <el-table-column :label="t('排名')" width="80" align="center">
          <template #default="{ row }">
            <span class="number-medal" :class="'top-' + row.rank">{{ row.rank }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('用户')" min-width="150">
          <template #default="{ row }">
            <RouterLink
              :to="'/users/' + encodeURIComponent(row.username)"
              class="user-inline table-link"
            >
              <AccountAvatar
                :username="row.username"
                :nickname="row.nickname"
                :avatar-id="row.avatar_id"
              />
              <AccountName disabled :username="row.username" :nickname="row.nickname" />
            </RouterLink>
          </template>
        </el-table-column>
        <template v-if="order === 'acm'">
          <el-table-column :label="t('通过题目')" prop="solved" width="110" align="right" />
          <el-table-column :label="t('总提交')" prop="submissions" width="100" align="right" />
          <el-table-column :label="t('通过率')" width="110" align="right">
            <template #default="{ row }">{{ percent(row.acceptance_rate) }}</template>
          </el-table-column>
        </template>
        <el-table-column
          v-else-if="order === 'oi'"
          :label="t('OI 得分')"
          prop="oi_score"
          width="125"
          align="right"
        />
        <el-table-column v-else :label="t('竞赛积分')" width="125" align="right">
          <template #default="{ row }">{{ row.rating ?? t('未定级') }}</template>
        </el-table-column>
        <el-table-column :label="t('个性签名')" min-width="210">
          <template #default="{ row }">
            <span class="row-signature">{{ row.signature }}</span>
          </template>
        </el-table-column>
      </el-table>
      <DiscussionPager :offset="offset" :next="page.next_offset" @change="offset = $event" />
    </template>
  </section>
</template>

<style scoped>
.rank-tabs {
  margin-bottom: 20px;
}
.rank-chart {
  margin: 0 0 24px;
  padding: clamp(14px, 2vw, 24px);
  border: 1px solid var(--el-border-color);
  border-radius: 12px;
  background: var(--el-fill-color-lighter);
}
.chart-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.chart-heading h2 {
  margin: 0 0 0.2rem;
  font-size: 1.05rem;
}
.chart-heading span {
  font-size: 0.82rem;
}
.plot-frame {
  display: grid;
  min-height: 14.5rem;
}
.plot-frame > p {
  place-self: center;
}
.rank-search {
  margin-bottom: 18px;
  padding: clamp(12px, 1.2vw, 18px);
}
.rank-search .el-input {
  width: min(100%, 24rem);
}
.team-rankings :deep(.el-table__row) {
  cursor: pointer;
}
.ranked-team-members {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem 1rem;
  padding: 0.35rem 1rem;
  margin: 0;
  list-style: none;
}
.ranked-team-members li {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 0.35rem 0.65rem;
  background-color: var(--accent-bg);
  border: 1px solid var(--accent-border);
  border-radius: 0.5rem;
}
.rating-tier-0,
.rating-tier-1 {
  color: var(--el-color-danger-dark-2);
}
.rating-tier-2 {
  color: var(--el-color-warning-dark-2);
}
.rating-tier-3 {
  color: light-dark(#8732a7, #dba3f2);
}
.rating-tier-4 {
  color: var(--el-color-primary-dark-2);
}
.rating-tier-5 {
  color: light-dark(#08777d, #5bd4d8);
}
.rating-tier-6 {
  color: var(--el-color-success-dark-2);
}
.rating-tier--1 {
  color: var(--muted);
}
.row-signature {
  overflow-wrap: anywhere;
  color: var(--el-text-color-secondary);
}
.plot-enter-active,
.plot-leave-active {
  transition:
    opacity 160ms ease,
    transform 160ms ease;
}
.plot-enter-from,
.plot-leave-to {
  opacity: 0;
  transform: translateY(3px);
}
@media (prefers-reduced-motion: reduce) {
  .plot-enter-active,
  .plot-leave-active {
    transition: none;
  }
  .plot-enter-from,
  .plot-leave-to {
    opacity: 1;
    transform: none;
  }
}
</style>
