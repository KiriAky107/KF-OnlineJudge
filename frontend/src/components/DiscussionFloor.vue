<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { ref, watch } from 'vue'
import { ArrowDown, ArrowUp } from '@element-plus/icons-vue'
import {
  createComment,
  listComments,
  type CommentsPage,
  type DiscussionComment,
  type DiscussionSort,
} from '../api/community'
import { errorText } from '../api/transport'
import { useSession } from '../composables/useSession'
import DiscussionCommentEntry from './DiscussionCommentEntry.vue'
import DiscussionEditor from './DiscussionEditor.vue'
import DiscussionPager from './DiscussionPager.vue'

const props = defineProps<{
  postId: string
  moderator: boolean
  floor: DiscussionComment
  sort: DiscussionSort
}>()
const emit = defineEmits<{ updated: [item: DiscussionComment]; hidden: []; recount: [] }>()
const { user } = useSession()
const expanded = ref(false)
const target = ref<DiscussionComment>()
const replies = ref<CommentsPage>()
const offset = ref(0)
const reload = ref(0)
const error = useFeedback()

watch([expanded, offset, reload, () => props.sort], async ([open, start, , order], _, cleanup) => {
  const request = new AbortController()
  cleanup(() => request.abort())
  replies.value = undefined
  error.value = ''
  if (!open) return
  try {
    const data = await listComments(props.postId, start, request.signal, props.floor.id, order)
    if (!request.signal.aborted) replies.value = data
  } catch (cause) {
    if (!request.signal.aborted) error.value = () => errorText(cause)
  }
})

function updateReply(index: number, item: DiscussionComment) {
  const items = replies.value!.items
  const liked = items[index]?.like_count !== item.like_count
  items[index] = item
  if (liked) {
    if (props.sort === 'likes') reload.value++
    emit('recount')
  }
}

function toggle() {
  expanded.value = !expanded.value
  target.value = undefined
  offset.value = 0
}
async function reply(_title: string, body: string, key: string, signal: AbortSignal) {
  await createComment(
    props.postId,
    { body, idempotency_key: key, reply_to_id: target.value!.id },
    signal,
  )
  if (!signal.aborted) {
    target.value = undefined
    offset.value = 0
    expanded.value = true
    reload.value++
    emit('recount')
  }
}
function hiddenReply() {
  if (replies.value?.items.length === 1) {
    if (offset.value) offset.value -= 20
    else if (props.floor.reply_count === 1) expanded.value = false
  }
  target.value = undefined
  reload.value++
  emit('recount')
}
</script>
<template>
  <article class="comment-floor">
    <DiscussionCommentEntry
      :moderator="moderator"
      :post-id="postId"
      :item="floor"
      @reply="target = floor"
      @updated="emit('updated', $event)"
      @hidden="emit('hidden')"
    >
      <el-button
        v-if="floor.reply_count"
        text
        size="small"
        :icon="expanded ? ArrowUp : ArrowDown"
        :aria-expanded="expanded"
        :aria-label="t('{0} {1} 条回复', expanded ? t('收起') : t('展开'), floor.reply_count)"
        @click="toggle"
      >
        {{ t('{0} 条回复', floor.reply_count) }}
      </el-button>
    </DiscussionCommentEntry>
    <section v-if="expanded || target" class="floor-replies" :aria-label="t('楼内回复')">
      <template v-if="expanded">
        <h3>{{ t('楼内回复') }}</h3>
        <p v-if="error" role="alert">
          {{ error }} <el-button link @click="reload++">{{ t('重试') }}</el-button>
        </p>
        <p v-else-if="!replies" role="status">{{ t('正在加载回复…') }}</p>
        <template v-else>
          <DiscussionCommentEntry
            v-for="(item, index) in replies.items"
            :key="item.id"
            :moderator="moderator"
            :post-id="postId"
            :item="item"
            @reply="target = item"
            @updated="updateReply(index, $event)"
            @hidden="hiddenReply"
          />
          <DiscussionPager :offset="offset" :next="replies.next_offset" @change="offset = $event" />
        </template>
      </template>
      <DiscussionEditor
        v-if="target && user"
        :key="target.id"
        :creation-scope="JSON.stringify([user.id, postId, target.id])"
        :body-label="t('回复 @') + (target.author_nickname ?? target.author_name)"
        :save="reply"
        :submit-label="t('发布回复')"
        cancelable
        @cancel="target = undefined"
      />
    </section>
  </article>
</template>
<style scoped>
.comment-floor {
  padding-block: 18px;
  border-top: 1px solid var(--line);
}
.floor-replies {
  display: grid;
  gap: 14px;
  margin: 12px 0 0 clamp(12px, 4vw, 44px);
  padding: 14px 16px;
  background: var(--surface-soft);
  border-inline-start: 3px solid var(--accent-border);
  border-radius: 0 8px 8px 0;
}
.floor-replies h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 650;
  color: var(--secondary-ink);
}
</style>
