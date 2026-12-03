<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import LoginPrompt from '../components/LoginPrompt.vue'
import AccountName from '../components/AccountName.vue'
import { computed, ref, watch } from 'vue'
import { EditPen, Search } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'
import {
  kindNames,
  listDiscussions,
  type DiscussionKind,
  type DiscussionSort,
} from '../api/community'
import type { components } from '../api/generated/schema'
import { api } from '../api/client'
import { errorText, unwrap } from '../api/transport'
import DiscussionPager from './DiscussionPager.vue'
import DiscussionThread from './DiscussionThread.vue'
import NewDiscussion from './NewDiscussion.vue'
import PageHeading from './PageHeading.vue'
import PanelCard from './PanelCard.vue'
import UiIcon from './UiIcon.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

const { user } = useSession()
const router = useRouter()
const props = defineProps<{
  problem?: string
  problemCode?: string
  problemTitle?: string
  embedded?: boolean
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
const kind = ref<DiscussionKind | ''>('')
const sort = ref<DiscussionSort>('latest')
const selectedPost = ref<string>()
const searchInput = ref('')
const search = ref('')
const offset = ref(0)
const retry = ref(0)
const result = ref<components['schemas']['DiscussionPage']>()
const error = useFeedback()
const composing = ref(false)
watch(
  [() => props.problem, kind, sort, search],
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
  [() => props.problem, kind, sort, search, offset, retry],
  async ([version, selectedKind, order, term, start], _, cleanup) => {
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
function openPost(id: string) {
  composing.value = false
  if (props.embedded) selectedPost.value = id
  else void router.push('/discussions/' + id)
}
function backToList() {
  selectedPost.value = undefined
  retry.value++
}
</script>
<template>
  <DiscussionThread
    v-if="selectedPost"
    :id="selectedPost"
    :key="selectedPost"
    embedded
    @back="backToList"
  />
  <div v-else class="stack">
    <PageHeading v-if="!embedded" :title="t('讨论社区')" />
    <PanelCard v-if="composing && user" :title="t('发帖')" icon="document">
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
      :title="problem ? problemLabel || t('本题帖子') : t('全部帖子')"
      icon="discussions"
    >
      <template #actions>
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
        <el-radio-group v-model="kind" size="small" :aria-label="t('帖子分类')">
          <el-radio-button value="">{{ t('全部') }}</el-radio-button>
          <el-radio-button v-for="(label, value) in kindNames" :key="value" :value="value">{{
            label
          }}</el-radio-button>
        </el-radio-group>
        <el-radio-group v-model="sort" class="post-sort" size="small" :aria-label="t('帖子排序')">
          <el-radio-button value="latest"><UiIcon name="clock" /> {{ t('最新') }}</el-radio-button>
          <el-radio-button value="likes"
            ><UiIcon name="heart" /> {{ t('最多点赞') }}</el-radio-button
          >
        </el-radio-group>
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
      <p v-if="error" role="alert">
        {{ error }} <el-button size="small" @click="retry++">{{ t('重试') }}</el-button>
      </p>
      <p v-else-if="!result" role="status">{{ t('正在加载帖子…') }}</p>
      <template v-else>
        <article v-for="post in result.items" :key="post.id" class="discussion-item">
          <RouterLink
            class="avatar"
            :to="'/users/' + post.author_name"
            :aria-label="post.author_nickname ?? post.author_name"
            ><AccountAvatar
              :username="post.author_name"
              :nickname="post.author_nickname"
              :avatar-id="post.avatar_id"
          /></RouterLink>
          <div class="post-info">
            <h2>
              <el-tag size="small" effect="plain">{{ kindNames[post.kind] }}</el-tag
              ><button v-if="embedded" class="post-title" type="button" @click="openPost(post.id)">
                {{ post.title }}
              </button>
              <RouterLink v-else :to="'/discussions/' + post.id">{{ post.title }}</RouterLink>
            </h2>
            <p>
              <RouterLink v-if="!embedded" :to="'/problems/' + post.problem_version_id">{{
                post.problem_code + ' · ' + post.problem_title
              }}</RouterLink>
              <RouterLink :to="'/users/' + post.author_name"
                ><AccountName :username="post.author_name" :nickname="post.author_nickname"
              /></RouterLink>
              <time :datetime="post.created_at">{{ displayTime(post.created_at) }}</time>
            </p>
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
          :description="search || kind ? t('没有符合条件的帖子') : t('暂无帖子')"
        />
        <DiscussionPager :offset="offset" :next="result.next_offset" @change="offset = $event" />
      </template>
    </PanelCard>
  </div>
</template>
<style scoped>
.discussion-item .avatar {
  background: var(--accent-bg);
  color: var(--accent-ink);
  text-transform: uppercase;
}
.post-info {
  min-width: 0;
  overflow-wrap: anywhere;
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
.filters .el-input {
  flex: 1 1 160px;
  max-width: 300px;
}
.post-sort :deep(.el-radio-button__inner) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.post-sort :deep(.el-radio-button.is-active .el-radio-button__inner) {
  background: var(--surface);
  color: var(--accent-ink);
  border-color: var(--accent-border);
  box-shadow: -1px 0 0 var(--accent-border);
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
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
</style>
