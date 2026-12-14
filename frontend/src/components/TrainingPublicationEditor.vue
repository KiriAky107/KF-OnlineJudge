<script setup lang="ts">
import { ElCheckbox } from 'element-plus'
import 'element-plus/es/components/checkbox/style/css'
import { computed, onBeforeUnmount, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { trainingDifficultyLabels } from '../lib/trainingSetChat'
import StatementMarkdown from './StatementMarkdown.vue'

type Detail = components['schemas']['ManagedTrainingDetail']
type Draft = components['schemas']['EditTrainingPublication']
type OfficialMetadata = Pick<
  components['schemas']['EditOfficialTraining'],
  'category' | 'difficulty'
>
type CatalogProblem = components['schemas']['CatalogProblem']

const props = defineProps<{ initial?: Detail; official?: boolean; saving: boolean }>()
const emit = defineEmits<{ save: [draft: Draft, metadata: OfficialMetadata]; cancel: [] }>()

const title = ref(props.initial?.title ?? '')
const description = ref(props.initial?.description ?? '')
const category = ref(props.initial?.category ?? '')
const difficulty = ref(props.initial?.difficulty ?? null)
const selected = ref(
  (props.initial?.items ?? []).map((item) => ({
    id: item.selected_version_id,
    slug: item.slug ?? '',
    title: item.title ?? '',
  })),
)
const draft = computed(() =>
  JSON.stringify([
    title.value,
    description.value,
    category.value,
    difficulty.value,
    selected.value,
  ]),
)
defineExpose({ draft })
const preview = ref(false)
const search = ref('')
const appliedSearch = ref('')
const matches = ref<CatalogProblem[]>([])
const cursor = ref<(string | undefined)[]>([undefined])
const next = ref<string | null>(null)
const searching = ref(false)
const searchError = useFeedback()
const canSave = computed(() => !!title.value.trim() && selected.value.length > 0)
let request = new AbortController()

async function searchCatalog(pages: (string | undefined)[]) {
  request.abort()
  request = new AbortController()
  const { signal } = request
  searching.value = true
  searchError.value = ''
  try {
    const page = unwrap(
      await api.GET('/api/v1/problems', {
        params: {
          query: { limit: 8, search: appliedSearch.value || undefined, after: pages.at(-1) },
        },
        signal,
      }),
    )
    if (!signal.aborted) {
      matches.value = page.items
      cursor.value = pages
      next.value = page.next_after
    }
  } catch (cause) {
    if (!signal.aborted) searchError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) searching.value = false
  }
}

function runSearch() {
  appliedSearch.value = search.value.trim()
  matches.value = []
  cursor.value = [undefined]
  next.value = null
  void searchCatalog(cursor.value)
}

function isSelected(problem: CatalogProblem) {
  return selected.value.some((item) => item.id === problem.version_id)
}

function cannotAdd(problem: CatalogProblem) {
  return (
    !isSelected(problem) &&
    (selected.value.length >= 10 || selected.value.some((item) => item.slug === problem.slug))
  )
}

function toggle(problem: CatalogProblem) {
  const index = selected.value.findIndex((item) => item.id === problem.version_id)
  if (index >= 0) selected.value.splice(index, 1)
  else if (!cannotAdd(problem))
    selected.value.push({ id: problem.version_id, slug: problem.slug, title: problem.title })
}

function move(index: number, direction: number) {
  const target = index + direction
  if (target < 0 || target >= selected.value.length) return
  const [item] = selected.value.splice(index, 1)
  selected.value.splice(target, 0, item)
}

function save(published: boolean) {
  if (!canSave.value || props.saving) return
  const fields = {
    title: title.value.trim(),
    description: description.value,
    published,
    problem_version_ids: selected.value.map((item) => item.id),
  }
  emit('save', fields, { category: category.value.trim(), difficulty: difficulty.value })
}

void searchCatalog(cursor.value)
onBeforeUnmount(() => request.abort())
</script>

