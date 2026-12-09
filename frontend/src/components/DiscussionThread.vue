<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import AccountName from '../components/AccountName.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowLeft, EditPen, Hide } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import {
  createComment,
  discussionFilterQuery,
  discussionFilters,
  discussionImageSrc,
  editDiscussion,
  fetchDiscussion,
  problemDiscussions,
  hideDiscussion,
  kindNames,
  listComments,
  type Discussion,
  type CommentsPage,
  type DiscussionComment,
  type DiscussionSort,
} from '../api/community'
import { errorText } from '../api/transport'
import DiscussionEditor from './DiscussionEditor.vue'
import DiscussionBoardFilters from './DiscussionBoardFilters.vue'
import DiscussionFloor from './DiscussionFloor.vue'
import DiscussionPager from './DiscussionPager.vue'
import DiscussionProblemLink from './DiscussionProblemLink.vue'
import DiscussionTag from './DiscussionTag.vue'
import PanelCard from './PanelCard.vue'
import StatementMarkdown from './StatementMarkdown.vue'
import DiscussionSortButtons from './DiscussionSortButtons.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

const router = useRouter()
const route = useRoute()
type BoardFilters = ReturnType<typeof discussionFilters>
const {
  id,
  embedded,
  boardFilters = undefined,
} = defineProps<{
  id: string
  embedded?: boolean
  boardFilters?: BoardFilters
}>()
const emit = defineEmits<{ back: [filters?: BoardFilters]; filterTag: [tag: string] }>()
const filters = computed(() => boardFilters ?? discussionFilters(route.query))
function browse(change: Partial<BoardFilters>) {
  const next = { ...filters.value, ...change }
  if (embedded) emit('back', next)
  else
    void router.push({
      path: '/discussions',
      query: { ...route.query, ...discussionFilterQuery(next) },
    })
}
function browseTag(tag: string) {
  if (embedded) emit('filterTag', tag)
  else browse({ tag, mine: false })
}
const { user } = useSession()
const moderator = computed(() => post.value?.can_moderate === true)
const post = ref<Discussion>()
const page = ref<CommentsPage>()
const offset = ref(0)
const commentSort = ref<DiscussionSort>('latest')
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
  [() => post.value?.id, offset, () => user.value?.id, commentSort, reloadComments],
  async ([topicId, start, viewer, order], previous, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    if (
      topicId !== previous[0] ||
      start !== previous[1] ||
      viewer !== previous[2] ||
      order !== previous[3]
    )
      page.value = undefined
    commentsError.value = ''
    if (!topicId) return
    try {
      const data = await listComments(topicId, start, request.signal, undefined, order)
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

async function updatePost(
  title: string,
  body: string,
  _key: string,
  signal: AbortSignal,
  tags: string[],
) {
  const original = editingPost.value
  if (!original) return
  const updated = await editDiscussion(
    id,
    { title, body, tags, revision: original.revision },
    signal,
  )
  if (!signal.aborted) {
    post.value = { ...updated, can_moderate: original.can_moderate }
    editingPost.value = undefined
  }
}
function reloadAfterComment() {
  reloadPost.value++
  reloadComments.value++
}
function setCommentSort(order: DiscussionSort) {
  offset.value = 0
  commentSort.value = order
}
function updateFloor(index: number, item: DiscussionComment) {
  const items = page.value!.items
  const liked = items[index]?.like_count !== item.like_count
  items[index] = item
  if (liked) {
    reloadPost.value++
    if (commentSort.value === 'likes') reloadComments.value++
  }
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
      else if (post.value?.problem_version_id)
        await router.replace(
          problemDiscussions(
            post.value.problem_version_id,
            post.value.problem_code ?? '',
            post.value.problem_title ?? '',
          ),
        )
      else await router.replace('/discussions')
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
    <RouterLink :to="{ path: '/discussions', query: discussionFilterQuery(filters) }">{{
      t('讨论社区')
    }}</RouterLink>
    <template v-if="post?.problem_version_id"
      ><span>/</span
      ><RouterLink
        :to="{
          path: '/discussions',
          query: {
            ...problemDiscussions(
              post.problem_version_id,
              post.problem_code ?? '',
              post.problem_title ?? '',
            ).query,
            ...discussionFilterQuery(filters),
          },
        }"
        >{{ t('本题帖子') }}</RouterLink
      ></template
    >
  </nav>
  <p v-if="postError" role="alert">
    {{ postError }} <el-button size="small" @click="reloadPost++">{{ t('重试') }}</el-button>
  </p>
  <p v-else-if="!post" role="status">{{ t('正在加载帖子…') }}</p>
  <template v-else>
    <header class="thread-heading">
      <component :is="embedded ? 'h2' : 'h1'">{{ post.title }}</component>
      <DiscussionProblemLink v-if="post.problem_version_id" :version-id="post.problem_version_id" />
      <el-tag effect="plain">{{ kindNames[post.kind] }}</el-tag>
    </header>
    <div class="stack">
      <nav class="thread-filters" :aria-label="t('浏览帖子')">
        <DiscussionBoardFilters
          :kind="filters.kind"
          :sort="filters.sort"
          @update:kind="browse({ kind: $event })"
          @update:sort="browse({ sort: $event })"
        />
      </nav>
      <PanelCard class="thread-post roomy-panel" :title="t('正文')" icon="reading">
        <template #actions>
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
          <RouterLink :to="'/users/' + encodeURIComponent(post.author_name)"
            ><AccountAvatar
              :username="post.author_name"
              :nickname="post.author_nickname"
              :avatar-id="post.avatar_id" />
            <AccountName disabled :username="post.author_name" :nickname="post.author_nickname"
          /></RouterLink>
          <time :datetime="post.created_at">{{ displayTime(post.created_at) }}</time>
          <span v-if="post.revision > 1">{{ t('编辑于 {0}', displayTime(post.updated_at)) }}</span>
          <span v-if="post.problem_version_id"
            >{{ post.problem_code }} · {{ post.problem_title }}</span
          >
        </div>
        <div v-if="!editingPost && post.tags.length" class="thread-tags">
          <DiscussionTag v-for="tag in post.tags" :key="tag" :tag="tag" @click="browseTag(tag)" />
        </div>
        <DiscussionEditor
          v-if="editingPost"
          :initial-title="editingPost.title"
          :initial-body="editingPost.body"
          :initial-tags="editingPost.tags"
          :save="updatePost"
          :submit-label="t('保存帖子')"
          cancelable
          @cancel="editingPost = undefined"
        />
        <StatementMarkdown
          v-else
          :source="post.body"
          :image-source="discussionImageSrc"
          highlight-code
        />
      </PanelCard>
      <PanelCard class="roomy-panel" :title="t('评论区')" icon="discussions">
        <DiscussionEditor
          v-if="user"
          :key="user.id"
          :creation-scope="JSON.stringify([user.id, id])"
          :save="reply"
          :submit-label="t('发表评论')"
        />
        <LoginPrompt v-else>{{ t('登录后发表评论') }}</LoginPrompt>
        <div class="comments-heading">
          <el-button plain @click="setCommentSort('latest')"
            >{{ t('全部评论') }}
            <span class="comment-count">{{ post.comment_count }}</span></el-button
          >
          <DiscussionSortButtons
            :model-value="commentSort"
            :label="t('评论排序')"
            @update:model-value="setCommentSort"
          />
        </div>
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
            :sort="commentSort"
            @updated="updateFloor(index, $event)"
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
.thread-heading {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-block-end: 24px;
  overflow-wrap: anywhere;
}
.thread-heading :is(h1, h2) {
  margin: 0;
  color: var(--strong-ink);
  letter-spacing: -0.025em;
}
.thread-heading h1 {
  font-size: clamp(1.6rem, 2.4vw, 2.2rem);
}
.thread-post :deep(.panel-heading) {
  overflow-wrap: anywhere;
}
.detail-meta {
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-bottom: 16px;
  overflow-wrap: anywhere;
}
.thread-filters,
.thread-tags,
.comments-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
}
.thread-tags {
  margin-bottom: 16px;
}
.comments-heading {
  margin: 28px 0 16px;
}
.comment-count {
  margin-inline-start: 0.4rem;
  padding: 2px 8px;
  border-radius: 10px;
  background: var(--accent-bg);
  color: var(--accent-ink);
  font-size: 12px;
}
</style>
