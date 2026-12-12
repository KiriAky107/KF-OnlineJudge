<script setup lang="ts">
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
const current = ref<string | undefined>()
const previous = ref<(string | undefined)[]>([])
const error = useFeedback()
const notice = useFeedback()
const loadingPage = ref(false)
const session = useSession()
const allAccounts = ref(false)
const slugInput = ref('')
const problemSlug = ref<string>()
const administrator = computed(() =>
  ['admin', 'super_admin'].includes(session.user.value?.role ?? ''),
)
let poll: ReturnType<typeof boundedPoll<components['schemas']['SubmissionPage']>> | undefined
function load(after?: string) {
  poll?.dispose()
  if (after !== current.value) page.value = null
  current.value = after
  const problem_slug = problemSlug.value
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
              problem_slug,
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
function restartHistory() {
  page.value = null
  previous.value = []
  load()
}
function filterByProblem() {
  problemSlug.value = slugInput.value.trim() || undefined
  restartHistory()
}
function visibility() {
  poll?.visible(document.visibilityState === 'visible')
}
function forward() {
  if (loadingPage.value || !page.value?.next_after) return
  previous.value.push(current.value)
  load(page.value.next_after)
}
function back() {
  if (loadingPage.value || !previous.value.length) return
  load(previous.value.pop())
}
watch(
  () => session.user.value?.id,
  (owner) => {
    poll?.dispose()
    page.value = null
    current.value = undefined
    previous.value = []
    allAccounts.value = false
    slugInput.value = ''
    problemSlug.value = undefined
    loadingPage.value = false
    notice.value = ''
    if (owner) load()
  },
  { immediate: true, flush: 'sync' },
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
    ><el-switch v-model="allAccounts" @change="restartHistory" /> {{ t('查看全站提交') }}</label
  >
  <PanelCard :title="t('提交记录')" icon="submissions">
    <LoginPrompt v-if="!session.user.value">{{ t('登录后查看个人提交') }}</LoginPrompt>
    <form v-else class="submission-filters" @submit.prevent="filterByProblem">
      <el-input
        v-model="slugInput"
        :aria-label="t('按题号筛选')"
        :placeholder="t('按题号筛选')"
        :maxlength="64"
        clearable
        @clear="filterByProblem"
      />
      <el-button native-type="submit">{{ t('搜索') }}</el-button>
    </form>
    <p v-if="error && session.user.value" role="alert">
      {{ error }} <el-button size="small" @click="load(current)">{{ t('重试') }}</el-button>
    </p>
    <p v-if="page?.items.some((item) => item.result_hidden)" class="small muted">
      {{ t('部分成绩已隐藏，请在成绩公开后刷新。') }}
    </p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <el-table
      :data="page?.items ?? []"
      :empty-text="loadingPage ? t('正在加载提交…') : t('当前页没有提交')"
    >
      <el-table-column :label="t('提交账号')" min-width="130">
        <template #default="{ row }">
          <AccountName :username="allAccounts ? row.submitter : session.user.value?.username" />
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
      <el-button :disabled="loadingPage || !session.user.value" @click="load(current)">{{
        t('刷新列表')
      }}</el-button
      ><el-button :disabled="loadingPage || !previous.length" @click="back">{{
        t('上一页')
      }}</el-button
      ><el-button :disabled="loadingPage || !page?.next_after" @click="forward">{{
        t('下一页')
      }}</el-button>
    </div>
  </PanelCard>
</template>

<style scoped>
.submission-filters {
  display: flex;
  gap: 0.5rem;
  max-width: 24rem;
  margin-bottom: 1rem;
}
</style>
