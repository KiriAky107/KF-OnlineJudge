import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

export type ProblemLanguage = components['schemas']['CreateProblem']['languages'][number]
export type CheckerSettings = {
  mode: components['schemas']['JudgeMode']
  source: string
  time: number | ''
  memory: number | ''
}
export function checkerFields(settings: CheckerSettings) {
  return {
    judge_mode: settings.mode,
    ...(settings.mode === 'spj' && {
      checker_language: 'cpp20' as const,
      checker_source: settings.source,
      checker_time_limit_ms: settings.time || 5000,
      checker_memory_limit_mb: settings.memory || 256,
    }),
  }
}
export function validChecker(settings: CheckerSettings) {
  return (
    settings.mode === 'standard' ||
    (settings.mode === 'spj' &&
      settings.source.trim().length > 0 &&
      new TextEncoder().encode(settings.source).length <= 262144)
  )
}
export const languageNames: Record<ProblemLanguage, string> = {
  c17: 'C17',
  cpp20: 'C++20',
  python313: 'Python 3.13',
  java21: 'Java 21',
}
export type Visibility = components['schemas']['SetProblemVisibility']['visibility']
export const visibilityNames = computed<Record<Visibility, string>>(() => ({
  public: t('公开'),
  hidden: t('隐藏'),
  contest_only: t('仅比赛可见'),
}))
