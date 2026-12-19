<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { ElCollapse, ElCollapseItem } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { relatedMistakes, type MistakeLink } from '../api/relatedMistakes'
import { errorText, unwrap } from '../api/transport'
import EmptyState from '../components/EmptyState.vue'
import PageHeading from '../components/PageHeading.vue'
import ProblemNotePanel from '../components/ProblemNotePanel.vue'
import StatementMarkdown from '../components/StatementMarkdown.vue'
import { useSession } from '../composables/useSession'
import { confirmedMistakeReview } from '../lib/assistantNavigation'

type Note = components['schemas']['PersonalNote']

const route = useRoute()
const { user } = useSession()
const owner = computed(() => (user.value?.username === route.params.username ? user.value : null))
const versionMistakes = ref<Record<string, MistakeLink>>({})
const profile = computed(() => ({
  name: 'profile',
  params: { username: user.value?.username ?? '' },
}))
const query = ref('')
const search = ref('')
const items = ref<Note[]>([])
const after = ref<string | null>(null)
const pending = ref(false)
const error = useFeedback()
const expanded = ref<string[]>([])
const editingArchived = ref('')
const requestedMistakes = new Set<string>()
const failedVersions = ref<string[]>([])
let request: AbortController | undefined

async function load(cursor: string | null = null) {
  if (!owner.value || (cursor !== null && (pending.value || cursor !== after.value))) return
  if (cursor === null || !request) {
    request?.abort()
    request = new AbortController()
  }
  const { signal } = request
  if (cursor === null) {
    items.value = []
    versionMistakes.value = {}
    requestedMistakes.clear()
    failedVersions.value = []
    after.value = null
    expanded.value = []
    editingArchived.value = ''
  }
  pending.value = true
  error.value = ''
  try {
    const page = unwrap(
      await api.GET('/api/v1/learning/notes', {
        params: { query: { search: search.value, after: cursor ?? undefined, limit: 24 } },
        signal,
      }),
    )
    if (signal.aborted) return
    items.value = [...items.value, ...page.items]
    after.value = page.next_after
    const versionIds = [...new Set(page.items.map((item) => item.problem_version_id))].filter(
      (id) => !requestedMistakes.has(id),
    )
    versionIds.forEach((id) => requestedMistakes.add(id))
    void loadMistakes(versionIds, signal)
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) pending.value = false
  }
}

async function loadMistakes(ids: string[], signal: AbortSignal) {
  try {
    const findings = await relatedMistakes('problem', ids, signal)
    if (!signal.aborted) {
      Object.assign(
        versionMistakes.value,
        Object.fromEntries(findings.map((finding) => [finding.problem_version_id, finding])),
      )
    }
  } catch {
    if (!signal.aborted) failedVersions.value.push(...ids)
  }
}

function retryMistakes() {
  if (request) void loadMistakes(failedVersions.value.splice(0, 24), request.signal)
}

function submitSearch() {
  search.value = query.value.trim()
  void load()
}

function archiveNoteSaved(version: string, text: string) {
  const matches = (note: Note) => note.source === 'problem' && note.id === version
  items.value = text
    ? items.value.map((note) => (matches(note) ? { ...note, note: text } : note))
    : items.value.filter((note) => !matches(note))
  if (!text) expanded.value = expanded.value.filter((key) => key !== 'problem:' + version)
  editingArchived.value = ''
}

watch(
  () => owner.value?.id,
  (ownerId, _previous, onCleanup) => {
    onCleanup(() => request?.abort())
    query.value = search.value = error.value = ''
    items.value = expanded.value = []
    editingArchived.value = ''
    versionMistakes.value = {}
    failedVersions.value = []
    after.value = null
    pending.value = false
    if (ownerId) void load()
  },
  { immediate: true, flush: 'sync' },
)
</script>

