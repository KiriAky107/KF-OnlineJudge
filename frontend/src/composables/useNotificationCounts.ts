import { readonly, ref, watch } from 'vue'
import { unreadNotifications, type NotificationCounts } from '../api/notifications'
import { useSession } from './useSession'

const { user } = useSession()
const counts = ref<NotificationCounts>()
let request: AbortController | undefined

watch(
  () => user.value?.id,
  () => {
    request?.abort()
    counts.value = undefined
  },
  { flush: 'sync' },
)

async function refresh() {
  if (!user.value) return
  request?.abort()
  const pending = new AbortController()
  request = pending
  try {
    const unread = await unreadNotifications(pending.signal)
    if (!pending.signal.aborted) counts.value = unread
  } catch {
    // Keep the last confirmed count until the next refresh.
  } finally {
    if (request === pending) request = undefined
  }
}

export function useNotificationCounts() {
  return { counts: readonly(counts), refresh }
}
