<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { locale, t } from '../i18n'
import AccountAvatar from '../components/AccountAvatar.vue'
import { showActionError } from '../lib/actionError'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api } from '../api/client'
import { ApiError, errorText, unwrap } from '../api/transport'
import type { components } from '../api/generated/schema'
import { useRetryable } from '../composables/useRetryable'
import { relatedMistakes } from '../api/relatedMistakes'
import { useSession } from '../composables/useSession'
import { confirmedMistakeReview } from '../lib/assistantNavigation'
import { difficultyName, displayTime } from '../lib/presentation'
import ProfileLock from '../components/ProfileLock.vue'
import ProfileSections from '../components/ProfileSections.vue'
import { roleLabels } from '../admin/roles'
import JudgementStatus from '../components/JudgementStatus.vue'
import PanelCard from '../components/PanelCard.vue'
import SubmissionHeatmap from '../components/SubmissionHeatmap.vue'
import UiIcon from '../components/UiIcon.vue'

const route = useRoute()
const router = useRouter()
const session = useSession()
const username = computed(() =>
  typeof route.params.username === 'string' ? route.params.username : session.user.value?.username,
)
const owner = computed(() => {
  const user = session.user.value
  return user?.username === username.value ? user : null
})
const showingContests = computed(() => route.query.tab === 'contests')
const showingSolved = computed(() => route.query.records === 'solved')
const page = ref<components['schemas']['SubmissionPage'] | null>(null)
const versions = computed(() => page.value?.problem_versions ?? {})
const error = useFeedback()
const profile = ref<components['schemas']['ProfileDetails']>()
const profileError = useFeedback()
const identity = computed(() => owner.value ?? profile.value)
const activity = computed(() => profile.value?.activity)
const difficultyLevels = ref<components['schemas']['DifficultyLevel'][]>()
const difficultyError = useFeedback()
const rating = computed(() => profile.value?.contest_rating)
const resumingTraining = ref(false)
let resumeRequest: AbortController | undefined
const limit = 8
const languages = { c17: 'C17', cpp20: 'C++20', python313: 'Python 3.13', java21: 'Java 21' }
const records = computed(() => page.value?.items ?? [])
const {
  data: submissionMistakes,
  failed: mistakesFailed,
  pending: mistakesPending,
  retry: loadMistakes,
  reset: resetMistakes,
} = useRetryable(async (signal) => {
  const ids = records.value.map((item) => item.submission_id)
  const findings = await relatedMistakes('submission', ids, signal)
  return Object.fromEntries(findings.map((finding) => [finding.submission_id, finding]))
})
const solved = computed(() => profile.value?.recent_solved ?? [])
const submissionCount = computed(() =>
  activity.value?.days.reduce((total, day) => total + day.count, 0),
)
const difficultyLabels = computed(
  () => ({ easy: t('简单'), medium: t('中等'), hard: t('困难'), unrated: t('未标注') }) as const,
)
const difficulties = computed(() => {
  const counts = activity.value?.solved_by_difficulty
  if (!counts) return undefined
  const precise = activity.value?.solved_by_difficulty_key
  if (precise) {
    if (!difficultyLevels.value) return undefined
    return [
      ...difficultyLevels.value.map(({ key, label, color }) => ({
        key,
        label: difficultyName({ key, label }),
        color,
        count: precise[key] ?? 0,
      })),
      { key: 'unrated', label: t('未标注'), color: undefined, count: counts.unrated ?? 0 },
    ]
  }
  return (Object.keys(difficultyLabels.value) as (keyof typeof difficultyLabels.value)[]).map(
    (key) => ({
      key,
      label: difficultyLabels.value[key],
      color: undefined,
      count: counts[key] ?? 0,
    }),
  )
})
const solvedCount = computed(() => {
  const counts = activity.value?.solved_by_difficulty
  return counts ? Object.values(counts).reduce((total, count) => total + count, 0) : undefined
})
function problemTitle(version: string) {
  return versions.value[version]?.title ?? t('题目版本 {0}', version.slice(0, 8))
}

