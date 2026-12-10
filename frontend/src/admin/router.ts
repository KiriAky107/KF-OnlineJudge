import { watchEffect } from 'vue'
import { t } from '../i18n/index.ts'
import { trackNavigation } from '../router/progress'
import { createRouter, createWebHashHistory } from 'vue-router'
import { adminSections } from './navigation'
import { useSession } from '../composables/useSession'
import { siteName } from '../composables/useSiteBranding'
import { canOpenSection } from './roles'
export const adminRouter = createRouter({
  history: createWebHashHistory('/admin/index.html'),
  scrollBehavior: () => ({ top: 0 }),
  routes: [
    { path: '/login', component: () => import('./AdminLogin.vue'), meta: { public: true } },
    {
      path: '/forbidden',
      component: () => import('./AdminUnavailable.vue'),
      meta: { public: true },
    },
    {
      path: '/unavailable',
      component: () => import('./AdminUnavailable.vue'),
      meta: { public: true },
    },
    { path: '/skill-reviews', component: () => import('./AdminSkillReviews.vue') },
    { path: '/skill-reports', component: () => import('./AdminSkillReports.vue') },
    { path: '/learning-observations', component: () => import('./AdminLearningObservations.vue') },
    { path: '/telemetry', component: () => import('./AdminObservability.vue') },
    { path: '/notices', component: () => import('./AdminNotices.vue') },
    { path: '/carousel', component: () => import('./AdminCarousel.vue') },
    { path: '/accounts', redirect: '/users' },
    { path: '/users', component: () => import('./AdminUsers.vue') },
    { path: '/settings', component: () => import('./AdminSystemSettings.vue') },
    { path: '/smtp', redirect: { path: '/settings', query: { tab: 'smtp' } } },
    {
      path: '/contests/new',
      meta: { title: '新建比赛' },
      component: () => import('./AdminContestEditor.vue'),
    },
    {
      path: '/contests/:key/edit',
      meta: { title: '管理比赛' },
      component: () => import('./AdminContestEditor.vue'),
    },
    { path: '/contests', component: () => import('./AdminContestSettlement.vue') },
    { path: '/trainings', component: () => import('./AdminTrainings.vue') },
    {
      path: '/trainings/new',
      meta: { title: '新建官方训练集' },
      component: () => import('./AdminTrainingEditor.vue'),
    },
    {
      path: '/trainings/:id',
      meta: { title: '编辑官方训练集' },
      component: () => import('./AdminTrainingEditor.vue'),
    },
    { path: '/problem-difficulties', component: () => import('./AdminDifficultyLevels.vue') },
    {
      path: '/problems/new',
      meta: { title: '新建题目' },
      component: () => import('./AdminProblemCreate.vue'),
    },
    { path: '/problems', component: () => import('./AdminProblems.vue') },
    {
      path: '/problems/:id/edit',
      name: 'admin-problem-editor',
      meta: { title: '编辑题目' },
      component: () => import('./AdminProblemEditor.vue'),
    },
    { path: '/submissions', component: () => import('./AdminSubmissionRejudge.vue') },
    { path: '/judges', component: () => import('./AdminJudgeStatus.vue') },
    { path: '/:section?', component: () => import('./AdminView.vue') },
  ],
})
trackNavigation(adminRouter)
adminRouter.beforeEach(async (to) => {
  if (to.meta.public) return true
  const session = useSession()
  try {
    if (!(await session.refresh())) return { path: '/login', query: { next: to.fullPath } }
    return canOpenSection(session.user.value?.role, to.path.split('/')[1] || 'overview')
      ? true
      : '/forbidden'
  } catch {
    return '/unavailable'
  }
})
watchEffect(() => {
  const to = adminRouter.currentRoute.value
  const section = adminSections.value.find((item) => item.id === (to.path.slice(1) || 'overview'))
  const title = to.meta.title ? t(to.meta.title) : (section?.title ?? t('管理员身份'))
  document.title = `${title} · ${siteName.value}`
})
