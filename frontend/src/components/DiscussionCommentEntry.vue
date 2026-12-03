<script setup lang="ts">
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import AccountName from '../components/AccountName.vue'
import { ref } from 'vue'
import { ChatLineRound, EditPen, Hide } from '@element-plus/icons-vue'
import { editComment, hideComment, setCommentLike, type DiscussionComment } from '../api/community'
import { useDiscussionSubmit } from '../composables/useDiscussionSubmit'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'
import DiscussionEditor from './DiscussionEditor.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{ postId: string; moderator: boolean; item: DiscussionComment }>()
const emit = defineEmits<{ updated: [item: DiscussionComment]; reply: []; hidden: [] }>()
const { user } = useSession()
const { send, busy } = useDiscussionSubmit()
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
    <AccountAvatar
      class="comment-avatar"
      :username="item.author_name"
      :nickname="item.author_nickname"
      :avatar-id="item.avatar_id"
    />
    <div class="comment-main">
      <header class="comment-byline">
        <RouterLink :to="'/users/' + item.author_name"
          ><AccountName :username="item.author_name" :nickname="item.author_nickname"
        /></RouterLink>
        <span v-if="item.reply_to_name"
          >{{ t('回复') }}
          <RouterLink :to="'/users/' + item.reply_to_name"
            >@{{ item.reply_to_nickname ?? item.reply_to_name }}</RouterLink
          ></span
        >
        <time :datetime="item.created_at">{{ displayTime(item.created_at) }}</time>
        <span v-if="item.revision > 1">{{ t('已编辑') }}</span>
      </header>
      <DiscussionEditor
        v-if="editing"
        :initial-body="editing.body"
        :save="save"
        :submit-label="t('保存评论')"
        cancelable
        @cancel="editing = undefined"
      />
      <p v-else class="comment-text">{{ item.body }}</p>
      <div class="comment-actions">
        <button
          type="button"
          class="comment-like"
          :aria-label="
            t(
              '给 {0} 的{1}点赞，当前 {2} 个赞',
              item.author_nickname ?? item.author_name,
              item.reply_to_name ? t('回复') : t('评论'),
              item.like_count,
            )
          "
          :aria-pressed="item.liked"
          :title="!user ? t('登录后点赞') : item.liked ? t('取消点赞') : t('点赞')"
          :disabled="!user || busy"
          @click="like"
        >
          <UiIcon :name="item.liked ? 'heart-filled' : 'heart'" />{{ item.like_count }}
        </button>
        <el-button v-if="user" text size="small" :icon="ChatLineRound" @click="emit('reply')">{{
          t('回复')
        }}</el-button>
        <slot />
        <el-button
          v-if="user?.id === item.author_id && !editing"
          text
          size="small"
          :icon="EditPen"
          :title="t('编辑评论')"
          :aria-label="t('编辑评论')"
          @click="editing = item"
        />
        <el-popconfirm
          v-if="moderator"
          :title="item.reply_count ? t('隐藏这条主评及其楼内回复？') : t('隐藏这条评论？')"
          :confirm-button-text="t('隐藏')"
          :cancel-button-text="t('取消')"
          @confirm="hide"
        >
          <template #reference
            ><el-button
              text
              size="small"
              :icon="Hide"
              :title="t('隐藏评论')"
              :aria-label="t('隐藏评论')"
              :disabled="busy"
          /></template>
        </el-popconfirm>
      </div>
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
.comment-actions {
  gap: 3px;
}
.comment-actions :deep(.el-button) {
  margin: 0;
  min-height: 28px;
  padding-inline: 7px;
}
.comment-like {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 28px;
  min-width: 44px;
  padding: 2px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--surface);
  color: var(--secondary-ink);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.comment-like .el-icon {
  font-size: 16px;
}
.comment-like[aria-pressed='true'],
.comment-like:hover:enabled {
  background: var(--danger-soft);
  color: var(--danger-ink);
}
.comment-like:hover:enabled {
  border-color: currentColor;
}
.comment-like:focus-visible {
  outline: 2px solid var(--accent-ink);
  outline-offset: 2px;
}
.comment-like:disabled {
  opacity: 0.55;
}
</style>