<template>
  <el-form class="training-editor" label-position="top" :disabled="saving" @submit.prevent>
    <el-form-item :label="t('标题')" required>
      <el-input v-model="title" maxlength="120" />
    </el-form-item>
    <div v-if="official" class="training-editor-fields">
      <el-form-item :label="t('分类')">
        <el-input v-model="category" maxlength="64" />
      </el-form-item>
      <el-form-item :label="t('难度')">
        <el-select v-model="difficulty" :value-on-clear="null" clearable>
          <el-option
            v-for="(label, value) in trainingDifficultyLabels"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
      </el-form-item>
    </div>
    <el-form-item :label="t('训练简介（Markdown）')" for="training-description">
      <el-input
        id="training-description"
        v-model="description"
        type="textarea"
        :rows="4"
        maxlength="10000"
      />
      <el-button class="preview-button" text :aria-expanded="preview" @click="preview = !preview">
        {{ preview ? t('收起预览') : t('预览简介') }}
      </el-button>
      <div v-if="preview" class="training-description">
        <StatementMarkdown v-if="description.trim()" :source="description" />
        <span v-else class="muted">{{ t('暂无简介') }}</span>
      </div>
    </el-form-item>
    <div class="training-editor-fields exercise-columns">
      <section class="exercise-column">
        <h3>{{ t('搜索题目') }}</h3>
        <div class="catalog-search">
          <el-input
            v-model="search"
            :aria-label="t('题号或标题')"
            :placeholder="t('题号或标题')"
            maxlength="80"
            @keydown.enter.prevent="runSearch"
          />
          <el-button :loading="searching" @click="runSearch">{{ t('搜索') }}</el-button>
        </div>
        <p v-if="searchError" role="alert">{{ searchError }}</p>
        <p v-else-if="!searching && !matches.length" class="muted">{{ t('暂无匹配题目') }}</p>
        <ul v-if="matches.length" class="exercise-list">
          <li v-for="problem in matches" :key="problem.version_id">
            <el-checkbox
              :model-value="isSelected(problem)"
              :disabled="cannotAdd(problem)"
              @change="toggle(problem)"
            >
              <strong>{{ problem.slug }}</strong> {{ problem.title }}
            </el-checkbox>
          </li>
        </ul>
        <div v-if="cursor.length > 1 || next" class="editor-actions">
          <el-button
            size="small"
            :disabled="searching || cursor.length === 1"
            @click="searchCatalog(cursor.slice(0, -1))"
            >{{ t('上一页') }}</el-button
          >
          <el-button
            size="small"
            :disabled="searching || !next"
            @click="next && searchCatalog([...cursor, next])"
            >{{ t('下一页') }}</el-button
          >
        </div>
      </section>
      <section class="exercise-column">
        <h3>{{ t('已选题目（{0}/10）', selected.length) }}</h3>
        <p v-if="!selected.length" class="muted">{{ t('请选择至少一道公开题目。') }}</p>
        <ol class="exercise-order">
          <li v-for="(problem, index) in selected" :key="problem.id">
            <span
              ><strong v-if="problem.slug">{{ problem.slug }} </strong
              >{{ problem.title || t('题目暂不可用') }}</span
            >
            <div class="editor-actions">
              <el-button
                size="small"
                :aria-label="t('上移第 {0} 题', index + 1)"
                :disabled="index === 0"
                @click="move(index, -1)"
                >{{ t('上移') }}</el-button
              >
              <el-button
                size="small"
                :aria-label="t('下移第 {0} 题', index + 1)"
                :disabled="index === selected.length - 1"
                @click="move(index, 1)"
                >{{ t('下移') }}</el-button
              >
              <el-button
                size="small"
                :aria-label="t('移除第 {0} 题', index + 1)"
                @click="selected.splice(index, 1)"
                >{{ t('移除') }}</el-button
              >
            </div>
          </li>
        </ol>
      </section>
    </div>
    <div class="editor-actions save-actions">
      <el-button @click="emit('cancel')">{{ t('取消') }}</el-button>
      <el-button :disabled="!canSave" @click="save(false)">{{
        initial?.published ? t('保存并下架') : t('保存草稿')
      }}</el-button>
      <el-button type="primary" :disabled="!canSave" :loading="saving" @click="save(true)">
        {{ initial?.published ? t('保存修改') : t('发布') }}
      </el-button>
    </div>
  </el-form>
</template>

<style scoped>
.training-editor-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.training-editor :deep(.el-select) {
  width: 100%;
}
.training-description {
  width: 100%;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  padding: 12px 16px;
}
.preview-button {
  margin-top: 4px;
}
.exercise-columns {
  align-items: start;
}
.exercise-column {
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  padding: 14px;
}
.exercise-column h3 {
  margin: 0 0 12px;
  font-size: 1rem;
}
.catalog-search,
.editor-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.editor-actions {
  flex-wrap: wrap;
}
.editor-actions :deep(.el-button) {
  margin-left: 0;
}
.exercise-list {
  list-style: none;
  padding: 0;
  margin: 8px 0;
}
.exercise-list :deep(.el-checkbox) {
  height: auto;
  min-height: 32px;
  max-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
}
.exercise-order {
  margin: 0;
  padding-inline-start: 1.5rem;
}
.exercise-order li {
  padding: 8px 0;
  overflow-wrap: anywhere;
}
.exercise-order li + li {
  border-top: 1px solid var(--el-border-color-lighter);
}
.exercise-order .editor-actions {
  margin-top: 4px;
}
.save-actions {
  justify-content: flex-end;
  margin-top: 18px;
}
@media (max-width: 760px) {
  .training-editor-fields {
    grid-template-columns: 1fr;
  }
}
</style>
