<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useSession } from '../composables/useSession'
import type { components } from '../api/generated/schema'
import { t } from '../i18n'
import AccountName from './AccountName.vue'
import { contestProblemLabel, standingId } from '../lib/contest'

type Board = components['schemas']['ContestStandings']
const props = defineProps<{
  board: Board
  reveal?: { account: string | undefined; version: string }
  resolving?: boolean
}>()

const { user } = useSession()
const pageSize = 50
const page = ref(1)
const search = ref('')
const viewport = ref<HTMLElement>()
const mine = computed(() => {
  const account = user.value
  return (
    account &&
    props.board.rows.find(
      (row) =>
        row.account_id === account.id ||
        row.team?.members.some((member) => member.username === account.username),
    )
  )
})
const matches = computed(() => {
  const query = search.value.trim().toLowerCase()
  if (!query) return props.board.rows
  return props.board.rows.filter((row) =>
    [
      row.username,
      row.team?.name,
      ...(row.team?.members.map((member) => member.username) ?? []),
    ].some((name) => name?.toLowerCase().includes(query)),
  )
})
const pages = computed(() => Math.max(1, Math.ceil(matches.value.length / pageSize)))
const offset = computed(() => (page.value - 1) * pageSize)
const visible = computed(() => matches.value.slice(offset.value, offset.value + pageSize))
watch(search, () => (page.value = 1), { flush: 'sync' })
watch(pages, (count) => (page.value = Math.min(count, page.value)))
watch(page, () => {
  if (viewport.value) viewport.value.scrollTop = 0
})
function locate() {
  if (!mine.value) return
  search.value = ''
  page.value = Math.floor(props.board.rows.indexOf(mine.value) / pageSize) + 1
  void nextTick(() =>
    viewport.value
      ?.querySelector('.my-row')
      ?.scrollIntoView({ block: 'center', inline: 'nearest' }),
  )
}
watch(
  () => props.reveal,
  (reveal) => {
    if (!props.resolving && !reveal) return
    search.value = ''
    const index = reveal
      ? props.board.rows.findIndex((row) => standingId(row) === reveal.account)
      : props.board.rows.length - 1
    page.value = Math.floor(Math.max(index, 0) / pageSize) + 1
  },
  { immediate: true },
)

const balloonColors = ['#e65472', '#3e99df', '#e99c24', '#21a887', '#a479e3', '#ed7446']
</script>

