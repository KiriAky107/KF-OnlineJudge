<script setup lang="ts">
import ContestMessages from '../components/ContestMessages.vue'
import ListReturn from '../components/ListReturn.vue'
import { computed, defineAsyncComponent, ref, shallowRef, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ElDialog,
  ElMessage,
  ElMessageBox,
  ElProgress,
  ElRadioGroup,
  ElRadioButton,
} from 'element-plus'
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/progress/style/css'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { notifyContestRegistration } from '../composables/useContestAgentAccess'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { showActionError } from '../lib/actionError'
import {
  contestFrozen,
  contestProblemLabel,
  contestProblemLink,
  unfreezeContest,
  useContestClock,
  type ContestSchedule,
} from '../lib/contest'
import { displayTime } from '../lib/presentation'
import ContestRegistrationList from '../components/ContestRegistrationList.vue'
import ContestRatingChanges from '../components/ContestRatingChanges.vue'
import { standingsPoll } from '../lib/standings'
import ContestResolver from '../components/ContestResolver.vue'
import ContestStandingsTable from '../components/ContestStandingsTable.vue'
import JudgementStatus from '../components/JudgementStatus.vue'
import LoginPrompt from '../components/LoginPrompt.vue'
import PageHeading from '../components/PageHeading.vue'
import AccountName from '../components/AccountName.vue'

type Problem = components['schemas']['ContestEditorProblem']
type Submission = components['schemas']['ContestSubmission']
const ProblemWorkspaceView = defineAsyncComponent(() => import('./ProblemDetailView.vue'))
const route = useRoute()
const router = useRouter()
const { user } = useSession()
const key = String(route.params.id)
const params = { path: { key } }
const contest = ref<ContestSchedule>()
const confirmed = ref(false)
const registeredTeam = ref<components['schemas']['ContestTeam']>()
const captainTeams = ref<components['schemas']['TeamView'][]>([])
const teamId = ref('')
const loadingTeams = ref(false)
const teamError = useFeedback()
let teamRequest: AbortController | undefined
const teamMembers = ref<components['schemas']['TeamMemberView'][]>([])
const loadingTeamMembers = ref(false)
const teamMembersError = useFeedback()
const canCancel = ref(false)
const registrationDialog = ref(false)
const registering = ref(false)
const cancelling = ref(false)
const captcha = ref<components['schemas']['ContestRegistrationCaptcha']>()
const captchaLoading = ref(false)
const captchaError = useFeedback()
const registrationError = useFeedback()
const captchaCode = ref('')
const contestPassword = ref('')
const loading = ref(true)
const error = useFeedback()
const now = useContestClock()
const starts = computed(() => Date.parse(contest.value?.starts_at ?? ''))
const ends = computed(() => Date.parse(contest.value?.ends_at ?? ''))
const started = computed(() => now.value >= starts.value)
const ended = computed(() => now.value >= ends.value)
const frozen = computed(() => contest.value && contestFrozen(contest.value, now.value))
const teamContest = computed(() => contest.value?.participation_mode === 'team')
const maxTeamSize = computed(() => contest.value?.max_team_size ?? 3)
const isOi = computed(() => contest.value?.format === 'oi')
const admin = computed(() => user.value?.role === 'admin' || user.value?.role === 'super_admin')
const canViewProblems = computed(
  () =>
    started.value &&
    (ended.value ? contest.value?.allow_upsolving : confirmed.value || admin.value),
)
const hiddenOi = computed(() => isOi.value && !ended.value && !admin.value)
const hasNetworkLimit = computed(() => Boolean(contest.value?.allowed_ip_cidrs?.length))
const restrictions = computed(() => [
  t('禁用学习 Agent'),
  ...(contest.value?.discussion_disabled ? [t('禁用讨论与题解')] : []),
  ...(contest.value?.semantic_completion_enabled === false ? [t('禁用语义补全')] : []),
])
const status = computed(() => {
  if (ended.value) return contest.value?.allow_upsolving ? t('已结束 · 补题中') : t('已结束')
  if (frozen.value) return t('封榜中')
  return started.value ? t('进行中') : t('未开始')
})
const remaining = computed(() => {
  const seconds = Math.max(
    0,
    Math.ceil(((started.value ? ends.value : starts.value) - now.value) / 1000),
  )
  const clock = [Math.floor(seconds / 3600) % 24, Math.floor(seconds / 60) % 60, seconds % 60]
    .map((unit) => String(unit).padStart(2, '0'))
    .join(':')
  const days = Math.floor(seconds / 86400)
  return days ? t('{0} 天 {1}', days, clock) : clock
})
const progress = computed(() =>
  Math.max(0, Math.min(100, ((now.value - starts.value) / (ends.value - starts.value)) * 100)),
)

