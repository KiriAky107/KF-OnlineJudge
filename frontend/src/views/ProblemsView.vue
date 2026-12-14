<script setup lang="ts">
import RequestState from '../components/RequestState.vue'
import { useFeedback } from '../i18n/feedback'
import { locale, t } from '../i18n'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useListQuery } from '../composables/useListQuery'
import { useSession } from '../composables/useSession'
import { difficultyName, difficultyLabels, passRate } from '../lib/presentation'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import DifficultyTag from '../components/DifficultyTag.vue'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'

type Problem = components['schemas']['CatalogProblem']
type Difficulty = NonNullable<Problem['difficulty']>
const difficultyOptions = computed(
  () => Object.entries(difficultyLabels.value) as [Difficulty, string][],
)
const items = ref<Problem[]>([])
const { user } = useSession()
const { field, choice, after: current, pageNumber, forward, back } = useListQuery()
const search = field('search')
const difficulty = field('difficulty')
const tag = field('tag')
const allTags = ref<string[]>([])
const status = choice('status', ['solved', 'attempted', 'unsolved'] as const)
const statuses = { unsolved: '未尝试', attempted: '尝试过', solved: '已通过' } as const
function solveLabel(value: Problem['solve_status']) {
  return value ? t(statuses[value]) : '—'
}
const levels = ref<components['schemas']['DifficultyLevel'][]>([])
const levelRequest = new AbortController()
const showTags = ref(true)
const pointedVersion = ref<string>()
const focusedVersion = ref<string>()
const activeProblem = computed(() =>
  items.value.find((item) => item.version_id === (pointedVersion.value ?? focusedVersion.value)),
)
const scoreLevels = computed(() => {
  const published = new Map(levels.value.map((level) => [level.key, level]))
  for (const { difficulty_level: level } of items.value) {
    if (level) published.set(level.key, level)
  }
  return [...published.values()].sort((a, b) => a.score - b.score)
})
const error = useFeedback()
const busy = ref(false)
const next = ref<string | null>(null)
let request: AbortController | undefined
let generation = 0

const tags = computed(() =>
  [...new Set(items.value.flatMap((problem) => problem.tags ?? []))].sort((a, b) =>
    a.localeCompare(b, locale.value),
  ),
)
const distribution = computed(() => {
  const counts = { easy: 0, medium: 0, hard: 0, unrated: 0 }
  for (const item of items.value) counts[item.difficulty ?? 'unrated']++
  return [
    ...difficultyOptions.value.map(([key, label]) => ({ label, count: counts[key], color: key })),
    { label: t('未标注'), count: counts.unrated, color: 'unrated' },
  ]
})

async function load(after?: string) {
  request?.abort()
  const epoch = ++generation
  const controller = new AbortController()
  request = controller
  error.value = ''
  busy.value = true

  pointedVersion.value = focusedVersion.value = undefined
  try {
    const page = unwrap(
      await api.GET('/api/v1/problems', {
        params: {
          query: {
            after,
            limit: 20,
            search: search.value.trim() || undefined,
            difficulty_key: difficulty.value || undefined,
            tag: tag.value || undefined,
            solve_status: user.value ? status.value : undefined,
          },
        },
        signal: controller.signal,
      }),
    )
    if (epoch !== generation) return
    items.value = page.items
    next.value = page.next_after
  } catch (cause) {
    if (epoch === generation) {
      error.value = () => errorText(cause)
      items.value = []
      next.value = null
    }
  } finally {
    if (epoch === generation) busy.value = false
  }
}

function chooseTag(value: string) {
  tag.value = tag.value === value ? undefined : value
}
const verdictLabels = computed(
  () =>
    [
      ['accepted', 'AC', t('通过'), 'success'],
      ['wrong_answer', 'WA', t('答案错误'), 'danger'],
      ['presentation_error', 'PE', t('格式错误'), 'danger'],
      ['compilation_error', 'CE', t('编译错误'), 'warning'],
      ['runtime_error', 'RE', t('运行错误'), 'danger'],
      ['time_limit_exceeded', 'TLE', t('运行超时'), 'warning'],
      ['memory_limit_exceeded', 'MLE', t('内存超限'), 'warning'],
      ['output_limit_exceeded', 'OLE', t('输出超限'), 'warning'],
    ] as const,
)

function pointAt(row: Problem) {
  pointedVersion.value = row.version_id
}

function leaveCell(row: Problem, _column: unknown, cell: HTMLElement, event: MouseEvent) {
  if (
    pointedVersion.value === row.version_id &&
    !(event.relatedTarget instanceof Node && cell.parentElement?.contains(event.relatedTarget))
  ) {
    pointedVersion.value = undefined
  }
}

