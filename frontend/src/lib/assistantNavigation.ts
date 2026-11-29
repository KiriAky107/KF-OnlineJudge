import type { LocationQuery, RouteLocationRaw } from 'vue-router'

export const assistantRouteName = 'learning-assistant'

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
  contextProblem?: string,
  contextTraining?: string,
): RouteLocationRaw {
  const { helpRun, trainingRun, assistantTab } = query
  return {
    name: assistantRouteName,
    query: {
      run: helpRun,
      trainingRun,
      assistantTab,
      problem: contextProblem,
      training: contextTraining,
    },
  }
}
