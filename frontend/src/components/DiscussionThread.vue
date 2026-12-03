<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import AccountName from '../components/AccountName.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowLeft, EditPen, Hide } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'
import {
  createComment,
  editDiscussion,
  fetchDiscussion,
  problemDiscussions,
  hideDiscussion,
  kindNames,
  listComments,
  type Discussion,
  type CommentsPage,
} from '../api/community'
import { errorText } from '../api/transport'
import DiscussionEditor from './DiscussionEditor.vue'
import DiscussionFloor from './DiscussionFloor.vue'
import DiscussionPager from './DiscussionPager.vue'
import PageHeading from './PageHeading.vue'
import PanelCard from './PanelCard.vue'
import StatementMarkdown from './StatementMarkdown.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

const router = useRouter()
const { id, embedded } = defineProps<{ id: string; embedded?: boolean }>()
const emit = defineEmits<{ back: [] }>()
const { user } = useSession()
const moderator = computed(() => post.value?.can_moderate === true)
const post = ref<Discussion>()
const page = ref<CommentsPage>()
const offset = ref(0)
const reloadPost = ref(0)
const reloadComments = ref(0)
const postError = useFeedback()
const commentsError = useFeedback()
const editingPost = ref<Discussion>()
const moderating = ref(false)
const scope = new AbortController()
onBeforeUnmount(() => scope.abort())

watch(
  [reloadPost, () => user.value?.id],
  async (_value, _previous, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    postError.value = ''
    try {
      const data = await fetchDiscussion(id, request.signal)
      if (!request.signal.aborted) post.value = data
    } catch (cause) {
      if (!request.signal.aborted) {
        post.value = undefined
        postError.value = () => errorText(cause)
      }
    }
  },
  { immediate: true },
)

watch(
  [() => post.value?.id, offset, () => user.value?.id, reloadComments],
  async ([topicId, start, viewer], previous, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    if (topicId !== previous[0] || start !== previous[1] || viewer !== previous[2])
      page.value = undefined
    commentsError.value = ''
    if (!topicId) return
    try {
      const data = await listComments(topicId, start, request.signal)
      if (!request.signal.aborted) page.value = data
    } catch (cause) {
      if (!request.signal.aborted) commentsError.value = () => errorText(cause)
    }
  },
  { immediate: true },
)
watch(
  () => user.value?.id,
  () => {
    editingPost.value = undefined
  },
)

