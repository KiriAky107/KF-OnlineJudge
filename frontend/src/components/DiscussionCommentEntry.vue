<script setup lang="ts">
import { ref } from 'vue'
import { editComment, hideComment, setCommentLike, type DiscussionComment } from '../api/community'
import { useDiscussionSubmit } from '../composables/useDiscussionSubmit'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'
import DiscussionEditor from './DiscussionEditor.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{ postId: string; item: DiscussionComment }>()
const emit = defineEmits<{ updated: [item: DiscussionComment]; reply: []; hidden: [] }>()
const { user } = useSession()
const { send, busy, error } = useDiscussionSubmit()
const editing = ref<DiscussionComment>()

function like() {
  return send(undefined, [], async (_, signal) => {
    const updated = await setCommentLike(props.postId, props.item.id, !props.item.liked, signal)
    if (!signal.aborted) emit('updated', updated)
  })
}
function hide() {
  return send(undefined, [], async (_, signal) => {
    await hideComment(props.postId, props.item.id, signal)
    if (!signal.aborted) emit('hidden')
  })
}
async function save(_title: string, body: string, _key: string, signal: AbortSignal) {
  const original = editing.value!
  const updated = await editComment(
    props.postId,
    original.id,
    { body, revision: original.revision },
    signal,
  )
  if (!signal.aborted) {
    editing.value = undefined
    emit('updated', updated)
  }
}
</script>
<template>
  <div class="comment-entry">
    <span class="avatar comment-avatar" aria-hidden="true">{{
      item.author_name[0]?.toUpperCase()
    }}</span>
    <div class="comment-main">
      <header class="comment-byline">
        <RouterLink :to="'/users/' + item.author_name">{{ item.author_name }}</RouterLink>
        <span v-if="item.reply_to_name"
          >回复
          <RouterLink :to="'/users/' + item.reply_to_name"
            >@{{ item.reply_to_name }}</RouterLink
          ></span
        >
        <time :datetime="item.created_at">{{ displayTime(item.created_at) }}</time>
        <span v-if="item.revision > 1">已编辑</span>
      </header>
      <DiscussionEditor
        v-if="editing"
        :initial-body="editing.body"
        :save="save"
        submit-label="保存评论"
        cancelable
        @cancel="editing = undefined"
      />
      <p v-else class="comment-text">{{ item.body }}</p>
      <div class="comment-actions">
        <el-button
          link
          :type="item.liked ? 'primary' : 'default'"
          :aria-pressed="item.liked"
          :disabled="!user || busy"
          @click="like"
          >{{ item.liked ? '已赞' : '点赞' }} {{ item.like_count }}</el-button
        >
        <el-button v-if="user" link @click="emit('reply')"><UiIcon name="chat" />回复</el-button>
        <slot />
        <el-button v-if="user?.id === item.author_id && !editing" link @click="editing = item"
          >编辑评论</el-button
        >
        <el-popconfirm
          v-if="user?.capabilities?.problem_maintenance"
          :title="item.reply_count ? '隐藏这条主评及其楼内回复？' : '隐藏这条评论？'"
          confirm-button-text="隐藏"
          cancel-button-text="取消"
          @confirm="hide"
        >
          <template #reference><el-button link :disabled="busy">隐藏评论</el-button></template>
        </el-popconfirm>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
    </div>
  </div>
</template>
<style scoped>
.comment-entry {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.comment-avatar {
  flex: none;
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.comment-main {
  flex: 1;
  min-width: 0;
}
.comment-byline,
.comment-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
}
.comment-byline {
  font-size: 13px;
  color: var(--secondary-ink);
  overflow-wrap: anywhere;
}
.comment-byline > a {
  color: var(--strong-ink);
  font-weight: 650;
}
.comment-byline span a {
  color: var(--accent-ink);
}
.comment-byline time {
  font-size: 12px;
}
.comment-text {
  margin: 8px 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.65;
}
.comment-actions :deep(.el-button) {
  margin: 0;
  font-size: 13px;
}
</style>
