// Each reader has its own deadline (boundedFetch), error and completion cadence.
export function diagnosticPoll<T>(
  load: (signal: AbortSignal) => Promise<T>,
  accept: (value: T, started: number) => void,
  fail: (error: unknown) => void,
) {
  let active: AbortController | undefined
  let timer: ReturnType<typeof setTimeout> | undefined

  function pause() {
    clearTimeout(timer)
    active?.abort()
    active = undefined
  }

  async function refresh() {
    pause()
    active = new AbortController()
    const { signal } = active
    const started = performance.now()
    try {
      const result = await load(signal)
      if (!signal.aborted) accept(result, started)
    } catch (error) {
      if (!signal.aborted) fail(error)
    } finally {
      if (!signal.aborted) {
        active = undefined
        timer = setTimeout(refresh, 5000)
      }
    }
  }

  return { refresh, pause }
}