<template>
  <div v-if="!resolving || pages > 1" class="board-tools">
    <template v-if="!resolving">
      <input
        v-model="search"
        type="search"
        :placeholder="t('搜索选手或队伍')"
        :aria-label="t('搜索选手或队伍')"
      />
      <el-button v-if="mine" @click="locate">{{ t('定位我的排名') }}</el-button>
    </template>
    <template v-if="pages > 1">
      <el-button :disabled="page === 1" @click="page--">{{ t('上一页') }}</el-button>
      <span>{{ page }} / {{ pages }}</span>
      <el-button :disabled="page === pages" @click="page++">{{ t('下一页') }}</el-button>
    </template>
  </div>
  <p v-if="search && !matches.length" role="status">{{ t('没有匹配的选手或队伍。') }}</p>
  <div ref="viewport" class="standings-scroll" tabindex="0" :aria-label="t('比赛榜单')">
    <table class="standings-table">
      <thead>
        <tr>
          <th scope="col">{{ resolving ? t('当前顺序') : t('名次') }}</th>
          <th scope="col">{{ board.participation_mode === 'team' ? t('参赛队伍') : t('选手') }}</th>
          <th v-if="board.format === 'oi'" scope="col">{{ t('总分') }}</th>
          <template v-else>
            <th scope="col">{{ t('通过题数') }}</th>
            <th scope="col">{{ t('总罚时（分钟）') }}</th>
          </template>
          <th v-for="(id, index) in board.version_ids" :key="id" scope="col">
            {{ contestProblemLabel(index) }}
          </th>
        </tr>
      </thead>
      <TransitionGroup tag="tbody" :name="resolving && pages === 1 ? 'contest-row' : undefined">
        <tr
          v-for="(row, position) in visible"
          :key="standingId(row)"
          :data-standing-account="standingId(row)"
          :class="{
            'my-row': mine === row,
            'revealed-row': reveal && reveal.account === standingId(row),
          }"
        >
          <td>
            {{
              board.format === 'oi' && row.score === null
                ? '—'
                : resolving
                  ? offset + position + 1
                  : row.rank
            }}
          </td>
          <th scope="row">
            <template v-if="row.team">
              <RouterLink :to="'/teams/' + row.team.id">{{ row.team.name }}</RouterLink>
              <ul class="standing-members" :aria-label="t('参赛队员')">
                <li v-for="member in row.team.members" :key="member.username">
                  <AccountName :username="member.username" :nickname="member.nickname" />
                </li>
              </ul>
            </template>
            <AccountName v-else :username="row.username" />
          </th>
          <td v-if="board.format === 'oi'">{{ row.score ?? '—' }}</td>
          <template v-else>
            <td>{{ row.solved }}</td>
            <td>{{ row.penalty_minutes }}</td>
          </template>
          <td v-for="(cell, index) in row.cells" :key="cell.version_id">
            <span
              class="standing-cell"
              :class="{
                'cell-pending': cell.frozen,
                'cell-solved': !cell.frozen && cell.solved,
                'cell-attempted':
                  !cell.frozen && board.format === 'acm' && !cell.solved && cell.attempts,
                'revealed-cell':
                  reveal &&
                  reveal.account === standingId(row) &&
                  reveal.version === cell.version_id,
              }"
            >
              <template v-if="cell.frozen">
                <span :aria-label="t('封榜待揭晓')">?</span>
                <small v-if="board.format === 'acm'">{{ t('{0} 次待揭晓', cell.pending) }}</small>
              </template>
              <template v-else-if="board.format === 'oi'">
                {{ cell.score ?? '—'
                }}<small v-if="cell.attempts">{{ t('{0} 次提交', cell.attempts) }}</small>
              </template>
              <template v-else-if="cell.solved">
                <span class="solved-count">
                  +{{ cell.attempts > 1 ? cell.attempts - 1 : '' }}
                  <svg
                    v-if="cell.first_blood"
                    class="first-blood"
                    viewBox="0 0 28 34"
                    role="img"
                    :aria-label="t('一血')"
                  >
                    <title>{{ t('一血') }}</title>
                    <path
                      d="M14 24c-4 4 5 5 1 9"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="1.6"
                      stroke-linecap="round"
                    />
                    <path
                      d="M14 24C8 23 3.5 17.5 3.5 11A10.5 10.5 0 0 1 14 .5 10.5 10.5 0 0 1 24.5 11c0 6.5-4.5 12-10.5 13l2 2h-4z"
                      :fill="balloonColors[index % balloonColors.length]"
                    />
                    <path
                      d="M7.6 10.6a6 6 0 0 1 4-5.9"
                      fill="none"
                      stroke="#fff"
                      stroke-opacity=".85"
                      stroke-width="2.2"
                      stroke-linecap="round"
                    />
                  </svg>
                </span>
                <small>{{ t('{0} 分钟', cell.penalty_minutes) }}</small>
              </template>
              <template v-else>{{ cell.attempts ? '−' + cell.attempts : '—' }}</template>
            </span>
          </td>
        </tr>
      </TransitionGroup>
    </table>
    <el-empty
      v-if="!board.rows.length"
      :description="board.participation_mode === 'team' ? t('暂无队伍入榜') : t('暂无选手入榜')"
      :image-size="64"
    />
  </div>
</template>

