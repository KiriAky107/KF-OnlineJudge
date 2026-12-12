<script setup lang="ts">
import { ElInputNumber } from 'element-plus'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import { ref, watch } from 'vue'
import { api } from '../api/client'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import TrainingNoteEditor from './TrainingNoteEditor.vue'

const props = defineProps<{ versionId: string; title: string; submissionId?: string }>()
const emit = defineEmits<{ saved: [note: string] }>()
const { user } = useSession()
const note = ref('')
const line = ref<number>()
function linkSubmission() {
  if (!props.submissionId) return
  const location =
    line.value && Number.isInteger(line.value) && line.value > 0
      ? ' · ' + t('第 {0} 行', line.value)
      : ''
  const title = t('提交') + ' ' + props.submissionId.slice(0, 8) + location
  const href = '/submissions/' + props.submissionId + (location ? '?line=' + line.value : '')
  const link = `[${title}](${href})`
  note.value = (note.value ? note.value + '\n\n' : '') + link
}
const saved = ref('')
const loading = ref(false)
const ready = ref(false)
const saving = ref(false)
const error = useFeedback()
let request: AbortController | undefined

async function load() {
  const signal = request?.signal
  if (!user.value || !signal || loading.value) return
  loading.value = true
  error.value = ''
  try {
    const result = unwrap(
      await api.GET('/api/v1/learning/problem-notes/{problem_version_id}', {
        params: { path: { problem_version_id: props.versionId } },
        signal,
      }),
    )
    if (!signal.aborted) {
      saved.value = note.value = result.note
      ready.value = true
    }
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

async function save() {
  const signal = request?.signal
  if (!user.value || !signal || !ready.value || saving.value || note.value === saved.value) return
  saving.value = true
  error.value = ''
  try {
    const result = unwrap(
      await api.PUT('/api/v1/learning/problem-notes/{problem_version_id}', {
        params: { path: { problem_version_id: props.versionId } },
        headers: csrfHeaders(),
        body: { note: note.value },
        signal,
      }),
    )
    if (!signal.aborted) {
      saved.value = note.value = result.note
      emit('saved', result.note)
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) saving.value = false
  }
}

watch(
  [() => user.value?.id, () => props.versionId],
  ([owner], _previous, onCleanup) => {
    const controller = new AbortController()
    request = controller
    onCleanup(() => controller.abort())
    line.value = undefined
    saved.value = note.value = error.value = ''
    loading.value = ready.value = saving.value = false
    if (owner) void load()
  },
  { flush: 'sync', immediate: true },
)
</script>

<template>
  <div class="problem-note">
    <LoginPrompt v-if="!user">{{ t('登录后可保存本人笔记') }}</LoginPrompt>
    <p v-else-if="loading" class="note-status" role="status">{{ t('正在读取笔记…') }}</p>
    <p v-if="error" class="note-status" role="alert">
      {{ error }}
      <el-button v-if="!ready" text size="small" @click="load">{{ t('重试读取') }}</el-button>
    </p>
    <div v-if="ready && submissionId" class="note-link">
      <el-input-number
        v-model="line"
        size="small"
        :min="1"
        :precision="0"
        :placeholder="t('源码行号')"
        :aria-label="t('源码行号')"
      />
      <el-button size="small" :disabled="saving || note.length > 900" @click="linkSubmission">{{
        t('关联提交 {0}', submissionId.slice(0, 8))
      }}</el-button>
    </div>
    <TrainingNoteEditor
      v-if="ready"
      v-model="note"
      :item-id="versionId"
      :title="title"
      :saved="saved"
      :saving="saving"
      :disabled="saving"
      @save="save"
    />
  </div>
</template>

<style scoped>
.problem-note {
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.problem-note > :deep(.training-note-editor) {
  flex: 1;
  height: auto;
}
.note-link {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.5rem;
  padding: 0.75rem;
}
.note-status {
  margin: 0.75rem 0.85rem;
}
</style>
