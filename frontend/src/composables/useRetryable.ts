import { onScopeDispose, ref, shallowRef } from 'vue'

// A retry replaces only this resource. Drop late results even for non-abortable imports.
export function useRetryable<T>(load: (signal: AbortSignal) => Promise<T>) {
  const data = shallowRef<T>()
  const pending = ref(false)
  const failed = ref(false)
  let request: AbortController | undefined

  function reset() {
    request?.abort()
    data.value = undefined
    pending.value = failed.value = false
  }
  onScopeDispose(reset)

  async function retry() {
    if (pending.value) return
    request = new AbortController()
    const { signal } = request
    pending.value = true
    failed.value = false
    try {
      const result = await load(signal)
      if (!signal.aborted) data.value = result
    } catch {
      if (!signal.aborted) failed.value = true
    } finally {
      if (!signal.aborted) pending.value = false
    }
  }

  return { data, pending, failed, retry, reset }
}
