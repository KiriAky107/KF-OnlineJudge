<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { useUnsavedChanges } from '../composables/useUnsavedChanges'
import ProblemChecklist from './ProblemChecklist.vue'
import { t } from '../i18n'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { adminProblems as api } from '../api/adminProblems'
import type { components } from '../api/generated/schema'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { adminBulkApi } from '../api/client'
import { useSession } from '../composables/useSession'
import ProblemAuthoringReview from './ProblemAuthoringReview.vue'
import { decodeAuthoringSample } from '../lib/problemAuthoringReview'
import { sha256Fingerprint } from '../lib/requestCrypto'
import {
  checkerFields,
  createProblemExtras,
  judgingExtraFields,
  languageNames,
  validChecker,
  validFileIO,
  type CheckerSettings,
  type ProblemLanguage,
} from './problemSettings'
import ProblemJudgingSettings from './ProblemJudgingSettings.vue'
import ProblemMetadataFields from './ProblemMetadataFields.vue'
import StatementAuthor from './StatementAuthor.vue'
import ProblemTestData from './ProblemTestData.vue'
import {
  emptyTestDraft,
  encoder,
  maintenanceDetail,
  revisionCases,
  type PublicSample,
} from './problemAuthoring'
import { loadIntent, mutationIntent, saveIntent, type MutationIntent } from './intents'

const route = useRoute()
const problemId = String(route.params.id)
const session = useSession()
const controller = new AbortController()
const editor = ref<components['schemas']['ProblemEditor']>()
const loading = ref(false)
const busy = ref(false)
const uploading = ref(false)
const conflict = ref(false)
const error = useFeedback()
const receipt = ref<components['schemas']['MaintenanceReceipt']>()
const title = ref('')
const statement = ref('')
const source = ref('')
const metadata = ref<components['schemas']['LearningMetadataUpdate']>({
  tags: [],
  difficulty: null,
})
const prerequisites = ref('')
const samples = ref<PublicSample[]>([])
const samplesValid = ref(true)
const testDraft = ref(emptyTestDraft())
const time = ref<number | ''>('')
const memory = ref<number | ''>('')
const ioMode = ref<NonNullable<components['schemas']['ReviseProblem']['io_mode']>>('stdio')
const inputFile = ref('')
const extras = ref(createProblemExtras())
const checker = ref<CheckerSettings>({
  mode: 'standard',
  source: '',
  scoreUnit: 'ratio',
  time: '',
  memory: '',
})
const outputFile = ref('')
const draftGeneration = ref(0)
const autoRejudge =
  ref<NonNullable<components['schemas']['ReviseProblem']['auto_rejudge_scope']>>('none')
const isAdmin = computed(() => ['admin', 'super_admin'].includes(session.user.value?.role ?? ''))
const reviewSamples = computed(() =>
  samples.value.map(({ input, output }) => ({
    input: decodeAuthoringSample(input),
    output: decodeAuthoringSample(output),
  })),
)
let intent = loadIntent<MutationIntent>('revision')