async function updatePost(title: string, body: string, _key: string, signal: AbortSignal) {
  const original = editingPost.value
  if (!original) return
  const updated = await editDiscussion(id, { title, body, revision: original.revision }, signal)
  if (!signal.aborted) {
    post.value = { ...updated, can_moderate: original.can_moderate }
    editingPost.value = undefined
  }
}
function reloadAfterComment() {
  reloadPost.value++
  reloadComments.value++
}
async function reply(_title: string, body: string, key: string, signal: AbortSignal) {
  await createComment(id, { body, idempotency_key: key }, signal)
  if (!signal.aborted) {
    offset.value = 0
    reloadAfterComment()
  }
}
function hiddenFloor() {
  if (page.value?.items.length === 1 && offset.value) offset.value -= 20
  reloadAfterComment()
}
async function hide() {
  if (!moderator.value || moderating.value) return
  const owner = user.value?.id
  moderating.value = true
  try {
    await hideDiscussion(id, scope.signal)
    if (!scope.signal.aborted && owner === user.value?.id) {
      if (embedded) emit('back')
      else if (post.value)
        await router.replace(
          problemDiscussions(
            post.value.problem_version_id,
            post.value.problem_code,
            post.value.problem_title,
          ),
        )
    }
  } catch (cause) {
    if (!scope.signal.aborted && owner === user.value?.id) showActionError(cause)
  } finally {
    moderating.value = false
  }
}
</script>
<template>
  <nav v-if="embedded" class="breadcrumbs" :aria-label="t('返回')">
    <el-button link type="primary" :icon="ArrowLeft" @click="emit('back')">{{
      t('返回本题帖子')
    }}</el-button>
  </nav>
  <nav v-else class="breadcrumbs" :aria-label="t('返回')">
    <RouterLink to="/discussions">{{ t('讨论社区') }}</RouterLink>
    <template v-if="post"
      ><span>/</span
      ><RouterLink
        :to="problemDiscussions(post.problem_version_id, post.problem_code, post.problem_title)"
        >{{ t('本题帖子') }}</RouterLink
      ></template
    >
  </nav>
  <p v-if="postError" role="alert">
    {{ postError }} <el-button size="small" @click="reloadPost++">{{ t('重试') }}</el-button>
  </p>
  <p v-else-if="!post" role="status">{{ t('正在加载帖子…') }}</p>
  <template v-else>
    <PageHeading v-if="!embedded" :title="post.title"
      ><el-tag effect="plain">{{ kindNames[post.kind] }}</el-tag></PageHeading
    >
    <div class="stack">
      <PanelCard class="thread-post" :title="embedded ? post.title : t('正文')" icon="reading">
        <template #actions>
          <el-tag v-if="embedded" size="small" effect="plain">{{ kindNames[post.kind] }}</el-tag>
          <el-button
            v-if="user?.id === post.author_id && !editingPost"
            size="small"
            text
            :icon="EditPen"
            @click="editingPost = post"
            >{{ t('编辑帖子') }}</el-button
          >
          <el-popconfirm
            v-if="moderator"
            :title="t('隐藏这篇帖子及其评论？')"
            :confirm-button-text="t('隐藏')"
            :cancel-button-text="t('取消')"
            @confirm="hide()"
            ><template #reference
              ><el-button size="small" text :icon="Hide" :disabled="moderating">{{
                t('隐藏帖子')
              }}</el-button></template
            ></el-popconfirm
          >
        </template>
        <div class="detail-meta">
          <RouterLink :to="'/users/' + post.author_name"
            ><AccountAvatar
              :username="post.author_name"
              :nickname="post.author_nickname"
              :avatar-id="post.avatar_id" />
            <AccountName :username="post.author_name" :nickname="post.author_nickname"
          /></RouterLink>
          <time :datetime="post.created_at">{{ displayTime(post.created_at) }}</time>
          <span v-if="post.revision > 1">{{ t('编辑于 {0}', displayTime(post.updated_at)) }}</span>
          <RouterLink class="text-link" :to="'/problems/' + post.problem_version_id"
            >{{ post.problem_code }} · {{ post.problem_title }}</RouterLink
          >
        </div>
        <DiscussionEditor
          v-if="editingPost"
          :initial-title="editingPost.title"
          :initial-body="editingPost.body"
          :save="updatePost"
          :submit-label="t('保存帖子')"
          cancelable
          @cancel="editingPost = undefined"
        />
        <StatementMarkdown v-else :source="post.body" />
      </PanelCard>
      <PanelCard :title="t('评论区')" icon="discussions">
        <DiscussionEditor
          v-if="user"
          :key="user.id"
          :creation-scope="JSON.stringify([user.id, id])"
          :save="reply"
          :submit-label="t('发表评论')"
        />
        <LoginPrompt v-else>{{ t('登录后发表评论') }}</LoginPrompt>
        <h3 class="comments-heading">
          {{ t('全部评论') }} <span>{{ post.comment_count }}</span>
        </h3>
        <p v-if="commentsError" role="alert">
          {{ commentsError }}
          <el-button size="small" @click="reloadComments++">{{ t('重试') }}</el-button>
        </p>
        <p v-else-if="!page" role="status">{{ t('正在加载评论…') }}</p>
        <template v-else>
          <DiscussionFloor
            v-for="(item, index) in page.items"
            :key="item.id"
            :moderator="moderator"
            :post-id="id"
            :floor="item"
            @updated="page.items[index] = $event"
            @hidden="hiddenFloor"
            @recount="reloadAfterComment"
          />
          <p v-if="!page.items.length" class="muted">{{ t('暂无评论。') }}</p>
          <DiscussionPager :offset="offset" :next="page.next_offset" @change="offset = $event" />
        </template>
      </PanelCard>
    </div>
  </template>
</template>
<style scoped>
.thread-post :deep(.panel-heading) {
  flex-wrap: wrap;
  overflow-wrap: anywhere;
}
.detail-meta {
  flex-wrap: wrap;
  margin-bottom: 12px;
  overflow-wrap: anywhere;
}
.comments-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 24px 0 0;
  font-size: 16px;
  color: var(--strong-ink);
}
.comments-heading span {
  padding: 2px 8px;
  border-radius: 10px;
  background: var(--accent-bg);
  color: var(--accent-ink);
  font-size: 12px;
}
</style>