const reviewAvailable = computed(() => Boolean(ended.value && user.value && canViewProblems.value))
const tabs = [
  'overview',
  'problems',
  'upsolving',
  'submissions',
  'standings',
  'registrations',
] as const
type Tab = (typeof tabs)[number]
const tab = computed({
  get: () =>
    tabs.find(
      (name) => name === route.query.tab && (name !== 'upsolving' || reviewAvailable.value),
    ) ?? 'overview',
  set: (name: Tab) => {
    void router.replace({
      query: { tab: name === 'overview' ? undefined : name, problem: route.query.problem },
    })
  },
})
const live = ref(false)
const board = shallowRef<components['schemas']['ContestStandings']>()
const problems = ref<Problem[]>([])
const selectedProblem = computed(() =>
  problems.value.find((problem) => problem.version_id === route.query.problem),
)
const submissions = ref<Submission[]>([])
const nextAfter = ref<string | null>(null)
const panelError = useFeedback()
const boardError = useFeedback()
const panelLoading = ref(false)
const boardLoading = ref(false)
const boardPaused = ref(false)
const unfreezing = ref(false)
const resolverLoading = ref(false)
const sequence = shallowRef<components['schemas']['ContestResolver']>()
const revision = ref(0)
let sessionSignal: AbortSignal
let panelSignal: AbortSignal
const problemStatuses = {
  solved: '赛时通过',
  upsolved: '补题通过',
  unsolved: '未通过',
} as const
const labels = computed(
  () =>
    new Map([
      ...(board.value?.version_ids.map((id, index) => [id, contestProblemLabel(index)] as const) ??
        []),
      ...problems.value.map((problem) => [problem.version_id, problem.label] as const),
    ]),
)
const rosterReady = computed(() =>
  Boolean(
    teamId.value &&
    !loadingTeamMembers.value &&
    !teamMembersError.value &&
    teamMembers.value.length + 1 <= maxTeamSize.value,
  ),
)
const outstanding = computed(() =>
  problems.value
    .filter((p) => p.status === 'unsolved')
    .sort((a, b) => Number(b.attempted) - Number(a.attempted)),
)
const visible = ref(!document.hidden)
const updated = ref('')
function visibility() {
  visible.value = !document.hidden
}
function switchProblem(event: KeyboardEvent) {
  if (
    !event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.isComposing ||
    !['BracketLeft', 'BracketRight'].includes(event.code) ||
    tab.value !== 'problems' ||
    !selectedProblem.value
  )
    return
  const index = problems.value.indexOf(selectedProblem.value)
  const target = problems.value[index + (event.code === 'BracketRight' ? 1 : -1)]
  if (target) {
    event.preventDefault()
    void router.replace(contestProblemLink(target.version_id, key))
  }
}
document.addEventListener('visibilitychange', visibility)
window.addEventListener('keydown', switchProblem)
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', visibility)
  window.removeEventListener('keydown', switchProblem)
})

watch(
  () => user.value && user.value.id + ':' + user.value.role,
  async (account, _, cleanup) => {
    const request = new AbortController()
    const { signal } = request
    sessionSignal = signal
    cleanup(() => request.abort())
    contest.value = undefined
    problems.value = []
    registeredTeam.value = undefined
    confirmed.value = registering.value = live.value = false
    canCancel.value = registrationDialog.value = cancelling.value = captchaLoading.value = false
    sequence.value = undefined
    error.value = ''
    loading.value = true
    try {
      const schedule = unwrap(await api.GET('/api/v1/contests/{key}', { params, signal }))
      const registration = account
        ? unwrap(await api.GET('/api/v1/contests/{key}/registration', { params, signal }))
        : undefined
      if (signal.aborted) return
      confirmed.value = registration?.confirmed ?? false
      canCancel.value = registration?.can_cancel ?? false
      registeredTeam.value = registration?.team ?? undefined
      contest.value = schedule
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    } finally {
      if (!signal.aborted) loading.value = false
    }
  },
  { immediate: true },
)

function reportPanelError(cause: unknown, target: typeof panelError) {
  target.value = () => errorText(cause)
  if (cause instanceof ApiError && cause.reason === 'contest_ip_not_allowed') showActionError(cause)
}

function accessLost(cause: unknown) {
  return cause instanceof ApiError && [401, 403, 404].includes(cause.status)
}

async function refreshProblemProgress() {
  const signal = panelSignal
  try {
    const rows = unwrap(await api.GET('/api/v1/contests/{key}/editor-problems', { params, signal }))
    if (!signal.aborted) problems.value = rows
  } catch (cause) {
    if (!signal.aborted) {
      if (accessLost(cause)) problems.value = []
      showActionError(cause)
    }
  }
}

async function loadSubmissions(signal: AbortSignal, after?: string) {
  panelLoading.value = true
  panelError.value = ''
  try {
    const result = unwrap(
      await api.GET('/api/v1/contests/{key}/submissions', {
        params: { ...params, query: { after } },
        signal,
      }),
    )
    if (signal.aborted) return
    submissions.value = after ? [...submissions.value, ...result.items] : result.items
    nextAfter.value = result.next_after
  } catch (cause) {
    if (!signal.aborted) reportPanelError(cause, panelError)
  } finally {
    if (!signal.aborted) panelLoading.value = false
  }
}

watch(
  [
    tab,
    () => Boolean(contest.value),
    started,
    ended,
    frozen,
    confirmed,
    revision,
    () => tab.value === 'problems' && !route.query.problem,
  ],
  async ([current, ready, hasStarted], _, cleanup) => {
    const request = new AbortController()
    const { signal } = request
    panelSignal = signal
    cleanup(() => request.abort())
    if (!canViewProblems.value || !ready || !user.value) problems.value = []
    submissions.value = []
    nextAfter.value = null
    panelLoading.value = false
    panelError.value = ''
    if (!ready || !user.value) return
    if (current === 'submissions') {
      const labelsRequest = hasStarted
        ? api
            .GET('/api/v1/contests/{key}/editor-problems', { params, signal })
            .then(unwrap)
            .then((rows) => {
              if (!signal.aborted) problems.value = rows
            })
            .catch(() => {
              /* Submission access and errors are reported by their own endpoint. */
            })
        : undefined
      await Promise.all([loadSubmissions(signal), labelsRequest])
    } else if (
      canViewProblems.value &&
      (current === 'problems' ||
        current === 'upsolving' ||
        current === 'overview' ||
        (!problems.value.length && (confirmed.value || admin.value)))
    ) {
      panelLoading.value = true
      try {
        const rows = unwrap(
          await api.GET('/api/v1/contests/{key}/editor-problems', { params, signal }),
        )
        if (!signal.aborted) problems.value = rows
      } catch (cause) {
        if (!signal.aborted) {
          if (accessLost(cause)) problems.value = []
          reportPanelError(cause, panelError)
        }
      } finally {
        if (!signal.aborted) panelLoading.value = false
      }
    }
  },
  { immediate: true },
)

