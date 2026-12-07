<script setup lang="ts">
import { assistantPageContext } from '../lib/assistantNavigation'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { sample } from '../lib/publicSample'
import { displayRuntimeVersion } from '../lib/presentation'
import { showActionError } from '../lib/actionError'
import {
  editorFontSize,
  editorThemePresets,
  saveEditorFontSize,
  savedEditorFontSize,
  savedEditorTheme,
  type EditorAppearancePreference,
  type EditorThemePreset,
} from '../lib/editorHighlighting'
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Checked,
  CopyDocument,
  Download,
  Position,
  Refresh,
  Setting,
  VideoPlay,
} from '@element-plus/icons-vue'
import { api } from '../api/client'
import { problemDiscussions } from '../api/community'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { submissionIntent, type SubmissionInput } from '../api/submissionIntent'
import { activeJudgementPolling, boundedPoll } from '../api/polling'
import type { components } from '../api/generated/schema'
import { useSession } from '../composables/useSession'
import { useContestAgentAccess } from '../composables/useContestAgentAccess'
import { useCodeDraft, languageLabels } from '../composables/useCodeDraft'
import {
  editorLanguages,
  languageCapability,
  preparationName,
} from '../composables/judgingLanguage'
import {
  completionHttpError,
  completionReason,
  completionTransportError,
} from '../lib/completionErrors'
import EmptyState from '../components/EmptyState.vue'
import DifficultyTag from '../components/DifficultyTag.vue'
import StatementMarkdown from '../components/StatementMarkdown.vue'
import PreservedText from '../components/PreservedText.vue'
import JudgementStatus from '../components/JudgementStatus.vue'
import ProblemDock from '../components/ProblemDock.vue'
import FloatingAssistant from '../components/FloatingAssistant.vue'
import { useSiteTheme } from '../composables/useSiteTheme'

import EditorSkeleton from '../components/EditorSkeleton.vue'

const props = defineProps<{ versionId?: string; trainingId?: string; contestKey?: string }>()
const CodeEditor = defineAsyncComponent({
  loader: () => import('../components/CodeEditor.vue'),
  loadingComponent: EditorSkeleton,
  delay: 0,
})
const ProblemSubmissionList = defineAsyncComponent(
  () => import('../components/ProblemSubmissionList.vue'),
)
const SelfTestPanel = defineAsyncComponent(() => import('../components/SelfTestPanel.vue'))
const ProblemNotePanel = defineAsyncComponent(() => import('../components/ProblemNotePanel.vue'))
const SubmissionInspector = defineAsyncComponent(
  () => import('../components/SubmissionInspector.vue'),
)
const LearningAgent = defineAsyncComponent(() => import('./LearningAgentView.vue'))
const DiscussionView = defineAsyncComponent(() => import('./DiscussionView.vue'))
const route = useRoute()
const router = useRouter()
const id = props.versionId ?? String(route.params.id)
const problem = ref<components['schemas']['ProblemDetail'] | null>(null)
const interactive = computed(() => problem.value?.judge_mode === 'interactive')
const { language, code, state, save, restoreTemplate } = useCodeDraft(id, (editorLanguage) => {
  const wire = languageCapability(problem.value, editorLanguage)?.wire
  return wire ? problem.value?.code_templates?.[wire] : undefined
})
const session = useSession()
const { blocked: contestBlocked, checking: contestChecking } = useContestAgentAccess()
const assistantAvailable = computed(() => !contestBlocked.value && !contestChecking.value)
const contestKey = props.contestKey
const dock = ref<InstanceType<typeof ProblemDock>>()
watch(
  [dock, () => route.query.panel],
  ([workspace, panel]) => {
    if ((!props.versionId || contestKey) && panel === 'notes') workspace?.open('notes')
  },
  { flush: 'post' },
)
const requestedSelfTestSample = computed(() => {
  const value = route.query.selfTestSample
  if (
    !problem.value ||
    interactive.value ||
    typeof value !== 'string' ||
    !/^[1-9]\d{0,4}$/.test(value)
  )
    return null
  const index = Number(value) - 1
  return index < problem.value.samples.length ? index : null
})
const requestedSelfTestDiagnostic = computed(() => {
  const value = route.query.selfTestDiagnostic
  return typeof value === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value)
    ? value
    : undefined
})
watch(
  [dock, requestedSelfTestSample],
  ([workspace, index]) => {
    if (workspace && index !== null) workspace.open('selftest', true)
  },
  { flush: 'post' },
)
function consumeSelfTestSample(index: number) {
  if (requestedSelfTestSample.value !== index) return
  const query = { ...route.query }
  delete query.selfTestSample
  delete query.selfTestDiagnostic
  void router.replace({ path: route.path, query, hash: route.hash })
}
const selectedSubmission = ref<string | null>(null)
const assistantContext = computed(() =>
  assistantPageContext(route, {
    problem_version_id: problem.value?.version_id,
    training_id: props.trainingId,
    submission_id: dock.value?.isVisible('result') ? selectedSubmission.value : undefined,
  }),
)
const detailPane = ref<HTMLDivElement>()
function selectSubmission(id: string) {
  selectedSubmission.value = id
  dock.value?.open('result')
  void nextTick(() => detailPane.value?.focus())
}
const preferences = savedEditorTheme()
const themePreset = ref<EditorThemePreset>(preferences.preset)
const appearance = ref<EditorAppearancePreference>(preferences.appearance)
const { theme: siteTheme } = useSiteTheme()
const theme = computed(
  () =>
    editorThemePresets[themePreset.value][
      appearance.value === 'site' ? siteTheme.value : appearance.value
    ],
)
watch([themePreset, appearance], ([preset, mode]) => {
  try {
    localStorage.setItem('kf-editor-theme', `${preset}:${mode}`)
  } catch {
    // Keep the active selection for this page.
  }
})
const fontSize = ref(savedEditorFontSize())
watch(fontSize, saveEditorFontSize, { flush: 'sync' })
const error = useFeedback()
const judgeReady = ref<boolean>()
const busy = ref(false)
type Submission = components['schemas']['SubmissionDetail']
type RecentSubmission = Pick<Submission, 'submission_id' | 'state' | 'language' | 'verdict'>
const recentSubmission = ref<RecentSubmission | null>(null)
const solved = ref(false)
const submissionFinished = (value: RecentSubmission) =>
  ['finished', 'failed', 'cancelled'].includes(value.state)