const editable = computed(
  () => editor.value?.enabled && !conflict.value && !loading.value && !busy.value,
)
const canPublish = computed(
  () =>
    editable.value &&
    validIO.value &&
    !uploading.value &&
    samplesValid.value &&
    validChecker(checker.value) &&
    languages.value.length > 0 &&
    revisionCases(testDraft.value).length > 0 &&
    revisionCases(testDraft.value).length <= 256,
)
const languages = ref<ProblemLanguage[]>([])
const limits = computed(() => {
  const detail = editor.value?.detail
  if (!detail) return []
  return detail.run_limits
    ? [
        {
          language: detail.languages.map((name) => languageNames[name]).join(' / '),
          run: detail.run_limits,
        },
      ]
    : (detail.language_configurations ?? []).map((item) => ({
        language: languageNames[item.language],
        run: item.run_limits,
      }))
})
const currentTime = computed(() => {
  const values = [...new Set(limits.value.map(({ run }) => run.cpu_time_us / 1000))]
  return values.length === 1 ? String(values[0]) : t('保留现有配置')
})
const currentMemory = computed(() => {
  const values = [...new Set(limits.value.map(({ run }) => run.memory_bytes / 1048576))]
  return values.length === 1 ? String(values[0]) : t('保留现有配置')
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const value = await api.editor(problemId, controller.signal)
    editor.value = value
    languages.value = [...value.detail.languages]
    ioMode.value = value.detail.io_mode ?? 'stdio'
    checker.value = {
      mode: value.detail.judge_mode ?? 'standard',
      source: value.checker_source ?? '',
      scoreUnit: value.checker_score_unit ?? (value.checker_source ? '' : 'ratio'),
      time: value.checker_time_limit_ms ?? '',
      memory: value.checker_memory_limit_mb ?? '',
    }
    extras.value = createProblemExtras(
      value.judge_case_mode,
      value.user_extra_files,
      value.judge_extra_files,
      value.detail.code_templates,
    )
    inputFile.value = value.detail.input_file ?? ''
    outputFile.value = value.detail.output_file ?? ''
    title.value = value.detail.title
    statement.value = value.detail.statement
    source.value = value.detail.source ?? ''
    metadata.value = {
      difficulty: value.metadata.difficulty,
      difficulty_key: value.metadata.difficulty_key,
      tags: value.metadata.tags,
    }
    prerequisites.value = (value.metadata.prerequisite_tags ?? []).join(', ')
    samples.value = [...value.detail.samples]
    samplesValid.value = true
    testDraft.value = emptyTestDraft(value.test_cases ?? [])
    if (value.case_count) testDraft.value.manual = []
    uploading.value = false
    time.value = ''
    memory.value = ''
    autoRejudge.value = 'none'
    draftGeneration.value++
    conflict.value = false
    original.value = draftFields.value
    accept()
  } catch (cause) {
    if (!controller.signal.aborted) error.value = () => errorText(cause)
  } finally {
    loading.value = false
  }
}

const testContent = computed(() => JSON.stringify(testDraft.value))
const draftFields = computed(() => ({
  basic: JSON.stringify([
    title.value,
    source.value,
    metadata.value,
    prerequisites.value,
    autoRejudge.value,
  ]),
  statement: statement.value,
  samples: JSON.stringify([samples.value, samplesValid.value]),
  judging: JSON.stringify([
    time.value,
    memory.value,
    languages.value,
    ioMode.value,
    inputFile.value,
    outputFile.value,
    extras.value,
    checkerFields(checker.value),
  ]),
  tests: testContent.value,
}))
const { accept, status } = useUnsavedChanges(() => Object.values(draftFields.value), busy)
const validIO = computed(() => validFileIO(ioMode.value, inputFile.value, outputFile.value))

const original = ref(draftFields.value)
const changes = computed(() => {
  const labels = {
    basic: t('基本信息'),
    statement: t('题面'),
    samples: t('公开样例'),
    judging: t('评测模式'),
    tests: t('隐藏测试数据'),
  }
  return (Object.keys(labels) as (keyof typeof labels)[])
    .filter((key) => draftFields.value[key] !== original.value[key])
    .map((key) => labels[key])
})
const latest = ref<components['schemas']['ProblemEditor']>()
async function copyText() {
  try {
    await navigator.clipboard.writeText([title.value, statement.value].join('\n\n'))
  } catch (cause) {
    error.value = () => errorText(cause)
  }
}
async function reload(keepText = false) {
  if (
    !window.confirm(
      keepText
        ? t('仅重新应用标题和题面，其余修改将丢弃。继续？')
        : t('尚有未保存的修改，确认放弃？'),
    )
  )
    return
  const local = [title.value, statement.value] as const
  await load()
  if (keepText && !conflict.value && !error.value) {
    title.value = local[0]
    statement.value = local[1]
    draftGeneration.value++
  }
}

