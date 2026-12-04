<script setup lang="ts">
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { difficultyName } from '../lib/presentation'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps<{ disabled?: boolean }>()
const metadata = defineModel<components['schemas']['LearningMetadataUpdate']>({ required: true })
const source = defineModel<string>('source', { required: true })
const levels = ref<components['schemas']['DifficultyLevel'][]>([])
const options = ref<string[]>([])
const error = ref('')
const loading = ref(false)
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

const difficulty = computed({
  get: () => metadata.value.difficulty_key ?? metadata.value.difficulty ?? '',
  set: (key: string) => {
    const level = levels.value.find((item) => item.key === key)
    metadata.value = {
      ...metadata.value,
      difficulty: level?.tier ?? null,
      difficulty_key: level?.key,
    }
  },
})
const tags = computed({
  get: () => metadata.value.tags,
  set: (values: string[]) => {
    metadata.value = {
      ...metadata.value,
      tags: [...new Set(values.map((value) => value.trim()).filter(Boolean))],
    }
  },
})
const tagOptions = computed(() => [...new Set([...options.value, ...tags.value])])

async function load() {
  loading.value = true
  error.value = ''
  try {
    const signal = controller.signal
    const [configured, overview] = await Promise.all([
      api.GET('/api/v1/problems/difficulty-levels', { signal }).then(unwrap),
      api.GET('/api/v1/problems/overview', { signal }).then(unwrap),
    ])
    levels.value = configured
    options.value = Object.keys(overview.tag_counts).sort((a, b) => a.localeCompare(b))
  } catch (cause) {
    if (!controller.signal.aborted) error.value = errorText(cause)
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<template>
  <label>
    {{ t('难度') }}
    <select
      v-model="difficulty"
      :aria-label="t('难度')"
      :disabled="props.disabled || loading || !!error"
    >
      <option value="">{{ t('未标注') }}</option>
      <option
        v-if="difficulty && !levels.some((level) => level.key === difficulty)"
        :value="difficulty"
      >
        {{ difficulty }}
      </option>
      <option v-for="level in levels" :key="level.key" :value="level.key">
        {{ difficultyName(level) }} · {{ level.score }}
      </option>
    </select>
  </label>
  <label
    >{{ t('题目来源') }}<input v-model="source" maxlength="160" :disabled="props.disabled"
  /></label>
  <div class="tag-field">
    <label :for="'problem-authoring-tags'">{{ t('题目标签') }}</label>
    <el-select
      id="problem-authoring-tags"
      v-model="tags"
      :aria-label="t('题目标签')"
      :placeholder="t('选择标签或输入新标签')"
      multiple
      filterable
      allow-create
      default-first-option
      :multiple-limit="16"
      :disabled="props.disabled"
    >
      <el-option v-for="tag in tagOptions" :key="tag" :label="tag" :value="tag" />
    </el-select>
    <p v-if="error" class="admin-feedback" role="alert">
      {{ error }}
      <button type="button" :disabled="props.disabled || loading" @click="load">
        {{ t('重试') }}
      </button>
    </p>
  </div>
</template>

<style scoped>
.tag-field {
  display: grid;
  gap: 8px;
  min-width: 0;
}
.tag-field :deep(.el-input__inner) {
  min-height: unset;
}
</style>
