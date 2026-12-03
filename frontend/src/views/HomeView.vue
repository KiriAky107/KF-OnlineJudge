<script setup lang="ts">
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
import TagSphere from '../components/TagSphere.vue'
import UiIcon from '../components/UiIcon.vue'

const router = useRouter()
const request = new AbortController()
const { signal } = request
onBeforeUnmount(() => request.abort())

function useSection<T>(load: () => Promise<T>) {
  const section = shallowReactive<{ data?: T; error: string }>({ error: '' })
  onMounted(async () => {
    try {
      section.data = await load()
    } catch (cause) {
      if (!signal.aborted) section.error = errorText(cause)
    }
  })
  return section
}

const notices = useSection(async () => unwrap(await api.GET('/api/v1/notices', { signal })))
const activity = useSection(async () =>
  unwrap(await api.GET('/api/v1/submissions/weekly-activity', { signal })),
)
const overview = useSection(async () =>
  unwrap(await api.GET('/api/v1/problems/overview', { signal })),
)
const rankings = useSection(() => getRankings({ order: 'solved', limit: 5 }, signal))
const upcoming = useSection(async () =>
  unwrap(await api.GET('/api/v1/contests', { signal }))
    .filter((contest) => Date.parse(contest.ends_at) > Date.now())
    .sort((a, b) => Date.parse(a.starts_at) - Date.parse(b.starts_at))
    .slice(0, 3),
)
const totals = computed(() =>
  activity.data?.reduce(
    (sum, day) => ({ total: sum.total + day.total, accepted: sum.accepted + day.accepted }),
    { total: 0, accepted: 0 },
  ),
)
const selectedNotice = ref<components['schemas']['SiteNotice']>()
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
    <header class="practice-hero">
      <div>
        <h1>练习中心</h1>
        <p v-if="overview.data" class="muted">
          {{ overview.data.problem_count }} 道公开题目 ·
          {{ Object.keys(overview.data.tag_counts).length }} 个标签
        </p>
        <div class="practice-actions">
          <RouterLink class="el-button el-button--primary" to="/problems"
            >开始解题 <UiIcon name="arrow"
          /></RouterLink>
          <RouterLink class="text-link" to="/trainings"
            >浏览训练题单 <UiIcon name="arrow"
          /></RouterLink>
        </div>
      </div>
      <img src="/images/practice-space.svg" alt="" />
    </header>
    <section class="practice-announcements panel" aria-label="站内公告">
      <header class="panel-heading">
        <h2><UiIcon name="bell" />站内公告</h2>
      </header>
      <div class="notice-content">
        <p v-if="notices.error" role="alert">{{ notices.error }}</p>
        <p v-else-if="!notices.data" role="status">正在读取公告…</p>
        <p v-else-if="!notices.data.length" class="muted">暂无公告</p>
        <Transition v-else name="notice" mode="out-in" @after-enter="focusNoticeControl">
          <article v-if="selectedNotice" class="notice-detail">
            <button class="notice-back" @click="selectedNotice = undefined">
              <UiIcon name="arrow" />返回列表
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
      <PanelCard title="近七天活跃">
        <template #actions
          ><RouterLink to="/submissions">查看评测 <UiIcon name="arrow" /></RouterLink
        ></template>
        <p v-if="activity.error" role="alert">{{ activity.error }}</p>
        <template v-else-if="activity.data && totals">
          <div class="activity-totals">
            <div>
              <span>总提交</span><strong>{{ totals.total }}</strong>
            </div>
            <div>
              <span>通过提交</span><strong>{{ totals.accepted }}</strong>
            </div>
            <small>{{ activity.data[0]?.day }} 至 {{ activity.data.at(-1)?.day }}</small>
          </div>
          <SubmissionChart :points="activity.data" />
        </template>
        <p v-else role="status">正在读取提交统计…</p>
      </PanelCard>
      <PanelCard id="tags" title="题目标签">
        <p v-if="overview.error" role="alert">{{ overview.error }}</p>
        <TagSphere
          v-else-if="overview.data"
          :tags="overview.data.tag_counts"
          @select="(tag) => router.push({ path: '/problems', query: { tag } })"
        />
        <p v-else role="status">正在读取标签…</p>
      </PanelCard>
    </div>
    <div class="practice-row">
      <PanelCard title="最新题目">
        <template #actions
          ><RouterLink to="/problems">完整题库 <UiIcon name="arrow" /></RouterLink
        ></template>
        <p v-if="overview.error" role="alert">{{ overview.error }}</p>
        <ProblemTable v-else-if="overview.data" :items="overview.data.latest" />
        <p v-else role="status">正在读取题目…</p>
      </PanelCard>
      <PanelCard title="过题榜">
        <template #actions
          ><RouterLink to="/rankings">总排名 <UiIcon name="arrow" /></RouterLink
        ></template>
        <p v-if="rankings.error" role="alert">{{ rankings.error }}</p>
        <p v-else-if="!rankings.data" role="status">正在读取排名…</p>
        <p v-else-if="!rankings.data.items.length" class="muted">暂无排名</p>
        <ol v-else class="practice-ranks">
          <li v-for="user in rankings.data.items" :key="user.username">
            <RouterLink :to="'/users/' + user.username">
              <span class="number-medal" :class="'top-' + user.rank">{{ user.rank }}</span>
              <strong>{{ user.username }}</strong
              ><span class="rank-solved">{{ user.solved }} 题</span>
            </RouterLink>
          </li>
        </ol>
      </PanelCard>
    </div>
    <PanelCard title="近期比赛">
      <template #actions
        ><RouterLink to="/contests">比赛日历 <UiIcon name="arrow" /></RouterLink
      ></template>
      <p v-if="upcoming.error" role="alert">{{ upcoming.error }}</p>
      <p v-else-if="!upcoming.data" role="status">正在读取赛程…</p>
      <p v-else-if="!upcoming.data.length" class="muted">暂无近期比赛</p>
      <div v-else class="practice-contests">
        <RouterLink
          v-for="contest in upcoming.data"
          :key="contest.key"
          :to="'/contests/' + contest.key"
        >
          <span class="tag">{{
            Date.parse(contest.starts_at) <= Date.now() ? '进行中' : '即将开始'
          }}</span>
          <strong>{{ contest.title }}</strong>
          <time :datetime="contest.starts_at"
            ><UiIcon name="clock" /> {{ displayTime(contest.starts_at) }}</time
          >
        </RouterLink>
      </div>
    </PanelCard>
    <nav class="practice-links" aria-label="更多入口">
      <RouterLink to="/discussions"><UiIcon name="discussions" />讨论交流</RouterLink>
      <RouterLink to="/teams/create"><UiIcon name="teams" />创建团队</RouterLink>
      <RouterLink to="/about"><UiIcon name="about" />关于 KF OJ</RouterLink>
    </nav>
  </div>