async function publish() {
  const current = editor.value
  const user = session.user.value
  if (!current || !user || !canPublish.value) return
  busy.value = true
  error.value = ''
  receipt.value = undefined
  try {
    if (
      !title.value.trim() ||
      !statement.value.trim() ||
      encoder.encode(statement.value).length > 262144
    ) {
      throw new Error(t('请输入标题和题面，题面最多 256 KiB。'))
    }
    const inherited = current.metadata.prerequisite_tags ?? []
    const body = {
      schema_version: 1 as const,
      auto_rejudge_scope: isAdmin.value ? autoRejudge.value : ('none' as const),
      expected_active_version_id: current.detail.version_id,
      expected_metadata_revision: current.metadata.revision,
      title: title.value.trim(),
      source: source.value.trim(),
      time_limit_ms: time.value === '' ? undefined : time.value,
      memory_limit_mb: memory.value === '' ? undefined : memory.value,
      io_mode: ioMode.value,
      ...checkerFields(checker.value),
      ...judgingExtraFields(extras.value),
      input_file: ioMode.value === 'file' ? inputFile.value : undefined,
      output_file: ioMode.value === 'file' ? outputFile.value : undefined,
      languages: languages.value,
      statement: statement.value,
      samples: samples.value,
      test_cases: revisionCases(testDraft.value),
      metadata: {
        ...metadata.value,
        prerequisite_tags:
          prerequisites.value === inherited.join(', ')
            ? inherited
            : [
                ...new Set(
                  prerequisites.value
                    .split(/[,，]/)
                    .map((value) => value.trim())
                    .filter(Boolean),
                ),
              ],
      },
    }
    const fingerprint = sha256Fingerprint(encoder.encode(JSON.stringify({ problemId, body })))
    intent = mutationIntent(intent, user.id, fingerprint)
    saveIntent('revision', intent)
    const result = await adminBulkApi.POST('/api/v1/admin/problems/{problem_id}/revisions', {
      params: { path: { problem_id: problemId } },
      body: { ...body, operation_id: intent.operation_id },
      headers: csrfHeaders(),
      signal: controller.signal,
    })
    maintenanceDetail(result)
    receipt.value = unwrap(result)
    accept(true)
    await load()
  } catch (cause) {
    if (controller.signal.aborted) return
    if (cause instanceof ApiError && cause.reason === 'maintenance precondition conflict') {
      conflict.value = true
      latest.value = await api.editor(problemId, controller.signal).catch(() => undefined)
      error.value = () => t('当前版本或学习元数据已变更。请先复制需要保留的修改，再载入最新版本。')
    } else {
      error.value = () => errorText(cause)
    }
  } finally {
    busy.value = false
  }
}

onMounted(load)
onUnmounted(() => controller.abort())
</script>

