<script setup lang="ts">
import RequestState from '../components/RequestState.vue'
import { useListQuery } from '../composables/useListQuery'
import { editorLanguages, type WireLanguage } from '../composables/judgingLanguage'
import { languageLabels } from '../composables/useCodeDraft'
import { verdictLabels } from '../lib/judgementStatus'
import ContestPicker from '../components/ContestPicker.vue'
import AccountName from '../components/AccountName.vue'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import LoginPrompt from '../components/LoginPrompt.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '../api/client'
import { ApiError, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { contestProblemLink } from '../lib/contest'
import { boundedPoll, stopSubmissionPolling } from '../api/polling'
import type { components } from '../api/generated/schema'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import JudgementStatus from '../components/JudgementStatus.vue'
import { displayTime } from '../lib/presentation'
const page = ref<components['schemas']['SubmissionPage'] | null>(null)
const { field, flag, choice, after: current, pageNumber, forward, back } = useListQuery()
const problemSlug = field('problem')
const version = field('version')
const language = choice('language', Object.keys(editorLanguages) as WireLanguage[])
const verdict = choice('verdict', Object.keys(verdictLabels) as (keyof typeof verdictLabels)[])
const contest = field('contest')
const stage = choice('stage', ['official', 'upsolving'] as const)
const from = field('from')
const to = field('to')
function day(value: string, next = false) {
  if (!/^\d{4}-\d\d-\d\d$/.test(value)) return undefined
  const date = new Date(value + 'T00:00:00')
  if (!Number.isFinite(date.getTime())) return undefined
  if (next) date.setDate(date.getDate() + 1)
  return date.toISOString()
}
const error = useFeedback()
const notice = useFeedback()
const loadingPage = ref(false)
const session = useSession()
const allAccounts = flag('all')
const administrator = computed(() =>
  ['admin', 'super_admin'].includes(session.user.value?.role ?? ''),
)
let poll: ReturnType<typeof boundedPoll<components['schemas']['SubmissionPage']>> | undefined
function load(after?: string) {
  poll?.dispose()
  if (from.value && to.value && from.value > to.value) {
    loadingPage.value = false
    error.value = () => t('结束日期不能早于开始日期。')
    return
  }
  loadingPage.value = true
  error.value = ''
  notice.value = ''
  poll = boundedPoll({
    load: async (signal) =>
      unwrap(
        await api.GET('/api/v1/submissions', {
          params: {
            query: {
              after,
              limit: 20,
              all_accounts: administrator.value && allAccounts.value,
              problem_slug: problemSlug.value.trim() || undefined,
              problem_version_id: version.value || undefined,
              language: language.value,
              verdict: verdict.value,
              contest_key: contest.value || undefined,
              submitted_from: day(from.value),
              submitted_before: day(to.value, true),
              upsolving: stage.value ? stage.value === 'upsolving' : undefined,
            },
          },
          signal,
        }),
      ),
    terminal: (value) => value.items.every(stopSubmissionPolling),
    result: (value) => {
      page.value = value
      loadingPage.value = false
    },
    error: (cause) => {
      loadingPage.value = false
      error.value = () => errorText(cause)
      if (cause instanceof ApiError && cause.status === 401) page.value = null
    },
    exhausted: () => {
      loadingPage.value = false
      notice.value = () => t('自动查询已停止，请手动刷新查看最新状态。')
    },
  })
  visibility()
  poll.start()
}
function visibility() {
  poll?.visible(document.visibilityState === 'visible')
}
watch(
  [
    () => session.user.value?.id,
    problemSlug,
    administrator,
    allAccounts,
    current,
    version,
    language,
    verdict,
    contest,
    stage,
    from,
    to,
  ],
  ([owner, slug], [, previousSlug], cleanup) => {
    poll?.dispose()
    page.value = null
    error.value = notice.value = ''
    loadingPage.value = !!owner
    if (!owner) return
    if (previousSlug !== undefined && slug !== previousSlug) {
      const timer = window.setTimeout(() => load(current.value), 220)
      cleanup(() => window.clearTimeout(timer))
    } else load(current.value)
  },
  { immediate: true },
)
onMounted(() => {
  document.addEventListener('visibilitychange', visibility)
})
onBeforeUnmount(() => {
  poll?.dispose()
  document.removeEventListener('visibilitychange', visibility)
})
</script>
<template>
  <PageHeading :title="administrator && allAccounts ? t('全站提交') : t('个人提交')" />
  <label v-if="administrator" class="scope-switch"
    ><el-switch v-model="allAccounts" /> {{ t('查看全站提交') }}</label
  >
  <PanelCard
    :data-list-loading="loadingPage || undefined"
    :title="t('提交记录')"
    icon="submissions"
  >
    <LoginPrompt v-if="!session.user.value">{{ t('登录后查看个人提交') }}</LoginPrompt>
    <div v-else class="submission-filters">
      <el-input
        v-model="problemSlug"
        :aria-label="t('按题号筛选')"
        :placeholder="t('按题号筛选')"
        :maxlength="64"
        clearable
      />
      <el-select v-model="language" clearable :placeholder="t('全部语言')" :aria-label="t('语言')">
        <el-option
          v-for="(editor, key) in editorLanguages"
          :key="key"
          :value="key"
          :label="languageLabels[editor]"
        />
      </el-select>
      <el-select
        v-model="verdict"
        clearable
        :placeholder="t('全部结果')"
        :aria-label="t('评测结果')"
      >
        <el-option v-for="(label, key) in verdictLabels" :key="key" :value="key" :label="label" />
      </el-select>
      <ContestPicker v-model="contest" />
      <el-select v-model="stage" clearable :placeholder="t('全部提交')" :aria-label="t('提交类型')">
        <el-option value="official" :label="t('正式赛')" />
        <el-option value="upsolving" :label="t('赛后补题')" />
      </el-select>
      <label>{{ t('开始日期') }} <input v-model="from" type="date" :max="to" /></label>
      <label>{{ t('结束日期') }} <input v-model="to" type="date" :min="from" /></label>
      <el-tag v-if="version" closable :title="version" @close="version = ''">{{
        t('题目版本：{0}', version.slice(0, 8))
      }}</el-tag>
    </div>
    <RequestState
      v-if="error && session.user.value"
      kind="error"
      :message="error"
      :retry="() => load(current)"
    />
    <RequestState
      v-else-if="loadingPage"
      :kind="page ? 'refresh' : 'loading'"
      :message="page ? t('刷新中…') : t('正在加载提交…')"
    />
    <RequestState
      v-else-if="page && !page.items.length"
      kind="empty"
      :message="t('当前页没有提交')"
    >
      <RouterLink class="text-link" to="/submissions">{{ t('清空筛选') }}</RouterLink>
    </RequestState>
    <p v-if="page?.items.some((item) => item.result_hidden)" class="small muted">
      {{ t('部分成绩已隐藏，请在成绩公开后刷新。') }}
    </p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <div class="mobile-records">
      <RouterLink
        v-for="row in page?.items"
        :key="row.submission_id"
        class="record-link"
        :to="'/submissions/' + row.submission_id"
      >
        <JudgementStatus
          :state="row.state"
          :result-hidden="row.result_hidden"
          :verdict="row.verdict"
          :language="row.language"
        />
        <time :datetime="row.created_at">{{ displayTime(row.created_at) }}</time>
        <strong>{{ row.problem_slug }} {{ row.problem_title || t('提交') }}</strong>
        <span v-if="administrator && allAccounts">{{ row.submitter }}</span>
        <span>{{ languageLabels[editorLanguages[row.language as WireLanguage]] }}</span>
      </RouterLink>
    </div>
    <el-table
      v-if="page?.items.length"
      class="desktop-records"
      :data="page?.items ?? []"
      :empty-text="loadingPage ? t('正在加载提交…') : t('当前页没有提交')"
    >
      <el-table-column :label="t('提交账号')" min-width="130">
        <template #default="{ row }">
          <AccountName
            :username="administrator && allAccounts ? row.submitter : session.user.value?.username"
          />
        </template>
      </el-table-column>
      <el-table-column :label="t('提交')" width="110"
        ><template #default="{ row }"
          ><RouterLink :to="'/submissions/' + row.submission_id" class="text-link">{{
            t('查看详情')
          }}</RouterLink></template
        ></el-table-column
      >
      <el-table-column :label="t('题目')" min-width="220">
        <template #default="{ row }">
          <RouterLink
            v-if="row.problem_available || (row.contest_key && row.problem_title)"
            :to="
              row.contest_key
                ? contestProblemLink(row.submitted_problem_version_id, row.contest_key)
                : { name: 'problem-workspace', params: { id: row.problem_version_id } }
            "
            class="text-link"
          >
            {{ row.problem_slug }} · {{ row.problem_title }}
          </RouterLink>
          <span v-else-if="row.problem_slug">{{ row.problem_slug }} · {{ row.problem_title }}</span>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column prop="language" :label="t('语言')" width="100" /><el-table-column
        :label="t('状态')"
        min-width="130"
        ><template #default="{ row }"
          ><JudgementStatus
            :result-hidden="row.result_hidden"
            :state="row.state"
            :verdict="row.verdict"
            :language="row.language" /></template></el-table-column
      ><el-table-column :label="t('提交时间')" min-width="180"
        ><template #default="{ row }"
          ><time :datetime="row.created_at">{{ displayTime(row.created_at) }}</time></template
        ></el-table-column
      >
    </el-table>
    <div class="pagination-row">
      <span>{{ t('第 {0} 页', pageNumber) }}</span>
      <el-button :disabled="loadingPage || !session.user.value" @click="load(current)">{{
        t('刷新列表')
      }}</el-button
      ><el-button :disabled="loadingPage || !current" @click="back">{{ t('上一页') }}</el-button
      ><el-button :disabled="loadingPage || !page?.next_after" @click="forward(page?.next_after)">{{
        t('下一页')
      }}</el-button>
    </div>
  </PanelCard>
</template>

<style scoped>
.submission-filters {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
  gap: 0.6rem;
  align-items: center;
  margin-bottom: 1rem;
}
.submission-filters label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--secondary-ink);
  font-size: 0.875rem;
}
.submission-filters input {
  flex: 1;
  min-width: 0;
  background: var(--surface);
  color: inherit;
  border: 1px solid var(--line);
  border-radius: 4px;
  padding: 0.4rem;
}
</style>
