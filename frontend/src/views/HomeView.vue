<script setup lang="ts">
import RequestState from '../components/RequestState.vue'
import { t } from '../i18n'
import { useContestPage } from '../composables/useContestPage'
import { useFeedback } from '../i18n/feedback'
import AccountAvatar from '../components/AccountAvatar.vue'
import AccountName from '../components/AccountName.vue'
import { computed, onBeforeUnmount, onMounted, ref, shallowReactive } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { getRankings } from '../api/rankings'
import { errorText, unwrap } from '../api/transport'
import { displayTime } from '../lib/presentation'
import PanelCard from '../components/PanelCard.vue'
import ProblemTable from '../components/ProblemTable.vue'
import SubmissionChart from '../components/SubmissionChart.vue'
import HomeCarousel from '../components/HomeCarousel.vue'
import TagSphere from '../components/TagSphere.vue'
import UiIcon from '../components/UiIcon.vue'
import { siteName } from '../composables/useSiteBranding'

const router = useRouter()
const request = new AbortController()
const { signal } = request
onBeforeUnmount(() => request.abort())

function useSection<T>(load: () => Promise<T>) {
  const section = shallowReactive<{ data?: T; error?: unknown }>({})
  async function retry() {
    section.error = undefined
    try {
      section.data = await load()
    } catch (cause) {
      if (!signal.aborted) section.error = cause
    }
  }
  onMounted(retry)
  return Object.assign(section, { retry })
}

