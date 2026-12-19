import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

export type ProblemLanguage = components['schemas']['CreateProblem']['languages'][number]
export type CheckerSettings = {
  policy?: components['schemas']['CheckerPolicy'] | null
  mode: components['schemas']['JudgeMode']
  scoreUnit: NonNullable<components['schemas']['CreateProblem']['checker_score_unit']> | ''
  source: string
  time: number | ''
  memory: number | ''
}
export function checkerFields(settings: CheckerSettings) {
  return {
    judge_mode: settings.mode,
    ...(settings.mode !== 'standard' && {
      checker_language: 'cpp20' as const,
      checker_source: settings.source,
      checker_score_unit: settings.scoreUnit || undefined,
      checker_time_limit_ms: settings.time || undefined,
      checker_memory_limit_mb: settings.memory || undefined,
    }),
  }
}
export function checkerLimitIssue({ mode, policy, time, memory, scoreUnit }: CheckerSettings) {
  if (mode === 'standard') return
  if (mode === 'interactive' || !policy) return '当前部署不支持此评测模式。'
  if (!scoreUnit) return '请核对旧版判题程序并选择部分分单位。'
  if (time !== '' && (!Number.isInteger(time) || time < 500 || time > policy.max_time_ms))
    return '时间限制超出判题机允许的范围。'
  if (memory !== '' && (!Number.isInteger(memory) || memory < 64 || memory > policy.max_memory_mb))
    return '内存限制超出判题机允许的范围。'
}

export function validChecker(settings: CheckerSettings) {
  return (
    settings.mode === 'standard' ||
    (!checkerLimitIssue(settings) && !checkerSourceIssue(settings.source))
  )
}

export function checkerSourceIssue(source: string) {
  if (!source.trim()) return '请输入源码。'
  if (source.includes('\0')) return '源码包含 NUL 字符。'
  if (new TextEncoder().encode(source).length > 262144) return '源码不能超过 256 KiB。'
}
export const languageNames: Record<ProblemLanguage, string> = {
  c17: 'C17',
  cpp20: 'C++20',
  python313: 'Python 3.13',
  java21: 'Java 21',
}
export type ExtraFile = { id: number; name: string; content: string }
export type ProblemExtras = {
  mode: 'all' | 'fail_fast'
  userEnabled: boolean
  judgeEnabled: boolean
  userFiles: ExtraFile[]
  judgeFiles: ExtraFile[]
  templates: Partial<Record<ProblemLanguage, string>>
}

let nextExtraId = 0
export function extraFile(name = '', content = ''): ExtraFile {
  return { id: nextExtraId++, name, content }
}

export function createProblemExtras(
  mode: ProblemExtras['mode'] = 'all',
  user: Record<string, string> = {},
  judge: Record<string, string> = {},
  templates: ProblemExtras['templates'] = {},
): ProblemExtras {
  const userFiles = Object.entries(user).map(([name, content]) => extraFile(name, content))
  const judgeFiles = Object.entries(judge).map(([name, content]) => extraFile(name, content))
  return {
    mode,
    userFiles,
    judgeFiles,
    userEnabled: userFiles.length > 0,
    judgeEnabled: judgeFiles.length > 0,
    templates: { ...templates },
  }
}

export function judgingExtraFields(extras: ProblemExtras) {
  function files(entries: ExtraFile[]) {
    if (new Set(entries.map((file) => file.name.toLowerCase())).size !== entries.length)
      throw new Error(t('评测额外文件的文件名不能重复。'))
    return Object.fromEntries(entries.map(({ name, content }) => [name, content]))
  }
  return {
    judge_case_mode: extras.mode,
    user_extra_files: extras.userEnabled ? files(extras.userFiles) : {},
    judge_extra_files: extras.judgeEnabled ? files(extras.judgeFiles) : {},
    code_templates: extras.templates,
  }
}

export type Visibility = components['schemas']['SetProblemVisibility']['visibility']
export const visibilityNames = computed<Record<Visibility, string>>(() => ({
  public: t('公开'),
  hidden: t('隐藏'),
  contest_only: t('仅比赛可见'),
}))

export function validFileIO(mode: string, input: string, output: string) {
  if (mode !== 'file') return true
  return (
    input.toLowerCase() !== output.toLowerCase() &&
    [input, output].every(
      (name) =>
        /^[A-Za-z0-9._-]{1,64}$/.test(name) &&
        name !== '.' &&
        !name.includes('..') &&
        !/^(main|a\.out)$|\.(c|cc|cpp|cxx|h|hpp|py|pyc|java|class|exe|o|obj|jar)$/i.test(name),
    )
  )
}
