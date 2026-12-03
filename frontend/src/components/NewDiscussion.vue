<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { onBeforeUnmount, ref } from 'vue'
import { api } from '../api/client'
import { createDiscussion, kindNames, type DiscussionKind } from '../api/community'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import DiscussionEditor from './DiscussionEditor.vue'

const props = defineProps<{
  problem?: string
  problemLabel?: string
  owner: string
  defaultKind?: DiscussionKind
}>()
const emit = defineEmits<{ cancel: []; created: [id: string] }>()
const selection = ref(props.problem)
const kind = ref<DiscussionKind>(props.defaultKind ?? 'discussion')
const options = ref<components['schemas']['CatalogProblem'][]>([])
const loading = ref(false)
const error = useFeedback()
let request: AbortController | undefined
async function findProblems(search: string) {
  request?.abort()
  const current = new AbortController()
  request = current
  loading.value = true
  error.value = ''
  try {
    const page = unwrap(
      await api.GET('/api/v1/problems', {
        params: { query: { search: search.trim().slice(0, 80) || undefined, limit: 20 } },
        signal: current.signal,
      }),
    )
    if (!current.signal.aborted) options.value = page.items
  } catch (cause) {
    if (!current.signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}
async function publish(
  title: string,
  body: string,
  key: string,
  signal: AbortSignal,
  tags: string[],
) {
  const post = await createDiscussion(
    {
      problem_version_id: selection.value || null,
      kind: kind.value,
      title,
      body,
      tags,
      idempotency_key: key,
    },
    signal,
  )
  if (!signal.aborted) emit('created', post.id)
}
onBeforeUnmount(() => request?.abort())
</script>
<template>
  <DiscussionEditor
    initial-title=""
    :submit-label="t('发布')"
    :creation-scope="JSON.stringify([owner, selection, kind])"
    :disabled="kind === 'solution' && !selection"
    cancelable
    :save="publish"
    @cancel="$emit('cancel')"
  >
    <el-form-item :label="t('分类')">
      <el-button-group role="group" :aria-label="t('帖子分类')">
        <el-button
          v-for="(label, value) in kindNames"
          :key="value"
          :type="kind === value ? 'primary' : 'default'"
          :aria-pressed="kind === value"
          @click="kind = value"
          >{{ label }}</el-button
        >
      </el-button-group>
    </el-form-item>
    <el-form-item
      :label="kind === 'solution' ? t('相关题目') : t('相关题目（可选）')"
      :required="kind === 'solution'"
    >
      <RouterLink v-if="problem" :to="'/problems/' + problem" class="text-link">{{
        problemLabel || t('查看当前题目')
      }}</RouterLink>
      <el-select
        v-else
        v-model="selection"
        filterable
        clearable
        remote
        :remote-method="findProblems"
        :loading="loading"
        :placeholder="t('按题号或标题搜索')"
        @visible-change="(open: boolean) => open && findProblems('')"
      >
        <el-option
          v-for="item in options"
          :key="item.version_id"
          :label="item.slug + ' · ' + item.title"
          :value="item.version_id"
        />
      </el-select>
      <span v-if="error" role="alert">{{ error }}</span>
      <span v-else-if="kind === 'solution' && !selection" class="muted">{{
        t('题解须关联已发布题目。')
      }}</span>
    </el-form-item>
  </DiscussionEditor>
</template>