<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <RouterLink :to="{ path: '/problems', query: route.query }" class="text-link">{{
        t('返回题目维护')
      }}</RouterLink>
      <h1>{{ t('编辑题目') }}</h1>
      <p v-if="editor">{{ t('{0} · 当前版本 {1}', editor.detail.slug, editor.detail.revision) }}</p>
    </header>
    <p v-if="loading" role="status">{{ t('正在读取题目…') }}</p>
    <p v-if="receipt" class="admin-feedback" role="status">
      {{ t('已发布版本 {0}。', receipt.problem.revision) }}
      <a
        v-if="receipt.published_version_id"
        :href="'/problems/' + receipt.published_version_id"
        class="text-link"
      >
        {{ t('查看新题面') }}
      </a>
      <RouterLink v-if="receipt.rejudge_job_id" :to="{ path: '/submissions' }" class="text-link">
        {{ t('查看重评任务') }}
      </RouterLink>
    </p>
    <button
      v-if="conflict || (!editor && error)"
      type="button"
      :disabled="loading || busy"
      @click="conflict ? reload() : load()"
    >
      {{ t('载入最新版本') }}
    </button>
    <section v-if="conflict" class="admin-real-panel">
      <h2>{{ t('版本冲突') }}</h2>
      <p v-if="latest">
        {{ t('服务端版本 {0} · {1}', latest.detail.revision, latest.detail.title) }} ·
        {{ t('隐藏测试数据') }} {{ latest.case_count }}
      </p>
      <details v-if="latest">
        <summary>{{ t('对照题面') }}</summary>
        <div class="admin-fields">
          <pre style="white-space: pre-wrap">{{ statement }}</pre>
          <pre style="white-space: pre-wrap">{{ latest.detail.statement }}</pre>
        </div>
      </details>
      <button @click="copyText">{{ t('复制本地标题和题面') }}</button>
      <button :disabled="loading" @click="reload(true)">
        {{ t('载入最新版本并重新应用标题和题面') }}
      </button>
    </section>
    <p v-if="!editor && error" class="admin-feedback" role="alert">{{ error }}</p>
    <p v-if="editor && !editor.enabled" class="admin-feedback">
      {{ t('请先恢复题目，再发布新版本。') }}
    </p>
    <form v-if="editor" class="admin-management problem-authoring-form" @submit.prevent="publish">
      <fieldset :disabled="!editable">
        <section id="author-basic" class="admin-real-panel">
          <h2>{{ t('基本信息') }}</h2>
          <div class="admin-fields">
            <label>{{ t('题号 / Slug') }}<input :value="editor.detail.slug" readonly /></label>
            <label>{{ t('题目标题') }}<input v-model="title" maxlength="160" required /></label>
            <ProblemMetadataFields
              v-model="metadata"
              v-model:source="source"
              :disabled="!editable"
            />
            <label>{{ t('先修知识点（逗号分隔）') }}<input v-model="prerequisites" /></label>
          </div>
        </section>
        <ProblemJudgingSettings
          id="author-judging"
          v-model="languages"
          v-model:time="time"
          v-model:memory="memory"
          v-model:io-mode="ioMode"
          v-model:checker="checker"
          v-model:extras="extras"
          v-model:input-file="inputFile"
          v-model:output-file="outputFile"
          :time-placeholder="currentTime"
          :memory-placeholder="currentMemory"
          :disabled="!editable"
        >
          <p v-if="limits.length > 1" class="admin-muted">
            {{
              limits
                .map(({ language, run }) =>
                  t(
                    '{0} · CPU {1} ms · 内存 {2} MiB',
                    language,
                    run.cpu_time_us / 1000,
                    run.memory_bytes / 1048576,
                  ),
                )
                .join(' / ')
            }}
          </p>
        </ProblemJudgingSettings>
        <StatementAuthor
          id="author-statement"
          :key="draftGeneration"
          v-model:statement="statement"
          v-model:samples="samples"
          v-model:valid="samplesValid"
          :disabled="!editable"
        />
        <ProblemTestData
          id="author-tests"
          :key="'test-' + draftGeneration"
          v-model="testDraft"
          v-model:uploading="uploading"
          :disabled="!editable"
          :version-id="editor.detail.version_id"
        />
      </fieldset>
      <ProblemChecklist
        :title="title"
        :statement="statement"
        :samples="samples.length"
        :valid="samplesValid"
        :cases="revisionCases(testDraft).length"
        :uploading="uploading"
        :languages="languages"
        :templates="Object.keys(extras.templates).length"
        :checker="checker"
        :io-mode="ioMode"
        :input="inputFile"
        :output="outputFile"
        :time="time"
        :memory="memory"
        :changes="changes"
      />
      <p v-if="status" role="status">{{ status }}</p>
      <ProblemAuthoringReview :statement="statement" :samples="reviewSamples" />
      <p v-if="error" class="admin-feedback" role="alert">{{ error }}</p>
      <div class="admin-actions">
        <label v-if="isAdmin">
          {{ t('发布后自动重评（不含正式比赛提交）') }}
          <select v-model="autoRejudge" :disabled="!editable">
            <option value="none">{{ t('不重评') }}</option>
            <option value="all">{{ t('全部提交') }}</option>
            <option value="accepted_only">{{ t('仅 AC') }}</option>
            <option value="non_accepted_only">{{ t('仅非 AC') }}</option>
          </select>
        </label>
        <button class="admin-primary" type="submit" :disabled="!canPublish">
          {{ busy ? t('正在发布…') : t('发布新版本') }}
        </button>
      </div>
    </form>
  </div>
</template>
