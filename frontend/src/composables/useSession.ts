import { readonly, ref, watch } from 'vue'
import { bindGuestDraft, clearCodeDrafts } from './useCodeDraft'
import { advanceAuthorization, api, onUnauthorized } from '../api/client'
import { ApiError, assertResponse, csrfHeaders, unwrap } from '../api/transport'
import type { components } from '../api/generated/schema'

const user = ref<components['schemas']['CurrentUser'] | null>(null)
watch(
  () => user.value?.id,
  (owner, previous) => {
    if (previous && owner !== previous) clearCodeDrafts()
  },
  { flush: 'sync' },
)
let generation = 0
let pending: Promise<boolean> | undefined
function invalidate() {
  advanceAuthorization()
  generation++
  user.value = null
}
onUnauthorized(invalidate)

// Session cookies are shared by tabs. Invalidate stale editors immediately.
const changes =
  typeof window !== 'undefined' && window.BroadcastChannel
    ? new BroadcastChannel('kf-oj:session')
    : null
changes?.addEventListener('message', () => {
  invalidate()
  clearCodeDrafts()
})

async function refresh() {
  if (pending) return pending
  const current = generation
  pending = (async () => {
    try {
      const data = unwrap(await api.GET('/api/v1/auth/me'))
      if (current === generation) user.value = data
      return current === generation && user.value !== null
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return false
      throw error
    } finally {
      pending = undefined
    }
  })()
  return pending
}

async function login(username: string, password: string) {
  advanceAuthorization()
  const current = ++generation
  user.value = null
  const data = unwrap(await api.POST('/api/v1/auth/login', { body: { username, password } }))
  if (current === generation) {
    bindGuestDraft(data.user.id)
    user.value = data.user
    changes?.postMessage('login')
  }
}

async function setNickname(nickname: string | null) {
  const current = generation
  const data = unwrap(
    await api.PUT('/api/v1/auth/me/nickname', { body: { nickname }, headers: csrfHeaders() }),
  )
  if (current === generation) {
    generation++
    user.value = data
  }
}

async function logout() {
  advanceAuthorization()
  const response = await api.POST('/api/v1/auth/logout', { headers: csrfHeaders() })
  if (response.response.status !== 401) assertResponse(response)
  invalidate()
  clearCodeDrafts()
  changes?.postMessage('logout')
}

export function useSession() {
  return { user: readonly(user), refresh, login, logout, setNickname }
}