const carousel = useSection(async () => unwrap(await api.GET('/api/v1/carousel', { signal })))
const notices = useSection(async () => unwrap(await api.GET('/api/v1/notices', { signal })))
const activity = useSection(async () =>
  unwrap(await api.GET('/api/v1/submissions/weekly-activity', { signal })),
)
const overview = useSection(async () =>
  unwrap(await api.GET('/api/v1/problems/overview', { signal })),
)
const rankings = useSection(() => getRankings({ order: 'acm', limit: 5 }, signal))
const {
  contests: upcoming,
  error: contestError,
  loading: contestsLoading,
} = useContestPage(() => ({ status: 'active', limit: 3 }))
const totals = computed(() =>
  activity.data?.reduce(
    (sum, day) => ({ total: sum.total + day.total, accepted: sum.accepted + day.accepted }),
    { total: 0, accepted: 0 },
  ),
)
const selectedNotice = ref<components['schemas']['SiteNotice']>()
const randomBusy = ref(false)
const randomNotice = useFeedback()
async function openRandomProblem() {
  randomBusy.value = true
  randomNotice.value = ''
  try {
    const id = unwrap(await api.GET('/api/v1/problems/random', { signal }))
    if (id === null) randomNotice.value = () => t('题库暂无公开题目。')
    else await router.push({ name: 'problem-workspace', params: { id } })
  } catch (cause) {
    if (!signal.aborted) randomNotice.value = () => errorText(cause)
  } finally {
    randomBusy.value = false
  }
}
let lastNoticeId = ''
function openNotice(notice: components['schemas']['SiteNotice']) {
  lastNoticeId = notice.id
  selectedNotice.value = notice
}
function focusNoticeControl(panel: Element) {
  const selector = selectedNotice.value ? '.notice-back' : `[data-notice-id="${lastNoticeId}"]`
  panel.querySelector<HTMLButtonElement>(selector)?.focus({ preventScroll: true })
}
</script>
<template>
  <div class="practice-home">
    <HomeCarousel :slides="carousel.data ?? []" />
    <RequestState
      v-if="carousel.error"
      kind="error"
      :message="errorText(carousel.error)"
      :retry="carousel.retry"
    />
    <section class="practice-announcements panel roomy-panel" :aria-label="t('站内公告')">
      <header class="panel-heading">
        <h2><UiIcon name="bell" />{{ t('站内公告') }}</h2>
      </header>
      <div class="notice-content panel-body">
        <RequestState
          v-if="notices.error"
          kind="error"
          :message="errorText(notices.error)"
          :retry="notices.retry"
        />
        <RequestState v-else-if="!notices.data" kind="loading" :message="t('正在读取公告…')" />
        <p v-else-if="!notices.data.length" class="muted">{{ t('暂无公告') }}</p>
        <Transition v-else name="notice" mode="out-in" @after-enter="focusNoticeControl">
          <article v-if="selectedNotice" class="notice-detail">
            <button class="notice-back" @click="selectedNotice = undefined">
              <UiIcon name="arrow" />{{ t('返回列表') }}
            </button>
            <h3>{{ selectedNotice.title }}</h3>
            <p class="notice-meta">
              <span>{{ selectedNotice.category }}</span>
              <time :datetime="selectedNotice.created_at">{{
                displayTime(selectedNotice.created_at)
              }}</time>
            </p>
            <p class="notice-body">{{ selectedNotice.body }}</p>
          </article>
          <ul v-else class="notice-list">
            <li v-for="notice in notices.data" :key="notice.id">
              <button :data-notice-id="notice.id" @click="openNotice(notice)">
                <span>{{ notice.title }}</span>
                <time :datetime="notice.created_at">{{
                  displayTime(notice.created_at).slice(0, 10)
                }}</time>
                <UiIcon name="arrow" />
              </button>
            </li>
          </ul>
        </Transition>
      </div>
    </section>
    <div class="practice-row">
      <PanelCard class="roomy-panel" :title="t('近七天活跃')">
        <template #actions
          ><RouterLink to="/submissions">{{ t('查看评测') }} <UiIcon name="arrow" /></RouterLink
        ></template>
        <RequestState
          v-if="activity.error"
          kind="error"
          :message="errorText(activity.error)"
          :retry="activity.retry"
        />
        <template v-else-if="activity.data && totals">
          <div class="activity-totals">
            <div>
              <span>{{ t('总提交') }}</span
              ><strong>{{ totals.total }}</strong>
            </div>
            <div>
              <span>{{ t('通过提交') }}</span
              ><strong>{{ totals.accepted }}</strong>
            </div>
            <small>{{ t('{0} 至 {1}', activity.data[0]?.day, activity.data.at(-1)?.day) }}</small>
          </div>
          <SubmissionChart :points="activity.data" />
        </template>
        <RequestState v-else kind="loading" :message="t('正在读取提交统计…')" />
      </PanelCard>
      <PanelCard id="tags" class="roomy-panel" :title="t('题目标签')">
        <RequestState
          v-if="overview.error"
          kind="error"
          :message="errorText(overview.error)"
          :retry="overview.retry"
        />
        <TagSphere
          v-else-if="overview.data"
          :tags="overview.data.tag_counts"
          @select="(tag) => router.push({ path: '/problems', query: { tag } })"
        />
        <RequestState v-else kind="loading" :message="t('正在读取标签…')" />
        <div class="random-problem">
          <el-button type="primary" plain :loading="randomBusy" @click="openRandomProblem">
            <UiIcon v-if="!randomBusy" name="dice" />{{ t('随机一题') }}
          </el-button>
          <p v-if="randomNotice" role="status">{{ randomNotice }}</p>
        </div>
      </PanelCard>
    </div>
    <div class="practice-row">
      <PanelCard class="roomy-panel" :title="t('最新题目')">
        <template #actions
          ><RouterLink to="/problems">{{ t('完整题库') }} <UiIcon name="arrow" /></RouterLink
        ></template>
        <RequestState
          v-if="overview.error"
          kind="error"
          :message="errorText(overview.error)"
          :retry="overview.retry"
        />
        <ProblemTable v-else-if="overview.data" :items="overview.data.latest" />
        <RequestState v-else kind="loading" :message="t('正在读取题目…')" />
      </PanelCard>
      <PanelCard class="roomy-panel" :title="t('过题榜')">
        <template #actions
          ><RouterLink to="/rankings">{{ t('总排名') }} <UiIcon name="arrow" /></RouterLink
        ></template>
        <RequestState
          v-if="rankings.error"
          kind="error"
          :message="errorText(rankings.error)"
          :retry="rankings.retry"
        />
        <RequestState v-else-if="!rankings.data" kind="loading" :message="t('正在读取排名…')" />
        <p v-else-if="!rankings.data.items.length" class="muted">{{ t('暂无排名') }}</p>
        <ol v-else class="practice-ranks">
          <li v-for="user in rankings.data.items" :key="user.username">
            <RouterLink :to="'/users/' + encodeURIComponent(user.username)">
              <span class="number-medal" :class="'top-' + user.rank">{{ user.rank }}</span>
              <AccountAvatar
                :username="user.username"
                :nickname="user.nickname"
                :avatar-id="user.avatar_id"
              /><strong
                ><AccountName
                  disabled
                  :username="user.username"
                  :nickname="user.nickname" /></strong
              ><span class="rank-solved">{{ t('{0} 题', user.solved) }}</span>
            </RouterLink>
          </li>
        </ol>
      </PanelCard>
    </div>
    <PanelCard class="roomy-panel" :title="t('近期比赛')">
      <template #actions
        ><RouterLink to="/contests">{{ t('比赛日历') }} <UiIcon name="arrow" /></RouterLink
      ></template>
      <p v-if="contestError" role="alert">{{ contestError }}</p>
      <RequestState v-else-if="contestsLoading" kind="loading" :message="t('正在读取赛程…')" />
      <p v-else-if="!upcoming.length" class="muted">{{ t('暂无近期比赛') }}</p>
      <div v-else class="practice-contests">
        <RouterLink v-for="contest in upcoming" :key="contest.key" :to="'/contests/' + contest.key">
          <span class="tag">{{
            Date.parse(contest.starts_at) <= Date.now() ? t('进行中') : t('即将开始')
          }}</span>
          <strong>{{ contest.title }}</strong>
          <time :datetime="contest.starts_at"
            ><UiIcon name="clock" /> {{ displayTime(contest.starts_at) }}</time
          >
        </RouterLink>
      </div>
    </PanelCard>
    <nav class="practice-links" :aria-label="t('更多入口')">
      <RouterLink to="/discussions"><UiIcon name="discussions" />{{ t('讨论交流') }}</RouterLink>
      <RouterLink to="/teams/create"><UiIcon name="teams" />{{ t('创建团队') }}</RouterLink>
      <RouterLink to="/about"><UiIcon name="about" />{{ t('关于 {0}', siteName) }}</RouterLink>
    </nav>
  </div>
