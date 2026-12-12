<script setup lang="ts">
import { t } from '../i18n'
import { onBeforeUnmount } from 'vue'
import type { Middleware } from 'openapi-fetch'
import { api } from '../api/client'
import { discussionContestMessage } from '../api/errorMessages'
import DiscussionBoard from '../components/DiscussionBoard.vue'
import DiscussionThread from '../components/DiscussionThread.vue'
import PageHeading from '../components/PageHeading.vue'
import { useContestAgentAccess } from '../composables/useContestAgentAccess'
import { useSession } from '../composables/useSession'

defineProps<{
  id?: string
  problem?: string
  problemCode?: string
  problemTitle?: string
  embedded?: boolean
  boardKind?: 'solution' | 'discussion'
}>()

const { user } = useSession()
const { blocked, checking, recheck } = useContestAgentAccess('discussion')
const contestAccess: Middleware = {
  onResponse({ schemaPath, response }) {
    if (response.status === 403 && schemaPath.startsWith('/api/v1/discussions')) void recheck()
  },
}
api.use(contestAccess)
onBeforeUnmount(() => api.eject(contestAccess))
</script>

<template>
  <template v-if="blocked || checking">
    <PageHeading v-if="!embedded" :title="id ? t('讨论详情') : t('讨论社区')" />
    <p role="status">{{ blocked ? t(discussionContestMessage) : t('正在确认参赛状态…') }}</p>
  </template>
  <DiscussionThread v-else-if="id" :id="id" :key="user?.id" />
  <slot v-else-if="$slots.warning" name="warning" />
  <DiscussionBoard
    v-else
    :key="user?.id"
    :problem="problem"
    :board-kind="boardKind"
    :problem-code="problemCode"
    :problem-title="problemTitle"
    :embedded="embedded"
  />
</template>