watch(
  [search, difficulty, tag, status, current, () => user.value?.id],
  ([nextSearch], [lastSearch], cleanup) => {
    request?.abort()
    generation++
    next.value = null
    items.value = []
    error.value = ''
    busy.value = true
    const timer = setTimeout(
      () => void load(current.value),
      lastSearch === undefined || nextSearch === lastSearch ? 0 : 200,
    )
    cleanup(() => clearTimeout(timer))
  },
  { immediate: true },
)
onMounted(() => {
  void api
    .GET('/api/v1/problems/overview', { signal: levelRequest.signal })
    .then(({ data }) => {
      if (data) allTags.value = Object.keys(data.tag_counts)
    })
    .catch(() => {})
  void api
    .GET('/api/v1/problems/difficulty-levels', { signal: levelRequest.signal })
    .then(({ data }) => {
      if (data) levels.value = data
    })
    .catch(() => {})
})
onBeforeUnmount(() => {
  generation++
  request?.abort()
  levelRequest.abort()
})
</script>

<template>
  <PageHeading :title="t('题库')" />
  <div class="catalog">
    <PanelCard
      :data-list-loading="busy || undefined"
      class="roomy-panel"
      :title="t('题目列表')"
      icon="problems"
    >
      <div class="catalog-search">
        <el-input
          v-model="search"
          :placeholder="t('搜索题号或题目')"
          :aria-label="t('搜索题目')"
          :maxlength="80"
          clearable
        />
        <el-select
          v-model="tag"
          style="width: min(14rem, 100%)"
          filterable
          clearable
          :placeholder="t('按标签筛选')"
          :aria-label="t('按标签筛选')"
        >
          <el-option v-for="label in allTags" :key="label" :value="label" :label="label" />
        </el-select>
        <label class="catalog-tag-toggle"
          ><input v-model="showTags" type="checkbox" />{{ t('显示标签') }}</label
        >
      </div>
      <div v-if="user" class="catalog-filters" role="group" :aria-label="t('个人状态')">
        <span class="muted">{{ t('个人状态') }}</span>
        <el-button
          size="small"
          :type="!status ? 'primary' : 'default'"
          :aria-pressed="!status"
          @click="status = undefined"
          >{{ t('全部') }}</el-button
        >
        <el-button
          v-for="(label, key) in statuses"
          :key="key"
          size="small"
          :type="status === key ? 'primary' : 'default'"
          :aria-pressed="status === key"
          @click="status = key"
          >{{ t(label) }}</el-button
        >
      </div>
      <div class="catalog-filters" role="group" :aria-label="t('按难度筛选')">
        <span class="muted">{{ t('难度') }}</span>
        <el-button
          size="small"
          :type="!difficulty ? 'primary' : 'default'"
          :aria-pressed="!difficulty"
          @click="difficulty = undefined"
          >{{ t('全部') }}</el-button
        >
        <el-button
          v-for="level in levels"
          :key="level.key"
          size="small"
          :type="difficulty === level.key ? 'primary' : 'default'"
          :aria-pressed="difficulty === level.key"
          @click="difficulty = level.key"
          >{{ difficultyName(level) }}</el-button
        >
      </div>
      <RequestState v-if="error" kind="error" :message="error" :retry="() => load(current)" />
      <RequestState
        v-else-if="busy"
        :kind="items.length ? 'refresh' : 'loading'"
        :message="items.length ? t('刷新中…') : t('正在加载…')"
      />
      <RequestState v-else-if="!items.length" kind="empty" :message="t('没有符合条件的题目')">
        <RouterLink class="text-link" to="/problems">{{ t('清空筛选') }}</RouterLink>
      </RequestState>
      <div class="mobile-records">
        <RouterLink
          v-for="row in items"
          :key="row.version_id"
          :to="'/problems/' + encodeURIComponent(row.slug)"
          class="record-link"
        >
          <strong>{{ row.slug }} · {{ row.title }}</strong>
          <span v-if="user">{{ solveLabel(row.solve_status) }}</span>
          <span v-if="row.difficulty">{{ difficultyLabels[row.difficulty as Difficulty] }}</span>
          <span v-if="row.judged_submissions > 0"
            >{{ t('通过率') }}
            {{ passRate(row.accepted_submissions, row.judged_submissions).toFixed(1) }}%</span
          >
          <small v-if="showTags">{{ row.tags?.join(' · ') }}</small>
        </RouterLink>
      </div>
      <el-table
        v-if="items.length"
        class="desktop-records"
        :data="items"
        stripe
        :empty-text="busy ? t('正在加载…') : t('没有符合条件的题目')"
        @cell-mouse-enter="pointAt"
        @cell-mouse-leave="leaveCell"
        @mouseleave="pointedVersion = undefined"
      >
        <el-table-column v-if="user" :label="t('个人状态')" width="106">
          <template #default="{ row }">
            <el-tag
              v-if="row.solve_status && row.solve_status !== 'unsolved'"
              :type="row.solve_status === 'solved' ? 'success' : 'warning'"
              size="small"
              >{{ solveLabel(row.solve_status) }}</el-tag
            >
            <span v-else class="muted small">{{ solveLabel(row.solve_status) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="slug" :label="t('题号')" min-width="104">
          <template #default="{ row }"
            ><span class="mono muted">{{ row.slug }}</span></template
          >
        </el-table-column>
        <el-table-column :label="t('题目')" min-width="160">
          <template #default="{ row }">
            <RouterLink
              :to="'/problems/' + encodeURIComponent(row.slug)"
              class="text-link"
              @focus="focusedVersion = row.version_id"
              @blur="focusedVersion = undefined"
            >
              {{ row.title }}
            </RouterLink>
          </template>
        </el-table-column>
        <el-table-column :label="t('难度')" min-width="125">
          <template #default="{ row }">
            <DifficultyTag
              v-if="row.difficulty"
              :value="difficultyLabels[row.difficulty as Difficulty]"
              :level="row.difficulty_level"
            />
            <span v-else class="muted">{{ t('未标注') }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="showTags" :label="t('标签')" min-width="164">
          <template #default="{ row }">
            <div class="catalog-tags">
              <el-button
                v-for="label in row.tags ?? []"
                :key="label"
                size="small"
                text
                @click="chooseTag(label)"
              >
                {{ label }}
              </el-button>
            </div>
          </template>
        </el-table-column>
        <el-table-column
          prop="total_submissions"
          :label="t('提交总数')"
          min-width="115"
          align="right"
        >
          <template #default="{ row }">
            <span class="tabular">{{ row.total_submissions ?? '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('通过率')" min-width="156">
          <template #default="{ row }">
            <div
              class="pass-rate"
              tabindex="0"
              :aria-label="
                row.title +
                t('通过率，') +
                (row.judged_submissions > 0
                  ? passRate(row.accepted_submissions, row.judged_submissions).toFixed(1) + '%'
                  : t('暂无评测'))
              "
              @focus="focusedVersion = row.version_id"
              @blur="focusedVersion = undefined"
            >
              <template v-if="row.judged_submissions > 0">
                <div
                  class="pass-rate-fill"
                  :style="{
                    width: passRate(row.accepted_submissions, row.judged_submissions) + '%',
                  }"
                  aria-hidden="true"
                />
                <span class="pass-rate-label tabular">
                  {{ passRate(row.accepted_submissions, row.judged_submissions).toFixed(1) }}%
                </span>
              </template>
              <span v-else class="pass-rate-label muted">{{ t('暂无评测') }}</span>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <div class="pagination-row">
        <span aria-live="polite">{{ t('第 {0} 页 · {1} 道题', pageNumber, items.length) }}</span>
        <el-button :disabled="busy || !current" @click="back">{{ t('上一页') }}</el-button>
        <el-button :disabled="busy || !next" @click="forward(next)">{{ t('下一页') }}</el-button>
      </div>
    </PanelCard>

    <aside class="catalog-side" :aria-label="t('题库概览')">
      <PanelCard
        :title="activeProblem ? t('题目判定分布') : t('本页难度')"
        class="catalog-distribution"
      >
        <template v-if="activeProblem">
          <p class="distribution-title">{{ activeProblem.title }}</p>
          <template v-if="activeProblem.judged_submissions">
            <p class="small muted">{{ t('{0} 次有效评测', activeProblem.judged_submissions) }}</p>
            <div
              v-for="[verdict, label, fullLabel, tone] in verdictLabels"
              :key="verdict"
              class="distribution-row verdict-row"
              :data-tone="tone"
            >
              <abbr :title="fullLabel">{{ label }}</abbr>
              <div class="distribution-track" aria-hidden="true">
                <div
                  :style="{
                    width:
                      passRate(
                        activeProblem.verdict_counts?.[verdict] ?? 0,
                        activeProblem.judged_submissions,
                      ) + '%',
                  }"
                />
              </div>
              <span class="tabular small">
                {{ activeProblem.verdict_counts?.[verdict] ?? 0 }} ·
                {{
                  passRate(
                    activeProblem.verdict_counts?.[verdict] ?? 0,
                    activeProblem.judged_submissions,
                  ).toFixed(1)
                }}%
              </span>
            </div>
          </template>
          <p v-else class="muted">{{ t('暂无有效评测') }}</p>
        </template>
        <template v-else>
          <div
            v-for="row in distribution"
            :key="row.label"
            class="distribution-row"
            :data-level="row.color"
          >
            <span>{{ row.label }}</span>
            <div class="distribution-track" aria-hidden="true">
              <div :style="{ width: passRate(row.count, items.length) + '%' }" />
            </div>
            <span class="tabular">{{ row.count }}</span>
          </div>
        </template>
      </PanelCard>
      <PanelCard class="roomy-panel" :title="t('本页标签')">
        <div v-if="tags.length" class="catalog-tags">
          <el-button
            v-for="label in tags"
            :key="label"
            size="small"
            :type="tag === label ? 'primary' : 'default'"
            :aria-pressed="tag === label"
            @click="chooseTag(label)"
            >{{ label }}</el-button
          >
        </div>
        <span v-else class="muted">{{ t('本页暂无标签') }}</span>
      </PanelCard>
      <PanelCard class="roomy-panel" :title="t('难度分')">
        <div v-if="activeProblem" class="score-selection">
          <span>{{ activeProblem.title }}</span>
          <strong v-if="activeProblem.difficulty_level" class="tabular">
            {{ activeProblem.difficulty_level.score }}
          </strong>
          <span v-else class="muted">{{ t('未标注') }}</span>
        </div>
        <dl v-if="scoreLevels.length" class="details-list score-list">
          <div v-for="level in scoreLevels" :key="level.key">
            <dt><DifficultyTag :value="level.label" :level="level" /></dt>
            <dd class="tabular">{{ level.score }}</dd>
          </div>
        </dl>
        <p v-else-if="!activeProblem" class="muted">{{ t('暂无难度分') }}</p>
      </PanelCard>
    </aside>
  </div>
</template>

<style scoped>
.catalog {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(15rem, 19rem);
  align-items: start;
  gap: clamp(16px, 1.7vw, 24px);
}
.catalog-side {
  display: grid;
  gap: clamp(16px, 1.7vw, 24px);
  min-width: 0;
  position: sticky;
  top: var(--site-header-height, 3.8rem);
}
.catalog-search,
.catalog-filters,
.catalog-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
}
.catalog-search {
  justify-content: space-between;
  margin-bottom: 16px;
}
.catalog-search .el-input {
  width: min(100%, 25rem);
}
.catalog-tag-toggle {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  cursor: pointer;
}
.catalog-tag-toggle input {
  accent-color: var(--el-color-primary);
}
.catalog-filters {
  margin-bottom: 16px;
}
.catalog-filters .el-button + .el-button,
.catalog-tags .el-button + .el-button {
  margin-left: 0;
}
.catalog-tags .el-button.is-text {
  height: auto;
  padding: 5px 7px;
  white-space: normal;
  overflow-wrap: anywhere;
}
.distribution-row {
  display: grid;
  grid-template-columns: 5.75rem minmax(0, 1fr) auto;
  align-items: center;
  gap: 0.5rem;
  margin-block: 0.55rem;
}
.catalog-distribution {
  min-height: 14rem;
}
.distribution-title {
  font-weight: 650;
  overflow-wrap: anywhere;
}
.verdict-row {
  grid-template-columns: 2.35rem minmax(0, 1fr) 5.2rem;
}
.verdict-row abbr {
  font-size: 0.76rem;
  font-weight: 650;
}
.score-selection {
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
  justify-content: space-between;
  padding-bottom: 0.55rem;
  border-bottom: 1px solid var(--line);
}
.score-list {
  margin: 0;
}
.distribution-row .tabular {
  text-align: right;
}
.pass-rate {
  text-align: right;
  position: relative;
  overflow: hidden;
  border-radius: 999px;
  background: var(--el-fill-color);
  line-height: 1.35rem;
  padding-inline: 0.65rem;
  font-size: 0.75rem;
}
.pass-rate-fill {
  position: absolute;
  inset: 0 auto 0 0;
  border-radius: inherit;
  background: var(--el-color-primary-light-5);
}
.pass-rate-label {
  position: relative;
}
.distribution-track {
  height: 0.45rem;
  overflow: hidden;
  border-radius: 999px;
  background: var(--el-fill-color);
}
.distribution-track > div {
  height: 100%;
  border-radius: inherit;
  background: var(--el-text-color-secondary);
}
[data-level='easy'] .distribution-track > div,
[data-tone='success'] .distribution-track > div {
  background: var(--el-color-success);
}
[data-level='medium'] .distribution-track > div,
[data-tone='warning'] .distribution-track > div {
  background: var(--el-color-warning);
}
[data-level='hard'] .distribution-track > div,
[data-tone='danger'] .distribution-track > div {
  background: var(--el-color-danger);
}
@media (max-width: 920px) {
  .catalog {
    grid-template-columns: minmax(0, 1fr);
  }
  .catalog-side {
    position: static;
  }
}
@media (max-width: 600px) {
  .catalog-search .el-input {
    width: 100%;
  }
}
</style>