<style scoped>
.board-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-block: 0.75rem;
}
.board-tools input {
  border: 1px solid var(--line);
  background: var(--surface);
  border-radius: 0.4rem;
  padding: 0.45rem 0.6rem;
  color: var(--strong-ink);
}
.standings-scroll {
  --rank-width: 5rem;
  --entrant-width: 13rem;
  max-height: 65vh;
  scroll-padding: 3.5rem 0 0 calc(var(--rank-width) + var(--entrant-width) + 6rem);
  overflow: auto;
}
.standings-table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-variant-numeric: tabular-nums;
  font-size: 0.875rem;
  text-align: center;
  white-space: nowrap;
}
.standings-table th,
.standings-table td {
  padding: 0.55rem 0.75rem;
  border-bottom: 1px solid var(--line);
}
.standings-table tr > :is(:first-child, :nth-child(2), :nth-child(3)) {
  position: sticky;
  z-index: 1;
  background: var(--surface);
}
.standings-table tr > :first-child {
  left: 0;
  box-sizing: border-box;
  min-width: var(--rank-width);
  max-width: var(--rank-width);
  width: var(--rank-width);
  white-space: normal;
}
.standings-table tr > :nth-child(2) {
  left: var(--rank-width);
  box-sizing: border-box;
  min-width: var(--entrant-width);
  width: var(--entrant-width);
  max-width: var(--entrant-width);
  white-space: normal;
  overflow-wrap: anywhere;
}
.standings-table tr > :nth-child(3) {
  left: calc(var(--rank-width) + var(--entrant-width));
  box-shadow: 1px 0 var(--line);
}
.standings-table tbody :is(.my-row, .revealed-row) > * {
  background: var(--accent-bg);
}
.standings-table .my-row > :first-child {
  box-shadow: inset 3px 0 var(--el-color-primary);
}
.standings-table thead tr th:nth-child(-n + 3) {
  z-index: 3;
  background: var(--surface-raised);
}
@media (max-width: 720px) {
  .standings-scroll {
    --rank-width: 3.5rem;
    --entrant-width: 7rem;
  }
  .standings-table tr > :nth-child(3) {
    left: auto;
  }
  .standings-table thead tr th:nth-child(3) {
    z-index: 2;
  }
  .standings-table tr > :nth-child(-n + 2) {
    padding: 0.35rem;
    overflow: hidden;
  }
}
.standings-table thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  color: var(--strong-ink);
  background: var(--surface-raised);
}
.standings-table th:nth-child(2),
.standings-table tbody th {
  text-align: left;
}
.standing-members {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem 0.6rem;
  margin: 0.25rem 0 0;
  padding: 0;
  font-size: 0.75rem;
  font-weight: 400;
  list-style: none;
  color: var(--muted);
}
.standing-cell {
  display: grid;
  place-content: center;
  min-width: 4rem;
  min-height: 2.65rem;
  border: 1px solid transparent;
  border-radius: 0.4rem;
  background: var(--surface-soft);
  color: var(--muted);
  font-weight: 700;
}
.standing-cell small {
  font-size: 0.7rem;
  font-weight: 500;
}
.cell-pending,
.cell-solved,
.cell-attempted {
  border-color: currentColor;
}
.cell-pending {
  color: var(--el-color-warning-dark-2);
  background: var(--el-color-warning-light-9);
}
.cell-solved {
  color: var(--el-color-success-dark-2);
  background: var(--el-color-success-light-9);
}
.cell-attempted {
  color: var(--el-color-danger-dark-2);
  background: var(--el-color-danger-light-9);
}
.solved-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
}
.first-blood {
  inline-size: 1.08rem;
  block-size: 1.35rem;
  filter: drop-shadow(0 1px 1px #172c5840);
}
.revealed-row {
  background: var(--accent-bg);
}
.revealed-cell {
  box-shadow: 0 0 0 2px var(--accent-border);
}
.contest-row-move {
  transition: transform 380ms ease;
}
@media (prefers-reduced-motion: reduce) {
  .contest-row-move {
    transition: none;
  }
}
@media (max-width: 767px) {
  .board-tools {
    flex-wrap: wrap;
    gap: 0.5rem;
  }
  .standings-table :is(td, th) {
    padding: 0.45rem;
  }
}
</style>
