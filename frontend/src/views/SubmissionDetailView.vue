<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import JudgementStatus from '../components/JudgementStatus.vue'
import SubmissionInspector from '../components/SubmissionInspector.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

const route = useRoute()
const { user } = useSession()
const id = computed(() => String(route.params.id))
const selected = ref<string>()
const revisions = ref<components['schemas']['SubmissionEvaluationRevision'][]>([])
const nextAfter = ref<string | null>(null)
const loaded = ref(false)
const busy = ref(false)
const error = useFeedback()
let request = new AbortController()

watch([id, () => user.value?.id], () => {
  request.abort()
  request = new AbortController()
  selected.value = undefined
  revisions.value = []
  nextAfter.value = null
  loaded.value = busy.value = false
  error.value = ''
})
onBeforeUnmount(() => request.abort())

async function load(after?: string) {
  if (busy.value || !user.value) return
  const { signal } = request
  busy.value = true
  error.value = ''
  try {
    const page = unwrap(
      await api.GET('/api/v1/submissions/{submission_id}/evaluations', {
        params: { path: { submission_id: id.value }, query: { after } },
        signal,
      }),
    )
    if (signal.aborted) return
    revisions.value = after ? [...revisions.value, ...page.items] : page.items
    nextAfter.value = page.next_after
    loaded.value = true
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

function toggle(event: Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) void load()
}
</script>

<template>
  <details v-if="user" :key="id + ':' + user.id" class="evaluation-history" @toggle="toggle">
    <summary>
      {{ t('评测版本') }}<span v-if="selected"> {{ t('· 正在查看历史评测') }}</span>
    </summary>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="busy && !loaded" role="status">{{ t('正在读取评测版本…') }}</p>
    <ul v-if="loaded">
      <li v-for="revision in revisions" :key="revision.evaluation_id">
        <el-button
          size="small"
          :aria-pressed="selected === (revision.is_current ? undefined : revision.evaluation_id)"
          @click="selected = revision.is_current ? undefined : revision.evaluation_id"
        >
          {{ revision.is_current ? t('当前评测') : t('查看历史评测') }}
        </el-button>
        <time :datetime="revision.created_at">{{ displayTime(revision.created_at) }}</time>
        <JudgementStatus :state="revision.state" :verdict="revision.verdict" />
      </li>
    </ul>
    <el-button v-if="error && !loaded" size="small" @click="load()">{{ t('重试') }}</el-button>
    <el-button v-if="nextAfter" size="small" :loading="busy" @click="load(nextAfter)">
      {{ t('加载更早的评测') }}
    </el-button>
  </details>
  <SubmissionInspector :submission-id="id" :evaluation-id="selected" />
</template>

<style scoped>
.evaluation-history {
  padding: 12px 16px;
  margin-bottom: 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  background: var(--el-bg-color);
}
.evaluation-history summary {
  cursor: pointer;
}
.evaluation-history ul {
  display: grid;
  gap: 8px;
  padding: 0;
  list-style: none;
}
.evaluation-history li {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
</style>
