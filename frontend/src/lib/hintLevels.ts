import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

export type HintLevel = NonNullable<components['schemas']['LearningChatRequest']['hint_level']>

export const hintLevels = computed(
  () =>
    [
      { value: 'L0', label: t('题意澄清') },
      { value: 'L1', label: t('方向提示') },
      { value: 'L2', label: t('状态与反例') },
      { value: 'L3', label: t('局部诊断') },
    ] as const satisfies ReadonlyArray<{ value: HintLevel; label: string }>,
)

export function hintIndex(level: HintLevel | null | undefined): number {
  return Math.max(
    0,
    hintLevels.value.findIndex(({ value }) => value === level),
  )
}
