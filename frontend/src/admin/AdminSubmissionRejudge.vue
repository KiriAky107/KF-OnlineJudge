<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, unwrap } from '../api/transport'
import PanelCard from '../components/PanelCard.vue'
import { useSession } from '../composables/useSession'
import { loadIntent, mutationIntent, saveIntent, type MutationIntent } from './intents'

const { user } = useSession()
const submissionId = ref('')
const queued = ref<components['schemas']['SubmissionCreated'] | null>(null)
const error = useFeedback()
const busy = ref(false)
let request = new AbortController()
let intent = loadIntent<MutationIntent>('rejudge')
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/

watch(
  () => user.value?.id,
  () => {
    request.abort()
    request = new AbortController()
    submissionId.value = ''
    queued.value = null
    error.value = ''
    busy.value = false
  },
)
onBeforeUnmount(() => request.abort())

async function rejudge() {
  const owner = user.value?.id
  if (busy.value || !owner) return
  const id = submissionId.value.trim().toLowerCase()
  error.value = ''
  queued.value = null
  if (!uuid.test(id)) {
    error.value = () => t('请输入有效的提交 ID。')
    return
  }
  const { signal } = request
  busy.value = true
  try {
    intent = mutationIntent(intent, owner, id)
    saveIntent('rejudge', intent)
    const result = unwrap(
      await api.POST('/api/v1/admin/submissions/{submission_id}/rejudge', {
        params: { path: { submission_id: id } },
        headers: csrfHeaders(),
        body: { operation_id: intent.operation_id },
        signal,
      }),
    )
    if (signal.aborted) return
    saveIntent('rejudge', null)
    intent = null
    queued.value = result
    submissionId.value = ''
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
</script>

<template>
  <PanelCard :title="t('提交重评')" :subtitle="t('使用原始源码和题目版本重新评测，保留已有结果。')">
    <form class="rejudge-form" @submit.prevent="rejudge">
      <label for="rejudge-submission-id">{{ t('提交 ID') }}</label>
      <el-input
        id="rejudge-submission-id"
        v-model="submissionId"
        :disabled="busy"
        :maxlength="36"
        spellcheck="false"
      />
      <el-button type="primary" native-type="submit" :loading="busy">{{ t('发起重评') }}</el-button>
    </form>
    <p v-if="error" class="field-error" role="alert">{{ error }}</p>
    <div v-if="queued" role="status">
      <p>{{ t('重评请求已受理。') }}</p>
      <p>
        {{ t('提交 ID') }} <code>{{ queued.submission_id }}</code>
      </p>
      <p>
        {{ t('新评测 ID') }} <code>{{ queued.evaluation_id }}</code>
      </p>
    </div>
  </PanelCard>
</template>

<style scoped>
.rejudge-form {
  display: grid;
  max-width: 420px;
  gap: 12px;
}
.rejudge-form .el-button {
  justify-self: start;
}
code {
  overflow-wrap: anywhere;
}
</style>
