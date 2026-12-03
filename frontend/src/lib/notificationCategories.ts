import type { NotificationCategory } from '../api/notifications'
import type { Message } from '../i18n/messages'

export const notificationCategories = [
  { id: 'comment', label: '评论我的', icon: 'discussions' },
  { id: 'reply', label: '回复我的', icon: 'chat' },
  { id: 'like', label: '收到的赞', icon: 'heart' },
  { id: 'system', label: '系统通知', icon: 'bell' },
  { id: 'message', label: '我的消息', icon: 'document' },
] as const satisfies ReadonlyArray<{ id: NotificationCategory; label: Message; icon: string }>
