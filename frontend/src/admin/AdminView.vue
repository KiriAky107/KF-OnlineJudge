<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api/client'
import { ApiError, unwrap, errorText } from '../api/transport'
import type { components } from '../api/generated/schema'
import { useSession } from '../composables/useSession'
import UiIcon from '../components/UiIcon.vue'
import { canOpenSection } from './roles'
const { user } = useSession()
const route = useRoute()
const stats = ref<components['schemas']['AdminOverview']>()
const judge = ref<components['schemas']['JudgeStatus']>()
const error = ref(''),
  judgeError = ref('')
const isOverview = computed(() => ['/', '/overview'].includes(route.path))
const cards = computed(
  () =>
    [
      ['用户数', stats.value?.users, 'teams'],
      ['公开题目', stats.value?.public_problems, 'problems'],
      ['今日提交', stats.value?.today_submissions, 'submissions'],
      ['今日通过', stats.value?.today_accepted, 'rankings'],
    ] as const,
)
const shortcuts = [
  ['skill-reviews', '待审技能', '/skill-reviews', 'trainings'],
  ['skill-reports', '待处理举报', '/skill-reports', 'discussions'],
  ['contests', '新建比赛', '/contests/new', 'contests'],
  ['problems', '新建题目', '/problems/new', 'problems'],
  ['notices', '新建公告', '/notices?new=1', 'bell'],
] as const
const links = computed(() => shortcuts.filter(([id]) => canOpenSection(user.value?.role, id)))
watch(
  [isOverview, () => user.value?.role],
  async ([overview, role], _, cleanup) => {
    if (!overview || !role) return
    const controller = new AbortController(),
      signal = controller.signal
    cleanup(() => controller.abort())
    stats.value = judge.value = undefined
    error.value = judgeError.value = ''
    await Promise.all([
      api
        .GET('/api/v1/admin/overview', { signal })
        .then(unwrap)
        .then((value) => {
          stats.value = value
        })
        .catch((cause) => {
          if (!signal.aborted) error.value = errorText(cause)
        }),
      canOpenSection(role, 'judges') &&
        api
          .GET('/api/v1/admin/judge-status', { signal })
          .then(unwrap)
          .then((value) => {
            judge.value = value
          })
          .catch((cause) => {
            if (!signal.aborted)
              judgeError.value =
                cause instanceof ApiError && cause.reason === 'judge_status_not_configured'
                  ? '未配置协调器'
                  : '暂时无法读取'
          }),
    ])
  },
  { immediate: true },
)
</script>
<template>
  <div v-if="isOverview" class="admin-management">
    <header class="admin-page-heading">
      <h1>后台概览</h1>
      <p>今日数据按北京时间统计</p>
    </header>
    <p v-if="error" role="alert">{{ error }}</p>
    <div class="metric-grid">
      <section
        v-for="[label, value, icon] in cards"
        :key="label"
        class="admin-real-panel metric-card"
      >
        <h2>{{ label }}</h2>
        <UiIcon :name="icon" /><strong>{{ value ?? '—' }}</strong>
      </section>
    </div>
    <div class="dashboard-panels">
      <section v-if="canOpenSection(user?.role, 'judges')" class="admin-real-panel">
        <div class="panel-title">
          <h2>判题运行状态</h2>
          <RouterLink to="/judges">节点详情 ›</RouterLink>
        </div>
        <dl class="judge-summary">
          <div>
            <dt>判题节点</dt>
            <dd>
              {{
                judge
                  ? judge.consumer_ready
                    ? '有节点在线就绪'
                    : '暂无就绪节点'
                  : judgeError || '读取中'
              }}
            </dd>
          </div>
          <div>
            <dt>排队中</dt>
            <dd>
              {{
                judge
                  ? judge.counters.queued.count_capped +
                    (judge.counters.queued.truncated ? '+' : '')
                  : '—'
              }}
            </dd>
          </div>
          <div>
            <dt>执行中</dt>
            <dd>
              {{
                judge
                  ? judge.counters.in_flight.count_capped +
                    (judge.counters.in_flight.truncated ? '+' : '')
                  : '—'
              }}
            </dd>
          </div>
        </dl>
      </section>
      <section class="admin-real-panel">
        <h2>待办与快捷入口</h2>
        <div class="shortcut-grid">
          <RouterLink v-for="[id, label, path, icon] in links" :key="id" :to="path"
            ><UiIcon :name="icon" />{{ label }}<span aria-hidden="true">›</span></RouterLink
          >
        </div>
      </section>
    </div>
  </div>
  <section v-else class="admin-real-panel">
    <h1>页面不存在</h1>
    <RouterLink to="/">返回后台概览</RouterLink>
  </section>
</template>