const followingSubmission = ref(false)
const submissionNotice = useFeedback()
let submissionPoll: ReturnType<typeof boundedPoll<Submission>> | undefined
let statusRequest: AbortController | undefined
const loading = ref(true)
const settingsOpen = ref(false)
const request = new AbortController()
let alive = true
const intents = new Map<string, ReturnType<typeof submissionIntent>>()
const availableLanguages = computed(() =>
  (problem.value?.languages ?? []).map((id) => editorLanguages[id]),
)
watch(availableLanguages, (choices) => {
  if (choices[0] && !choices.some((choice) => choice === language.value))
    language.value = choices[0]
})
const capability = computed(() => languageCapability(problem.value, language.value))
const wireLanguage = computed(() => capability.value?.wire ?? null)
const semanticAvailable = ref(false)
const semanticEnabled = ref(true)
const completionIssue = ref<string>()
const completionAccessIssue = ref<string>()
watch([language, semanticAvailable, semanticEnabled], () => {
  completionIssue.value = undefined
})
watch(
  [() => session.user.value?.id, wireLanguage, settingsOpen],
  async ([account, selected], _, onCleanup) => {
    semanticAvailable.value = false
    completionAccessIssue.value = undefined
    if (!account || !selected) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const result = await api.GET('/api/v1/problems/versions/{version_id}/editor-completion', {
        params: { path: { version_id: id } },
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      if (!result.response.ok) {
        completionAccessIssue.value = completionHttpError(result.response, result.error)
      } else if (typeof result.data?.enabled === 'boolean') {
        semanticAvailable.value = result.data.enabled
        if (result.data.reason) completionAccessIssue.value = completionReason(result.data.reason)
      } else {
        completionAccessIssue.value = t('补全响应格式错误。')
      }
    } catch (error) {
      if (!controller.signal.aborted) completionAccessIssue.value = completionTransportError(error)
    }
  },
  { immediate: true },
)
const supported = computed(() => capability.value !== null)
const executionUnavailable = computed(
  () => problem.value?.execution_available === false || judgeReady.value === false,
)
async function refreshReadiness() {
  try {
    judgeReady.value = unwrap(
      await api.GET('/api/v1/submissions/readiness', { signal: request.signal }),
    )
  } catch (cause) {
    if (alive) {
      judgeReady.value = undefined
      ElMessage.error(errorText(cause))
    }
  }
}
function observeRejection(cause: unknown) {
  if (cause instanceof ApiError && cause.reason === 'no ready judge worker')
    judgeReady.value = false
}
function shortcut(event: KeyboardEvent) {
  if (
    event.key !== 'Enter' ||
    !event.ctrlKey ||
    event.altKey ||
    event.shiftKey ||
    event.metaKey ||
    event.isComposing
  )
    return
  if (
    (event.target as HTMLElement).closest('textarea,input,[contenteditable=true]') &&
    !(event.target as HTMLElement).closest('.editor-area')
  )
    return
  event.preventDefault()
  event.stopPropagation()
  if (!event.repeat) void submit()
}
const runLimits = computed(() => capability.value?.runLimits)
const draftText = computed(
  () =>
    ({
      initial: t('本地草稿'),
      saved: t('草稿已保存'),
      changed: t('正在保存…'),
      unavailable: t('浏览器无法保存草稿'),
    })[state.value],
)
async function load() {
  loading.value = true
  error.value = ''
  try {
    const signal = request.signal
    const data = unwrap(
      contestKey
        ? await api.GET('/api/v1/contests/{key}/problems/{version_id}', {
            params: { path: { key: contestKey, version_id: id } },
            signal,
          })
        : await api.GET('/api/v1/problems/versions/{version_id}', {
            params: { path: { version_id: id } },
            signal,
          }),
    )
    if (alive) problem.value = data
  } catch (cause) {
    if (alive) {
      error.value = () => errorText(cause)
      if (cause instanceof ApiError && cause.reason === 'contest_ip_not_allowed')
        showActionError(cause)
    }
  } finally {
    if (alive) loading.value = false
  }
}
async function resetCode() {
  try {
    await ElMessageBox.confirm(t('将当前语言的草稿恢复为初始模板？'), t('重置代码'), {
      confirmButtonText: t('重置'),
      cancelButtonText: t('保留草稿'),
    })
    restoreTemplate()
  } catch {
    /* kept */
  }
}
function downloadCode() {
  const url = URL.createObjectURL(new Blob([code.value], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download =
    language.value === 'java'
      ? 'Main.java'
      : language.value === 'python'
        ? 'main.py'
        : 'solution-' + id + '.' + { c: 'c', cpp: 'cpp', rust: 'rs' }[language.value]
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
async function copySample(value: string) {
  try {
    await navigator.clipboard.writeText(sample(value))
    ElMessage.success(t('已复制样例'))
  } catch {
    ElMessage.info(t('请选中样例文本复制'))
  }
}
function submissionVisibility() {
  submissionPoll?.visible(document.visibilityState === 'visible')
}
async function restoreSubmissionStatus(versionId: string) {
  statusRequest?.abort()
  const controller = new AbortController()
  statusRequest = controller
  submissionNotice.value = ''
  try {
    const status = unwrap(
      await api.GET('/api/v1/submissions/problem-status/{problem_version_id}', {
        params: { path: { problem_version_id: versionId } },
        signal: controller.signal,
      }),
    )
    if (controller.signal.aborted) return
    solved.value ||= status.solved
    if (status.latest && !recentSubmission.value) {
      recentSubmission.value = status.latest
      if (!submissionFinished(status.latest)) followSubmission(status.latest.submission_id)
    }
  } catch (cause) {
    if (!controller.signal.aborted && !recentSubmission.value) {
      submissionNotice.value = () => errorText(cause)
    }
  }
}
function followSubmission(submissionId: string) {
  submissionPoll?.dispose()
  followingSubmission.value = true
  submissionNotice.value = ''
  submissionPoll = boundedPoll({
    ...activeJudgementPolling,
    load: async (signal) =>
      unwrap(
        await api.GET('/api/v1/submissions/{submission_id}', {
          params: { path: { submission_id: submissionId } },
          signal,
        }),
      ),
    terminal: submissionFinished,
    result: (value) => {
      recentSubmission.value = value
      solved.value ||= value.state === 'finished' && value.verdict === 'accepted'
      followingSubmission.value = !submissionFinished(value)
    },
    error: (cause) => {
      followingSubmission.value = false
      submissionNotice.value = () => errorText(cause)
    },
    exhausted: () => {
      followingSubmission.value = false
      submissionNotice.value = () => t('自动查询已停止，可手动刷新。')
    },
  })
  submissionVisibility()
  submissionPoll.start()
}
watch([() => session.user.value?.id, () => problem.value?.version_id], ([owner, versionId]) => {
  selectedSubmission.value = null
  dock.value?.open('editor')
  statusRequest?.abort()
  submissionPoll?.dispose()
  recentSubmission.value = null
  solved.value = false
  followingSubmission.value = false
  submissionNotice.value = ''
  if (owner && versionId) void restoreSubmissionStatus(versionId)
})
async function submit() {
  if (
    busy.value ||
    followingSubmission.value ||
    !problem.value ||
    !supported.value ||
    !wireLanguage.value
  )
    return
  const input: SubmissionInput = {
    problem_version_id: problem.value.version_id,
    language: wireLanguage.value,
    source: code.value,
    contest_key: contestKey,
  }
  const clickedOwner = session.user.value?.id
  save()
  busy.value = true
  try {
    const authenticated = await session.refresh()
    if (!alive) return
    const owner = session.user.value?.id
    if (clickedOwner && owner && clickedOwner !== owner) return
    if (!authenticated || !owner) {
      await router.push({ path: '/login', query: { next: route.fullPath } })
      return
    }
    let intent = intents.get(owner)
    if (!intent) {
      intent = submissionIntent(localStorage, owner)
      intents.set(owner, intent)
    }
    const submissionId = await intent.submit(
      input,
      async (key) =>
        unwrap(
          await api.POST('/api/v1/submissions', {
            body: { ...input, idempotency_key: key },
            headers: csrfHeaders(),
            signal: request.signal,
          }),
        ).submission_id,
    )
    if (alive && session.user.value?.id === owner) {
      judgeReady.value = true
      recentSubmission.value = {
        submission_id: submissionId,
        language: input.language,
        state: 'queued',
        verdict: null,
      }
      followSubmission(submissionId)
    }
  } catch (cause) {
    if (alive) {
      observeRejection(cause)
      showActionError(cause)
    }
  } finally {
    if (alive) busy.value = false
  }
}
onMounted(() => {
  document.addEventListener('visibilitychange', submissionVisibility)
  void load()
  void refreshReadiness()
  window.addEventListener('focus', refreshReadiness)
})
onBeforeUnmount(() => {
  alive = false
  window.removeEventListener('focus', refreshReadiness)
  document.removeEventListener('visibilitychange', submissionVisibility)
  statusRequest?.abort()
  submissionPoll?.dispose()
  request.abort()
})
</script>
<template>
  <ProblemDock
    v-if="problem"
    ref="dock"
    :assistant-available="assistantAvailable"
    :start-with-assistant="!!(route.query.helpRun || route.query.trainingRun)"
    class="problem-workspace"
    :class="{ 'embedded-workspace': versionId }"
    @keydown.capture="shortcut"
  >
    <template #toolbar>
      <div class="workspace-identity">
        <RouterLink v-if="!versionId" class="text-link" to="/problems">{{ t('题库') }}</RouterLink>
        <span v-if="!versionId" aria-hidden="true">/</span>
        <span>{{ problem.title }}</span>
      </div>
    </template>
    <template #statement>
      <section class="statement-content" :aria-label="t('题目描述与样例')">
        <div class="problem-title-row">
          <div>
            <p class="small muted mono">
              {{ t('{0} · 版本 {1}', problem.slug, problem.revision) }}
            </p>
            <h1>{{ problem.title }}</h1>
            <DifficultyTag
              v-if="problem.difficulty_level"
              :level="problem.difficulty_level"
              :value="problem.difficulty_level.label"
            />
          </div>
        </div>
        <div class="problem-limits">
          <span>
            {{ t('CPU 限制：') }}
            {{ runLimits ? runLimits.cpu_time_us / 1000 + ' ms' : t('未提供') }}</span
          ><span>
            {{ t('墙钟限制：') }}
            {{ runLimits ? runLimits.wall_time_us / 1000 + ' ms' : t('未提供') }}</span
          ><span>
            {{ t('内存限制：') }}
            {{ runLimits ? runLimits.memory_bytes / 1048576 + ' MiB' : t('未提供') }}</span
          >
          <span v-if="problem.judge_mode === 'spj'" class="judge-mode-badge">Special Judge</span>
          <span v-else-if="interactive" class="judge-mode-badge interactive">{{
            t('交互题 (Interactive)')
          }}</span>
          <span v-else>{{ t('精确字节比较') }}</span>
          <span v-if="problem.io_mode === 'file'">
            {{ t('文件 IO：{0} / {1}', problem.input_file ?? '', problem.output_file ?? '') }}
          </span>
        </div>
        <div class="detail-prose">
          <p v-if="problem.source" class="small muted">{{ t('来源：{0}', problem.source) }}</p>
          <h2 v-if="!problem.statement.startsWith('## 题目描述\n')">{{ t('题目描述') }}</h2>
          <StatementMarkdown :source="problem.statement" />
          <div v-for="(item, index) in problem.samples" :key="index" class="sample-grid">
            <div>
              <h2>
                {{ t('样例输入 {0}', index + 1) }}
                <el-button
                  text
                  size="small"
                  :icon="CopyDocument"
                  :aria-label="t('复制样例输入 {0}', index + 1)"
                  :title="t('复制样例输入')"
                  @click="copySample(item.input)"
                />
              </h2>
              <PreservedText class="sample-block" :text="sample(item.input)" />
            </div>
            <div>
              <h2>
                {{ t('样例输出 {0}', index + 1) }}
                <el-button
                  text
                  size="small"
                  :icon="CopyDocument"
                  :aria-label="t('复制样例输出 {0}', index + 1)"
                  :title="t('复制样例输出')"
                  @click="copySample(item.output)"
                />
              </h2>
              <PreservedText class="sample-block" :text="sample(item.output)" />
            </div>
          </div>
          <h2>{{ t('提交说明') }}</h2>
          <p v-if="interactive">{{ t('交互题每次输出后需刷新缓冲区，暂不支持静态样例自测。') }}</p>
          <p v-else-if="problem.io_mode === 'file'">
            {{
              t(
                '从 {0} 读取输入并将答案写入 {1}。支持语言：{2}。隐藏测试数据不会公开。',
                problem.input_file ?? '',
                problem.output_file ?? '',
                problem.languages.join(' / '),
              )
            }}
          </p>
          <p v-else>
            {{
              t(
                '使用标准输入 / 标准输出。支持语言：{0}。隐藏测试数据不会公开。',
                problem.languages.join(' / '),
              )
            }}
          </p>
          <div class="problem-related-links">
            <RouterLink to="/submissions" class="text-link">{{ t('查看个人提交记录') }}</RouterLink>
            <RouterLink
              :to="problemDiscussions(problem.version_id, problem.slug, problem.title)"
              class="text-link"
              >{{ t('题目讨论与题解') }}</RouterLink
            >
          </div>
        </div>
      </section>
    </template>
    <template #discussions>
      <div class="workbench-detail">
        <DiscussionView
          embedded
          :problem="problem.version_id"
          :problem-code="problem.slug"
          :problem-title="problem.title"
        />
      </div>
    </template>
    <template #submissions>
      <div class="workbench-detail">
        <ProblemSubmissionList :problem-version-id="id" @select="selectSubmission" />
      </div>
    </template>
    <template #editor>
      <div class="editor-panel">
        <header class="editor-toolbar">
          <span class="small muted">{{ t('语言') }}</span
          ><el-select v-model="language" :aria-label="t('编程语言')" size="small"
            ><el-option
              v-for="value in availableLanguages"
              :key="value"
              :label="languageLabels[value]"
              :value="value" /></el-select
          ><el-button
            size="small"
            :icon="Refresh"
            :aria-label="t('恢复题目模板')"
            :title="t('重置代码模板')"
            @click="resetCode"
            >{{ t('恢复题目模板') }}</el-button
          ><span class="draft-label" aria-live="polite">{{ draftText }}</span
          ><el-button
            size="small"
            :icon="Download"
            :aria-label="t('下载代码')"
            :title="t('下载代码')"
            @click="downloadCode"
          />
          <el-popover v-model:visible="settingsOpen" trigger="click" width="264">
            <template #reference>
              <el-button
                size="small"
                :icon="Setting"
                :aria-label="t('编辑器设置')"
                :title="t('编辑器设置')"
              />
            </template>
            <div class="editor-settings">
              <label>{{ t('主题预设') }}</label>
              <el-select v-model="themePreset" :aria-label="t('主题预设')">
                <el-option
                  v-for="(preset, value) in editorThemePresets"
                  :key="value"
                  :label="preset.label"
                  :value="value"
                />
              </el-select>
              <label>{{ t('主题外观') }}</label>
              <el-select v-model="appearance" :aria-label="t('主题外观')">
                <el-option :label="t('跟随站点')" value="site" />
                <el-option :label="t('亮色')" value="light" />
                <el-option :label="t('暗色')" value="dark" />
              </el-select>
              <label>{{ t('字号') }}</label>
              <el-slider
                v-model="fontSize"
                :min="editorFontSize.min"
                :max="editorFontSize.max"
                show-input
              />
              <label v-if="semanticAvailable" class="small">
                <input v-model="semanticEnabled" type="checkbox" /> {{ t('语义补全') }}
              </label>
              <small v-else class="muted">{{
                completionAccessIssue ?? t('当前仅提供基础补全。')
              }}</small>
              <small class="muted">{{ t('按 Tab 接受补全候选。') }}</small>
            </div>
          </el-popover>
        </header>
        <div v-if="completionIssue" class="workbench-notes">
          <p class="notice-strip" role="status">{{ completionIssue }}</p>
        </div>
        <div class="editor-area">
          <CodeEditor
            v-model="code"
            :language="language"
            :theme="theme"
            :font-size="fontSize"
            :semantic-version-id="semanticAvailable && semanticEnabled ? id : undefined"
            @completion-issue="completionIssue = $event"
          />
        </div>
        <div
          v-if="executionUnavailable || !supported || capability?.configuration"
          class="workbench-notes"
        >
          <p v-if="executionUnavailable" class="notice-strip" role="status">
            {{ t('当前未配置可用判题机，暂无法提交评测。草稿仍可编辑和保存。') }}
          </p>
          <p v-if="!supported" class="notice-strip">
            {{ t('当前题目版本不支持此语言，草稿仍会保存。请选择题目公布的可用语言。') }}
          </p>
          <p
            v-else-if="!executionUnavailable && capability?.configuration"
            class="notice-strip"
            data-testid="language-capability"
          >
            {{
              t(
                '{0} · {1} · {2}后逐点运行。',
                languageLabels[language],
                displayRuntimeVersion(capability.configuration.runtime_version),
                preparationName(capability.wire),
              )
            }}
            <template v-if="capability.wire === 'java21'">
              {{ t('默认包 Main.java，入口为 public static void main(String[])。') }}
            </template>
            <template v-else-if="capability.wire === 'python313'">
              {{ t('单文件 main.py，仅标准库。') }}
            </template>
          </p>
        </div>
        <footer class="editor-buttons" :aria-label="t('评测状态与操作')">
          <div class="workbench-status">
            <span v-if="recentSubmission" class="status-label" role="status">
              {{ t('状态') }}
              <button
                type="button"
                class="status-tag"
                :title="t('查看提交详情和编译器输出')"
                @click="selectSubmission(recentSubmission.submission_id)"
              >
                <JudgementStatus
                  :state="recentSubmission.state"
                  :verdict="recentSubmission.verdict"
                  :language="recentSubmission.language"
                />
              </button>
            </span>
            <span
              v-if="solved && recentSubmission?.verdict !== 'accepted'"
              class="solved-badge verdict-ac"
              role="status"
            >
              <span aria-hidden="true">✓</span> {{ t('你已通过本题') }}
            </span>
            <LoginPrompt v-if="!session.user.value">{{ t('登录后可提交代码') }}</LoginPrompt>
            <span
              v-else-if="!recentSubmission && !solved && !submissionNotice"
              class="small muted"
              >{{ executionUnavailable ? t('仅保存草稿') : t('提交后评测隐藏测试') }}</span
            >
            <el-button
              v-if="recentSubmission || submissionNotice"
              size="small"
              link
              :disabled="followingSubmission"
              @click="
                recentSubmission
                  ? followSubmission(recentSubmission.submission_id)
                  : restoreSubmissionStatus(problem.version_id)
              "
            >
              {{ t('刷新状态') }}
            </el-button>
            <span v-if="submissionNotice" class="status-notice" role="status">{{
              submissionNotice
            }}</span>
          </div>
          <el-button size="small" :icon="Checked" @click="save">{{ t('保存草稿') }}</el-button>
          <el-button
            size="small"
            :icon="VideoPlay"
            :disabled="interactive"
            :title="interactive ? t('交互题暂不支持静态样例自测。') : undefined"
            @click="dock?.open('selftest', true)"
            >{{ t('在线自测') }}</el-button
          >
          <el-button
            size="small"
            type="primary"
            :icon="Position"
            :loading="busy"
            :disabled="!supported || followingSubmission"
            :title="t('提交代码（Ctrl+Enter）')"
            aria-keyshortcuts="Control+Enter"
            @click="submit"
            >{{ t('提交代码') }}</el-button
          >
        </footer>
      </div>
    </template>
    <template #result>
      <div
        ref="detailPane"
        class="workbench-detail"
        :aria-label="t('提交详情')"
        role="region"
        tabindex="-1"
        data-testid="workbench-detail"
      >
        <SubmissionInspector
          v-if="selectedSubmission"
          :submission-id="selectedSubmission"
          :theme="theme"
          embedded
        />
        <p v-else>{{ t('从提交记录选择一条查看。') }}</p>
      </div>
    </template>
    <template #selftest>
      <p v-if="interactive" class="workbench-notes" role="status">
        {{ t('交互题暂不支持在线自测。') }}
      </p>
      <SelfTestPanel
        v-else
        :problem="problem"
        :language="wireLanguage"
        :source="code"
        :requested-sample="requestedSelfTestSample"
        :requested-diagnostic="requestedSelfTestDiagnostic"
        :contest-key="contestKey"
        @rejected="observeRejection"
        @accepted="judgeReady = true"
        @sample-consumed="consumeSelfTestSample"
        @run="save"
      />
    </template>
    <template #notes>
      <slot name="notes">
        <ProblemNotePanel :version-id="problem.version_id" :title="problem.title" />
      </slot>
    </template>
    <template #assistant>
      <LearningAgent
        embedded
        :page-context="assistantContext"
        :context-submission="
          selectedSubmission ??
          (recentSubmission?.state === 'finished' ? recentSubmission.submission_id : undefined)
        "
      />
    </template>
  </ProblemDock>
  <EmptyState
    v-else
    :title="loading ? t('正在加载题目…') : t('题目暂时无法读取')"
    :description="error"
    ><el-button v-if="!loading" @click="load">{{ t('重试') }}</el-button
    ><RouterLink v-if="!contestKey" to="/problems"
      ><el-button>{{ t('返回题库') }}</el-button></RouterLink
    ></EmptyState
  >
  <FloatingAssistant
    v-if="problem && !versionId"
    :key="problem.version_id"
    :page-context="assistantContext"
    :problem-title="problem.title"
  />
</template>
<style>
.app-main:has(.problem-workspace) {
  width: calc(100% - 16px);
  max-width: none;
  margin: 6px auto 8px;
}
.app-shell:has(.problem-workspace) .header-inner {
  width: calc(100% - 24px);
  max-width: none;
}
.app-shell:has(.problem-workspace:not(.embedded-workspace)) .app-footer {
  display: none;
}
</style>
<style scoped>
.problem-workspace {
  --workspace-height: max(34rem, calc(100svh - 96px));
  --judge-sample-font: 'JetBrains Mono', 'Cascadia Code', 'SFMono-Regular', Consolas, monospace;
}
.embedded-workspace {
  --workspace-height: max(34rem, calc(100svh - 245px));
}
.workspace-identity {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--secondary-ink);
  font-size: 0.8rem;
  font-weight: 600;
}
.statement-content {
  padding: clamp(1rem, 2vw, 1.7rem);
}
.editor-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  container-type: inline-size;
}
.problem-title-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 15px;
}
.problem-title-row h1 {
  font-size: 27px;
  font-weight: 650;
  letter-spacing: -0.6px;
  margin-top: 6px;
}
.problem-limits {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
  margin: 20px 0;
  padding: 16px 18px;
  background: var(--surface-raised);
  border: 0;
  border-radius: 10px;
  font-size: 12px;
  color: var(--muted);
}
.judge-mode-badge {
  border-radius: 5px;
  background: color-mix(in srgb, #7772ef 18%, transparent);
  color: var(--el-text-color-primary);
  padding: 0 7px;
  font-weight: 600;
}
.judge-mode-badge.interactive {
  background: color-mix(in srgb, #18a4b2 18%, transparent);
}
.statement-content .detail-prose h2 {
  font-size: 16px;
  color: var(--secondary-ink);
  border-left: 3px solid var(--accent-border);
  padding-left: 12px;
  margin: 25px 0 12px;
}
.statement-content .detail-prose {
  font-size: 14px;
  line-height: 1.85;
}
.sample-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 18px;
}
.sample-grid .sample-block {
  font: 0.9375rem / 1.65 var(--judge-sample-font);
}
.sample-grid h2 {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.editor-toolbar {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  flex-wrap: wrap;
  background: var(--surface-soft);
  border-bottom: 1px solid var(--line);
  min-height: 45px;
}
.editor-toolbar .el-select {
  width: 110px;
}
.editor-toolbar > span {
  white-space: nowrap;
}
@container (max-width: 460px) {
  .draft-label {
    display: none;
  }
  .workbench-status {
    flex-basis: 100%;
  }
}
.draft-label {
  font-size: 11px;
  color: var(--muted);
  margin-left: auto;
}
.editor-area {
  min-height: 95px;
  flex: 1;
  overflow: hidden;
}
.editor-buttons {
  border-top: 1px solid var(--line);
  display: flex;
  flex-shrink: 0;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 8px 12px;
  min-height: 46px;
}
.editor-buttons .el-button + .el-button {
  margin-inline-start: 0;
}
.editor-settings {
  display: flex;
  flex-direction: column;
  gap: 12px;
  font-size: 12px;
}
@media (max-width: 980px) {
  .draft-label {
    display: none;
  }
  .editor-toolbar {
    flex-wrap: wrap;
  }
  .sample-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 880px) {
  .editor-panel {
    height: var(--dock-editor-height, clamp(28rem, 71svh, 40rem));
  }
}
.workbench-detail {
  flex: 1;
  min-height: 0;
  padding: clamp(1rem, 2vw, 1.5rem);
}
.workbench-notes {
  flex-shrink: 0;
  padding: 0 12px 4px;
  font-size: 13px;
}
.workbench-notes .notice-strip {
  margin: 0;
  padding: 4px 8px;
  color: var(--secondary-ink);
  background: var(--surface-soft);
  border-color: var(--line);
}
.solved-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  width: auto;
  padding: 5px 9px;
  border-radius: 5px;
  background: var(--verdict-background);
  color: var(--verdict-text);
  white-space: nowrap;
  font-size: 12px;
  font-weight: 700;
}
.workbench-status,
.status-label,
.status-tag {
  display: flex;
  align-items: center;
  gap: 6px;
}
.workbench-status {
  flex-wrap: wrap;
  margin-inline-end: auto;
  min-width: 0;
  font-size: 12px;
}
.status-label {
  font-weight: 600;
}
.status-tag {
  border: 0;
  border-radius: 5px;
  padding: 0;
  background: transparent;
}
.status-tag:hover {
  filter: brightness(0.96);
}
.status-tag:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}
.status-notice {
  flex-basis: 100%;
}
.problem-related-links {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
}
</style>
