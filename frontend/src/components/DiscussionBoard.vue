<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import LoginPrompt from '../components/LoginPrompt.vue'
import AccountName from '../components/AccountName.vue'
import { computed, ref, watch } from 'vue'
import { EditPen, Search } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import {
  problemDiscussions,
  discussionFilterQuery,
  discussionFilters,
  discussionTagName,
  kindNames,
  listDiscussions,
  type DiscussionKind,
  type DiscussionSort,
} from '../api/community'
import type { components } from '../api/generated/schema'
import { api } from '../api/client'
import { errorText, unwrap } from '../api/transport'
import { useDiscussionTags } from '../composables/useDiscussionTags'
import DiscussionSortButtons from './DiscussionSortButtons.vue'
import DiscussionBoardFilters from './DiscussionBoardFilters.vue'
import DiscussionPager from './DiscussionPager.vue'
import DiscussionProblemLink from './DiscussionProblemLink.vue'
import DiscussionTag from './DiscussionTag.vue'
import DiscussionThread from './DiscussionThread.vue'
import NewDiscussion from './NewDiscussion.vue'
import PageHeading from './PageHeading.vue'
import PanelCard from './PanelCard.vue'
import UiIcon from './UiIcon.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

const { user } = useSession()
const router = useRouter()
const route = useRoute()
const props = defineProps<{
  problem?: string
  problemCode?: string
  problemTitle?: string
  embedded?: boolean
  boardKind?: DiscussionKind
}>()
const legacyProblemLabel = ref('')
const problemLabel = computed(() =>
  props.problemCode
    ? [props.problemCode, props.problemTitle].filter(Boolean).join(' · ')
    : legacyProblemLabel.value || props.problemTitle,
)
// Older bookmarked lists identify the version without its public code.
watch(
  [() => props.problem, () => props.problemCode],
  async ([id, code], _, cleanup) => {
    legacyProblemLabel.value = ''
    if (!id || code) return
    const controller = new AbortController()
    cleanup(() => controller.abort())
    try {
      const problem = unwrap(
        await api.GET('/api/v1/problems/versions/{version_id}', {
          params: { path: { version_id: id } },
          signal: controller.signal,
        }),
      )
      if (!controller.signal.aborted)
        legacyProblemLabel.value = problem.slug + ' · ' + problem.title
    } catch (cause) {
      if (!controller.signal.aborted) error.value = () => errorText(cause)
    }
  },
  { immediate: true },
)
const stateKey = 'board:' + props.problem + ':' + props.boardKind + ':' + (user.value?.id ?? '')
const prior = props.boardKind ? history.state?.[stateKey] : undefined
const initial = discussionFilters(props.embedded ? (prior ?? {}) : route.query)
const kind = ref<DiscussionKind | ''>(props.boardKind ?? initial.kind)
const sort = ref<DiscussionSort>(initial.sort)
const tag = ref(initial.tag)
const mine = ref(initial.mine)
const filters = computed(() => ({
  kind: kind.value,
  sort: sort.value,
  tag: tag.value,
  mine: mine.value,
}))
const ownPosts = computed(() => !!user.value && mine.value)
const {
  options: tags,
  loading: tagsLoading,
  error: tagsError,
  find: findTags,
} = useDiscussionTags()
const selectedPost = ref<string | undefined>(prior?.post)
const searchInput = ref<string>(prior?.search ?? '')
const search = ref(searchInput.value)
const offset = ref<number>(prior?.offset ?? 0)
if (props.boardKind) {
  watch([filters, selectedPost, search, offset], ([selected, post, term, start]) => {
    history.replaceState(
      {
        ...history.state,
        [stateKey]: { ...discussionFilterQuery(selected), post, search: term, offset: start },
      },
      '',
    )
  })
}
const retry = ref(0)
const result = ref<components['schemas']['DiscussionPage']>()
const error = useFeedback()
const composing = ref(false)
watch(filters, (selected) => {
  if (props.embedded || route.path !== '/discussions') return
  void router.replace({
    query: { ...route.query, ...discussionFilterQuery(selected) },
  })
})
watch(
  () => route.query,
  (query) => {
    if (props.embedded || route.path !== '/discussions') return
    const filters = discussionFilters(query)
    kind.value = props.boardKind ?? filters.kind
    sort.value = filters.sort
    tag.value = filters.tag
    mine.value = filters.mine
  },
)
watch(
  [() => props.problem, kind, sort, search, tag, ownPosts],
  () => {
    offset.value = 0
  },
  { flush: 'sync' },
)
watch(
  [() => props.problem, () => user.value?.id],
  () => {
    composing.value = false
  },
  { flush: 'sync' },
)
watch(
  [() => props.problem, kind, sort, search, tag, ownPosts, offset, retry],
  async ([version, selectedKind, order, term, selectedTag, onlyMine, start], _, cleanup) => {
    const controller = new AbortController()
    cleanup(() => controller.abort())
    error.value = ''
    result.value = undefined
    try {
      const page = await listDiscussions(
        {
          problem_version_id: version,
          kind: selectedKind || undefined,
          sort: order,
          search: term || undefined,
          tag: selectedTag || undefined,
          mine: onlyMine || undefined,
          offset: start,
        },
        controller.signal,
      )
      if (!controller.signal.aborted) result.value = page
    } catch (cause) {
      if (!controller.signal.aborted) error.value = () => errorText(cause)
    }
  },
  { immediate: true },
)
function postLocation(id: string) {
  return {
    path: '/discussions/' + id,
    query: { ...route.query, ...discussionFilterQuery(filters.value) },
  }
}
function openPost(id: string) {
  composing.value = false
  if (props.embedded) selectedPost.value = id
  else void router.push(postLocation(id))
}
function filterByPostTag(selectedTag: string) {
  tag.value = selectedTag
  searchInput.value = search.value = ''
  mine.value = false
  offset.value = 0
}
function backToList(filters?: ReturnType<typeof discussionFilters>) {
  selectedPost.value = undefined
  if (filters) {
    kind.value = props.boardKind ?? filters.kind
    sort.value = filters.sort
    tag.value = filters.tag
    mine.value = filters.mine
  }
  retry.value++
}
function backToTag(tag: string) {
  selectedPost.value = undefined
  filterByPostTag(tag)
  retry.value++
}
</script>
<template>
  <DiscussionThread
    v-if="selectedPost"
    :id="selectedPost"
    :key="selectedPost"
    :board-filters="filters"
    embedded
    @back="backToList"
    @filter-tag="backToTag"
  />
  <div v-else class="stack">
    <PageHeading v-if="!embedded" class="board-heading" :title="t('讨论社区')" />
    <PanelCard v-if="composing && user" class="roomy-panel" :title="t('发帖')" icon="document">
      <NewDiscussion
        :key="user.id"
        :owner="user.id"
        :problem="problem"
        :problem-label="problemLabel"
        :default-kind="kind || undefined"
        @cancel="composing = false"
        @created="openPost"
      />
    </PanelCard>
    <PanelCard
      v-else
      class="roomy-panel"
      :title="
        problem
          ? problemLabel || t('本题帖子')
          : kind === 'solution'
            ? t('题解栏')
            : kind === 'discussion'
              ? t('讨论栏')
              : t('全部帖子')
      "
      :subtitle="
        result?.problem_counts
          ? t(
              '题解 {0} · 讨论 {1}',
              result.problem_counts.solution ?? 0,
              result.problem_counts.discussion ?? 0,
            )
          : undefined
      "
      icon="discussions"
    >
      <template #actions>
        <RouterLink
          v-if="boardKind && problem && problemCode && problemTitle"
          class="text-link"
          :to="{
            path: '/discussions',
            query: {
              ...problemDiscussions(problem, problemCode, problemTitle).query,
              ...discussionFilterQuery(filters),
            },
          }"
          >{{ t('在独立页面打开') }}</RouterLink
        >
        <template v-if="problem && !embedded">
          <RouterLink class="text-link" :to="'/problems/' + problem">{{
            t('返回题目')
          }}</RouterLink>
          <RouterLink class="text-link" to="/discussions">{{ t('全部题目') }}</RouterLink>
        </template>
        <el-button
          v-if="user"
          size="small"
          type="primary"
          :icon="EditPen"
          @click="composing = true"
          >{{ t('发帖') }}</el-button
        >
        <LoginPrompt v-else>{{ t('登录后发帖') }}</LoginPrompt>
      </template>
      <form class="filters" @submit.prevent="search = searchInput.trim()">
        <DiscussionSortButtons v-if="boardKind" v-model="sort" :label="t('帖子排序')" />
        <DiscussionBoardFilters v-else v-model:kind="kind" v-model:sort="sort" />
        <el-button
          v-if="user"
          class="my-posts"
          :type="ownPosts ? 'primary' : 'default'"
          :aria-pressed="ownPosts"
          @click="mine = !mine"
          ><UiIcon name="document" />{{ t('我的帖子') }}</el-button
        >
        <div class="tag-picker">
          <el-select
            v-model="tag"
            filterable
            remote
            :remote-method="findTags"
            :loading="tagsLoading"
            :placeholder="t('按标签筛选')"
            :aria-label="t('按标签筛选')"
            @visible-change="(open: boolean) => open && findTags('')"
          >
            <template #label="{ value }">{{ discussionTagName(value) }}</template>
            <el-option
              v-for="item in tags"
              :key="item"
              :value="item"
              :label="discussionTagName(item)"
            />
          </el-select>
          <el-button v-if="tag" link type="primary" @click="tag = undefined">
            {{ t('清除标签') }}
          </el-button>
        </div>
        <el-input
          v-model="searchInput"
          maxlength="120"
          :placeholder="t('按标题搜索')"
          :aria-label="t('搜索帖子标题')"
          clearable
          @clear="search = ''"
        >
          <template #append>
            <el-button
              native-type="submit"
              :icon="Search"
              :aria-label="t('搜索帖子')"
              :title="t('搜索帖子')"
            />
          </template>
        </el-input>
      </form>
      <p v-if="tagsError" role="alert">{{ tagsError }}</p>
      <p v-if="error" role="alert">
        {{ error }} <el-button size="small" @click="retry++">{{ t('重试') }}</el-button>
      </p>
      <p v-else-if="!result" role="status">{{ t('正在加载帖子…') }}</p>
      <template v-else>
        <article v-for="post in result.items" :key="post.id" class="discussion-item">
          <RouterLink
            class="avatar"
            :to="'/users/' + encodeURIComponent(post.author_name)"
            :aria-label="post.author_nickname ?? post.author_name"
            ><AccountAvatar
              :username="post.author_name"
              :nickname="post.author_nickname"
              :avatar-id="post.avatar_id"
          /></RouterLink>
          <div class="post-info">
            <div class="post-heading">
              <h2>
                <el-tag size="small" effect="plain">{{ kindNames[post.kind] }}</el-tag
                ><button
                  v-if="embedded"
                  class="post-title"
                  type="button"
                  @click="openPost(post.id)"
                >
                  {{ post.title }}
                </button>
                <RouterLink v-else :to="postLocation(post.id)">{{ post.title }}</RouterLink>
              </h2>
              <DiscussionProblemLink
                v-if="post.problem_version_id"
                :version-id="post.problem_version_id"
              />
            </div>
            <p>
              <span v-if="!embedded && post.problem_version_id">
                {{ post.problem_code }} · {{ post.problem_title }}
              </span>
              <AccountName :username="post.author_name" :nickname="post.author_nickname" />
              <time :datetime="post.created_at">{{ displayTime(post.created_at) }}</time>
            </p>
            <div v-if="post.tags.length" class="post-tags">
              <DiscussionTag
                v-for="item in post.tags"
                :key="item"
                :tag="item"
                :selected="tag === item"
                @click="filterByPostTag(item)"
              />
            </div>
          </div>
          <div class="post-counts">
            <span :title="t('评论数')"
              ><UiIcon name="chat" />{{ post.comment_count
              }}<span class="sr-only"> {{ t('条评论') }}</span></span
            >
            <span :title="t('主评与楼内回复的获赞总数')"
              ><UiIcon name="heart" />{{ post.like_count
              }}<span class="sr-only"> {{ t('个赞') }}</span></span
            >
          </div>
        </article>
        <el-empty
          v-if="!result.items.length"
          :description="search || kind || tag || ownPosts ? t('没有符合条件的帖子') : t('暂无帖子')"
        />
        <DiscussionPager :offset="offset" :next="result.next_offset" @change="offset = $event" />
      </template>
    </PanelCard>
  </div>