const boardScope = computed(() =>
  [
    user.value?.id,
    user.value?.role,
    confirmed.value,
    contest.value?.public_standings,
    started.value,
    ended.value,
    frozen.value,
    live.value,
  ].join(':'),
)
watch(
  boardScope,
  () => {
    board.value = undefined
    sequence.value = undefined
    boardError.value = ''
    updated.value = ''
  },
  { flush: 'sync' },
)

watch(
  [tab, boardScope, visible, revision, () => Boolean(contest.value), () => Boolean(sequence.value)],
  (_, __, cleanup) => {
    boardLoading.value = boardPaused.value = false
    if (!contest.value || tab.value !== 'standings' || !visible.value || sequence.value) return
    const request = new AbortController()
    const { signal } = request
    let timer: number | undefined
    let failures = 0
    const nextPoll = standingsPoll()
    function schedule(result?: typeof board.value) {
      const delay = nextPoll(ended.value, admin.value && live.value, result, failures)
      if (delay === 'paused') boardPaused.value = true
      else if (delay !== undefined) timer = window.setTimeout(refresh, delay)
    }
    cleanup(() => {
      request.abort()
      window.clearTimeout(timer)
    })
    async function refresh() {
      if (signal.aborted || document.hidden) return
      boardLoading.value = true
      const realTime = admin.value && live.value
      try {
        const result = unwrap(
          await api.GET('/api/v1/contests/{key}/standings', {
            params: { ...params, query: { live: realTime } },
            signal,
          }),
        )
        if (signal.aborted) return
        if (frozen.value && !result.frozen && !realTime) {
          const schedule = unwrap(await api.GET('/api/v1/contests/{key}', { params, signal }))
          if (signal.aborted) return
          contest.value = schedule
        }
        board.value = result
        updated.value = new Date().toISOString()
        boardError.value = ''
        failures = 0
        schedule(result)
      } catch (cause) {
        if (signal.aborted) return
        reportPanelError(cause, boardError)
        if (accessLost(cause)) {
          board.value = undefined
          updated.value = ''
          return
        }
        schedule()
        failures++
      } finally {
        if (!signal.aborted) boardLoading.value = false
      }
    }
    void refresh()
  },
  { immediate: true },
)

function openRegistration() {
  registrationError.value = ''
  contestPassword.value = ''
  registrationDialog.value = true
  if (teamContest.value) {
    teamId.value = ''
    captainTeams.value = []
    void loadCaptainTeams()
  }
  void refreshCaptcha()
}

const moreTeams = ref(false)
let teamQuery = ''
async function loadCaptainTeams(search = '', append = false) {
  if (!append) {
    teamQuery = search
    moreTeams.value = false
  }
  teamRequest?.abort()
  teamRequest = new AbortController()
  const signal = AbortSignal.any([sessionSignal, teamRequest.signal])
  loadingTeams.value = true
  teamError.value = ''
  try {
    const page = unwrap(
      await api.GET('/api/v1/teams/captained', {
        params: {
          query: {
            offset: append ? captainTeams.value.length : 0,
            search: Array.from(search.trim()).slice(0, 30).join(''),
          },
        },
        signal,
      }),
    )
    if (!signal.aborted) {
      captainTeams.value = append ? [...captainTeams.value, ...page.items] : page.items
      moreTeams.value = page.truncated
    }
  } catch (cause) {
    if (!signal.aborted) teamError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loadingTeams.value = false
  }
}

watch([registrationDialog, teamId], async ([open, id], _, cleanup) => {
  teamMembers.value = []
  teamMembersError.value = ''
  loadingTeamMembers.value = Boolean(open && id)
  if (!open || !id) return

  const request = new AbortController()
  cleanup(() => request.abort())
  const signal = AbortSignal.any([sessionSignal, request.signal])
  const members: components['schemas']['TeamMemberView'][] = []
  let offset: number | null = 0
  try {
    while (offset !== null && !signal.aborted) {
      const page: components['schemas']['TeamMembersPage'] = unwrap(
        await api.GET('/api/v1/teams/{team_id}/members', {
          params: { path: { team_id: id }, query: { role: 'member', offset } },
          signal,
        }),
      )
      members.push(...page.items)
      offset = page.next_offset
    }
    if (!signal.aborted) teamMembers.value = members
  } catch (cause) {
    if (!signal.aborted) teamMembersError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loadingTeamMembers.value = false
  }
})

