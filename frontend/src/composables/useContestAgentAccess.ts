import { computed, inject, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { api } from '../api/client'
import { unwrap } from '../api/transport'
import { useSession } from './useSession'

const registrationKey = 'kf-oj:contest-registration'
const agentAccessKey = Symbol('contest-agent-access')
const participantRefresh = 30_000
const maxTimeout = 2_147_000_000
type Feature = 'agent' | 'discussion'

export function notifyContestRegistration() {
  window.dispatchEvent(new Event(registrationKey))
  try {
    localStorage.setItem(registrationKey, new Date().toISOString())
  } catch {
    // The server still enforces access when browser storage is disabled.
  }
}

function trackContestAccess(feature: Feature) {
  const { user } = useSession()
  const blocked = ref(false)
  const checking = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined
  let request: AbortController | undefined

  function schedule(delay: number, starts: boolean) {
    clearTimeout(timer)
    timer = setTimeout(() => {
      timer = undefined
      if (starts) blocked.value = true
      void recheck()
    }, delay)
  }

  async function recheck() {
    if (!user.value) return
    request?.abort()
    const { signal } = (request = new AbortController())
    try {
      const status = unwrap(
        await api.GET('/api/v1/contests/agent-access', { signal, params: { query: { feature } } }),
      )
      if (signal.aborted) return
      clearTimeout(timer)
      timer = undefined
      blocked.value = Boolean(status.blocked_until)
      const transition = status.blocked_until ?? status.next_start_at
      const untilTransition = transition
        ? Math.max(Date.parse(transition) - Date.parse(status.checked_at), 100)
        : Infinity
      const delay = Math.min(untilTransition, feature === 'agent' ? participantRefresh : maxTimeout)
      if (transition || feature === 'agent')
        schedule(delay, !status.blocked_until && delay === untilTransition)
    } catch {
      // Feature endpoints also enforce contest access.
      if (!signal.aborted && timer === undefined && feature === 'agent')
        schedule(participantRefresh, false)
    } finally {
      if (!signal.aborted) checking.value = false
    }
  }

  function syncRegistration(event: StorageEvent) {
    if (event.key === registrationKey) void recheck()
  }

  watch(
    () => user.value?.id,
    () => {
      request?.abort()
      clearTimeout(timer)
      timer = undefined
      blocked.value = false
      checking.value = Boolean(user.value)
      void recheck()
    },
    { immediate: true, flush: 'sync' },
  )
  onMounted(() => {
    window.addEventListener('focus', recheck)
    window.addEventListener('storage', syncRegistration)
    window.addEventListener(registrationKey, recheck)
  })
  onBeforeUnmount(() => {
    request?.abort()
    clearTimeout(timer)
    window.removeEventListener('focus', recheck)
    window.removeEventListener('storage', syncRegistration)
    window.removeEventListener(registrationKey, recheck)
  })
  return { blocked, checking, recheck }
}

export function provideContestAgentAccess() {
  const access = trackContestAccess('agent')
  const sessionPending = ref(true)
  const { refresh } = useSession()
  void refresh()
    .catch(() => {})
    .finally(() => (sessionPending.value = false))
  const shared = {
    ...access,
    checking: computed(() => sessionPending.value || access.checking.value),
  }
  provide(agentAccessKey, shared)
  return shared
}

export function useContestAgentAccess(feature: Feature = 'agent') {
  if (feature === 'discussion') return trackContestAccess(feature)
  return inject(agentAccessKey, () => trackContestAccess('agent'), true)
}
