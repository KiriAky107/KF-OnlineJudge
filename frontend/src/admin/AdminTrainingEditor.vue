<script setup lang="ts">
import { useUnsavedChanges } from '../composables/useUnsavedChanges'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'
import TrainingPublicationEditor from '../components/TrainingPublicationEditor.vue'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'

const route = useRoute()
const router = useRouter()
const id = computed(() => (typeof route.params.id === 'string' ? route.params.id : ''))
const training = ref<components['schemas']['ManagedTrainingDetail']>()
const saving = ref(false)
const editor = ref<InstanceType<typeof TrainingPublicationEditor>>()
const { accept, status } = useUnsavedChanges(() => [editor.value?.draft], saving)
watch(editor, () => accept(), { flush: 'sync' })
const loading = ref(false)
const error = useFeedback()
let request = new AbortController()

watch(
  id,
  async (trainingId) => {
    request.abort()
    request = new AbortController()
    const { signal } = request
    training.value = undefined
    error.value = ''
    saving.value = false
    loading.value = !!trainingId
    if (!trainingId) return
    try {
      const result = unwrap(
        await api.GET('/api/v1/admin/official-trainings/{training_id}', {
          params: { path: { training_id: trainingId } },
          signal,
        }),
      )
      if (!signal.aborted) training.value = result
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    } finally {
      if (!signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)

async function save(
  fields: components['schemas']['EditTrainingPublication'],
  metadata: Pick<components['schemas']['EditOfficialTraining'], 'category' | 'difficulty'>,
) {
  if (saving.value) return
  saving.value = true
  error.value = ''
  const { signal } = request
  const options = { headers: csrfHeaders(), body: { ...fields, ...metadata }, signal }
  try {
    unwrap(
      id.value
        ? await api.PUT('/api/v1/admin/official-trainings/{training_id}', {
            ...options,
            params: { path: { training_id: id.value } },
          })
        : await api.POST('/api/v1/admin/official-trainings', options),
    )
    if (!signal.aborted) {
      accept(true)
      await router.push('/trainings')
    }
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) saving.value = false
  }
}

onBeforeUnmount(() => request.abort())
</script>

<template>
  <PageHeading :title="id ? t('编辑官方训练集') : t('新建官方训练集')" />
  <p v-if="loading" role="status">{{ t('正在读取训练集…') }}</p>
  <p v-if="error" role="alert">{{ error }}</p>
  <section v-if="!id || training" class="panel">
    <div class="panel-body">
      <p v-if="status" role="status">{{ status }}</p>
      <TrainingPublicationEditor
        ref="editor"
        :key="id"
        :initial="training"
        :saving="saving"
        official
        @save="save"
        @cancel="router.push('/trainings')"
      />
    </div>
  </section>
</template>
