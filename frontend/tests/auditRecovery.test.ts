import assert from 'node:assert/strict'
import { test } from 'node:test'
import { effectScope } from 'vue'
import { diagnosticPoll } from '../src/admin/diagnosticPoll.ts'
import type { components } from '../src/api/generated/schema'
import { useRetryable } from '../src/composables/useRetryable.ts'
import { resolverReplay, standingsPoll } from '../src/lib/standings.ts'

test('a slow snapshot survives the audit failure and gets a full interval after completion', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const samples: number[] = []
  let failures = 0
  const snapshots = diagnosticPoll(
    (signal) =>
      new Promise<number>((resolve) => {
        setTimeout(() => resolve(signal.aborted ? -1 : 42), 6000)
      }),
    (sample) => samples.push(sample),
    () => assert.fail(),
  )
  const audits = diagnosticPoll(
    async () => {
      throw new Error()
    },
    () => assert.fail(),
    () => failures++,
  )
  const first = snapshots.refresh()
  await audits.refresh()
  t.mock.timers.tick(6000)
  await first
  assert.deepEqual([samples, failures], [[42], 2])
  t.mock.timers.tick(5000)
  t.mock.timers.tick(5999)
  await Promise.resolve()
  assert.equal(samples.length, 1)
  t.mock.timers.tick(1)
  await Promise.resolve()
  assert.deepEqual(samples, [42, 42])
  snapshots.pause()
  audits.pause()
})

function board(size: number): components['schemas']['ContestStandings'] {
  return {
    format: 'acm',
    participation_mode: 'individual',
    frozen: false,
    freeze_at: null,
    version_ids: ['v'],
    rows: Array.from({ length: size }, (_, i) => ({
      account_id: String(i),
      username: String(i),
      rank: i + 1,
      solved: 1,
      penalty_minutes: i,
      score: null,
      cells: [
        {
          version_id: 'v',
          attempts: 1,
          pending: 0,
          frozen: false,
          solved: true,
          score: null,
          first_blood: false,
          penalty_minutes: i,
          verdict: null,
        },
      ],
    })),
  }
}

test('seeking across a page boundary restores ties for rows that never moved', () => {
  const initial = board(52)
  initial.rows[49]!.penalty_minutes = 48
  initial.rows[49]!.rank = 49
  const seek = resolverReplay({
    initial,
    events: [
      {
        from_position: 52,
        to_position: 1,
        version_id: 'v',
        row: { ...initial.rows[51]!, solved: 2, rank: 1 },
      },
    ],
    final_ranks: [1, ...initial.rows.slice(0, 48).map((row) => row.rank + 1), 50, 50, 52],
  })
  assert.deepEqual(
    seek(1)
      .board.rows.slice(49, 51)
      .map((r) => r.rank),
    [50, 50],
  )
  assert.deepEqual(seek(0).board, initial)
  assert.equal(seek(1).board.rows[50]?.account_id, '49')
})

test('post-contest polling ignores concealed counts, stops on completion and caps retries', () => {
  const result = board(1)
  const cell = result.rows[0]!.cells[0]!
  cell.pending = 1
  const next = standingsPoll()
  assert.equal(next(true, false, result), 30000)
  cell.frozen = true
  assert.equal(next(true, false, result), undefined)
  cell.frozen = false
  const bounded = standingsPoll()
  for (let i = 0; i < 10; i++) assert.equal(bounded(true, false, result), 30000)
  assert.equal(bounded(true, false, result), 'paused')
  cell.pending = 0
  assert.equal(bounded(true, false, result), undefined)
})

test('related mistakes distinguish failure, empty results and a stale response after account change', async () => {
  const scope = effectScope()
  let read = async (): Promise<string[]> => {
    throw new Error()
  }
  const links = scope.run(() => useRetryable(() => read()))!
  await links.retry()
  assert.equal(links.failed.value, true)
  assert.equal(links.data.value, undefined)
  read = async () => []
  await links.retry()
  assert.equal(links.failed.value, false)
  assert.deepEqual(links.data.value, [])
  read = async () => ['old-account']
  const stale = links.retry()
  links.reset()
  await stale
  assert.equal(links.data.value, undefined)
  assert.equal(links.failed.value, false)
  scope.stop()
})
