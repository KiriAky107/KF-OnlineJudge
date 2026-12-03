<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useFeedback } from '../i18n/feedback'
import { locale, t } from '../i18n'
import type { Message } from '../i18n/messages'
import AccountAvatar from '../components/AccountAvatar.vue'
import AccountName from '../components/AccountName.vue'
import type { components } from '../api/generated/schema'
import { getRankings } from '../api/rankings'
import { errorText } from '../api/transport'
import DiscussionPager from '../components/DiscussionPager.vue'
import PageHeading from '../components/PageHeading.vue'
import RankingPlot from '../components/RankingPlot.vue'
import UiIcon from '../components/UiIcon.vue'

type Board = 'acm' | 'oi' | 'cf'
type Entry = components['schemas']['RankingEntry']
const boards = {
  acm: { title: 'ACM 排名', metric: '通过题目', value: (row: Entry) => row.solved },
  oi: { title: 'OI 排名', metric: 'OI 得分', value: (row: Entry) => row.oi_score },
  cf: { title: 'CF 排名', metric: '竞赛积分', value: (row: Entry) => row.rating },
} satisfies Record<
  Board,
  { title: Message; metric: Message; value: (row: Entry) => number | null | undefined }
>
const mode = ref<'bar' | 'line'>('bar')
const order = ref<Board>('acm')
const search = ref('')
const offset = ref(0)
const page = ref<components['schemas']['RankingPage']>()
const top = ref<Entry[]>()
const error = useFeedback()
const chartError = useFeedback()
const chartPoints = computed(() =>
  top.value?.flatMap((row) => {
    const value = boards[order.value].value(row)
    return value == null ? [] : [{ name: row.username, value }]
  }),
)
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
      const result = await getRankings({ order: board, limit: 10 }, controller.signal)
      if (!controller.signal.aborted) top.value = result.items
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
    error.value = ''
    async function load() {
      try {
        const result = await getRankings(
          { order, search: search.trim(), offset, limit: 20 },
          controller.signal,
        )
        if (!controller.signal.aborted) page.value = result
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
    </el-radio-group>
    <figure class="rank-chart">
      <figcaption class="chart-heading">
        <div>
          <h2>{{ t('榜单前十') }}</h2>
          <span class="muted">{{ t(boards[order].metric) }}</span>
        </div>
        <el-radio-group v-model="mode" size="small" :aria-label="t('图表类型')">
          <el-radio-button value="bar">{{ t('柱状图') }}</el-radio-button>
          <el-radio-button value="line">{{ t('折线图') }}</el-radio-button>
        </el-radio-group>
      </figcaption>
      <div class="plot-frame">
        <Transition name="plot" mode="out-in">
          <RankingPlot
            v-if="chartPoints?.length"
            :key="`${order}-${mode}-${locale}`"
            :mode="mode"
            :points="chartPoints"
            :number="number"
            :label="`${t(boards[order].metric)} · ${chartPoints.map((point) => `${point.name} ${number(point.value)}`).join(', ')}`"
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
        :placeholder="t('搜索用户')"
        :aria-label="t('搜索排名用户')"
        :maxlength="24"
        clearable
      >
        <template #prefix><UiIcon name="search" /></template>
      </el-input>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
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
            <RouterLink :to="'/users/' + row.username" class="user-inline table-link">
              <AccountAvatar
                :username="row.username"
                :nickname="row.nickname"
                :avatar-id="row.avatar_id"
              />
              <AccountName :username="row.username" :nickname="row.nickname" />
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