</template>
<style scoped>
.board-heading {
  margin-block-end: 0;
}
.discussion-item {
  padding-inline: 0;
}
.discussion-item .avatar {
  flex: none;
}
.discussion-item .avatar {
  background: var(--accent-bg);
  color: var(--accent-ink);
  text-transform: uppercase;
}
.post-info {
  min-width: 0;
  overflow-wrap: anywhere;
}
.post-info .el-tag {
  flex: none;
  background: var(--accent-bg);
  color: var(--accent-ink);
  border-color: var(--accent-border);
}
.post-title {
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: start;
  overflow-wrap: anywhere;
}
.post-title:hover {
  color: var(--accent-ink);
}
.post-info p,
.filters {
  flex-wrap: wrap;
}
.filters {
  gap: 10px 16px;
  padding: clamp(12px, 1.2vw, 18px);
  margin-bottom: 4px;
}
.my-posts {
  gap: 6px;
  margin: 0;
}
.tag-picker,
.post-heading {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
}
.tag-picker {
  flex: 1 1 170px;
  max-width: 320px;
}
.tag-picker .el-select {
  flex: 1;
  min-width: 130px;
  max-width: 220px;
}
.post-heading h2 {
  margin: 0;
}
.filters .el-input {
  flex: 1 1 160px;
  max-width: 300px;
}
.post-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}
.post-tags .el-button {
  margin: 0;
}
.post-counts,
.post-counts > span {
  display: inline-flex;
  align-items: center;
}
.post-counts {
  margin-inline-start: auto;
  gap: 12px;
  color: var(--secondary-ink);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.post-counts > span {
  gap: 4px;
}
.post-counts .el-icon {
  font-size: 15px;
}
@media (max-width: 600px) {
  .discussion-item {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    align-items: start;
    gap: 8px 12px;
    padding-block: 18px;
  }
  .post-counts {
    grid-column: 2;
    margin-inline-start: 0;
  }
  .filters .el-input,
  .tag-picker {
    max-width: none;
    flex-basis: 100%;
  }
  .tag-picker .el-select {
    max-width: none;
  }
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
</style>