async function refreshCaptcha() {
  const signal = sessionSignal
  captcha.value = undefined
  captchaCode.value = ''
  captchaError.value = ''
  captchaLoading.value = true
  try {
    const challenge = unwrap(
      await api.POST('/api/v1/contests/{key}/registration-captcha', {
        params,
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted) captcha.value = challenge
  } catch (cause) {
    if (!signal.aborted) captchaError.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) captchaLoading.value = false
  }
}

function applyRegistration(registration: components['schemas']['ContestRegistration']) {
  confirmed.value = registration.confirmed
  canCancel.value = registration.can_cancel
  registeredTeam.value = registration.team ?? undefined
  notifyContestRegistration()
}

async function confirm() {
  if (
    registering.value ||
    !captcha.value ||
    !captchaCode.value.trim() ||
    (teamContest.value && !rosterReady.value)
  )
    return
  const signal = sessionSignal
  registrationError.value = ''
  registering.value = true
  try {
    const registration = unwrap(
      await api.PUT('/api/v1/contests/{key}/registration', {
        params,
        body: {
          captcha_id: captcha.value.captcha_id,
          captcha_code: captchaCode.value.trim(),
          password: contestPassword.value || undefined,
          team_id: teamContest.value ? teamId.value : undefined,
        },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (signal.aborted) return
    applyRegistration(registration)
    registrationDialog.value = false
  } catch (cause) {
    if (!signal.aborted) {
      registrationError.value = () => errorText(cause)
      void refreshCaptcha()
    }
  } finally {
    if (!signal.aborted) registering.value = false
  }
}

async function cancelRegistration() {
  const signal = sessionSignal
  cancelling.value = true
  try {
    await ElMessageBox.confirm(
      teamContest.value ? t('确定取消全队在本场比赛的报名吗？') : t('确定取消本场比赛的报名吗？'),
      t('取消报名'),
      {
        type: 'warning',
        confirmButtonText: t('确认取消报名'),
        cancelButtonText: t('保留报名'),
      },
    )
    if (signal.aborted) return
    const registration = unwrap(
      await api.DELETE('/api/v1/contests/{key}/registration', {
        params,
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted) applyRegistration(registration)
  } catch (cause) {
    if (cause !== 'cancel' && cause !== 'close' && !signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) cancelling.value = false
  }
}

async function openResolver() {
  const signal = sessionSignal
  resolverLoading.value = true
  try {
    const result = unwrap(await api.GET('/api/v1/contests/{key}/resolver', { params, signal }))
    if (!signal.aborted) sequence.value = result
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    resolverLoading.value = false
  }
}

function closeResolver() {
  sequence.value = undefined
  if (route.query.resolver)
    void router.replace({ query: { tab: 'standings', problem: route.query.problem } })
}

watch(
  () =>
    tab.value === 'standings' &&
    route.query.resolver === '1' &&
    Boolean(board.value) &&
    ended.value &&
    frozen.value,
  (open) => {
    if (open) void openResolver()
  },
)

async function unfreeze() {
  const signal = sessionSignal
  unfreezing.value = true
  try {
    await ElMessageBox.confirm(t('确认公开完整榜单？'), t('解封榜单'), {
      type: 'warning',
      confirmButtonText: t('确认'),
      cancelButtonText: t('取消'),
    })
    const { unfrozen_at } = await unfreezeContest(key, signal)
    if (signal.aborted) return
    contest.value!.unfrozen_at = unfrozen_at
    closeResolver()
    live.value = false
    ElMessage.success(t('榜单已解封。'))
  } catch (cause) {
    if (cause !== 'cancel' && cause !== 'close' && !signal.aborted) showActionError(cause)
  } finally {
    unfreezing.value = false
  }
}
</script>

<template>
  <PageHeading :title="t('比赛详情')">
    <ListReturn class="el-button" to="/contests">{{ t('返回比赛列表') }}</ListReturn>
  </PageHeading>
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-else-if="loading" role="status">{{ t('正在读取比赛…') }}</p>
  <template v-else-if="contest">
    <section class="contest-hero panel">
      <div class="contest-hero-top">
        <div>
          <div class="contest-tags">
            <el-tag effect="dark">{{ contest.contest_format }}</el-tag>
            <el-tag v-if="teamContest" effect="plain">{{ t('团队赛') }}</el-tag>
            <el-tag v-if="contest.is_rated" type="warning" effect="plain">Rated</el-tag>
            <el-tag
              :type="frozen ? 'warning' : ended || started ? 'success' : 'info'"
              effect="plain"
            >
              {{ status }}
            </el-tag>
            <el-tag v-if="ended && frozen" type="warning" effect="plain">{{ t('封榜中') }}</el-tag>
          </div>
          <h2>{{ contest.title }}</h2>
          <div class="contest-tags">
            <el-tag type="info" effect="plain">{{
              contest.public_standings ? t('外榜开放') : t('仅参赛者可看榜')
            }}</el-tag>
            <el-tag v-if="contest.registration_mode === 'password'" effect="plain">{{
              t('密码赛')
            }}</el-tag>
            <el-tag v-if="contest.registration_mode === 'contest_accounts_only'" effect="plain">{{
              t('专场赛')
            }}</el-tag>
            <el-tag v-if="hasNetworkLimit" type="warning" effect="plain">{{
              t('赛时 IP 限制')
            }}</el-tag>
            <el-tag v-if="restrictions.length" type="info" effect="plain">{{
              t('赛时防作弊')
            }}</el-tag>
          </div>
        </div>
        <div class="contest-participation">
          <template v-if="confirmed">
            <el-tag type="success" effect="plain">{{ t('已确认参赛') }}</el-tag>
            <el-button
              v-if="canCancel && !started"
              :loading="cancelling"
              @click="cancelRegistration"
            >
              {{ t('取消报名') }}
            </el-button>
          </template>
          <template v-else-if="!ended">
            <el-button
              v-if="user && contest.registration_mode !== 'contest_accounts_only'"
              type="primary"
              size="large"
              :disabled="captchaLoading"
              @click="openRegistration"
            >
              {{ teamContest ? t('团队报名') : t('确认参赛') }}
            </el-button>
            <LoginPrompt v-else-if="!user">{{ t('登录后参赛') }}</LoginPrompt>
            <p v-if="contest.registration_mode === 'contest_accounts_only'">
              {{ t('本场比赛仅限专属临时赛号参赛。') }}
            </p>
          </template>
        </div>
      </div>
      <div v-if="registeredTeam" class="registered-team">
        <RouterLink :to="'/teams/' + registeredTeam.id">{{ registeredTeam.name }}</RouterLink>
        <ul :aria-label="t('参赛队员')">
          <li v-for="member in registeredTeam.members" :key="member.username">
            <AccountName :username="member.username" :nickname="member.nickname" />
          </li>
        </ul>
      </div>
      <div class="contest-timing">
        <div class="contest-timing-label">
          <span>{{ ended ? t('比赛已结束') : started ? t('距比赛结束') : t('距比赛开始') }}</span>
          <strong v-if="!ended">{{ remaining }}</strong>
        </div>
        <ElProgress
          :percentage="Math.floor(progress)"
          :show-text="false"
          :aria-label="t('比赛进度')"
        />
        <div class="contest-dates">
          <time :datetime="contest.starts_at">{{ displayTime(contest.starts_at) }}</time>
          <time :datetime="contest.ends_at">{{ displayTime(contest.ends_at) }}</time>
        </div>
      </div>
    </section>

    <ElDialog
      v-model="registrationDialog"
      :title="teamContest ? t('团队报名') : t('确认参赛')"
      width="min(420px, calc(100% - 2rem))"
      :close-on-click-modal="!registering"
      :close-on-press-escape="!registering"
      :show-close="!registering"
    >
      <el-form label-position="top" @submit.prevent="confirm">
        <el-form-item v-if="teamContest" :label="t('选择参赛队伍')">
          <el-select
            v-model="teamId"
            :aria-label="t('选择参赛队伍')"
            :disabled="registering"
            :loading="loadingTeams"
            :no-data-text="t('没有可选的队伍')"
            filterable
            remote
            :remote-method="loadCaptainTeams"
          >
            <el-option
              v-for="team in captainTeams"
              :key="team.id"
              :value="team.id"
              :label="t('{0}（{1} 人）', team.name, team.member_count)"
              :disabled="team.member_count > maxTeamSize"
            />
            <template v-if="moreTeams" #footer
              ><el-button :loading="loadingTeams" @click="loadCaptainTeams(teamQuery, true)">{{
                t('加载更多')
              }}</el-button></template
            ></el-select
          >
          <p v-if="teamError" role="alert">{{ teamError }}</p>
          <p v-else class="muted">
            {{ t('仅队长可报名，每队最多 {0} 人。报名时的队员将一同参赛。', maxTeamSize) }}
          </p>
        </el-form-item>
        <div v-if="teamContest && teamId" class="registration-roster">
          <strong>{{ t('参赛队员') }}</strong>
          <p v-if="loadingTeamMembers" role="status" class="muted">{{ t('正在加载队员名单…') }}</p>
          <p v-else-if="teamMembersError" role="alert">{{ teamMembersError }}</p>
          <ul v-else :aria-label="t('参赛队员')">
            <li v-if="user">
              <AccountName :username="user.username" :nickname="user.nickname" />
              <el-tag size="small">{{ t('队长') }}</el-tag>
            </li>
            <li v-for="member in teamMembers" :key="member.account_id">
              <AccountName :username="member.username" :nickname="member.nickname" />
            </li>
          </ul>
          <p v-if="!loadingTeamMembers && !teamMembersError">
            {{ t('已选 {0} 人，上限 {1} 人', teamMembers.length + 1, maxTeamSize) }}
          </p>
        </div>
        <el-form-item
          v-if="contest.registration_mode === 'password'"
          :label="t('比赛密码')"
          for="contest-registration-password"
        >
          <el-input
            id="contest-registration-password"
            v-model="contestPassword"
            type="password"
            maxlength="128"
            :disabled="registering"
          />
        </el-form-item>
        <div class="contest-captcha">
          <button
            v-if="captcha"
            type="button"
            :aria-label="t('刷新图形验证码')"
            :title="t('刷新图形验证码')"
            :disabled="registering"
            @click="refreshCaptcha"
          >
            <img :src="captcha.image_data_url" :alt="t('图形验证码')" width="176" height="60" />
          </button>
          <p v-else-if="captchaLoading" role="status">{{ t('正在加载图形验证码…') }}</p>
          <el-button v-else @click="refreshCaptcha">{{ t('刷新图形验证码') }}</el-button>
        </div>
        <p v-if="captchaError" role="alert">{{ captchaError }}</p>
        <el-form-item :label="t('图形验证码')" for="contest-registration-captcha">
          <el-input
            id="contest-registration-captcha"
            v-model="captchaCode"
            autocomplete="off"
            autocapitalize="characters"
            maxlength="5"
            :disabled="registering"
          />
        </el-form-item>
        <p v-if="registrationError" role="alert">{{ registrationError }}</p>
        <div class="contest-dialog-actions">
          <el-button :disabled="registering" @click="registrationDialog = false">
            {{ t('取消') }}
          </el-button>
          <el-button
            type="primary"
            native-type="submit"
            :loading="registering"
            :disabled="
              !captcha ||
              !captchaCode.trim() ||
              (teamContest && !rosterReady) ||
              (contest.registration_mode === 'password' && !contestPassword)
            "
          >
            {{ t('确认') }}
          </el-button>
        </div>
      </el-form>
    </ElDialog>

    <section class="panel contest-sections">
      <div class="panel-body">
        <ContestMessages
          v-if="started && user && (confirmed || admin)"
          :key="user.id + user.role"
          :admin="admin"
          :ended="ended"
          :contest-key="key"
          :problems="problems"
        />
        <el-tabs v-model="tab" :aria-label="t('比赛内容')">
          <el-tab-pane :label="t('概览')" name="overview">
            <ContestRatingChanges
              v-if="contest.is_rated && ended && user && tab === 'overview'"
              :contest-key="key"
              :frozen="!!frozen"
            />
            <div
              v-if="reviewAvailable || (registeredTeam && canViewProblems)"
              class="progress-strip"
            >
              <template v-if="registeredTeam && problems.length">
                <strong>{{ t('本队进度') }} · {{ registeredTeam.name }}</strong>
                <span>{{
                  t(
                    '通过 {0} / {1} 题',
                    problems.filter((p) => p.team_solved).length,
                    problems.length,
                  )
                }}</span>
                <span>{{
                  t(
                    '{0} 次提交',
                    problems.reduce((sum, p) => sum + (p.team_attempts ?? 0), 0),
                  )
                }}</span>
                <span
                  >{{ t('我的进度') }} ·
                  {{
                    t(
                      '通过 {0} / {1} 题',
                      problems.filter((p) => p.status === 'solved').length,
                      problems.length,
                    )
                  }}</span
                >
              </template>
              <el-button v-if="reviewAvailable" type="primary" @click="tab = 'upsolving'">{{
                t('赛后补题')
              }}</el-button>
              <el-button v-if="registeredTeam" @click="revision++">{{ t('刷新') }}</el-button>
            </div>
            <p v-if="registeredTeam && panelLoading && tab === 'overview'" role="status">
              {{ t('正在读取赛题…') }}
            </p>
            <p v-if="panelError && tab === 'overview'" role="alert">{{ panelError }}</p>
            <div class="contest-overview">
              <section>
                <h3>{{ t('比赛说明') }}</h3>
                <p>{{ t('{0} 采用 {1} 赛制。', contest.title, contest.contest_format) }}</p>
                <p>
                  {{
                    contest.allow_upsolving
                      ? t('比赛结束后可补题，补题提交单独标记。')
                      : t('本场比赛未开放赛后补题。')
                  }}
                </p>
                <h3>{{ t('比赛规则') }}</h3>
                <p v-if="isOi">{{ t('按各题得分之和排名，赛中对选手隐藏判定和分数。') }}</p>
                <p v-else>
                  {{ t('按通过题数排名，同题数按总罚时排名。通过前的每次计罚提交增加 20 分钟。') }}
                </p>
                <p v-if="contest.freeze_minutes">
                  {{ t('结束前 {0} 分钟封榜，封榜提交以 ? 标记。', contest.freeze_minutes) }}
                </p>
              </section>
              <section>
                <h3>{{ t('赛制与访问限制') }}</h3>
                <dl class="contest-facts">
                  <div>
                    <dt>{{ t('赛制') }}</dt>
                    <dd>{{ contest.contest_format }}</dd>
                  </div>
                  <div>
                    <dt>{{ t('计入 CF 评分（Rated）') }}</dt>
                    <dd>{{ contest.is_rated ? t('开启') : t('关闭') }}</dd>
                  </div>
                  <div v-if="isOi">
                    <dt>{{ t('OI 取分策略') }}</dt>
                    <dd>
                      {{ contest.oi_scoring_mode === 'last' ? t('最后一次有效提交') : t('最高分') }}
                    </dd>
                  </div>
                  <div>
                    <dt>{{ t('外榜') }}</dt>
                    <dd>{{ contest.public_standings ? t('开放') : t('仅参赛者可看榜') }}</dd>
                  </div>
                  <div>
                    <dt>{{ t('赛时网络') }}</dt>
                    <dd>{{ hasNetworkLimit ? t('仅允许白名单内的 IP 地址') : t('不限') }}</dd>
                  </div>
                  <div>
                    <dt>{{ t('赛时防作弊') }}</dt>
                    <dd>
                      <span v-for="item in restrictions" :key="item">{{ item }}</span
                      ><span v-if="!restrictions.length">{{ t('无额外限制') }}</span>
                    </dd>
                  </div>
                </dl>
              </section>
            </div>
          </el-tab-pane>

          <el-tab-pane :label="t('题目列表')" name="problems">
            <p v-if="!started">{{ t('比赛开始后开放赛题。') }}</p>
            <LoginPrompt v-else-if="!user">{{ t('登录后查看赛题') }}</LoginPrompt>
            <p v-else-if="!canViewProblems">
              {{ ended ? t('本场比赛未开放赛后补题。') : t('确认参赛后可查看赛题。') }}
            </p>
            <template v-else>
              <p v-if="panelError" role="alert">{{ panelError }}</p>
              <p v-if="panelLoading && !problems.length" role="status">{{ t('正在读取赛题…') }}</p>
              <template v-if="tab === 'problems' && selectedProblem">
                <nav class="contest-problem-nav" :aria-label="t('比赛题目导航')">
                  <RouterLink
                    v-for="item in problems"
                    :key="item.version_id"
                    class="el-button el-button--small"
                    :class="{ 'el-button--primary': item === selectedProblem }"
                    :aria-current="item === selectedProblem ? 'page' : undefined"
                    :title="item.title"
                    :to="contestProblemLink(item.version_id, key)"
                    >{{ item.label
                    }}{{
                      !hiddenOi && item.status !== 'unsolved' ? ' ✓' : item.attempted ? ' ·' : ''
                    }}</RouterLink
                  >
                  <RouterLink
                    class="el-button el-button--small contest-problem-back"
                    :to="{ query: { tab: 'problems' } }"
                    >{{ t('返回题目列表') }}</RouterLink
                  >
                  <span class="small muted">{{ t('Alt + [ / ] 切题') }}</span>
                </nav>
              </template>
              <KeepAlive v-if="problems.length" :key="user.id" :max="3">
                <ProblemWorkspaceView
                  v-if="tab === 'problems' && selectedProblem"
                  :key="selectedProblem.version_id"
                  :version-id="selectedProblem.version_id"
                  :contest-key="key"
                  @submission-completed="refreshProblemProgress"
                />
              </KeepAlive>
              <template v-if="tab === 'problems' && !selectedProblem && !panelLoading">
                <p
                  v-if="tab === 'problems' && route.query.problem"
                  class="small muted"
                  role="status"
                >
                  {{ t('该题目当前无法打开，请从下方重新选择。') }}
                </p>
                <el-table :data="problems" :empty-text="t('暂无赛题')">
                  <el-table-column prop="label" :label="t('题号')" width="88" />
                  <el-table-column :label="t('标题')" min-width="170">
                    <template #default="{ row }">
                      <RouterLink
                        class="table-link"
                        :to="contestProblemLink(row.version_id, key)"
                        >{{ row.title }}</RouterLink
                      >
                    </template>
                  </el-table-column>
                  <el-table-column :label="t('我的状态')" min-width="140">
                    <template #default="{ row }">
                      <el-tag
                        :type="
                          hiddenOi || row.status === 'unsolved'
                            ? 'info'
                            : row.status === 'solved'
                              ? 'success'
                              : 'warning'
                        "
                        effect="plain"
                      >
                        {{
                          hiddenOi
                            ? t('赛中隐藏')
                            : t(problemStatuses[row.status as Problem['status']])
                        }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column v-if="registeredTeam" :label="t('本队进度')" min-width="145">
                    <template #default="{ row }"
                      >{{ row.team_solved ? t('赛时通过') : '—' }} ·
                      {{ t('{0} 次提交', row.team_attempts ?? 0) }}</template
                    >
                  </el-table-column>
                  <el-table-column :label="t('通过 / 提交')" min-width="135">
                    <template #default="{ row }">
                      {{ row.passed ?? '—' }} / {{ row.attempts ?? '—' }}
                    </template>
                  </el-table-column>
                </el-table>
                <p class="contest-note">{{ t('仅统计正式提交，通过数按可见成绩计算。') }}</p>
              </template>
            </template>
          </el-tab-pane>
          <el-tab-pane v-if="reviewAvailable" :label="t('赛后补题')" name="upsolving">
            <p v-if="panelError" role="alert">{{ panelError }}</p>
            <p v-if="panelLoading" role="status">{{ t('正在读取赛题…') }}</p>
            <template v-else-if="problems.length">
              <div class="progress-strip">
                <strong>{{ t('共 {0} 题', problems.length) }}</strong>
                <span
                  >{{ t('赛时通过') }}
                  {{ problems.filter((p) => p.status === 'solved').length }}</span
                >
                <span
                  >{{ t('补题通过') }}
                  {{ problems.filter((p) => p.status === 'upsolved').length }}</span
                >
                <span>{{ t('待补 {0} 题', outstanding.length) }}</span>
                <RouterLink
                  v-if="outstanding[0]"
                  class="el-button el-button--primary"
                  :to="contestProblemLink(outstanding[0].version_id, key)"
                  >{{ t('继续补题') }}</RouterLink
                >
              </div>
              <p v-if="frozen">{{ t('仍在封榜，复盘仅包含可见成绩。') }}</p>
              <ol class="review-list">
                <li v-for="item in outstanding" :key="item.version_id">
                  <RouterLink :to="contestProblemLink(item.version_id, key)"
                    >{{ item.label }} · {{ item.title }}</RouterLink
                  >
                  <span class="muted">{{ item.attempted ? t('尝试过') : t('未尝试') }}</span>
                </li>
              </ol>
            </template>
          </el-tab-pane>

          <el-tab-pane :label="t('提交记录')" name="submissions">
            <LoginPrompt v-if="!user">{{ t('登录后查看比赛提交') }}</LoginPrompt>
            <template v-else>
              <div class="contest-board-controls">
                <el-button :disabled="panelLoading" @click="revision++">{{ t('刷新') }}</el-button>
              </div>
              <p v-if="panelError" role="alert">{{ panelError }}</p>
              <p v-if="panelLoading && !submissions.length" role="status">
                {{ t('正在读取提交记录…') }}
              </p>
              <el-table v-else :data="submissions" :empty-text="t('暂无比赛提交')">
                <el-table-column :label="t('题号')" min-width="100">
                  <template #default="{ row }">
                    <RouterLink
                      class="table-link"
                      :to="contestProblemLink(row.problem_version_id, key)"
                      >{{ labels.get(row.problem_version_id) ?? t('题目') }}</RouterLink
                    >
                  </template>
                </el-table-column>
                <el-table-column v-if="admin" :label="t('选手')" min-width="110">
                  <template #default="{ row }">
                    <AccountName :username="row.submitter" />
                  </template>
                </el-table-column>
                <el-table-column :label="t('判定')" min-width="182">
                  <template #default="{ row }">
                    <el-tag v-if="row.result_hidden" type="info" effect="plain">{{
                      t('结果已隐藏')
                    }}</el-tag>
                    <RouterLink v-else :to="'/submissions/' + row.submission_id">
                      <JudgementStatus
                        :verdict="row.verdict"
                        :state="row.state"
                        :language="row.language"
                      />
                    </RouterLink>
                  </template>
                </el-table-column>
                <el-table-column v-if="isOi" :label="t('得分')" min-width="95">
                  <template #default="{ row }">{{ row.score ?? '—' }}</template>
                </el-table-column>
                <el-table-column :label="t('提交时间')" min-width="170">
                  <template #default="{ row }">{{ displayTime(row.created_at) }}</template>
                </el-table-column>
                <el-table-column :label="t('提交类型')" min-width="135">
                  <template #default="{ row }">
                    <el-tag v-if="row.upsolving" type="warning" effect="plain">{{
                      t('赛后补题')
                    }}</el-tag>
                    <span v-else>{{ t('正式比赛') }}</span>
                  </template>
                </el-table-column>
              </el-table>
              <el-button
                v-if="nextAfter"
                class="contest-load-more"
                :loading="panelLoading"
                @click="loadSubmissions(panelSignal, nextAfter)"
                >{{ t('加载更多') }}</el-button
              >
            </template>
          </el-tab-pane>

          <el-tab-pane :label="t('报名名单')" name="registrations">
            <ContestRegistrationList
              v-if="tab === 'registrations'"
              :contest-key="key"
              :confirmed="confirmed"
            />
          </el-tab-pane>

          <el-tab-pane :label="t('实时榜单与滚榜')" name="standings">
            <div class="contest-board-controls">
              <ElRadioGroup
                v-if="admin && (frozen || (isOi && !ended))"
                v-model="live"
                :aria-label="t('榜单视角')"
              >
                <ElRadioButton :value="false">{{ t('封榜视角') }}</ElRadioButton>
                <ElRadioButton :value="true">{{ t('实时榜') }}</ElRadioButton>
              </ElRadioGroup>
              <el-button
                v-if="ended && frozen && board"
                type="primary"
                :loading="resolverLoading"
                @click="openResolver"
                >{{ t('进入滚榜') }}</el-button
              >
              <el-button v-if="admin && frozen" :loading="unfreezing" @click="unfreeze">{{
                t('解封榜单')
              }}</el-button>
              <el-button :disabled="boardLoading" @click="revision++">{{ t('刷新') }}</el-button>
            </div>
            <p v-if="boardPaused" role="status">
              {{ t('仍有提交待评测，自动刷新已暂停。请手动刷新榜单。') }}
            </p>
            <p v-if="boardError" role="alert">{{ boardError }}</p>
            <p v-if="updated" class="small muted">{{ t('上次刷新 {0}', displayTime(updated)) }}</p>
            <p v-if="boardLoading && !board" role="status">{{ t('正在读取榜单…') }}</p>
            <template v-if="board && tab === 'standings'">
              <p v-if="board.format === 'oi' && !ended && !live" class="contest-note">
                {{ t('比赛结束后公开 OI 成绩。') }}
              </p>
              <p v-else-if="board.frozen" class="contest-note">
                {{ t('封榜中，标有 ? 的提交等待揭晓。') }}
              </p>
              <ContestStandingsTable :board="board" />
            </template>
          </el-tab-pane>
        </el-tabs>
      </div>
    </section>
    <ContestResolver
      v-if="sequence"
      :sequence="sequence"
      :title="contest.title"
      :administrator="admin"
      :unfreezing="unfreezing"
      @close="closeResolver"
      @unfreeze="unfreeze"
    />
  </template>
</template>

<style scoped>
.progress-strip,
.review-list li {
  display: flex;
  flex-wrap: wrap;
  gap: 0.8rem;
  align-items: center;
  padding: 0.85rem;
  margin-bottom: 0.75rem;
  background: var(--surface-soft);
  border-radius: 0.5rem;
}
.review-list {
  padding: 0;
}
.review-list li {
  justify-content: space-between;
}

.registered-team {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 1rem;
  padding: 0.65rem 0.85rem;
  margin-block: 0.65rem;
  background: var(--accent-bg);
  border: 1px solid var(--accent-border);
  border-radius: 0.5rem;
}
.registered-team > a {
  font-weight: 700;
}
.registered-team ul {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem 0.75rem;
  padding: 0;
  margin: 0;
  list-style: none;
}

.registration-roster {
  margin-block-end: 18px;
}
.registration-roster p,
.registration-roster ul {
  margin: 0.35rem 0 0;
}
.registration-roster ul {
  display: grid;
  gap: 0.35rem;
  padding: 0;
  list-style: none;
}
.registration-roster li {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.contest-captcha button {
  display: block;
  padding: 0;
  border: 0;
  border-radius: 4px;
  overflow: hidden;
  cursor: pointer;
}
.contest-captcha img {
  display: block;
}
.contest-dialog-actions {
  display: flex;
  justify-content: flex-end;
}
.contest-problem-nav {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.35rem;
  margin-block-end: 0.5rem;
}
.contest-problem-nav .el-button + .el-button {
  margin: 0;
}
.contest-problem-nav .contest-problem-back {
  margin-inline-start: auto;
}
.contest-hero {
  padding: clamp(1rem, 3vw, 2rem);
  margin-block-end: 1rem;
  border-top: 3px solid var(--accent-border);
  background: linear-gradient(110deg, var(--accent-bg), var(--surface) 75%);
}
.contest-hero-top,
.contest-tags,
.contest-dates,
.contest-timing-label,
.contest-board-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.55rem;
}
.contest-hero-top,
.contest-dates,
.contest-timing-label {
  justify-content: space-between;
}
.contest-hero-top {
  gap: 1rem;
}
.contest-hero h2 {
  font-size: clamp(1.5rem, 3.5vw, 2.45rem);
  margin: 0.55rem 0 0.8rem;
  overflow-wrap: anywhere;
}
.contest-timing {
  margin-block-start: 1.4rem;
}
.contest-timing-label {
  margin-block-end: 0.5rem;
  color: var(--secondary-ink);
}
.contest-timing-label strong {
  font-variant-numeric: tabular-nums;
  font-size: 1.25rem;
  color: var(--accent-ink);
}
.contest-dates,
.contest-note {
  color: var(--muted);
  font-size: 0.85rem;
  margin-block-start: 0.55rem;
}
.contest-overview {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 320px), 1fr));
  gap: 1rem;
}
.contest-overview section {
  padding: 1rem;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--surface-soft);
}
.contest-overview h3 {
  margin: 0 0 0.65rem;
}
.contest-overview p:last-child {
  margin-bottom: 0;
}
.contest-facts {
  margin: 0;
}
.contest-facts > div {
  display: grid;
  grid-template-columns: minmax(7rem, 1fr) 1.1fr;
  gap: 0.75rem;
  padding: 0.55rem 0;
  border-bottom: 1px solid var(--line);
}
.contest-facts > div:last-child {
  border-bottom: 0;
}
.contest-facts dt {
  color: var(--muted);
}
.contest-facts dd {
  display: grid;
  gap: 0.25rem;
  margin: 0;
}
.contest-board-controls {
  margin-block-end: 0.85rem;
}
.contest-board-controls .el-button + .el-button {
  margin: 0;
}
.contest-load-more {
  margin-block-start: 0.8rem;
}
@media (prefers-reduced-motion: reduce) {
  .contest-timing :deep(.el-progress-bar__inner) {
    transition: none;
  }
}
</style>
