<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import { ElInputNumber, vLoading } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { trainingIntent } from '../api/trainingIntent'
import { trainingRankingLabels, type TrainingRankingProfile } from '../api/trainingRanking'
import type { components } from '../api/generated/schema'
import { useSession } from '../composables/useSession'
import { judgementLabel } from '../lib/judgementStatus'
import { displayTime } from '../lib/presentation'
import PageHeading from '../components/PageHeading.vue'
import UiIcon from '../components/UiIcon.vue'
import PanelCard from '../components/PanelCard.vue'
import TrainingFeedbackSource from '../components/TrainingFeedbackSource.vue'
import TrainingGoalCoverage from '../components/TrainingGoalCoverage.vue'
import TrainingNavigation from '../components/TrainingNavigation.vue'
import TrainingPrerequisites from '../components/TrainingPrerequisites.vue'
import TrainingTimingSource from '../components/TrainingTimingSource.vue'
const { user, refresh } = useSession()
const route = useRoute()
const router = useRouter()
const overviewError = useFeedback()
const overview = ref<components['schemas']['LearningOverview'] | null>(null)
const page = ref<components['schemas']['TrainingPage'] | null>(null)
const official = ref<components['schemas']['TrainingPublicationPage'] | null>(null)
const officialError = useFeedback()
const officialRequest = new AbortController()
function changeFilter(key: 'search' | 'source' | 'progress', value: string) {
  const query = { ...route.query }
  if (key === 'source' && value === 'official') delete query.progress
  if (!value || (key !== 'search' && value === 'all')) delete query[key]
  else query[key] = value
  void router.replace({ query, hash: route.hash })
}
const search = computed({
  get: () => (typeof route.query.search === 'string' ? route.query.search : ''),
  set: (value: string) => changeFilter('search', value),
})
const sourceFilter = computed(() => {
  const value = route.query.source
  return value === 'official' || value === 'mine' ? value : 'all'
})
const sourceFilters = computed(
  () => ({ all: t('全部'), official: t('官方'), mine: t('我的训练') }) as const,
)
const progressFilter = computed(() => {
  const value = route.query.progress
  return value === 'active' || value === 'completed' ? value : 'all'
})
const showOfficial = computed(() => sourceFilter.value !== 'mine' && progressFilter.value === 'all')
const progressFilters = computed(
  () => ({ all: t('全部'), active: t('待完成'), completed: t('已完成') }) as const,
)
const visiblePlans = computed(() => {
  const name = search.value.trim().toLocaleLowerCase()
  const matches = (plan: { title: string }) => plan.title.toLocaleLowerCase().includes(name)
  const officialRows = !showOfficial.value
    ? []
    : (official.value?.items ?? [])
        .filter(matches)
        .map((plan) => ({ source: 'official' as const, plan }))
  const personalRows =
    sourceFilter.value === 'official'
      ? []
      : (page.value?.items ?? [])
          .filter((plan) => {
            const complete = plan.item_count > 0 && plan.completed_count === plan.item_count
            return (
              matches(plan) &&
              (progressFilter.value === 'all' ||
                (progressFilter.value === 'completed' ? complete : !complete))
            )
          })
          .map((plan) => ({ source: 'mine' as const, plan }))
  return [...personalRows, ...officialRows]
})
const recommendations = ref<components['schemas']['LearningRecommendations'] | null>(null)
const title = ref(t('个人训练计划'))
const tags = ref('')
const coverEachGoal = ref(false)
const difficulty = ref<'' | 'easy' | 'medium' | 'hard'>('')
const rankingProfile = ref<'' | TrainingRankingProfile>('')
const count = ref(5)
const parameters = computed(() => ({
  tags: [
    ...new Set(
      tags.value
        .split(/[,，]/)
        .map((v) => v.trim())
        .filter(Boolean),
    ),
  ],
  difficulty: difficulty.value || null,
  count: count.value,
  cover_each_goal: coverEachGoal.value,
  ranking_profile: rankingProfile.value || null,
}))
const error = useFeedback()
const loading = ref(false)
const busy = ref(false)
let controller = new AbortController()
let action: AbortController | undefined
function clear() {
  controller.abort()
  action?.abort()
  controller = new AbortController()
  overviewError.value = ''
  overview.value = null
  page.value = null
  recommendations.value = null
  loading.value = false
  busy.value = false
  error.value = ''
}
async function load() {
  clear()
  if (!user.value) return
  const { signal } = controller
  loading.value = true
  void api
    .GET('/api/v1/learning/overview', { signal })
    .then(unwrap)
    .then((stats) => {
      if (!signal.aborted) overview.value = stats
    })
    .catch((cause) => {
      if (!signal.aborted) overviewError.value = () => errorText(cause)
    })
  try {
    const plans = unwrap(await api.GET('/api/v1/trainings', { signal }))
    if (!signal.aborted) page.value = plans
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}
async function recommend() {
  if (busy.value || !user.value) return
  action = new AbortController()
  const { signal } = action
  busy.value = true
  error.value = ''
  recommendations.value = null
  try {
    const result = unwrap(
      await api.POST('/api/v1/learning/recommendations', {
        body: parameters.value,
        signal,
        headers: csrfHeaders(),
      }),
    )
    if (!signal.aborted) recommendations.value = result
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
async function create() {
  if (busy.value || !user.value || !recommendations.value?.items.length) return
  action = new AbortController()
  const { signal } = action
  const owner = user.value.id
  busy.value = true
  error.value = ''
  try {
    const input = { ...parameters.value, title: title.value.trim() }
    const intent = trainingIntent(localStorage, owner, JSON.stringify(input))
    const result = unwrap(
      await api.POST('/api/v1/trainings', {
        body: { ...input, idempotency_key: intent.key },
        signal,
        headers: csrfHeaders(),
      }),
    )
    if (!signal.aborted) {
      intent.complete()
      await router.push('/trainings/' + result.id)
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
watch(parameters, () => {
  recommendations.value = null
})
watch(
  () => user.value?.id,
  () => {
    tags.value = ''
    coverEachGoal.value = false
    difficulty.value = ''
    rankingProfile.value = ''
    title.value = t('个人训练计划')
    void load()
  },
  { immediate: true },
)
onMounted(async () => {
  void api
    .GET('/api/v1/official-trainings', { signal: officialRequest.signal })
    .then(unwrap)
    .then((result) => {
      if (!officialRequest.signal.aborted) official.value = result
    })
    .catch((cause) => {
      if (!officialRequest.signal.aborted) officialError.value = () => errorText(cause)
    })
  if (!user.value) {
    try {
      await refresh()
    } catch (cause) {
      showActionError(cause)
    }
  }
})
const createDialogOpen = ref(false)
onBeforeUnmount(() => {
  officialRequest.abort()
  clear()
})
</script>
<template>
  <PageHeading :title="t('训练集')">
    <RouterLink
      v-if="user"
      class="el-button el-button--primary"
      :to="{ name: 'learning-assistant', query: { assistantTab: 'training' } }"
    >
      <UiIcon name="assistant" /> {{ t('让助手建训练集') }}
    </RouterLink>
    <el-button v-if="user" @click="createDialogOpen = true">
      <UiIcon name="settings" /> {{ t('按条件创建') }}
    </el-button>
    <RouterLink class="el-button" to="/trainings/assistant"
      ><UiIcon name="assistant" /> {{ t('学习助手') }}</RouterLink
    >
  </PageHeading>
  <TrainingNavigation :section="sourceFilter" />
  <section v-loading="loading" class="panel training-catalog" :aria-label="t('训练集列表')">
    <header>
      <h2>{{ t('训练集列表') }}</h2>
      <span aria-live="polite">{{ t('{0} 个', visiblePlans.length) }}</span>
    </header>
    <div class="training-filters">
      <label class="filter-row">
        <span><UiIcon name="search" /> {{ t('搜索') }}</span>
        <el-input
          v-model="search"
          clearable
          :aria-label="t('搜索训练集')"
          :placeholder="t('按名称搜索')"
        />
      </label>
      <div class="filter-row">
        <span>{{ t('来源') }}</span>
        <div class="filter-options" role="group" :aria-label="t('来源')">
          <button
            v-for="(label, key) in sourceFilters"
            :key="key"
            type="button"
            :aria-pressed="sourceFilter === key"
            @click="changeFilter('source', key)"
          >
            {{ label }}
          </button>
        </div>
      </div>
      <div v-if="sourceFilter !== 'official'" class="filter-row">
        <span>{{ t('进度') }}</span>
        <div class="filter-options" role="group" :aria-label="t('进度')">
          <button
            v-for="(label, key) in progressFilters"
            :key="key"
            type="button"
            :aria-pressed="progressFilter === key"
            @click="changeFilter('progress', key)"
          >
            {{ label }}
          </button>
        </div>
      </div>
    </div>
    <p v-if="progressFilter !== 'all' && sourceFilter !== 'mine'" class="small muted">
      {{ t('按课程或阶段选题，开始后在我的训练查看进度。') }}
    </p>
    <p v-if="officialError && showOfficial" class="catalog-empty" role="alert">
      {{ officialError }}
    </p>
    <p v-if="error && sourceFilter !== 'official'" class="catalog-empty" role="alert">
      {{ error }}
    </p>
    <div v-if="visiblePlans.length" class="training-table">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('训练名称') }}</th>
            <th scope="col">{{ t('权限') }}</th>
            <th scope="col">{{ t('进度') }}</th>
            <th scope="col">{{ t('题数') }}</th>
            <th scope="col">{{ t('创建时间') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="{ source, plan } in visiblePlans" :key="source + plan.id">
            <th scope="row">
              <RouterLink
                :to="{
                  name: source === 'official' ? 'official-training-detail' : 'training-detail',
                  params: { id: plan.id },
                }"
                >{{ plan.title }}</RouterLink
              >
            </th>
            <td>
              <span v-if="source === 'official'" class="tag">{{ t('官方') }}</span>
              <span v-else class="tag">{{ plan.is_public ? t('公开') : t('私有') }}</span>
            </td>
            <td>
              <div v-if="source === 'mine'" class="training-list-progress">
                <progress
                  :value="plan.completed_count"
                  :max="plan.item_count || 1"
                  :aria-label="t('完成进度')"
                />
                <span>{{ plan.completed_count }} / {{ plan.item_count }}</span>
              </div>
              <span v-else class="muted">{{ t('无个人进度') }}</span>
            </td>
            <td>{{ plan.item_count }}</td>
            <td>
              <time :datetime="plan.created_at">{{ displayTime(plan.created_at) }}</time>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="!official && !officialError && showOfficial" class="catalog-empty" role="status">
      {{ t('正在加载训练集…') }}
    </p>
    <el-empty v-else-if="!loading" :description="t('没有匹配的训练集')" />
    <p v-if="official?.truncated && showOfficial" class="small muted catalog-limit" role="status">
      {{ t('显示最近 50 个官方训练。') }}
    </p>
    <p
      v-if="page?.truncated && sourceFilter !== 'official'"
      class="small muted catalog-limit"
      role="status"
    >
      {{ t('显示最近 {0} 个训练集。', page.limit) }}
    </p>
  </section>
  <LoginPrompt v-if="!user && sourceFilter !== 'official'">
    {{ t('登录后查看本人的学习记录与训练计划') }}
  </LoginPrompt>
  <div v-if="user" class="stack">
    <el-dialog
      v-model="createDialogOpen"
      :title="t('按条件创建')"
      width="min(680px, 92vw)"
      destroy-on-close
    >
      <PanelCard :title="t('按目标生成计划')" icon="trainings" :subtitle="t('规则推荐')">
        <el-form label-position="top" :disabled="busy">
          <el-form-item :label="t('计划名称')"
            ><el-input v-model="title" maxlength="120"
          /></el-form-item>
          <el-form-item :label="t('目标知识点（逗号分隔，最多 10 个；可留空）')"
            ><el-input v-model="tags"
          /></el-form-item>
          <label class="small">
            <input v-model="coverEachGoal" type="checkbox" :disabled="busy" />
            {{ t('用不同题目覆盖各知识点') }}
          </label>
          <div class="filters">
            <el-select v-model="difficulty" :aria-label="t('目标难度')"
              ><el-option :label="t('不限难度')" value="" /><el-option
                :label="t('简单')"
                value="easy" /><el-option :label="t('中等')" value="medium" /><el-option
                :label="t('困难')"
                value="hard" /></el-select
            ><el-input-number v-model="count" :min="1" :max="10" :aria-label="t('题目数量')" />
          </div>
          <el-form-item :label="t('排序侧重')">
            <el-select v-model="rankingProfile" :aria-label="t('排序侧重')">
              <el-option :label="t('常规排序')" value="" />
              <el-option
                v-for="(label, profile) in trainingRankingLabels"
                :key="profile"
                :label="label"
                :value="profile"
              />
            </el-select>
          </el-form-item>
          <el-button :loading="busy" @click="recommend">{{ t('查看推荐候选') }}</el-button>
        </el-form>
        <template v-if="recommendations">
          <p class="small muted">
            {{ t('候选范围最多') }} {{ recommendations.candidate_limit }} {{ t('题。') }}
            {{ recommendations.candidates_truncated ? t('已截断，可缩小目标范围。') : '' }}
          </p>
          <TrainingGoalCoverage
            v-if="recommendations.goal_coverage"
            :coverage="recommendations.goal_coverage"
          />
          <p v-for="gap in recommendations.gaps" :key="gap" role="status">{{ gap }}</p>
          <el-empty
            v-if="!recommendations.items.length"
            :description="t('暂无匹配题目，可调整目标。')"
          />
          <ol>
            <li v-for="item in recommendations.items" :key="item.problem_version_id">
              <RouterLink :to="'/problems/' + item.problem_version_id">{{ item.title }}</RouterLink>
              <p>{{ item.reasons.join('；') }}</p>
              <TrainingTimingSource v-if="item.timing" :timing="item.timing" />
              <TrainingPrerequisites
                v-if="item.prerequisites?.length"
                :proofs="item.prerequisites"
              />
              <TrainingFeedbackSource
                v-if="item.feedback_evidence"
                :evidence="item.feedback_evidence"
                compact
              />
              <span class="small muted"
                >{{ item.tags.join(' / ') || t('未标注知识点') }} ·
                {{ item.difficulty || t('未标注难度') }}</span
              >
            </li>
          </ol>
          <p class="small muted">
            {{ t('保存时重新选题 · 规则版本 {0}', recommendations.rule_version) }}
          </p>
          <el-button
            type="primary"
            :loading="busy"
            :disabled="!recommendations.items.length || !title.trim()"
            @click="create"
            >{{ t('按当前条件生成并保存') }}</el-button
          >
        </template>
      </PanelCard>
    </el-dialog>
    <section class="panel training-overview-card">
      <details class="training-extra">
        <DisclosureHeading icon="rankings">{{ t('本人学习概况') }}</DisclosureHeading>
        <PanelCard :title="t('本人学习概况')" icon="submissions">
          <template #actions
            ><el-button :disabled="loading || busy" @click="load">{{
              t('刷新')
            }}</el-button></template
          >
          <p v-if="overviewError" role="alert">{{ overviewError }}</p>
          <template v-else-if="overview">
            <p class="small muted">
              {{ t('统计范围：') }} {{ displayTime(overview.since) }} {{ t('至') }}
              {{ displayTime(overview.generated_at) }} {{ t('，最多') }} {{ overview.limit }}
              {{ t('次提交。') }}
              {{ overview.truncated ? t('已截断，仅展示该范围最近记录。') : '' }}
            </p>
            <p v-if="overview.earliest_record_at" class="small muted">
              {{ t('本次样本最早记录：{0}', displayTime(overview.earliest_record_at)) }}
            </p>
            <p v-if="!overview.submission_count">{{ t('此范围内暂无学习记录。') }}</p>
            <template v-else>
              <div class="tag-list">
                <span class="tag">{{ t('{0} 次提交', overview.submission_count) }}</span
                ><span class="tag">{{ t('{0} 次普通判定', overview.ordinary_sample_count) }}</span
                ><span class="tag">{{ t('{0} 道独立题目', overview.distinct_problem_count) }}</span
                ><span class="tag">{{
                  t('{0} 道题至少一个版本 AC', overview.accepted_problem_count)
                }}</span>
              </div>
              <p class="small muted">{{ t('AC 仅对应通过的版本。知识点统计仅记录评测表现。') }}</p>
              <div class="tag-list">
                <span v-for="(value, verdict) in overview.verdict_counts" :key="verdict" class="tag"
                  >{{ judgementLabel('finished', verdict) }} {{ value }}</span
                >
              </div>
              <p v-for="tag in overview.tags" :key="tag.tag">
                {{
                  t(
                    '{0}：{1} 个有效样本，AC {2} 次，普通非 AC {3} 次',
                    tag.tag,
                    tag.sample_count,
                    tag.accepted_count,
                    tag.non_accepted_count,
                  )
                }}
              </p>
              <p v-if="overview.missing_metadata_count" class="small muted">
                {{
                  t(
                    '{0} 条记录缺少学习元数据，未推测知识点或难度。',
                    overview.missing_metadata_count,
                  )
                }}
              </p>
              <details>
                <DisclosureHeading icon="submissions" tone="muted">{{
                  t('最近提交与证据')
                }}</DisclosureHeading>
                <ul>
                  <li v-for="record in overview.recent" :key="record.submission_id">
                    <RouterLink :to="'/submissions/' + record.submission_id"
                      >{{ displayTime(record.submitted_at) }} ·
                      {{ judgementLabel(record.state, record.verdict) }}</RouterLink
                    >
                    ·
                    <RouterLink :to="'/problems/' + record.problem_version_id">{{
                      t('题目版本')
                    }}</RouterLink>
                  </li>
                </ul>
              </details>
            </template>
          </template>
        </PanelCard>
      </details>
    </section>
  </div>
</template>

<style scoped>
.catalog-empty {
  margin: 0;
  padding: 0 1.25rem 1.15rem;
}
.training-overview-card {
  padding: 0.85rem 1.25rem;
}
.training-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem 1.5rem;
  padding: 0.75rem 1.25rem 1rem;
  border-bottom: 1px solid var(--line);
}
.filter-row {
  display: flex;
  gap: 1rem;
  align-items: center;
}
.filter-row > span {
  flex: 0 0 4rem;
  font-weight: 600;
}
.filter-row .el-input {
  max-width: 22rem;
}
.filter-options {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.filter-options button {
  background: var(--surface);
  color: var(--secondary-ink);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 0.25rem 0.75rem;
}
.filter-options button[aria-pressed='true'] {
  background: var(--accent-bg);
  color: var(--accent-ink);
  border-color: var(--accent-border);
}
.training-catalog > header {
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
  padding: 1rem 1.25rem;
}
.training-catalog > header h2 {
  font-size: 1rem;
}
.training-catalog > header span {
  color: var(--muted);
  font-size: 0.8rem;
}
.training-catalog .training-table {
  padding: 0 0.75rem 0.75rem;
}
.training-catalog .training-table tbody tr:hover {
  background: var(--surface-soft);
}
.training-list-progress {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.training-list-progress progress {
  width: clamp(3rem, 9vw, 9rem);
  accent-color: var(--blue);
}
.catalog-limit {
  padding: 0 1.25rem 1rem;
}

.training-extra > summary {
  cursor: pointer;
  padding: 0.75rem 0;
}
</style>
