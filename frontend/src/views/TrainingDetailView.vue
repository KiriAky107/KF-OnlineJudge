<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import { ElDialog, vLoading } from 'element-plus'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { trainingIntent } from '../api/trainingIntent'
import { trainingRankingLabels } from '../api/trainingRanking'
import type { components } from '../api/generated/schema'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'
import { hintIndex, hintLevels, type HintLevel } from '../lib/hintLevels'
import PanelCard from '../components/PanelCard.vue'
import UiIcon from '../components/UiIcon.vue'
import DifficultyTag from '../components/DifficultyTag.vue'
import TrainingGoalCoverage from '../components/TrainingGoalCoverage.vue'
import TrainingNoteEditor from '../components/TrainingNoteEditor.vue'
type FollowUpPace = Omit<components['schemas']['CreateTrainingFollowUp'], 'idempotency_key'>
const route = useRoute()
const router = useRouter()
const { user, refresh } = useSession()
const canPublishOfficial = computed(
  () => user.value?.role === 'admin' || user.value?.role === 'super_admin',
)
const training = ref<components['schemas']['TrainingDetail'] | null>(null)
const confirmingPublication = ref(false)
const publicationError = useFeedback()
const confirmingTeamPublication = ref(false)
const canPublishTeam = ref(false)
const captainTeams = ref<components['schemas']['TeamView'][]>([])
const teamChoice = ref<components['schemas']['TeamView']>()
const teamPublication = ref<{ teamId: string; id: string }>()
const loadingTeams = ref(false)
let teamSearch = new AbortController()
const hintCeiling = ref<HintLevel>('L3')
const availableHintLevels = computed(() =>
  hintLevels.value.slice(0, hintIndex(training.value?.publication_max_hint_level ?? 'L3') + 1),
)
watch(
  () => training.value?.max_hint_level,
  (level) => {
    hintCeiling.value = level ?? 'L3'
  },
)
const ProblemWorkspaceView = defineAsyncComponent(() => import('./ProblemDetailView.vue'))
const showTags = ref(false)
const tab = computed(() => {
  if (route.query.tab === 'problems') return 'problems'
  return route.query.tab === 'notes' || route.hash.startsWith('#training-item-')
    ? 'notes'
    : 'overview'
})
const selectedNote = computed(() => {
  const id = route.query.note ?? route.hash.slice('#training-item-'.length)
  return training.value?.items.find((item) => item.id === id) ?? training.value?.items[0]
})
const openNote = (id?: string) => ({ path: route.path, query: { tab: 'notes', note: id } })
const selectedProblem = computed(() =>
  tab.value === 'problems'
    ? training.value?.items.find(
        (item) => item.available && item.problem_version_id === route.query.problem,
      )
    : undefined,
)
const problemList = computed(() => ({ path: route.path, query: { tab: 'problems' } }))
const openProblem = (version: string) => ({
  path: route.path,
  query: { tab: 'problems', problem: version },
})
const rates = ref<Record<string, number | null>>({})
const rateSnapshot = computed(() => {
  if (tab.value !== 'problems' || selectedProblem.value) return ''
  return (
    training.value?.items
      .filter((item) => item.available)
      .map((item) => item.problem_version_id)
      .join(',') ?? ''
  )
})
watch(
  rateSnapshot,
  async (snapshot, _previous, cleanup) => {
    if (!snapshot) return
    const versions = [...new Set(snapshot.split(','))]
    if (versions.every((version) => Object.hasOwn(rates.value, version))) return
    const request = new AbortController()
    cleanup(() => request.abort())
    try {
      const result = unwrap(
        await api.GET('/api/v1/problems/acceptance-rates', {
          params: { query: { versions } },
          signal: request.signal,
        }),
      )
      if (!request.signal.aborted)
        rates.value = Object.fromEntries(
          versions.map((version) => [
            version,
            result[version] == null ? null : result[version] * 100,
          ]),
        )
    } catch {
      // Leave missing versions retryable when the list reopens.
    }
  },
  { immediate: true },
)

