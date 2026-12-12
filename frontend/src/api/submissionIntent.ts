import { ApiError } from './transport.ts'
import { t } from '../i18n/index.ts'
// No source is stored here. Fingerprints bind an immutable request and owner to a UUID.
import type { components } from './generated/schema'
import { newRequestId, sha256Fingerprint } from '../lib/requestCrypto.ts'
export type SubmissionInput = {
  problem_version_id: string
  language: components['schemas']['kf_oj__contracts__judging_v2__Language']
  source: string
  contest_key?: string
}
type Intent = { fingerprint: string; key: string; submissionId?: string }

export function submissionIntent(
  storage: Pick<Storage, 'getItem' | 'setItem'>,
  owner: string,
  trainingId?: string,
) {
  const prefix = 'kf-oj:submission-intent:' + owner + ':'
  let pending: Promise<string> | undefined
  return {
    submit(input: SubmissionInput, send: (key: string) => Promise<string>): Promise<string> {
      if (pending) return pending
      const snapshot = { ...input }
      pending = (async () => {
        const bytes = new TextEncoder().encode(snapshot.source)
        if (!bytes.length || bytes.length > 262144)
          throw new Error(t('源码必须为 1 至 262144 字节。'))
        const fingerprint = sha256Fingerprint(new TextEncoder().encode(JSON.stringify(snapshot)))
        const location =
          prefix +
          snapshot.problem_version_id +
          (snapshot.contest_key ? ':' + snapshot.contest_key : '') +
          (trainingId ? ':training:' + trainingId : '')
        let intent: Intent
        try {
          const raw: unknown = JSON.parse(storage.getItem(location) ?? 'null')
          intent =
            raw &&
            typeof raw === 'object' &&
            !('submissionId' in raw) &&
            'fingerprint' in raw &&
            raw.fingerprint === fingerprint &&
            'key' in raw &&
            typeof raw.key === 'string' &&
            /^[0-9a-f-]{36}$/.test(raw.key)
              ? (raw as Intent)
              : { fingerprint, key: newRequestId() }
          storage.setItem(location, JSON.stringify(intent))
        } catch {
          throw new Error(t('浏览器无法保存提交凭据。请恢复本地存储后重试，草稿仍在编辑器中。'))
        }
        // Only ambiguous delivery may reuse a key. Do not overwrite a newer attempt from another tab.
        function settle(submissionId: string | null) {
          try {
            if (storage.getItem(location) === JSON.stringify(intent))
              storage.setItem(location, JSON.stringify({ ...intent, submissionId }))
          } catch {
            // The pending key is still safe to replay if storage became unavailable.
          }
        }
        try {
          const id = await send(intent.key)
          settle(id)
          return id
        } catch (cause) {
          if (
            cause instanceof ApiError &&
            cause.status >= 400 &&
            cause.status < 500 &&
            cause.status !== 408
          )
            settle(null)
          throw cause
        }
      })().finally(() => {
        pending = undefined
      })
      return pending
    },
  }
}
