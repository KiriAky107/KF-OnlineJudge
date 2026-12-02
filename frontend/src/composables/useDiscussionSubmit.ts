import { onBeforeUnmount, ref } from 'vue'
import { errorText } from '../api/transport'
import { newRequestId, sha256Fingerprint } from '../lib/requestCrypto'

export function useDiscussionSubmit() {
  const busy = ref(false)
  const error = ref('')
  const controller = new AbortController()
  let pending = { fingerprint: '', key: '' }
  onBeforeUnmount(() => controller.abort())

  async function send(
    scope: string | undefined,
    fields: string[],
    save: (key: string, signal: AbortSignal) => Promise<void>,
  ) {
    if (busy.value) return false
    busy.value = true
    error.value = ''
    try {
      const location = scope && 'kf-oj:discussion-intent:' + scope
      if (location) {
        const fingerprint = sha256Fingerprint(
          new TextEncoder().encode(JSON.stringify([location, ...fields])),
        )
        if (pending.fingerprint !== fingerprint) {
          let key = ''
          try {
            const previous = JSON.parse(sessionStorage.getItem(location) ?? 'null')
            if (previous?.fingerprint === fingerprint && typeof previous.key === 'string')
              key = previous.key
          } catch {
            /* Storage may be unavailable. */
          }
          pending = { fingerprint, key: key || newRequestId() }
          try {
            sessionStorage.setItem(location, JSON.stringify(pending))
          } catch {
            /* Keep the in-memory key. */
          }
        }
      }
      await save(pending.key, controller.signal)
      if (location) {
        try {
          if (JSON.parse(sessionStorage.getItem(location) ?? 'null')?.key === pending.key)
            sessionStorage.removeItem(location)
        } catch {
          /* Keep the in-memory fallback working. */
        }
      }
      pending = { fingerprint: '', key: '' }
      return true
    } catch (cause) {
      if (!controller.signal.aborted) error.value = errorText(cause)
      return false
    } finally {
      busy.value = false
    }
  }
  return { send, error, busy }
}
