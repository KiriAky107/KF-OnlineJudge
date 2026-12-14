<script setup lang="ts">
import RequestState from '../components/RequestState.vue'
import { computed, ref, watch } from 'vue'
import {
  listNotifications,
  markCategoryRead,
  markNotificationRead,
  type Notification,
  type NotificationCategory,
} from '../api/notifications'
import { errorText } from '../api/transport'
import DiscussionPager from '../components/DiscussionPager.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import UiIcon from '../components/UiIcon.vue'
import { useNotificationCounts } from '../composables/useNotificationCounts'
import { useSession } from '../composables/useSession'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import type { Message } from '../i18n/messages'
import { notificationCategories } from '../lib/notificationCategories'
import { displayTime } from '../lib/presentation'

const props = defineProps<{ category: NotificationCategory }>()
const { user } = useSession()
const { counts, refresh } = useNotificationCounts()
const offset = ref(0)
const reload = ref(0)
const page = ref<Awaited<ReturnType<typeof listNotifications>>>()
const loadError = useFeedback()
const writeError = useFeedback()
const saving = ref(false)
const categoryUnread = computed(
  () => counts.value?.[props.category] || page.value?.items.some((item) => !item.read_at),
)
const actionLabels: Partial<Record<NotificationCategory, Message>> = {
  comment: '{0} 评论了你的帖子',
  reply: '{0} 回复了你的评论',
  like: '{0} 赞了你的评论',
}

function summary(item: Notification) {
  const label = actionLabels[item.category]
  return label && item.actor_name ? t(label, item.actor_name) : item.actor_name
}

watch(
  () => props.category,
  () => {
    offset.value = 0
    writeError.value = ''
  },
  { flush: 'sync' },
)

watch(
  [() => props.category, offset, reload, () => user.value?.id],
  async ([category, start, , owner], previous, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    if (category !== previous[0] || start !== previous[1] || owner !== previous[3])
      page.value = undefined
    loadError.value = ''
    if (!owner) return
    try {
      const data = await listNotifications(category, start, request.signal)
      if (!request.signal.aborted) page.value = data
    } catch (cause) {
      if (!request.signal.aborted) loadError.value = () => errorText(cause)
    }
  },
  { immediate: true },
)

async function markRead(id?: string) {
  const owner = user.value?.id
  const category = props.category
  saving.value = true
  writeError.value = ''
  try {
    if (id) await markNotificationRead(id)
    else await markCategoryRead(category)
    if (owner === user.value?.id) {
      reload.value++
      await refresh()
    }
  } catch (cause) {
    if (owner === user.value?.id && category === props.category)
      writeError.value = () => errorText(cause)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="stack notification-inbox">
    <PageHeading :title="t('通知中心')" />
    <nav class="inbox-categories" :aria-label="t('通知分类')">
      <RouterLink
        v-for="tab in notificationCategories"
        :key="tab.id"
        :to="{ name: 'notifications', params: { category: tab.id } }"
      >
        <UiIcon :name="tab.icon" />{{ t(tab.label) }}
      </RouterLink>
    </nav>
    <PanelCard
      :title="t(notificationCategories.find((tab) => tab.id === category)!.label)"
      icon="bell"
    >
      <template #actions>
        <el-button size="small" :disabled="!categoryUnread || saving" @click="markRead()">{{
          t('全部标为已读')
        }}</el-button>
      </template>
      <p v-if="writeError" role="alert">{{ writeError }}</p>
      <RequestState v-if="loadError" kind="error" :message="loadError" :retry="() => reload++" />
      <RequestState v-else-if="!page" kind="loading" :message="t('正在加载通知…')" />
      <template v-if="page">
        <el-empty v-if="!page.items.length" :description="t('暂无通知')" />
        <ul v-else class="inbox-items">
          <li v-for="item in page.items" :key="item.id" class="inbox-item">
            <div class="inbox-copy">
              <RouterLink v-if="item.post_id" :to="'/discussions/' + item.post_id">{{
                item.title
              }}</RouterLink>
              <strong v-else>{{ item.title ?? t('帖子暂不可访问') }}</strong>
              <div class="inbox-meta">
                <span v-if="summary(item)">{{ summary(item) }}</span>
                <time :datetime="item.created_at">{{ displayTime(item.created_at) }}</time>
              </div>
            </div>
            <div v-if="!item.read_at" class="inbox-actions">
              <span class="inbox-unread">{{ t('未读') }}</span>
              <el-button size="small" text :disabled="saving" @click="markRead(item.id)">{{
                t('标为已读')
              }}</el-button>
            </div>
          </li>
        </ul>
        <DiscussionPager :offset="offset" :next="page.next_offset" @change="offset = $event" />
      </template>
    </PanelCard>
  </div>
</template>

<style scoped>
.notification-inbox :deep(.panel-heading) {
  flex-wrap: wrap;
}
.inbox-categories,
.inbox-categories a,
.inbox-actions,
.inbox-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.inbox-categories a {
  padding: 8px 11px;
  border-radius: 7px;
  color: var(--secondary-ink);
}
.inbox-categories a:hover,
.inbox-categories a[aria-current='page'] {
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.inbox-items {
  padding: 0;
  margin: 0;
  list-style: none;
}
.inbox-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding-block: 13px;
}
.inbox-item + .inbox-item {
  border-top: 1px solid var(--line);
}
.inbox-copy {
  flex: 1 1 14rem;
  min-width: 0;
  overflow-wrap: anywhere;
}
.inbox-copy > a {
  color: var(--accent-ink);
  font-weight: 650;
}
.inbox-copy > a:hover {
  text-decoration: underline;
}
.inbox-meta {
  margin-top: 4px;
  color: var(--secondary-ink);
  font-size: 0.8rem;
}
.inbox-unread {
  color: var(--accent-ink);
  background: var(--accent-bg);
  border-radius: 99px;
  padding: 2px 8px;
  font-size: 0.75rem;
}
</style>
