<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { kindNames, listDiscussions, type DiscussionKind } from '../api/community'
import type { components } from '../api/generated/schema'
import { errorText } from '../api/transport'
import DiscussionPager from '../components/DiscussionPager.vue'
import NewDiscussion from '../components/NewDiscussion.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

const { user } = useSession()
const route = useRoute()
const router = useRouter()
const problem = computed(() =>
  typeof route.query.problem === 'string' ? route.query.problem : undefined,
)
const problemTitle = computed(() =>
  typeof route.query.title === 'string' ? route.query.title : undefined,
)
const kind = ref<DiscussionKind | ''>('')
const searchInput = ref('')
const search = ref('')
const offset = ref(0)
const retry = ref(0)
const result = ref<components['schemas']['DiscussionPage']>()
const error = ref('')
const composing = ref(false)
watch(
  [problem, kind, search],
  () => {
    offset.value = 0
  },
  { flush: 'sync' },
)
watch(
  [problem, () => user.value?.id],
  () => {
    composing.value = false
  },
  { flush: 'sync' },
)
watch(
  [problem, kind, search, offset, retry],
  async ([version, selectedKind, term, start], _, cleanup) => {
    const controller = new AbortController()
    cleanup(() => controller.abort())
    error.value = ''
    result.value = undefined
    try {
      const page = await listDiscussions(
        {
          problem_version_id: version,
          kind: selectedKind || undefined,
          search: term || undefined,
          offset: start,
        },
        controller.signal,
      )
      if (!controller.signal.aborted) result.value = page
    } catch (cause) {
      if (!controller.signal.aborted) error.value = errorText(cause)
    }
  },
  { immediate: true },
)
</script>
<template>
  <PageHeading title="讨论社区">
    <el-button v-if="user" type="primary" @click="composing = true">发起讨论</el-button>
    <RouterLink v-else class="text-link" :to="{ path: '/login', query: { next: route.fullPath } }"
      >登录后发帖</RouterLink
    >
  </PageHeading>
  <div class="stack">
    <PanelCard v-if="composing && user" title="发帖" icon="document">
      <NewDiscussion
        :key="user.id"
        :owner="user.id"
        :problem="problem"
        :problem-title="problemTitle"
        :default-kind="kind || undefined"
        @cancel="composing = false"
        @created="(id) => router.push('/discussions/' + id)"
      />
    </PanelCard>
    <PanelCard :title="problem ? '本题帖子' : '最新帖子'" icon="discussions">
      <template v-if="problem" #actions>
        <RouterLink class="text-link" :to="'/problems/' + problem">{{
          problemTitle || '返回题目'
        }}</RouterLink>
        <RouterLink class="text-link" to="/discussions">全部题目</RouterLink>
      </template>
      <form class="filters" @submit.prevent="search = searchInput.trim()">
        <el-radio-group v-model="kind" aria-label="帖子分类">
          <el-radio-button value="">全部</el-radio-button>
          <el-radio-button v-for="(label, value) in kindNames" :key="value" :value="value">{{
            label
          }}</el-radio-button>
        </el-radio-group>
        <el-input
          v-model="searchInput"
          maxlength="120"
          placeholder="按标题搜索"
          aria-label="搜索帖子标题"
          clearable
          @clear="search = ''"
        />
        <el-button native-type="submit">搜索</el-button>
      </form>
      <p v-if="error" role="alert">
        {{ error }} <el-button size="small" @click="retry++">重试</el-button>
      </p>
      <p v-else-if="!result" role="status">正在加载帖子…</p>
      <template v-else>
        <article v-for="post in result.items" :key="post.id" class="discussion-item">
          <RouterLink
            class="avatar"
            :to="'/users/' + post.author_name"
            :aria-label="post.author_name"
            >{{ post.author_name[0] }}</RouterLink
          >
          <div class="post-info">
            <h2>
              <el-tag size="small" effect="plain">{{ kindNames[post.kind] }}</el-tag
              ><RouterLink :to="'/discussions/' + post.id">{{ post.title }}</RouterLink>
            </h2>
            <p>
              <RouterLink :to="'/problems/' + post.problem_version_id">{{
                post.problem_title
              }}</RouterLink>
              <RouterLink :to="'/users/' + post.author_name">{{ post.author_name }}</RouterLink>
              <time :datetime="post.created_at">{{ displayTime(post.created_at) }}</time>
              <span>{{ post.comment_count }} 条评论</span>
            </p>
          </div>
        </article>
        <el-empty
          v-if="!result.items.length"
          :description="search || kind ? '没有符合条件的帖子' : '暂无帖子'"
        />
        <DiscussionPager :offset="offset" :next="result.next_offset" @change="offset = $event" />
      </template>
    </PanelCard>
  </div>
</template>
<style scoped>
.post-info {
  min-width: 0;
  overflow-wrap: anywhere;
}
.post-info p,
.filters {
  flex-wrap: wrap;
}
</style>