</template>
<style scoped>
.practice-home {
  display: grid;
  gap: 16px;
}
.practice-hero {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 22px;
  padding: 20px clamp(18px, 3vw, 44px);
  border: 1px solid var(--line);
  border-radius: 16px;
  background: linear-gradient(110deg, var(--surface) 35%, var(--accent-bg));
}
.practice-hero h1 {
  color: var(--strong-ink);
  font-size: clamp(24px, 3vw, 36px);
  margin: 0 0 6px;
}
.practice-hero img {
  width: min(38%, 290px);
  max-height: 145px;
}
.practice-actions,
.practice-links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 18px;
  margin-top: 16px;
}
.notice-content {
  padding: 0 18px 12px;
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
  padding: 9px 4px;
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
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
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
.practice-row {
  display: grid;
  grid-template-columns: minmax(0, 1.6fr) minmax(280px, 1fr);
  gap: 16px;
}
.activity-totals {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px 32px;
  margin-bottom: 14px;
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
  padding: 7px 0;
}
.practice-ranks li + li {
  border-top: 1px solid var(--line);
}
.rank-solved {
  margin-left: auto;
  color: var(--secondary-ink);
  font-variant-numeric: tabular-nums;
}
.practice-contests {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
  gap: 14px;
}
.practice-contests a {
  display: grid;
  justify-items: start;
  gap: 8px;
  padding: 12px;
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
@media (max-width: 760px) {
  .practice-row {
    grid-template-columns: minmax(0, 1fr);
  }
  .practice-hero img {
    display: none;
  }
}
</style>
