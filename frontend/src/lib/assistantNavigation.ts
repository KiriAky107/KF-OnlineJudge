import type { LocationQuery, RouteLocationNormalizedLoaded, RouteLocationRaw } from 'vue-router'
import type { components } from '../api/generated/schema'

export const assistantRouteName = 'learning-assistant'
type PageContext = components['schemas']['AssistantPageContext']
const routePath = /^\/[a-zA-Z0-9_:/.-]{0,199}$/
const pageTypes: PageContext['page_type'][] = [
  'problem',
  'submission',
  'training',
  'assistant',
  'other',
]
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
export const isAssistantUuid = (value: unknown): value is string =>
  typeof value === 'string' && uuidPattern.test(value)
const routeId = (value: unknown) => (isAssistantUuid(value) ? value : undefined)

export function assistantPageContext(
  route: RouteLocationNormalizedLoaded,
  ids: Partial<Pick<PageContext, 'problem_version_id' | 'submission_id' | 'training_id'>> = {},
): PageContext {
  const template = (route.matched.at(-1)?.path ?? '/').replace(/\([^)]*\)\*?/g, '')
  const id = routeId(route.params.id)
  const submission = template === '/submissions/:id' || !!ids.submission_id
  const training = template.includes('/trainings/') || !!ids.training_id
  const problem = template === '/problems/:id' || !!ids.problem_version_id
  if (route.name === assistantRouteName) {
    const { pagePath, pageType, pageProblem, problem, submission, training } = route.query
    const page = pageTypes.find((type) => type === pageType)
    if (typeof pagePath === 'string' && routePath.test(pagePath) && page) {
      return {
        path: pagePath,
        page_type: page,
        problem_version_id: routeId(pageProblem),
        submission_id: routeId(submission),
        training_id: routeId(training),
      }
    }
    return {
      path: route.path,
      page_type: 'assistant',
      problem_version_id: routeId(problem),
      submission_id: routeId(submission),
      training_id: routeId(training),
    }
  }
  return {
    path: routePath.test(template) ? template : '/',
    page_type: submission ? 'submission' : problem ? 'problem' : training ? 'training' : 'other',
    problem_version_id:
      routeId(ids.problem_version_id) ?? (template === '/problems/:id' ? id : undefined),
    submission_id: routeId(ids.submission_id) ?? (template === '/submissions/:id' ? id : undefined),
    training_id: routeId(ids.training_id) ?? (template === '/trainings/:id' ? id : undefined),
  }
}

export function confirmedMistakeReview(mistake: {
  request_id: string
  submission_id: string
  problem_version_id: string
}): RouteLocationRaw {
  return {
    name: assistantRouteName,
    query: {
      purpose: 'submission_review',
      submission: mistake.submission_id,
      problem: mistake.problem_version_id,
      mistake: mistake.request_id,
    },
  }
}

export function assistantPage(
  query: LocationQuery = {},
  context?: PageContext,
  purpose?: 'submission_review',
): RouteLocationRaw {
  const { helpRun, trainingRun, assistantTab } = query
  return {
    name: assistantRouteName,
    query: {
      run: helpRun,
      trainingRun,
      assistantTab,
      pagePath: context?.path,
      pageType: context?.page_type,
      pageProblem: context?.problem_version_id,
      problem:
        context?.path === '/problems/:id' ||
        context?.page_type === 'problem' ||
        context?.training_id
          ? context.problem_version_id
          : undefined,
      submission: context?.submission_id,
      training: context?.training_id,
      purpose,
    },
  }
}
