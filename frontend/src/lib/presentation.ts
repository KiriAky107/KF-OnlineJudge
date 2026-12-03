import type { Message } from '../i18n/messages.ts'
import { locale, t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

const dateTime = computed(
  () =>
    new Intl.DateTimeFormat(locale.value, {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }),
)

export function displayTime(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? t('时间暂不可用') : dateTime.value.format(date)
}

// Keep the advertised runtime version, without exposing build commit/digest text.
export function displayRuntimeVersion(value: string) {
  return value
    .replace(/\+g[0-9a-f]{7,64}\b/gi, '')
    .replace(/\b(?:sha256:)?[0-9a-f]{32,64}\b/gi, t('已校验构建'))
}

export const difficultyLabels = computed<
  Record<NonNullable<components['schemas']['CatalogProblem']['difficulty']>, string>
>(() => ({ easy: t('简单'), medium: t('中等'), hard: t('困难') }))

export function passRate(accepted: number, judged: number) {
  return judged > 0 ? Math.min((100 * accepted) / judged, 100) : 0
}

// Built-in levels can be renamed by administrators. Only translate a matching default name.
const defaultLevelNames: Record<string, readonly Message[]> = {
  easy: ['入门', '简单'],
  medium: ['普及', '中等'],
  hard: ['提高', '困难'],
  luogu_popular_minus: ['普及−'],
  luogu_popular_plus: ['普及+/提高−'],
  luogu_advanced_plus: ['提高+/省选−'],
  luogu_provincial: ['省选/NOI−'],
}

export function difficultyName(
  level: Pick<components['schemas']['DifficultyLevel'], 'key' | 'label'>,
) {
  const name = defaultLevelNames[level.key]?.find((label) => label === level.label)
  return name ? t(name) : level.label
}
