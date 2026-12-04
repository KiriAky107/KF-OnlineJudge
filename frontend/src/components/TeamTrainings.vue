<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import PanelCard from './PanelCard.vue'
import TrainingPublicationEditor from './TrainingPublicationEditor.vue'

type Row = components['schemas']['TrainingPublicationSummary'] & { published?: boolean }
const props = defineProps<{ teamId: string; captain: boolean }>()
const managed = ref<components['schemas']['ManagedTrainingPage']>()
const published = ref<components['schemas']['TrainingPublicationPage']>()
const rows = computed<Row[]>(() => managed.value?.items ?? published.value?.items ?? [])
const offset = ref(0)
const loading = ref(false)
const changing = ref(false)
const error = useFeedback()
const editorError = useFeedback()
const editorOpen = ref(false)
const editingId = ref('')
const draft = ref<components['schemas']['ManagedTrainingDetail']>()
const readingDraft = ref(false)
const saving = ref(false)
const path = computed(() => ({ team_id: props.teamId }))
let request = new AbortController()
let editorRequest = new AbortController()

async function load(at = 0) {
  loading.value = true
  error.value = ''
  const { signal } = request
  try {
    if (props.captain) {
      const page = unwrap(
        await api.GET('/api/v1/teams/{team_id}/trainings/manage', {
          params: { path: path.value, query: { offset: at } },
          signal,
        }),
      )
      if (!signal.aborted) {
        managed.value = page
        offset.value = at
      }
    } else {
      const page = unwrap(
        await api.GET('/api/v1/teams/{team_id}/trainings', {
          params: { path: path.value },
          signal,
        }),
      )
      if (!signal.aborted) published.value = page
    }
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

async function edit(trainingId = '') {
  editorRequest.abort()
  editorRequest = new AbortController()
  const { signal } = editorRequest
  editingId.value = trainingId
  draft.value = undefined
  editorError.value = ''
  editorOpen.value = true
  readingDraft.value = !!trainingId
  if (!trainingId) return
  try {
    const result = unwrap(
      await api.GET('/api/v1/teams/{team_id}/trainings/manage/{training_id}', {
        params: { path: { ...path.value, training_id: trainingId } },
        signal,
      }),
    )
    if (!signal.aborted) draft.value = result
  } catch (cause) {
    if (!signal.aborted) editorError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) readingDraft.value = false
  }
}

async function save(body: components['schemas']['EditTrainingPublication']) {
  if (!props.captain || saving.value) return
  saving.value = true
  editorError.value = ''
  const { signal } = editorRequest
  const options = { body, headers: csrfHeaders(), signal }
  try {
    unwrap(
      editingId.value
        ? await api.PUT('/api/v1/teams/{team_id}/trainings/{training_id}', {
            ...options,
            params: { path: { ...path.value, training_id: editingId.value } },
          })
        : await api.POST('/api/v1/teams/{team_id}/trainings', {
            ...options,
            params: { path: path.value },
          }),
    )
    if (!signal.aborted) {
      saving.value = false
      editorOpen.value = false
      await load()
    }
  } catch (cause) {
    if (!signal.aborted) editorError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) saving.value = false
  }
}

async function setStatus(row: Row) {
  if (!props.captain || changing.value || loading.value) return
  changing.value = true
  error.value = ''
  const { signal } = request
  try {
    assertResponse(
      await api.PATCH('/api/v1/teams/{team_id}/trainings/{training_id}', {
        params: { path: { ...path.value, training_id: row.id } },
        headers: csrfHeaders(),
        body: { published: !row.published },
        signal,
      }),
    )
    if (!signal.aborted) await load(offset.value)
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) changing.value = false
  }
}

watch(
  () => [props.teamId, props.captain],
  () => {
    request.abort()
    request = new AbortController()
    editorRequest.abort()
    editorOpen.value = false
    saving.value = false
    changing.value = false
    published.value = undefined
    managed.value = undefined
    offset.value = 0
    void load()
  },
  { immediate: true },
)

watch(editorOpen, (open) => {
  if (!open) editorRequest.abort()
})
onBeforeUnmount(() => {
  request.abort()
  editorRequest.abort()
})
</script>

<template>
  <PanelCard :title="t('团队题单')">
    <template v-if="captain" #actions>
      <el-button type="primary" @click="edit()">{{ t('新建团队训练集') }}</el-button>
    </template>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="loading" role="status">{{ t('正在读取训练集…') }}</p>
    <p v-else-if="!error && !rows.length" class="muted">
      {{ captain ? t('暂无团队训练集') : t('暂无已发布的团队训练') }}
    </p>
    <ul v-if="rows.length" class="team-training-list">
      <li v-for="row in rows" :key="row.id">
        <div class="training-row">
          <RouterLink
            v-if="row.published !== false"
            :to="{ name: 'team-training-detail', params: { teamId, id: row.id } }"
            >{{ row.title }}</RouterLink
          >
          <span v-else>{{ row.title }}</span>
          <span class="muted">{{ t('{0} 道题', row.item_count) }}</span>
          <el-tag v-if="row.published !== undefined" :type="row.published ? 'success' : 'info'">
            {{ row.published ? t('已发布') : t('未发布') }}
          </el-tag>
        </div>
        <div v-if="row.published !== undefined" class="training-row">
          <el-button size="small" :disabled="changing" @click="edit(row.id)">{{
            t('编辑')
          }}</el-button>
          <el-button size="small" :disabled="changing || loading" @click="setStatus(row)">
            {{ row.published ? t('下架训练集') : t('发布') }}
          </el-button>
        </div>
      </li>
    </ul>
    <div v-if="offset || managed?.next_offset != null" class="training-row">
      <el-button
        size="small"
        :disabled="!offset || loading || changing"
        @click="load(offset - 50)"
        >{{ t('上一页') }}</el-button
      >
      <el-button
        size="small"
        :disabled="managed?.next_offset == null || loading || changing"
        @click="load(managed?.next_offset ?? 0)"
        >{{ t('下一页') }}</el-button
      >
    </div>
    <p v-if="published?.truncated" class="muted">{{ t('当前显示最近发布的 50 份训练。') }}</p>
  </PanelCard>

  <el-dialog
    v-if="captain"
    v-model="editorOpen"
    :title="editingId ? t('编辑团队训练集') : t('新建团队训练集')"
    width="min(900px, calc(100vw - 32px))"
    append-to-body
    destroy-on-close
    :show-close="!saving"
    :close-on-press-escape="!saving"
    :close-on-click-modal="false"
  >
    <p v-if="editorError" role="alert">{{ editorError }}</p>
    <p v-if="readingDraft" role="status">{{ t('正在读取训练集…') }}</p>
    <TrainingPublicationEditor
      v-else-if="editorOpen && (!editingId || draft)"
      :key="editingId"
      :initial="draft"
      :saving="saving"
      @save="save"
      @cancel="editorOpen = false"
    />
  </el-dialog>
</template>

<style scoped>
.team-training-list {
  padding: 0;
  margin: 0;
  list-style: none;
}
.team-training-list li,
.training-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.team-training-list li {
  justify-content: space-between;
  border-bottom: 1px solid var(--el-border-color-lighter);
  padding: 10px 0;
  overflow-wrap: anywhere;
}
.team-training-list li:last-child {
  border-bottom: 0;
}
.training-row :deep(.el-button) {
  margin-left: 0;
}
</style>
