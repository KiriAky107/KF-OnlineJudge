import { watchEffect } from 'vue'
import { t } from '../i18n/index.ts'
import { trackNavigation } from '../router/progress'
import { createRouter, createWebHistory } from 'vue-router'
import { siteName } from '../composables/useSiteBranding'
import { useSession } from '../composables/useSession'
import { assistantRouteName } from '../lib/assistantNavigation'
import { discardGuestDraft } from '../composables/useCodeDraft'
import { contestProblemLink } from '../lib/contest'

const assistantQueryKeys = new Set(['helpRun', 'trainingRun', 'assistantTab'])
const profileView = () => import('../views/ProfileView.vue')
const profileMeta = { title: '个人主页', viewKey: 'profile' } as const
export const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: (to, from, saved) => {
    if (saved && saved.top && document.querySelector('[data-list-loading]')) {
      // Wait for the table to have its rows before the browser clamps the saved offset.
      return new Promise<typeof saved | false>((resolve) => {
        const observer = new MutationObserver(() => {
          if (!document.querySelector('[data-list-loading]') || router.currentRoute.value !== to) {
            observer.disconnect()
            resolve(router.currentRoute.value === to ? saved : false)
          }
        })
        observer.observe(document.body, {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ['data-list-loading'],
        })
      })
    }
    if (saved) return saved
    if (to.path === from.path && to.hash === from.hash) {
      const keys = new Set([...Object.keys(to.query), ...Object.keys(from.query)])
      const changed = [...keys].filter(
        (key) => JSON.stringify(to.query[key]) !== JSON.stringify(from.query[key]),
      )
      if (changed.length && changed.every((key) => assistantQueryKeys.has(key))) return false
    }
    return to.hash ? { el: to.hash } : { top: 0 }
  },
  routes: [
    {
      path: '/',
      name: 'home',
      meta: { title: '首页' },
      component: () => import('../views/HomeView.vue'),
    },
    {
      path: '/account/settings',
      name: 'account-settings',
      meta: { title: '账户设置' },
      component: () => import('../views/AccountSettingsView.vue'),
    },
    {
      path: '/problems',
      meta: { title: '题库' },
      component: () => import('../views/ProblemsView.vue'),
    },
    {
      path: '/problems/:id',
      name: 'problem-workspace',
      meta: { title: '题目详情' },
      component: () => import('../views/ProblemDetailView.vue'),
    },
    {
      path: '/trainings',
      meta: { title: '训练' },
      component: () => import('../views/TrainingsView.vue'),
    },
    {
      path: '/trainings/public',
      meta: { title: '公开训练集' },
      component: () => import('../views/PublicTrainingsView.vue'),
    },
    {
      path: '/trainings/public/:id',
      name: 'public-training-detail',
      meta: { title: '公开训练集' },
      component: () => import('../views/PublicTrainingDetailView.vue'),
    },
    {
      path: '/trainings/assistant',
      alias: '/agent',
      name: assistantRouteName,
      meta: { title: '学习助手' },
      component: () => import('../views/LearningAgentView.vue'),
    },
    {
      path: '/trainings/create',
      redirect: (to) => ({
        name: assistantRouteName,
        query: { trainingRun: to.query.run ?? to.query.trainingRun, assistantTab: 'training' },
      }),
    },
    {
      path: '/trainings/skill-drafts',
      meta: { title: '技能草稿' },
      component: () => import('../views/SkillDraftsView.vue'),
    },
    {
      path: '/trainings/skill-library',
      meta: { title: '技能目录' },
      component: () => import('../views/SkillLibraryView.vue'),
    },
    {
      path: '/trainings/official/:id',
      name: 'official-training-detail',
      meta: { title: '官方训练' },
      component: () => import('../views/TrainingPublicationView.vue'),
    },
    {
      path: '/trainings/:id',
      name: 'training-detail',
      meta: { title: '训练详情' },
      component: () => import('../views/TrainingDetailView.vue'),
    },
    {
      path: '/contests',
      meta: { title: '比赛' },
      component: () => import('../views/ContestsView.vue'),
    },
    {
      path: '/contests/:id',
      name: 'contest-detail',
      meta: { title: '比赛详情' },
      component: () => import('../views/ContestDetailView.vue'),
    },
    {
      path: '/submissions',
      meta: { title: '评测' },
      component: () => import('../views/SubmissionsView.vue'),
    },
    {
      path: '/submissions/:id',
      meta: { title: '评测详情' },
      component: () => import('../views/SubmissionDetailView.vue'),
    },
    {
      path: '/rankings',
      meta: { title: '排名' },
      component: () => import('../views/RankingsView.vue'),
    },
    {
      path: '/notifications',
      redirect: { name: 'notifications', params: { category: 'comment' } },
    },
    {
      path: '/notifications/:category(comment|reply|like|system|message)',
      name: 'notifications',
      meta: { title: '通知中心' },
      props: true,
      component: () => import('../views/NotificationsView.vue'),
    },
    {
      path: '/discussions',
      meta: { title: '讨论' },
      component: () => import('../views/DiscussionView.vue'),
      props: ({ query }) => ({
        problem: typeof query.problem === 'string' ? query.problem : undefined,
        problemCode: typeof query.code === 'string' ? query.code : undefined,
        problemTitle: typeof query.title === 'string' ? query.title : undefined,
      }),
    },
    {
      path: '/discussions/:id',
      meta: { title: '讨论详情' },
      component: () => import('../views/DiscussionView.vue'),
      props: true,
    },
    { path: '/teams', meta: { title: '团队' }, component: () => import('../views/TeamsView.vue') },
    {
      path: '/teams/create',
      meta: { title: '创建团队' },
      component: () => import('../views/CreateTeamView.vue'),
    },
    {
      path: '/teams/:id',
      name: 'team-detail',
      meta: { title: '团队详情' },
      component: () => import('../views/TeamDetailView.vue'),
    },
    {
      path: '/teams/:teamId/trainings/:id',
      name: 'team-training-detail',
      meta: { title: '团队训练' },
      component: () => import('../views/TrainingPublicationView.vue'),
    },
    {
      path: '/profile',
      name: 'my-profile',
      meta: profileMeta,
      component: profileView,
    },
    {
      path: '/users/:username',
      name: 'profile',
      meta: profileMeta,
      component: profileView,
    },
    {
      path: '/users/:username/notes',
      name: 'profile-notes',
      meta: { title: '我的笔记' },
      component: () => import('../views/ProfileNotesView.vue'),
    },
    { path: '/login', meta: { title: '登录' }, component: () => import('../views/AuthView.vue') },
    {
      path: '/register',
      meta: { title: '注册' },
      component: () => import('../views/AuthView.vue'),
    },
    {
      path: '/logout',
      meta: { title: '退出登录' },
      component: () => import('../views/LogoutView.vue'),
    },
    {
      path: '/about',
      meta: { title: '简介' },
      component: () => import('../views/AboutView.vue'),
    },
    {
      path: '/about/developers',
      alias: '/developers',
      meta: { title: '开发者' },
      component: () => import('../views/DevelopersView.vue'),
    },
    {
      path: '/:pathMatch(.*)*',
      name: 'not-found',
      meta: { title: '页面不存在' },
      component: () => import('../views/NotFoundView.vue'),
    },
  ],
})
trackNavigation(router)
router.afterEach((to, from, failure) => {
  if (failure || to.path === '/login' || to.path === '/register') return
  if (from.path === '/login' && to.fullPath === from.query.next) return
  discardGuestDraft()
})
router.beforeEach(async (to, from) => {
  if (to.path === '/submissions' && from.path === to.path && useSession().user.value) return true
  if (to.path === '/about' && to.hash === '#system') return '/about/developers#system'
  const { contest_key: contestKey, ...query } = to.query
  if (to.name === 'problem-workspace' && typeof contestKey === 'string' && contestKey) {
    const target = contestProblemLink(String(to.params.id), contestKey)
    return { ...target, query: { ...query, ...target.query }, hash: to.hash }
  }
  if (
    to.name === 'my-profile' ||
    to.name === 'profile-notes' ||
    to.name === 'notifications' ||
    to.path === '/submissions' ||
    to.path.startsWith('/submissions/') ||
    to.path === '/logout'
  ) {
    try {
      if (await useSession().refresh()) return true
    } catch {
      return { path: '/login', query: { next: to.fullPath, unavailable: '1' } }
    }
    return { path: '/login', query: { next: to.fullPath } }
  }
})
watchEffect(() => {
  document.title = `${t(router.currentRoute.value.meta.title ?? '首页')} · ${siteName.value}`
})