</template>
<style scoped>
.practice-home {
  --home-gap: clamp(16px, 2vw, 28px);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--home-gap);
}
.random-problem {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
.random-problem .el-icon {
  margin-inline-end: 7px;
  font-size: 16px;
}
.random-problem p {
  margin: 0;
  color: var(--secondary-ink);
  font-size: 13px;
}
@media (min-width: 601px) {
  .practice-home > .carousel {
    margin-inline: calc(clamp(0px, 1vw, 14px) * -1);
  }
}
.practice-links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 18px;
}
.notice-list {
  padding: 0;
  margin: 0;
  list-style: none;
}
.notice-list li + li {
  border-top: 1px solid var(--line);
}
.notice-list button,
.notice-back {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 0;
  border: 0;
  background: transparent;
  color: var(--secondary-ink);
  font: inherit;
  text-align: left;
}
.notice-list button {
  width: 100%;
}
.notice-list button span {
  flex: 1;
  min-width: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.notice-list button:hover,
.notice-back:hover,
.practice-links a:hover {
  color: var(--accent-ink);
}
.notice-back .el-icon {
  transform: rotate(180deg);
}
.notice-detail h3 {
  color: var(--strong-ink);
  overflow-wrap: anywhere;
}
.notice-meta,
.practice-links a {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.notice-meta,
.notice-back {
  font-size: 13px;
  color: var(--accent-ink);
}
.practice-announcements time,
.practice-contests time,
.activity-totals small {
  color: var(--muted);
  font-size: 12px;
}
.notice-list time {
  white-space: nowrap;
}
.practice-row {
  display: grid;
  grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
  gap: var(--home-gap);
}
.activity-totals {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px clamp(20px, 3vw, 42px);
  margin-bottom: 18px;
  color: var(--muted);
}
.activity-totals strong {
  display: block;
  color: var(--strong-ink);
  font-size: 28px;
  font-variant-numeric: tabular-nums;
}
.activity-totals small {
  margin-left: auto;
}
.practice-ranks {
  list-style: none;
  padding: 0;
  margin: 0;
}
.practice-ranks a {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 0;
}
.practice-ranks strong {
  min-width: 0;
}
.practice-ranks li + li {
  border-top: 1px solid var(--line);
}
.rank-solved {
  margin-left: auto;
  color: var(--secondary-ink);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.practice-contests {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
  gap: 16px;
}
.practice-contests a {
  display: grid;
  justify-items: start;
  gap: 8px;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.practice-links {
  margin: 0;
  font-size: 13px;
  color: var(--secondary-ink);
}
.notice-body {
  margin-top: 16px;
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
@media (max-width: 820px) {
  .practice-row {
    grid-template-columns: minmax(0, 1fr);
  }
  .activity-totals small {
    flex-basis: 100%;
    margin-inline-start: 0;
  }
}
</style>
