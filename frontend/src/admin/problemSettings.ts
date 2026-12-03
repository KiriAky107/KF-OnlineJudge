import type { components } from '../api/generated/schema'

export type ProblemLanguage = components['schemas']['CreateProblem']['languages'][number]
export const languageNames: Record<ProblemLanguage, string> = {
  c17: 'C17',
  cpp20: 'C++20',
  python313: 'Python 3.13',
  java21: 'Java 21',
}
export type Visibility = components['schemas']['SetProblemVisibility']['visibility']
export const visibilityNames: Record<Visibility, string> = {
  public: '公开',
  hidden: '隐藏',
  contest_only: '仅比赛可见',
}
