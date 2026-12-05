<script setup lang="ts">
import type { components } from '../api/generated/schema'
import { t } from '../i18n'
import AccountName from './AccountName.vue'
import { contestProblemLabel, standingId } from '../lib/contest'

type Board = components['schemas']['ContestStandings']
defineProps<{
  board: Board
  reveal?: { account: string | undefined; version: string }
  resolving?: boolean
}>()

const balloonColors = ['#e65472', '#3e99df', '#e99c24', '#21a887', '#a479e3', '#ed7446']
</script>

<template>
  <div class="standings-scroll" tabindex="0" :aria-label="t('比赛榜单')">
    <table class="standings-table">
      <thead>
        <tr>
          <th scope="col">{{ resolving ? t('当前排位') : t('名次') }}</th>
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
      <TransitionGroup tag="tbody" :name="resolving ? 'contest-row' : undefined">
        <tr
          v-for="(row, position) in board.rows"
          :key="standingId(row)"
          :data-standing-account="standingId(row)"
          :class="{ 'revealed-row': reveal && reveal.account === standingId(row) }"
        >
          <td>
            {{
              board.format === 'oi' && row.score === null
                ? '—'
                : resolving
                  ? position + 1
                  : row.rank
            }}
          </td>
          <th scope="row">
            <template v-if="row.team">
              <RouterLink :to="'/teams/' + row.team.id">{{ row.team.name }}</RouterLink>
              <ul class="standing-members" :aria-label="t('参赛队员')">
                <li v-for="member in row.team.members" :key="member.username">
                  <RouterLink :to="'/users/' + member.username">
                    <AccountName :username="member.username" :nickname="member.nickname" />
                  </RouterLink>
                </li>
              </ul>
            </template>
            <template v-else>{{ row.username }}</template>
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
                {{ cell.score ?? '—' }}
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
.standings-scroll {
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
.standings-table thead th {
  color: var(--ink);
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
</style>
