import { api } from './client'
import { unwrap } from './transport'
import type { components } from './generated/schema'

type Request = {
  controller: AbortController
  result: Promise<components['schemas']['SubmissionDetail']>
  readers: number
}
const pending = new Map<string, Request>()

// Share only overlapping reads. Never cache source or a completed private response.
export async function submissionDetail(
  owner: string | undefined,
  id: string,
  evaluation: string | undefined,
  signal: AbortSignal,
) {
  signal.throwIfAborted()
  const key = JSON.stringify([owner, id, evaluation])
  let entry = pending.get(key)
  if (!entry) {
    const controller = new AbortController()
    const result = api
      .GET('/api/v1/submissions/{submission_id}', {
        params: { path: { submission_id: id }, query: { evaluation_id: evaluation } },
        signal: controller.signal,
      })
      .then(unwrap)
    entry = { controller, result, readers: 0 }
    pending.set(key, entry)
  }
  const shared = entry
  shared.readers++
  function release() {
    if (--shared.readers === 0) {
      pending.delete(key)
      shared.controller.abort()
    }
  }
  signal.addEventListener('abort', release, { once: true })
  try {
    const value = await shared.result
    signal.throwIfAborted()
    return value
  } finally {
    signal.removeEventListener('abort', release)
    if (!signal.aborted) release()
  }
}
