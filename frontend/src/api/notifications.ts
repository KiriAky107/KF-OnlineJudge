import type { components } from './generated/schema'
import { api } from './client'
import { assertResponse, csrfHeaders, unwrap } from './transport'

export type Notification = components['schemas']['NotificationItem']
export type NotificationCategory = Notification['category']
export type NotificationCounts = components['schemas']['NotificationUnread']

export async function unreadNotifications(signal: AbortSignal) {
  return unwrap(await api.GET('/api/v1/notifications/unread', { signal }))
}

export async function listNotifications(
  category: NotificationCategory,
  offset: number,
  signal: AbortSignal,
) {
  return unwrap(
    await api.GET('/api/v1/notifications', { params: { query: { category, offset } }, signal }),
  )
}

export async function markNotificationRead(id: string) {
  assertResponse(
    await api.PUT('/api/v1/notifications/{notification_id}/read', {
      params: { path: { notification_id: id } },
      headers: csrfHeaders(),
    }),
  )
}

export async function markCategoryRead(category: NotificationCategory) {
  assertResponse(
    await api.PUT('/api/v1/notifications/read', {
      params: { query: { category } },
      headers: csrfHeaders(),
    }),
  )
}
