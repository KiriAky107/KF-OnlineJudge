import { readonly, ref } from 'vue'
import { advanceAuthorization, api, onUnauthorized } from '../api/client'
import { ApiError, assertResponse, csrfHeaders, unwrap } from '../api/transport'
import type { components } from '../api/generated/schema'

const user = ref<components['schemas']['CurrentUser'] | null>(null)
let generation = 0
let pending: Promise<boolean> | undefined
onUnauthorized(() => {
  advanceAuthorization()
  generation++
  user.value = null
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
  if (current === generation) user.value = data.user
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
  generation++
  user.value = null
}

export function useSession() {
  return { user: readonly(user), refresh, login, logout, setNickname }
}