const notes = ref<Record<string, string>>({})
const trainingDifficulties = computed(
  () => ({ easy: t('简单'), medium: t('中等'), hard: t('困难') }) as const,
)
const error = useFeedback()
const notice = useFeedback()
const loading = ref(false)
const saving = ref<string | null>(null)
const dailyMinutes = ref<number | ''>('')
const cycleDays = ref<number | ''>('')
const sessionsPerWeek = ref<number | ''>('')
const progressLabels = computed(() => ({
  not_started: t('尚未开始'),
  attempted: t('已尝试'),
  completed: t('已完成（AC）'),
}))
let controller = new AbortController()
let mutation: AbortController | undefined
function clear() {
  controller.abort()
  mutation?.abort()
  controller = new AbortController()
  training.value = null
  rates.value = {}
  notes.value = {}
  error.value = ''
  notice.value = ''
  loading.value = false
  saving.value = null
  confirmingPublication.value = false
  confirmingTeamPublication.value = false
  teamChoice.value = undefined
  teamPublication.value = undefined
  publicationError.value = ''
}

function openPublication() {
  publicationError.value = ''
  confirmingPublication.value = true
}

const moreTeams = ref(false)
let teamQuery = ''
async function loadCaptainTeams(search = '', append = false) {
  if (!append) {
    teamQuery = search
    moreTeams.value = false
  }
  teamSearch.abort()
  teamSearch = new AbortController()
  const { signal } = teamSearch
  loadingTeams.value = true
  try {
    const result = unwrap(
      await api.GET('/api/v1/teams/captained', {
        params: {
          query: {
            offset: append ? captainTeams.value.length : 0,
            search: Array.from(search.trim()).slice(0, 30).join(''),
          },
        },
        signal,
      }),
    )
    if (!signal.aborted) {
      captainTeams.value = append ? [...captainTeams.value, ...result.items] : result.items
      moreTeams.value = result.truncated
      if (!search) canPublishTeam.value = result.items.length > 0
    }
  } catch (cause) {
    if (!signal.aborted && confirmingTeamPublication.value) {
      publicationError.value = () => errorText(cause)
    }
  } finally {
    if (!signal.aborted) loadingTeams.value = false
  }
}

function openTeamPublication() {
  publicationError.value = ''
  teamChoice.value = undefined
  confirmingTeamPublication.value = true
  void loadCaptainTeams()
}

