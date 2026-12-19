import type { components } from '../src/api/generated/schema'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { importIntent, mutationIntent, hasMaintenance } from '../src/admin/intents.ts'
import { commandJournal, reconcileCommand } from '../src/admin/nodeCommand.ts'
const first = '11111111-1111-4111-8111-111111111111',
  second = '22222222-2222-4222-8222-222222222222'
test('import receipt survives retry but new content/actor/expiry receives a new UUID', () => {
  const value = importIntent(null, 'owner', 'a'.repeat(64), 100, 1000, () => first)
  assert.equal(
    importIntent(value, 'owner', 'a'.repeat(64), 100, 2000, () => second),
    value,
  )
  assert.equal(
    importIntent(value, 'owner', 'b'.repeat(64), 100, 2000, () => second).operation_id,
    second,
  )
  assert.equal(
    importIntent(value, 'other', 'a'.repeat(64), 100, 2000, () => second).operation_id,
    second,
  )
  assert.equal(
    importIntent(value, 'owner', 'a'.repeat(64), 100, 86402000, () => second).operation_id,
    second,
  )
  assert.throws(() => importIntent(value, 'owner', 'a'.repeat(64), 67108865))
  assert.deepEqual(Object.keys(value).sort(), [
    'archive_bytes',
    'archive_digest',
    'created',
    'operation_id',
    'owner',
  ])
})
test('mutation retries preserve UUID and changing any precondition creates a new receipt', () => {
  const v = mutationIntent(null, 'owner', 'publish:candidate:v1', 1000, () => first)
  assert.equal(
    mutationIntent(v, 'owner', 'publish:candidate:v1', 2000, () => second),
    v,
  )
  assert.equal(
    mutationIntent(v, 'owner', 'publish:candidate:v2', 2000, () => second).operation_id,
    second,
  )
  assert.equal(
    mutationIntent(v, 'owner', 'disable:problem:v1', 2000, () => second).operation_id,
    second,
  )
  assert.equal(hasMaintenance(null), false)
  assert.equal(hasMaintenance({ capabilities: { problem_maintenance: false } }), false)
  assert.equal(hasMaintenance({ capabilities: { problem_maintenance: true } }), true)
})

test('ambiguous cleanup keeps its owner and exact target until an authoritative receipt', async () => {
  const data = new Map<string, string>()
  const storage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value)
    },
    removeItem: (key: string) => {
      data.delete(key)
    },
  }
  const original = {
    action: 'force_cleanup' as const,
    reason: 'drain',
    request_id: first,
    session_epoch: 2,
    expected_revision: 4,
    expected_expiry: '2026-12-20T10:00:00Z',
    confirm_cleanup: true as const,
    cleanup: {
      attempt_epoch: 1,
      binding: { worker_id: second, evaluation_id: first, attempt_id: second, fencing_version: 3 },
    },
  }
  const journal = commandJournal('admin', second, storage)
  journal.save(original)
  assert.throws(() => journal.save({ ...original, request_id: second }))
  const restored = commandJournal('admin', second, storage).read()!
  assert.deepEqual(restored, original)
  const posted: unknown[] = []
  const post = async (
    body: components['schemas']['RequestCommand'],
  ): Promise<Pick<components['schemas']['CommandView'], 'status'>> => {
    posted.push(body)
    return { status: 'running' as const }
  }
  await reconcileCommand(
    restored,
    async (id) => {
      assert.equal(id, first)
      return { status: 'accepted' as const }
    },
    post,
  )
  await reconcileCommand(restored, async () => ({ status: 'succeeded' as const }), post)
  assert.deepEqual(posted, [original])
  assert.equal(commandJournal('other', second, storage).read(), undefined)
  assert.equal(journal.read(), undefined)
})