<template>
  <template v-if="owner">
    <PageHeading :title="t('我的笔记')">
      <RouterLink :to="profile" class="el-button">{{ t('返回个人主页') }}</RouterLink>
    </PageHeading>
    <form class="filters note-search" @submit.prevent="submitSearch">
      <el-input
        v-model="query"
        :aria-label="t('搜索题目名称')"
        :placeholder="t('按题目名称搜索')"
        maxlength="80"
        clearable
        @clear="submitSearch"
      />
      <el-button native-type="submit">{{ t('搜索') }}</el-button>
    </form>
    <p v-if="pending" role="status" class="muted">{{ t('正在读取笔记…') }}</p>
    <p v-if="error" role="alert">
      {{ error }}
      <el-button text @click="load(after)">{{ t('重试读取') }}</el-button>
    </p>
    <p v-if="failedVersions.length" role="alert">
      {{ t('关联错题暂时无法读取。') }}
      <el-button text @click="retryMistakes">{{ t('重试读取') }}</el-button>
    </p>
    <EmptyState
      v-if="!items.length && !after && !error && !pending"
      :title="search ? t('没有匹配的笔记') : t('还没有笔记')"
      :description="search ? undefined : t('在题目或训练中保存笔记后，可在这里查看。')"
    >
      <RouterLink v-if="!search" to="/problems" class="el-button">{{ t('前往题库') }}</RouterLink>
    </EmptyState>
    <el-collapse
      v-if="items.length"
      v-model="expanded"
      class="panel note-list"
      :aria-label="t('笔记列表')"
    >
      <el-collapse-item
        v-for="note in items"
        :key="note.source + ':' + note.id"
        :name="note.source + ':' + note.id"
      >
        <template #title>
          <span class="note-label">
            <span class="note-title">{{ note.problem_title }}</span>
            <span class="small muted">
              {{ note.source === 'problem' ? t('题目笔记') : note.training_title }}
            </span>
          </span>
        </template>
        <template v-if="expanded.includes(note.source + ':' + note.id)">
          <ProblemNotePanel
            v-if="note.source === 'problem' && editingArchived === note.id"
            class="archived-note-editor"
            :version-id="note.problem_version_id"
            :title="note.problem_title"
            @saved="archiveNoteSaved(note.id, $event)"
          />
          <StatementMarkdown v-else :source="note.note" />
        </template>
        <div class="note-actions">
          <RouterLink
            v-if="note.training_id"
            class="el-button"
            :to="{
              name: 'training-detail',
              params: { id: note.training_id },
              query: { tab: 'notes', note: note.id },
            }"
          >
            {{ t('打开训练笔记') }}
          </RouterLink>
          <RouterLink
            v-if="note.problem_available"
            class="el-button"
            :to="{
              name: 'problem-workspace',
              params: { id: note.problem_version_id },
              query: note.source === 'problem' ? { panel: 'notes' } : {},
            }"
          >
            {{ note.source === 'problem' ? t('打开题目笔记') : t('查看原题') }}
          </RouterLink>
          <span v-else class="small muted">{{ t('原题暂不可用') }}</span>
          <el-button
            v-if="note.source === 'problem' && !note.problem_available"
            @click="editingArchived = editingArchived === note.id ? '' : note.id"
          >
            {{ editingArchived === note.id ? t('返回预览') : t('编辑笔记') }}
          </el-button>
          <RouterLink
            v-if="versionMistakes[note.problem_version_id]"
            :to="confirmedMistakeReview(versionMistakes[note.problem_version_id]!)"
            class="el-button"
          >
            {{ t('按错因复盘') }}
          </RouterLink>
        </div>
      </el-collapse-item>
    </el-collapse>
    <el-button v-if="after && !error" class="note-more" :loading="pending" @click="load(after)">
      {{ t('加载更多') }}
    </el-button>
  </template>
  <EmptyState v-else :title="t('只能编辑自己的笔记')">
    <RouterLink v-if="user" :to="profile" class="el-button">{{ t('返回我的主页') }}</RouterLink>
  </EmptyState>
</template>

<style scoped>
.note-search {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 0.6rem;
  max-width: 32rem;
  margin-block-end: 1rem;
}
.note-search :deep(.el-input) {
  flex: 1;
  min-width: 0;
}
.note-list {
  padding: 0 1rem;
}
.note-list :deep(.el-collapse-item__header) {
  min-height: 3.2rem;
  height: auto;
  padding-block: 0.5rem;
  gap: 0.7rem;
}
.note-title {
  font-size: 0.98rem;
  font-weight: 650;
}
.note-label {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 0.2rem 0.6rem;
  min-width: 0;
  text-align: start;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.note-actions {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
  margin-block-start: 0.8rem;
}
.note-actions .el-button + .el-button {
  margin-left: 0;
}
.archived-note-editor {
  min-height: 12rem;
}
.note-more {
  margin-block-start: 1rem;
}
</style>
