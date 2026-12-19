<script setup lang="ts">
import { useUnsavedChanges } from '../composables/useUnsavedChanges'
import ProblemChecklist from './ProblemChecklist.vue'
import { t } from '../i18n'
import { ref, onBeforeUnmount, computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { adminBulkApi } from '../api/client'
import { csrfHeaders, unwrap } from '../api/transport'
import { useFeedback } from '../i18n/feedback'
import { errorText } from '../api/transport'
import { newRequestId } from '../lib/requestCrypto'
import {
  checkerFields,
  createProblemExtras,
  judgingExtraFields,
  validChecker,
  validFileIO,
  visibilityNames,
  type CheckerSettings,
  type Visibility,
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
  type PublicSample,
  type UploadedCase,
} from './problemAuthoring'
import type { ManagedProblem } from '../api/adminProblems'
import type { components } from '../api/generated/schema'

const props = defineProps<{ inContest?: boolean }>()
const emit = defineEmits<{ created: [problem: ManagedProblem]; cancel: [] }>()
const router = useRouter()
const route = useRoute()
const slug = ref('')
const title = ref('')
const statement = ref('')
const source = ref('')
const samples = ref<PublicSample[]>([])
const samplesValid = ref(true)
const metadata = ref<components['schemas']['LearningMetadataUpdate']>({
  tags: [],
  difficulty: null,
})
const time = ref<number | ''>('')
const memory = ref<number | ''>('')
const ioMode = ref<NonNullable<components['schemas']['CreateProblem']['io_mode']>>('stdio')
const extras = ref(createProblemExtras())
const checker = ref<CheckerSettings>({
  mode: 'standard',
  source: '',
  scoreUnit: 'ratio',
  time: '',
  memory: '',
})
const inputFile = ref('')
const outputFile = ref('')
const visibility = ref<Visibility>(props.inContest ? 'contest_only' : 'public')
const languages = ref<ProblemLanguage[]>(['cpp20'])
const testDraft = ref(emptyTestDraft())
const uploading = ref(false)
const busy = ref(false)
const error = useFeedback()
const controller = new AbortController()
const hasCases = computed(() =>
  testDraft.value.mode === 'files'
    ? testDraft.value.files.length > 0
    : testDraft.value.manual.length > 0,
)
let intent = ''
let operation = ''
onBeforeUnmount(() => controller.abort())

const testContent = computed(() => JSON.stringify(testDraft.value))
const draftFields = computed(() => ({
  basic: JSON.stringify([title.value, source.value, metadata.value, slug.value, visibility.value]),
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
const { accept, discard, status } = useUnsavedChanges(() => Object.values(draftFields.value), busy)
const validIO = computed(() => validFileIO(ioMode.value, inputFile.value, outputFile.value))

async function publish() {
  if (
    busy.value ||
    uploading.value ||
    !languages.value.length ||
    !samplesValid.value ||
    !validIO.value ||
    !hasCases.value ||
    !validChecker(checker.value)
  )
    return
  busy.value = true
  error.value = ''
  try {
    if (
      !title.value.trim() ||
      !statement.value.trim() ||
      encoder.encode(statement.value).length > 262144
    ) {
      throw new Error(t('请输入标题和题面，题面最多 256 KiB。'))
    }
    const body = {
      slug: slug.value.trim(),
      title: title.value.trim(),
      statement: statement.value,
      visibility: visibility.value,
      languages: languages.value,
      source: source.value.trim() || undefined,
      time_limit_ms: time.value === '' ? undefined : time.value,
      memory_limit_mb: memory.value === '' ? undefined : memory.value,
      io_mode: ioMode.value,
      ...checkerFields(checker.value),
      ...judgingExtraFields(extras.value),
      input_file: ioMode.value === 'file' ? inputFile.value : undefined,
      output_file: ioMode.value === 'file' ? outputFile.value : undefined,
      metadata: metadata.value,
      samples: samples.value,
      test_cases: testDraft.value.mode === 'files' ? (testDraft.value.files as UploadedCase[]) : [],
      cases: testDraft.value.mode === 'manual' ? testDraft.value.manual : [],
    }
    const fingerprint = JSON.stringify(body)
    if (intent !== fingerprint) {
      operation = newRequestId()
      intent = fingerprint
    }
    const result = await adminBulkApi.POST('/api/v1/admin/problems', {
      body: { ...body, operation_id: operation },
      headers: csrfHeaders(),
      signal: controller.signal,
    })
    maintenanceDetail(result)
    const receipt = unwrap(result)
    accept(true)
    if (props.inContest) emit('created', receipt.problem)
    else
      await router.push({
        name: 'admin-problem-editor',
        params: { id: receipt.problem.id },
        query: route.query,
      })
  } catch (cause) {
    if (!controller.signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <form class="admin-management problem-authoring-form" @submit.prevent="publish">
    <header class="admin-page-heading">
      <RouterLink
        v-if="!inContest"
        :to="{ path: '/problems', query: route.query }"
        class="text-link"
        >{{ t('返回题目维护') }}</RouterLink
      >
      <h1>{{ inContest ? t('新建赛题') : t('新建题目') }}</h1>
    </header>
    <fieldset :disabled="busy">
      <section id="author-basic" class="admin-real-panel">
        <h2>{{ t('基本信息') }}</h2>
        <div class="admin-fields">
          <label
            >{{ t('题号 / Slug')
            }}<input v-model="slug" required pattern="[a-z0-9][a-z0-9_\-]{0,63}" maxlength="64"
          /></label>
          <label>{{ t('题目标题') }}<input v-model="title" required maxlength="160" /></label>
          <label>
            {{ t('可见性') }}
            <select v-model="visibility" :aria-label="t('可见性')" :disabled="inContest">
              <option v-for="(name, id) in visibilityNames" :key="id" :value="id">
                {{ name }}
              </option>
            </select>
          </label>
          <ProblemMetadataFields v-model="metadata" v-model:source="source" :disabled="busy" />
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
        :disabled="busy"
      />
      <StatementAuthor
        id="author-statement"
        v-model:statement="statement"
        v-model:samples="samples"
        v-model:valid="samplesValid"
        :disabled="busy"
      />
      <ProblemTestData
        id="author-tests"
        v-model="testDraft"
        v-model:uploading="uploading"
        :disabled="busy"
      />
    </fieldset>
    <ProblemChecklist
      :title="title"
      :statement="statement"
      :samples="samples.length"
      :valid="samplesValid"
      :cases="testDraft.mode === 'files' ? testDraft.files.length : testDraft.manual.length"
      :uploading="uploading"
      :languages="languages"
      :templates="Object.keys(extras.templates).length"
      :checker="checker"
      :io-mode="ioMode"
      :input="inputFile"
      :output="outputFile"
      :time="time"
      :memory="memory"
    />
    <p v-if="status" role="status">{{ status }}</p>
    <p v-if="error" class="admin-feedback" role="alert">{{ error }}</p>
    <div class="admin-actions">
      <button v-if="inContest" type="button" :disabled="busy" @click="discard() && emit('cancel')">
        {{ t('取消') }}
      </button>
      <button
        class="admin-primary"
        type="submit"
        :disabled="
          busy ||
          uploading ||
          !languages.length ||
          !samplesValid ||
          !validIO ||
          !hasCases ||
          !validChecker(checker)
        "
      >
        {{ busy ? t('正在发布…') : t('创建并发布题目') }}
      </button>
    </div>
  </form>
</template>