async function publishToTeam() {
  if (!training.value || !teamChoice.value || saving.value) return
  const original = training.value.id
  const teamId = teamChoice.value.id
  mutation = new AbortController()
  const { signal } = mutation
  saving.value = 'publish-team'
  publicationError.value = ''
  try {
    const publication = unwrap(
      await api.POST('/api/v1/trainings/{training_id}/publish-team/{team_id}', {
        params: { path: { training_id: original, team_id: teamId } },
        headers: csrfHeaders(),
        body: { confirmed: true },
        signal,
      }),
    )
    if (!signal.aborted && training.value?.id === original) {
      teamPublication.value = { teamId, id: publication.id }
      confirmingTeamPublication.value = false
      notice.value = () => t('已发布团队训练。')
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = null
  }
}

watch(
  () => user.value?.id,
  (account) => {
    teamSearch.abort()
    captainTeams.value = []
    canPublishTeam.value = false
    if (account) void loadCaptainTeams()
  },
  { immediate: true, flush: 'sync' },
)
onBeforeUnmount(() => teamSearch.abort())

async function toggleVisibility() {
  if (!training.value || saving.value) return
  const plan_id = training.value.id
  const is_public = !training.value.is_public
  mutation = new AbortController()
  const { signal } = mutation
  saving.value = 'visibility'
  notice.value = ''
  try {
    const result = unwrap(
      await api.PATCH('/api/v1/learning/plans/{plan_id}/visibility', {
        params: { path: { plan_id } },
        headers: csrfHeaders(),
        body: { is_public },
        signal,
      }),
    )
    if (!signal.aborted && training.value?.id === plan_id) {
      training.value.is_public = result.is_public
      notice.value = () => (result.is_public ? t('训练集已公开。') : t('训练集已设为私有。'))
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = null
  }
}

async function publishOfficial() {
  if (!training.value || !canPublishOfficial.value || saving.value) return
  const original = training.value.id
  mutation = new AbortController()
  const { signal } = mutation
  saving.value = 'publish-official'
  publicationError.value = ''
  try {
    const publication = unwrap(
      await api.POST('/api/v1/trainings/{training_id}/publish-official', {
        params: { path: { training_id: original } },
        headers: csrfHeaders(),
        body: { confirmed: true },
        signal,
      }),
    )
    if (!signal.aborted && training.value?.id === original) {
      training.value.official_publication_id = publication.id
      confirmingPublication.value = false
      notice.value = () => t('已发布官方训练。')
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = null
  }
}
async function load(keepView = false) {
  if (keepView) {
    controller.abort()
    controller = new AbortController()
    error.value = ''
    notice.value = ''
  } else clear()
  if (!user.value) return
  const { signal } = controller
  loading.value = true
  try {
    const result = unwrap(
      await api.GET('/api/v1/trainings/{training_id}', {
        params: { path: { training_id: String(route.params.id) } },
        signal,
      }),
    )
    if (!signal.aborted) {
      const pendingNotes = new Map<string, string>()
      if (training.value?.id === result.id) {
        for (const item of training.value.items) {
          const note = notes.value[item.id]
          if (note !== undefined && note !== item.note) pendingNotes.set(item.id, note)
        }
      }
      training.value = result
      const schedule = result.schedule
      dailyMinutes.value = schedule?.purpose === 'focused_training' ? schedule.daily_minutes : ''
      cycleDays.value = schedule?.purpose === 'periodic_review' ? schedule.cycle_days : ''
      sessionsPerWeek.value =
        schedule?.purpose === 'periodic_review' ? schedule.sessions_per_week : ''
      notes.value = Object.fromEntries(
        result.items.map((item) => [item.id, pendingNotes.get(item.id) ?? item.note]),
      )
    }
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}
async function saveNote(itemId: string) {
  if (saving.value || !training.value) return
  mutation = new AbortController()
  const { signal } = mutation
  saving.value = 'note:' + itemId
  error.value = ''
  notice.value = ''
  try {
    const result = unwrap(
      await api.PATCH('/api/v1/trainings/{training_id}/items/{item_id}', {
        params: { path: { training_id: training.value.id, item_id: itemId } },
        headers: csrfHeaders(),
        body: { note: notes.value[itemId] ?? '' },
        signal,
      }),
    )
    if (!signal.aborted) {
      training.value = result
      notes.value[itemId] = result.items.find((item) => item.id === itemId)?.note ?? ''
      notice.value = () => t('笔记已保存。')
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = null
  }
}
async function saveHintCeiling() {
  const id = training.value?.id
  if (!id || saving.value || hintCeiling.value === (training.value?.max_hint_level ?? 'L3')) return
  mutation?.abort()
  mutation = new AbortController()
  const { signal } = mutation
  saving.value = 'hint-ceiling'
  error.value = ''
  notice.value = ''
  try {
    const policy = unwrap(
      await api.PUT('/api/v1/trainings/{training_id}/hint-ceiling', {
        params: { path: { training_id: id } },
        headers: csrfHeaders(),
        body: { max_hint_level: hintCeiling.value },
        signal,
      }),
    )
    if (!signal.aborted && training.value?.id === id) {
      training.value = { ...training.value, ...policy }
      notice.value = () => t('题单提示上限已保存。')
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = null
  }
}
async function followUp(pace: FollowUpPace = {}) {
  const owner = user.value?.id
  const source = training.value?.id
  if (!owner || !source || saving.value || loading.value) return
  mutation = new AbortController()
  const { signal } = mutation
  saving.value = 'follow-up'
  error.value = ''
  notice.value = ''
  try {
    const fingerprint = Object.keys(pace).length ? source + ':' + JSON.stringify(pace) : source
    const intent = trainingIntent(localStorage, `follow-up:${owner}:${source}`, fingerprint)
    const result = unwrap(
      await api.POST('/api/v1/trainings/{training_id}/follow-ups', {
        params: { path: { training_id: source } },
        body: { idempotency_key: intent.key, ...pace },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted) {
      intent.complete()
      await router.push('/trainings/' + result.id)
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = null
  }
}
function followUpAtNewPace() {
  const schedule = training.value?.schedule
  if (schedule?.purpose === 'focused_training' && dailyMinutes.value !== '') {
    void followUp(
      dailyMinutes.value === schedule.daily_minutes ? {} : { daily_minutes: dailyMinutes.value },
    )
  }
  if (
    schedule?.purpose === 'periodic_review' &&
    cycleDays.value !== '' &&
    sessionsPerWeek.value !== ''
  ) {
    const pace: FollowUpPace = {}
    if (cycleDays.value !== schedule.cycle_days) pace.cycle_days = cycleDays.value
    if (sessionsPerWeek.value !== schedule.sessions_per_week)
      pace.sessions_per_week = sessionsPerWeek.value
    void followUp(pace)
  }
}
watch([() => user.value?.id, () => route.params.id], () => void load(), { immediate: true })
onMounted(async () => {
  if (!user.value) {
    try {
      await refresh()
    } catch (cause) {
      showActionError(cause)
    }
  }
})
onBeforeUnmount(clear)
</script>
<template>
  <div v-if="!selectedProblem" class="breadcrumbs">
    <RouterLink to="/trainings">{{ t('训练集') }}</RouterLink
    ><span>/</span><span>{{ t('详情') }}</span>
  </div>
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-if="notice" role="status">{{ notice }}</p>
  <LoginPrompt v-if="!user">{{ t('登录后查看本人计划') }}</LoginPrompt>
  <template v-else>
    <div
      v-if="training"
      v-loading="loading && !selectedProblem"
      class="training-detail"
      :class="{ 'training-detail--practice': selectedProblem }"
    >
      <header class="panel training-hero">
        <div class="training-title">
          <div>
            <span class="tag">{{ training.is_public ? t('公开') : t('私有') }}</span>
            <h1>{{ training.title }}</h1>
          </div>
          <div class="training-hero-actions">
            <el-button
              :loading="saving === 'visibility'"
              :disabled="loading || !!saving"
              @click="toggleVisibility"
            >
              {{ training.is_public ? t('设为私有') : t('公开训练集') }}
            </el-button>
            <RouterLink
              v-if="training.is_public"
              class="el-button"
              :to="{ name: 'public-training-detail', params: { id: training.id } }"
            >
              {{ t('查看公开训练集') }}
            </RouterLink>
            <RouterLink
              v-if="training.official_publication_id"
              class="el-button"
              :to="{
                name: 'official-training-detail',
                params: { id: training.official_publication_id },
              }"
            >
              {{ t('查看官方训练') }}
            </RouterLink>
            <el-button
              v-else-if="canPublishOfficial && training.items.length"
              :disabled="loading || !!saving || training.items.some((item) => !item.available)"
              @click="openPublication"
            >
              {{ t('发布为官方训练') }}
            </el-button>
            <el-button
              v-if="canPublishTeam && training.items.length"
              :disabled="loading || !!saving || training.items.some((item) => !item.available)"
              @click="openTeamPublication"
            >
              {{ t('发布给团队') }}
            </el-button>
            <RouterLink
              v-if="teamPublication"
              class="el-button"
              :to="{ name: 'team-training-detail', params: teamPublication }"
            >
              {{ t('查看团队训练') }}
            </RouterLink>
            <el-button :disabled="loading || !!saving" @click="load(true)"
              ><UiIcon name="refresh" /> {{ t('刷新进度') }}</el-button
            >
          </div>
        </div>
        <div class="training-progress">
          <progress
            :value="training.completed_count"
            :max="training.item_count || 1"
            :aria-label="t('训练集完成进度')"
          />
          <span>{{ t('{0} / {1} 道已完成', training.completed_count, training.item_count) }}</span>
        </div>
      </header>
      <ElDialog
        v-if="canPublishOfficial"
        v-model="confirmingPublication"
        :title="t('发布官方训练')"
        width="min(92vw, 520px)"
      >
        <p>
          <strong>{{ training.title }}</strong>
        </p>
        <p>{{ t('发布后全站可浏览下列题目。各账号的练习进度、笔记和自评分别保存。') }}</p>
        <p>{{ t('题单提示上限为 {0}。', training.max_hint_level ?? 'L3') }}</p>
        <ol class="publication-exercises">
          <li v-for="item in training.items" :key="item.id">{{ item.title }}</li>
        </ol>
        <p v-if="publicationError" role="alert">{{ publicationError }}</p>
        <template #footer>
          <el-button :disabled="!!saving" @click="confirmingPublication = false">{{
            t('取消')
          }}</el-button>
          <el-button
            type="primary"
            :loading="saving === 'publish-official'"
            @click="publishOfficial"
          >
            {{ t('确认公开发布') }}
          </el-button>
        </template>
      </ElDialog>
      <ElDialog
        v-if="canPublishTeam"
        v-model="confirmingTeamPublication"
        :title="t('发布团队训练')"
        width="min(92vw, 520px)"
      >
        <p>
          <strong>{{ training.title }}</strong>
        </p>
        <el-select
          v-model="teamChoice"
          value-key="id"
          filterable
          remote
          :remote-method="loadCaptainTeams"
          :loading="loadingTeams"
          :disabled="!!saving"
          :placeholder="t('选择你担任队长的团队')"
          :aria-label="t('发布团队')"
        >
          <el-option
            v-for="option in captainTeams"
            :key="option.id"
            :label="option.name"
            :value="option"
          />
          <template v-if="moreTeams" #footer
            ><el-button :loading="loadingTeams" @click="loadCaptainTeams(teamQuery, true)">{{
              t('加载更多')
            }}</el-button></template
          ></el-select
        >
        <template v-if="teamChoice">
          <p>{{ t('发布后，只有「{0}」的正式成员可以查看这份题单。', teamChoice.name) }}</p>
          <p class="muted">{{ teamChoice.description }}</p>
        </template>
        <p>{{ t('各成员的练习进度、笔记和难度自评分别保存。') }}</p>
        <p>{{ t('题单提示上限为 {0}。', training.max_hint_level ?? 'L3') }}</p>
        <ol class="publication-exercises">
          <li v-for="item in training.items" :key="item.id">{{ item.title }}</li>
        </ol>
        <p v-if="publicationError" role="alert">{{ publicationError }}</p>
        <template #footer>
          <el-button :disabled="!!saving" @click="confirmingTeamPublication = false">{{
            t('取消')
          }}</el-button>
          <el-button
            type="primary"
            :disabled="!teamChoice"
            :loading="saving === 'publish-team'"
            @click="publishToTeam"
          >
            {{ t('确认发布给该团队') }}
          </el-button>
        </template>
      </ElDialog>
      <nav class="panel training-nav" :aria-label="t('训练集详情')">
        <RouterLink
          :to="{ path: route.path }"
          :aria-current="tab === 'overview' ? 'page' : undefined"
        >
          <UiIcon name="reading" /> {{ t('训练简介') }}
        </RouterLink>
        <RouterLink :to="problemList" :aria-current="tab === 'problems' ? 'page' : undefined">
          <UiIcon name="problems" /> {{ t('题目列表') }}
        </RouterLink>
        <RouterLink
          :to="openNote(selectedProblem?.id)"
          :aria-current="tab === 'notes' ? 'page' : undefined"
        >
          <UiIcon name="document" /> {{ t('训练笔记') }}
        </RouterLink>
      </nav>
      <section v-if="selectedProblem" class="training-practice" :aria-label="t('训练练习')">
        <div class="practice-toolbar">
          <RouterLink class="text-link" :to="problemList">{{ t('返回题目列表') }}</RouterLink>
          <span class="small muted">{{
            t('第 {0} / {1} 题', selectedProblem.position + 1, training.item_count)
          }}</span>
        </div>
        <ProblemWorkspaceView
          :key="selectedProblem.problem_version_id"
          :version-id="selectedProblem.problem_version_id"
          :training-id="training.id"
          @submission-completed="load(true)"
        >
          <template #notes>
            <TrainingNoteEditor
              :model-value="notes[selectedProblem.id] ?? ''"
              :item-id="selectedProblem.id"
              :title="selectedProblem.title"
              :saved="selectedProblem.note"
              :disabled="!!saving"
              :saving="saving === 'note:' + selectedProblem.id"
              @update:model-value="notes[selectedProblem.id] = $event"
              @save="saveNote(selectedProblem.id)"
            />
          </template>
        </ProblemWorkspaceView>
      </section>
      <PanelCard v-else-if="tab === 'problems'" :title="t('训练题单')" icon="problems">
        <template #actions>
          <el-button text size="small" :aria-pressed="showTags" @click="showTags = !showTags">{{
            showTags ? t('隐藏知识点') : t('显示知识点')
          }}</el-button>
        </template>
        <p v-if="route.query.problem" role="status" class="small muted">
          {{ t('该题目当前无法打开，请从下方重新选择。') }}
        </p>
        <div v-if="training.items.length" class="training-table">
          <table>
            <thead>
              <tr>
                <th scope="col">{{ t('进度') }}</th>
                <th scope="col">{{ t('题目标识') }}</th>
                <th scope="col">{{ t('题目') }}</th>
                <th scope="col">{{ t('难度') }}</th>
                <th v-if="showTags" scope="col">{{ t('知识点') }}</th>
                <th scope="col">{{ t('通过率') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in training.items" :key="item.id">
                <td>
                  <span :class="{ 'completed-status': item.progress === 'completed' }">{{
                    progressLabels[item.progress]
                  }}</span>
                </td>
                <td class="mono small">{{ item.slug }}</td>
                <th scope="row">
                  <RouterLink v-if="item.available" :to="openProblem(item.problem_version_id)">{{
                    item.title
                  }}</RouterLink>
                  <span v-else>{{ t('{0}（当前不可用）', item.title) }}</span>
                </th>
                <td>
                  <DifficultyTag
                    :value="item.difficulty ? trainingDifficulties[item.difficulty] : t('未标注')"
                  />
                </td>
                <td v-if="showTags">{{ item.tags.join('、') || t('未标注') }}</td>
                <td>
                  <div v-if="rates[item.problem_version_id] != null" class="problem-rate">
                    <progress
                      :value="rates[item.problem_version_id] ?? 0"
                      max="100"
                      :aria-label="t('{0}通过率', item.title)"
                    />
                    {{ rates[item.problem_version_id]?.toFixed(1) }}%
                  </div>
                  <span v-else class="small muted">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <el-empty v-else :description="t('此训练集没有题目')" />
      </PanelCard>
      <PanelCard v-else-if="tab === 'notes'" :title="t('训练笔记')" icon="document">
        <div v-if="selectedNote" class="training-notes">
          <nav class="note-list" :aria-label="t('按题查看笔记')">
            <RouterLink
              v-for="item in training.items"
              :key="item.id"
              :to="openNote(item.id)"
              :aria-current="item.id === selectedNote.id ? 'page' : undefined"
            >
              <span>{{ item.title }}</span>
              <span v-if="item.note" class="small muted">{{ t('已记录') }}</span>
            </RouterLink>
          </nav>
          <TrainingNoteEditor
            :model-value="notes[selectedNote.id] ?? ''"
            :item-id="selectedNote.id"
            :title="selectedNote.title"
            :saved="selectedNote.note"
            :disabled="!!saving"
            :saving="saving === 'note:' + selectedNote.id"
            @update:model-value="notes[selectedNote.id] = $event"
            @save="saveNote(selectedNote.id)"
          />
        </div>
        <el-empty v-else :description="t('此训练集没有题目')" />
      </PanelCard>
      <div v-else class="training-overview">
        <PanelCard :title="t('计划信息')" icon="trainings"
          ><dl class="details-list">
            <div>
              <dt>{{ t('创建时间') }}</dt>
              <dd>{{ displayTime(training.created_at) }}</dd>
            </div>
            <div v-if="training.previous_plan_id">
              <dt>{{ t('计划来源') }}</dt>
              <dd>
                <RouterLink class="text-link" :to="'/trainings/' + training.previous_plan_id">
                  {{ t('上一轮计划') }}
                </RouterLink>
              </dd>
            </div>
            <div>
              <dt>{{ t('完成进度') }}</dt>
              <dd>{{ training.completed_count }} / {{ training.item_count }}</dd>
            </div>
            <div>
              <dt>{{ t('目标知识点') }}</dt>
              <dd>{{ training.parameters.tags?.join(' / ') || t('不限') }}</dd>
            </div>
            <div v-if="training.schedule?.goal">
              <dt>{{ t('训练目标') }}</dt>
              <dd>{{ training.schedule.goal }}</dd>
            </div>
            <div v-if="training.schedule">
              <dt>{{ t('训练节奏') }}</dt>
              <dd v-if="training.schedule.purpose === 'focused_training'">
                {{ t('每日 {0} 分钟', training.schedule.daily_minutes) }}
              </dd>
              <dd v-else>
                {{
                  t(
                    '周期 {0} 天 · 每周 {1} 次',
                    training.schedule.cycle_days,
                    training.schedule.sessions_per_week,
                  )
                }}
                <template v-if="training.schedule.available_minutes != null">
                  {{ t('· 本次安排 {0} 分钟', training.schedule.available_minutes) }}
                </template>
              </dd>
            </div>
            <div>
              <dt>{{ t('规则版本') }}</dt>
              <dd>{{ training.rule_version }}</dd>
            </div>
            <div v-if="training.parameters.ranking_profile">
              <dt>{{ t('排序侧重') }}</dt>
              <dd>{{ trainingRankingLabels[training.parameters.ranking_profile] }}</dd>
            </div>
          </dl>
        </PanelCard>
        <PanelCard :title="t('训练简介')" icon="reading">
          <p v-if="training.schedule?.goal">{{ training.schedule.goal }}</p>
          <TrainingGoalCoverage v-if="training.goal_coverage" :coverage="training.goal_coverage" />
          <p class="small muted">
            {{ t('通过本计划所选题目版本即记为完成，只统计计划创建后的本人评测。') }}
          </p>
          <form class="overview-actions training-hint-setting" @submit.prevent="saveHintCeiling">
            <label>
              {{ t('训练提示上限') }}
              <select v-model="hintCeiling" :disabled="!!saving">
                <option v-for="{ value, label } in availableHintLevels" :key="value" :value="value">
                  {{ value }} · {{ label }}
                </option>
              </select>
            </label>
            <el-button
              native-type="submit"
              :disabled="!!saving || hintCeiling === (training.max_hint_level ?? 'L3')"
              :loading="saving === 'hint-ceiling'"
              >{{ t('保存上限') }}</el-button
            >
          </form>
          <p v-if="training.publication_max_hint_level" class="small muted">
            {{ t('共享题单提示上限为 {0}。', training.publication_max_hint_level) }}
          </p>
          <div class="overview-actions">
            <RouterLink class="el-button el-button--primary" :to="problemList">{{
              t('打开题单')
            }}</RouterLink>
            <el-button
              :disabled="loading || !!saving"
              :loading="saving === 'follow-up'"
              @click="followUp()"
              >{{ t('生成下一轮') }}</el-button
            >
          </div>
          <details v-if="training.schedule" class="follow-up-pace native-form">
            <DisclosureHeading icon="clock" tone="accent">{{
              t('调整下一轮节奏')
            }}</DisclosureHeading>
            <form class="stack" @submit.prevent="followUpAtNewPace">
              <label v-if="training.schedule.purpose === 'focused_training'">
                {{ t('每日分钟数') }}
                <input
                  v-model.number="dailyMinutes"
                  type="number"
                  min="5"
                  max="180"
                  required
                  :disabled="!!saving"
                />
              </label>
              <template v-else>
                <label>
                  {{ t('复习周期（天）') }}
                  <input
                    v-model.number="cycleDays"
                    type="number"
                    min="7"
                    max="90"
                    required
                    :disabled="!!saving"
                  />
                </label>
                <label>
                  {{ t('每周次数') }}
                  <input
                    v-model.number="sessionsPerWeek"
                    type="number"
                    min="1"
                    max="7"
                    required
                    :disabled="!!saving"
                  />
                </label>
              </template>
              <el-button
                native-type="submit"
                :loading="saving === 'follow-up'"
                :disabled="!!saving"
              >
                {{ t('按新节奏生成下一轮') }}
              </el-button>
            </form>
          </details>
        </PanelCard>
      </div>
    </div>
    <p v-else-if="!loading && !error">{{ t('暂无计划数据。') }}</p>
  </template>
</template>

<style>
.app-main:has(.training-detail--practice) {
  margin: 12px auto;
}
.app-shell:has(.training-detail--practice) .app-footer {
  display: none;
}
</style>

<style scoped>
.training-hero-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.publication-exercises {
  max-height: 17rem;
  overflow: auto;
  padding-inline-start: 1.35rem;
}
.publication-exercises li {
  padding-block: 0.25rem;
}
.training-detail {
  display: grid;
  gap: 0.9rem;
}
.training-hero {
  padding: 1.2rem 1.4rem;
}
.training-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.75rem;
}
.training-title h1 {
  margin-top: 0.5rem;
  color: var(--strong-ink);
  font-size: clamp(1.35rem, 2.2vw, 1.85rem);
}
.training-progress {
  display: flex;
  align-items: center;
  gap: 0.85rem;
  margin-top: 1rem;
  color: var(--secondary-ink);
  font-size: 0.82rem;
}
.training-progress progress {
  flex: 1;
  min-width: 0;
  height: 0.8rem;
  accent-color: var(--el-color-success);
}
.training-progress progress::-webkit-progress-value {
  background: var(--el-color-success);
}
.training-progress progress::-moz-progress-bar {
  background: var(--el-color-success);
}
.training-detail--practice {
  gap: 0.55rem;
}
.training-detail--practice .training-hero {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(12rem, 30%);
  align-items: center;
  gap: 1rem;
  padding: 0.55rem 0.85rem;
}
.training-detail--practice .training-title h1 {
  margin: 0;
  font-size: 1.2rem;
}
.training-detail--practice .training-title .tag {
  display: none;
}
.training-detail--practice .training-progress {
  margin-top: 0;
}
@media (max-width: 700px) {
  .training-detail--practice .training-hero {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.5rem;
  }
}
.training-nav {
  display: flex;
  align-items: stretch;
  gap: 0.4rem;
  padding-inline: 0.7rem;
}
.training-nav a {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.7rem 0.75rem;
  border-bottom: 2px solid transparent;
}
.training-nav a[aria-current='page'] {
  color: var(--accent-ink);
  border-color: var(--blue);
}
.training-overview {
  display: grid;
  grid-template-columns: minmax(14rem, 1fr) minmax(0, 2fr);
  gap: 0.9rem;
  align-items: start;
}
.overview-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-block: 1rem;
}
.overview-actions .el-button {
  margin: 0;
}
.training-hint-setting,
.training-hint-setting label {
  align-items: center;
}
.training-hint-setting label {
  display: flex;
  flex-wrap: wrap;
  gap: 0.55rem;
  font-size: 0.86rem;
}
.training-hint-setting select {
  min-height: 2rem;
  padding: 0.2rem 0.55rem;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--body-ink);
  font: inherit;
}
.practice-toolbar {
  display: flex;
  gap: 0.75rem;
  align-items: center;
  margin-bottom: 0.55rem;
}
.problem-rate {
  display: flex;
  gap: 0.45rem;
  align-items: center;
  white-space: nowrap;
}
.problem-rate progress {
  width: clamp(3rem, 8vw, 8rem);
  accent-color: var(--blue);
}
.completed-status {
  color: var(--success-ink);
  font-weight: 600;
}
.training-notes {
  display: grid;
  grid-template-columns: minmax(10rem, 14rem) minmax(0, 1fr);
  gap: 1rem;
  align-items: start;
}
.note-list {
  display: grid;
  gap: 0.35rem;
  border-inline-end: 1px solid var(--line);
  padding-inline-end: 0.75rem;
}
.note-list a {
  display: flex;
  justify-content: space-between;
  gap: 0.45rem;
  padding: 0.55rem;
  border-radius: var(--el-border-radius-base);
  overflow-wrap: anywhere;
}
.note-list a[aria-current='page'] {
  background: var(--accent-bg);
  color: var(--accent-ink);
}
@media (max-width: 700px) {
  .training-overview,
  .training-notes {
    grid-template-columns: minmax(0, 1fr);
  }
  .note-list {
    border-inline-end: 0;
    border-bottom: 1px solid var(--line);
    padding: 0 0 0.5rem;
  }
}
.follow-up-pace {
  border-top: 1px solid var(--line);
  padding-block: 0.75rem 0.5rem;
}
.follow-up-pace > summary {
  margin-bottom: 0.75rem;
  cursor: pointer;
  color: var(--el-text-color-primary);
}
.follow-up-pace label {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(4rem, 0.75fr);
  align-items: center;
  gap: 0.6rem;
}
.follow-up-pace button {
  justify-self: start;
}
</style>
