import { onBeforeUnmount, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, unwrap } from '../api/transport'

export type ContestSchedule = components['schemas']['ContestSchedule']

export function useContestClock() {
  const now = ref(Date.now())
  const timer = window.setInterval(() => (now.value = Date.now()), 1000)
  onBeforeUnmount(() => window.clearInterval(timer))
  return now
}

export function contestFrozen(contest: ContestSchedule, now: number) {
  return Boolean(
    contest.freeze_minutes &&
    !contest.unfrozen_at &&
    now >=
      Math.max(
        Date.parse(contest.starts_at),
        Date.parse(contest.ends_at) - contest.freeze_minutes * 60000,
      ),
  )
}

export function contestProblemLink(id: string, key: string) {
  return { name: 'contest-detail', params: { id: key }, query: { tab: 'problems', problem: id } }
}

export function standingId(row: components['schemas']['ContestStandingRow']) {
  return row.team?.id ?? row.account_id ?? undefined
}

export function contestProblemLabel(index: number) {
  return String.fromCharCode(65 + index)
}

export async function unfreezeContest(key: string, signal: AbortSignal) {
  return unwrap(
    await api.POST('/api/v1/contests/{key}/unfreeze', {
      params: { path: { key } },
      headers: csrfHeaders(),
      signal,
    }),
  )
}