async function resumeTraining() {
  if (!owner.value || resumingTraining.value) return
  const request = new AbortController()
  resumeRequest = request
  const { signal } = request
  resumingTraining.value = true
  try {
    const plans = unwrap(await api.GET('/api/v1/trainings', { signal }))
    if (signal.aborted) return
    const target = plans.resume
    await router.push(
      target
        ? {
            name: 'training-detail',
            params: { id: target.training_id },
            query: { tab: 'problems', problem: target.problem_version_id },
          }
        : { path: '/trainings', query: { progress: 'active' } },
    )
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) resumingTraining.value = false
  }
}

watch(
  [username, () => session.user.value?.id],
  async ([name], _, onCleanup) => {
    profile.value = undefined
    profileError.value = ''
    if (!name) return
    const request = new AbortController()
    onCleanup(() => request.abort())
    const { signal } = request
    try {
      const result = unwrap(
        await api.GET('/api/v1/auth/users/{username}', {
          params: { path: { username: name } },
          signal,
        }),
      )
      if (!signal.aborted) profile.value = result
    } catch (cause) {
      if (signal.aborted) return
      if (
        cause instanceof ApiError &&
        cause.status === 403 &&
        cause.reason === 'profile is private'
      ) {
        ElMessage.warning(errorText(cause))
        const sameOriginReferrer =
          document.referrer && new URL(document.referrer).origin === window.location.origin
        if (
          router.options.history.state.back ||
          (sameOriginReferrer && window.history.length > 1)
        ) {
          router.back()
        } else {
          void router.replace({ name: 'home' })
        }
        return
      }
      profileError.value = () =>
        cause instanceof ApiError && cause.status === 404
          ? t('该用户的公开资料不可用。')
          : errorText(cause)
    }
  },
  { immediate: true },
)

watch(
  username,
  async (name, _, onCleanup) => {
    if (!name || difficultyLevels.value) return
    difficultyError.value = ''
    const request = new AbortController()
    onCleanup(() => request.abort())
    const { signal } = request
    try {
      const result = unwrap(await api.GET('/api/v1/problems/difficulty-levels', { signal }))
      if (!signal.aborted) difficultyLevels.value = result
    } catch (cause) {
      if (!signal.aborted) difficultyError.value = () => errorText(cause)
    }
  },
  { immediate: true },
)

watch(
  () => owner.value?.id,
  async (ownerId, _, onCleanup) => {
    page.value = null
    resetMistakes()
    error.value = ''
    resumingTraining.value = false
    if (!ownerId) return

    const request = new AbortController()
    onCleanup(() => {
      request.abort()
      resumeRequest?.abort()
    })
    const { signal } = request
    try {
      const result = unwrap(
        await api.GET('/api/v1/submissions', {
          params: { query: { limit, include_problem_versions: true } },
          signal,
        }),
      )
      if (signal.aborted) return
      page.value = result
      if (result.items.length) void loadMistakes()
    } catch (cause) {
      if (!signal.aborted && page.value === null) error.value = () => errorText(cause)
    }
  },
  { immediate: true, flush: 'sync' },
)
</script>

<template>
  <div class="profile-shell">
    <div
      class="profile-overview"
      :class="{ 'profile-overview--wide': !identity || showingContests }"
    >
      <section class="panel profile-identity-card">
        <div v-if="identity" class="profile-identity-row">
          <div class="profile-identity">
            <AccountAvatar
              class="profile-avatar"
              :username="identity.username"
              :nickname="identity.nickname"
              :avatar-id="identity.avatar_id"
            />
            <div>
              <h1>{{ identity.nickname ?? identity.username }}</h1>
              <small class="muted">@{{ identity.username }}</small>
              <RouterLink v-if="owner" class="text-link" to="/account/settings">
                {{ t('账户设置') }}
              </RouterLink>
              <span v-if="owner?.capabilities?.problem_maintenance" class="tag">{{
                roleLabels[owner.role]
              }}</span>
            </div>
          </div>
          <div v-if="owner" class="profile-actions">
            <el-button type="primary" :loading="resumingTraining" @click="resumeTraining">
              {{ t('继续训练') }}
            </el-button>
            <RouterLink class="el-button" to="/trainings">{{ t('我的训练') }}</RouterLink>
          </div>
        </div>
        <p v-else-if="profileError" role="alert">{{ profileError }}</p>
        <p v-else role="status">{{ t('正在读取个人资料…') }}</p>
        <p v-if="identity?.signature" class="profile-signature muted">{{ identity.signature }}</p>
        <dl v-if="identity" class="profile-summary">
          <div class="profile-stat profile-stat--submissions">
            <dt><UiIcon name="submissions" />{{ t('近 365 天提交') }}</dt>
            <dd>{{ submissionCount?.toLocaleString(locale) ?? '—' }}</dd>
          </div>
          <div class="profile-stat profile-stat--solved">
            <dt><UiIcon name="problems" />{{ t('近 365 天通过题数') }}</dt>
            <dd>{{ solvedCount?.toLocaleString(locale) ?? '—' }}</dd>
          </div>
          <div class="profile-stat profile-stat--oi">
            <dt><UiIcon name="rankings" />{{ t('OI 得分') }}</dt>
            <dd>{{ activity?.oi_score?.toLocaleString(locale) ?? '—' }}</dd>
          </div>
          <div class="profile-stat profile-stat--rating">
            <dt><UiIcon name="contests" />{{ t('CF 得分') }}</dt>
            <dd>{{ rating ? (rating.rating?.toLocaleString(locale) ?? t('未定级')) : '—' }}</dd>
          </div>
        </dl>
      </section>
      <PanelCard
        v-if="identity && !showingContests"
        class="profile-progress"
        :title="t('解题难度分布')"
        icon="problems"
      >
        <p class="small muted profile-progress-caption">
          {{ t('近 365 天按题目去重，以最近通过版本的难度归类。') }}
        </p>
        <p v-if="profileError" role="alert">{{ profileError }}</p>
        <p v-else-if="!activity" role="status">{{ t('正在读取解题记录…') }}</p>
        <p v-else-if="activity.solved_by_difficulty_key && difficultyError" role="alert">
          {{ difficultyError }}
        </p>
        <p v-else-if="activity.solved_by_difficulty_key && !difficultyLevels" role="status">
          {{ t('正在读取难度档位…') }}
        </p>
        <p v-else-if="!difficulties" class="small muted">{{ t('暂时没有难度统计') }}</p>
        <dl v-else class="solved-difficulties">
          <div
            v-for="row in difficulties"
            :key="row.color ? `level:${row.key}` : row.key"
            :data-difficulty="row.key"
            :style="{ '--difficulty-ink': row.color }"
          >
            <dt>{{ row.label }}</dt>
            <dd>
              <progress :value="row.count" :max="solvedCount || 1" :aria-label="row.label" />
              <span>{{ row.count }}</span>
            </dd>
          </div>
        </dl>
      </PanelCard>
    </div>
    <nav v-if="identity" class="panel profile-nav" :aria-label="t('个人主页')">
      <RouterLink :to="{ path: route.path }" :aria-current="!showingContests ? 'page' : undefined">
        <UiIcon name="submissions" /> {{ t('练习动态') }}
      </RouterLink>
      <RouterLink
        :to="{ path: route.path, query: { tab: 'contests' } }"
        :aria-current="showingContests ? 'page' : undefined"
      >
        <UiIcon name="contests" /> {{ t('比赛') }}
      </RouterLink>
      <RouterLink
        :to="
          owner
            ? { name: 'profile-notes', params: { username: owner.username } }
            : { path: route.path, hash: '#profile-notes' }
        "
      >
        <UiIcon name="document" /> {{ owner ? t('我的笔记') : t('笔记') }}
      </RouterLink>
    </nav>
    <PanelCard
      v-if="identity && !showingContests"
      class="profile-calendar"
      :title="t('交题热力图')"
      icon="rankings"
    >
      <SubmissionHeatmap v-if="activity" :activity="activity" />
      <p v-else-if="profileError" role="alert">{{ profileError }}</p>
      <p v-else role="status">{{ t('正在读取交题活动…') }}</p>
    </PanelCard>
    <PanelCard v-else-if="identity" class="profile-calendar" :title="t('比赛评分')" icon="contests">
      <p v-if="profileError" role="alert">{{ profileError }}</p>
      <p v-else-if="!rating" role="status">{{ t('正在读取比赛评分…') }}</p>
      <p v-else-if="rating.rating === null" class="muted">
        {{ t('未定级 · 完成首场正式计分赛并结算后显示评分。') }}
      </p>
      <template v-else>
        <dl class="rating-summary">
          <div>
            <dt>{{ t('当前评分') }}</dt>
            <dd>{{ rating.rating }}</dd>
          </div>
          <div>
            <dt>{{ t('最高评分') }}</dt>
            <dd>{{ rating.highest_rating }}</dd>
          </div>
          <div>
            <dt>{{ t('计分比赛') }}</dt>
            <dd>{{ rating.rated_contests }}</dd>
          </div>
        </dl>
        <div v-if="rating.history.length" class="training-table">
          <table>
            <thead>
              <tr>
                <th scope="col">{{ t('比赛') }}</th>
                <th scope="col">{{ t('时间') }}</th>
                <th scope="col">{{ t('名次') }}</th>
                <th scope="col">{{ t('赛前 → 赛后') }}</th>
                <th scope="col">{{ t('变化') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="entry in rating.history" :key="entry.contest_key">
                <th scope="row">
                  <RouterLink v-if="entry.scheduled" :to="'/contests/' + entry.contest_key">{{
                    entry.title
                  }}</RouterLink
                  ><template v-else>{{ entry.title }} · {{ t('站外导入') }}</template>
                </th>
                <td>
                  <time :datetime="entry.ended_at">{{ displayTime(entry.ended_at) }}</time>
                </td>
                <td>{{ entry.rank }}</td>
                <td>{{ entry.old_rating }} → {{ entry.new_rating }}</td>
                <td
                  :class="
                    entry.new_rating > entry.old_rating
                      ? 'rating-rise'
                      : entry.new_rating < entry.old_rating
                        ? 'rating-fall'
                        : ''
                  "
                >
                  {{ entry.new_rating > entry.old_rating ? '+' : ''
                  }}{{ entry.new_rating - entry.old_rating }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="muted">{{ t('暂无历史记录。') }}</p>
        <p
          v-if="rating.history.length && rating.rated_contests > rating.history.length"
          class="small muted"
        >
          {{ t('显示最近 {0} 场。', rating.history.length) }}
        </p>
      </template>
    </PanelCard>
    <template v-if="identity && !showingContests">
      <div class="profile-lower">
        <PanelCard :title="owner ? t('近期记录') : t('最近评测')" icon="submissions">
          <template v-if="owner" #actions>
            <ProfileLock v-if="!owner.public_submissions" owner />
            <RouterLink class="text-link" to="/submissions"
              >{{ t('全部提交') }} <UiIcon name="arrow"
            /></RouterLink>
          </template>
          <template v-if="!owner">
            <p v-if="profileError" role="alert">{{ profileError }}</p>
            <p v-else-if="!profile" role="status">{{ t('正在读取记录…') }}</p>
            <ProfileLock v-else-if="!profile.public_submissions" />
            <p v-else-if="!profile.recent_submissions.length" class="profile-record-empty muted">
              {{ t('暂无提交') }}
            </p>
            <ul v-else class="profile-record-list" :aria-label="t('最近评测')">
              <li
                v-for="row in profile.recent_submissions"
                :key="row.id"
                class="profile-record profile-record--public"
              >
                <div class="profile-record-main">
                  <RouterLink
                    v-if="row.problem_slug"
                    :to="{ name: 'problem-workspace', params: { id: row.problem_version_id } }"
                    class="text-link"
                  >
                    {{ row.problem_title }}
                  </RouterLink>
                </div>
                <JudgementStatus :state="row.state" :verdict="row.verdict" />
                <time :datetime="row.created_at">{{ displayTime(row.created_at) }}</time>
              </li>
            </ul>
          </template>
          <template v-else>
            <nav class="profile-record-nav" :aria-label="t('近期记录')">
              <RouterLink
                :to="{ path: route.path }"
                :aria-current="!showingSolved ? 'page' : undefined"
              >
                {{ t('最近提交') }}
              </RouterLink>
              <RouterLink
                :to="{ path: route.path, query: { records: 'solved' } }"
                :aria-current="showingSolved ? 'page' : undefined"
              >
                {{ t('最近通过') }}
              </RouterLink>
            </nav>
            <template v-if="showingSolved">
              <p v-if="!profile && !profileError" role="status">{{ t('正在读取记录…') }}</p>
              <p v-else-if="profile && !solved.length" class="profile-record-empty muted">
                {{ t('暂无通过记录') }}
              </p>
              <ul v-else class="profile-record-list" :aria-label="t('最近通过的题目版本')">
                <li
                  v-for="row in solved"
                  :key="row.problem_version_id"
                  class="profile-record profile-record--solved"
                >
                  <div class="profile-record-main">
                    <RouterLink
                      v-if="row.available"
                      :to="'/problems/' + row.problem_version_id"
                      class="text-link"
                    >
                      {{ row.problem_title ?? problemTitle(row.problem_version_id) }}
                    </RouterLink>
                    <span v-else>{{
                      row.problem_title ?? problemTitle(row.problem_version_id)
                    }}</span>
                    <small v-if="!row.available" class="muted">
                      {{ t('题目暂不可用') }}
                    </small>
                  </div>
                  <span class="profile-record-language">{{ languages[row.language] }}</span>
                  <time :datetime="row.created_at">{{ displayTime(row.created_at) }}</time>
                </li>
              </ul>
            </template>
            <p v-else-if="error" role="alert">{{ error }}</p>
            <p v-else-if="!page" role="status">{{ t('正在读取记录…') }}</p>
            <template v-else>
              <p v-if="!records.length" class="profile-record-empty muted">{{ t('暂无提交') }}</p>
              <p v-else-if="mistakesFailed" role="alert">
                {{ t('关联错题暂时无法读取。') }}
                <el-button text @click="loadMistakes">{{ t('重试读取') }}</el-button>
              </p>
              <p v-else-if="mistakesPending" class="small muted" role="status">
                {{ t('正在读取关联错题…') }}
              </p>
              <p
                v-else-if="submissionMistakes && !Object.keys(submissionMistakes).length"
                class="small muted"
              >
                {{ t('最近提交暂无关联错题。') }}
              </p>
              <ul v-if="records.length" class="profile-record-list" :aria-label="t('最近提交')">
                <li
                  v-for="row in records.slice(0, 8)"
                  :key="row.submission_id"
                  class="profile-record"
                >
                  <div class="profile-record-main">
                    <RouterLink :to="'/submissions/' + row.submission_id" class="text-link">
                      {{ problemTitle(row.problem_version_id) }}
                    </RouterLink>
                    <RouterLink
                      v-if="submissionMistakes?.[row.submission_id]"
                      :to="confirmedMistakeReview(submissionMistakes[row.submission_id]!)"
                      class="small text-link mistake-link"
                    >
                      {{ t('按错因复盘') }}
                    </RouterLink>
                  </div>
                  <span class="profile-record-language">{{ languages[row.language] }}</span>
                  <JudgementStatus
                    :result-hidden="row.result_hidden"
                    :state="row.state"
                    :verdict="row.verdict"
                    :language="row.language"
                  />
                  <time :datetime="row.created_at">{{ displayTime(row.created_at) }}</time>
                </li>
              </ul>
            </template>
          </template>
        </PanelCard>
        <div class="profile-sections">
          <p v-if="profileError" role="alert">{{ profileError }}</p>
          <ProfileSections v-else-if="profile" :profile="profile" />
          <p v-else role="status">{{ t('正在读取个人资料…') }}</p>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.profile-signature {
  overflow-wrap: anywhere;
}
.profile-shell {
  display: grid;
  gap: 0.85rem;
  max-width: 72rem;
  margin-inline: auto;
}
.profile-sections {
  display: grid;
  gap: 0.85rem;
}
.profile-overview,
.profile-lower {
  display: grid;
  gap: 0.85rem;
  grid-template-columns: minmax(0, 1.7fr) minmax(18rem, 1fr);
}
.profile-overview--wide {
  grid-template-columns: minmax(0, 1fr);
}
.profile-identity-card {
  display: grid;
  align-content: space-between;
  gap: 0.95rem;
  padding: 1.12rem;
  background: linear-gradient(
    150deg,
    color-mix(in srgb, var(--accent-bg) 65%, var(--surface)),
    var(--surface) 72%
  );
}
.profile-identity-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.82rem 1rem;
}
.profile-identity {
  display: flex;
  align-items: center;
  gap: 0.85rem;
  min-width: 0;
  overflow-wrap: anywhere;
}
.profile-identity h1 {
  margin: 0 0 0.16rem;
  color: var(--strong-ink);
  font-size: clamp(1.35rem, 3vw, 1.72rem);
  line-height: 1.24;
  font-weight: 720;
}
.profile-avatar {
  flex: 0 0 auto;
  width: 3.65rem;
  height: 3.65rem;
  border: 1px solid var(--accent-border);
  border-radius: 1.05rem;
  font-size: 1.47rem;
  font-weight: 700;
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.profile-actions {
  flex-wrap: wrap;
  margin-left: 0;
}
.profile-actions .el-button + .el-button {
  margin-left: 0;
}
.profile-summary {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0.55rem;
  margin: 0;
}
.profile-stat {
  --stat-background: var(--accent-bg);
  --stat-ink: var(--accent-ink);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 0.68rem 0.72rem;
  border-radius: 0.72rem;
  background: var(--stat-background);
}
.profile-stat--solved {
  --stat-background: var(--success-soft);
  --stat-ink: var(--success-ink);
}
.profile-stat--oi {
  --stat-background: var(--violet-soft);
  --stat-ink: var(--violet-ink);
}
.profile-stat--rating {
  --stat-background: var(--warn-soft);
  --stat-ink: var(--warn-ink);
}
.profile-summary dt {
  display: flex;
  align-items: center;
  gap: 0.3rem;
  color: var(--stat-ink);
  line-height: 1.35;
  font-size: 0.76rem;
}
.profile-summary dt .el-icon {
  flex: 0 0 auto;
}
.profile-summary dd {
  margin: 0.32rem 0 0;
  color: var(--strong-ink);
  font-size: 1.35rem;
  line-height: 1.2;
  font-weight: 710;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.profile-progress-caption {
  margin-top: 0;
}
.profile-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 0.15rem 0.6rem;
  padding: 0.28rem 0.65rem;
}
.profile-nav a,
.profile-record-nav a {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.55rem 0.65rem;
  border-radius: var(--el-border-radius-base);
  color: var(--secondary-ink);
}
.profile-nav a:hover,
.profile-nav a[aria-current='page'],
.profile-record-nav a:hover,
.profile-record-nav a[aria-current='page'] {
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.profile-calendar {
  min-width: 0;
}
.profile-lower {
  grid-template-columns: minmax(0, 1fr) minmax(15rem, 0.36fr);
  align-items: start;
}
.profile-record-nav {
  display: flex;
  gap: 0.4rem;
  margin-bottom: 0.7rem;
}
.profile-record-nav a {
  font-size: 0.86rem;
}
.profile-record-list {
  display: grid;
  gap: 0.35rem;
  padding: 0;
  margin: 0;
  list-style: none;
}
.profile-record {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 5.4rem 5rem 9rem;
  align-items: center;
  gap: 0.45rem 0.65rem;
  min-width: 0;
  padding: 0.65rem 0.8rem;
  border-radius: 0.62rem;
  background: var(--surface-soft);
}
.profile-record--solved {
  grid-template-columns: minmax(0, 1fr) 5.4rem 9rem;
}
.profile-record--public {
  grid-template-columns: minmax(0, 1fr) 5rem 9rem;
}
.profile-record-main {
  min-width: 0;
  overflow-wrap: anywhere;
  font-weight: 620;
}
.profile-record-main small {
  display: block;
  margin-block-start: 0.15rem;
  font-weight: 400;
}
.profile-record-language,
.profile-record time {
  color: var(--secondary-ink);
  font-size: 0.78rem;
}
.profile-record time {
  text-align: end;
  font-variant-numeric: tabular-nums;
}
.profile-record-empty {
  margin: 0;
  padding: 1rem 0.8rem;
  border-radius: 0.62rem;
  background: var(--surface-soft);
}
.rating-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem 2rem;
  margin: 0 0 0.8rem;
}
.rating-summary dt {
  color: var(--muted);
  font-size: 0.8rem;
}
.rating-summary dd {
  margin: 0.15rem 0 0;
  font-weight: 700;
  font-size: 1.25rem;
  font-variant-numeric: tabular-nums;
}
.rating-rise {
  color: var(--success-ink);
}
.rating-fall {
  color: var(--danger-ink);
}
.mistake-link {
  display: block;
  margin-block-start: 0.15rem;
  font-weight: 400;
}
.solved-difficulties {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(7rem, 1fr));
  gap: 0.45rem 1.15rem;
  margin: 0.75rem 0 0;
  font-size: 0.82rem;
}
.solved-difficulties div {
  display: grid;
  gap: 0.1rem;
}
.solved-difficulties dd {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 1.8rem;
  align-items: center;
  gap: 0.65rem;
  margin: 0;
  font-variant-numeric: tabular-nums;
  text-align: end;
}
.solved-difficulties progress {
  appearance: none;
  width: 100%;
  height: 0.45rem;
  border: 0;
  border-radius: 100px;
  background: var(--surface-raised);
}
.solved-difficulties progress::-webkit-progress-bar {
  border-radius: inherit;
  background: var(--surface-raised);
}
.solved-difficulties progress::-webkit-progress-value {
  border-radius: inherit;
  background: var(--difficulty-ink, var(--muted));
}
.solved-difficulties progress::-moz-progress-bar {
  border-radius: inherit;
  background: var(--difficulty-ink, var(--muted));
}
.solved-difficulties [data-difficulty='easy'] {
  --difficulty-ink: var(--success-ink);
}
.solved-difficulties [data-difficulty='medium'] {
  --difficulty-ink: var(--warn-ink);
}
.solved-difficulties [data-difficulty='hard'] {
  --difficulty-ink: var(--danger-ink);
}
@media (max-width: 920px) {
  .profile-overview,
  .profile-lower {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 600px) {
  .profile-summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .profile-record {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .profile-record-main {
    grid-column: 1 / -1;
  }
  .profile-record time {
    grid-column: 1 / -1;
    text-align: start;
  }
  .profile-record--solved time {
    grid-column: auto;
    text-align: end;
  }
}
</style>
