import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from './generated/schema'

export type TrainingRankingProfile = NonNullable<
  components['schemas']['LearningParameters']['ranking_profile']
>

export const trainingRankingLabels = computed<Record<TrainingRankingProfile, string>>(() => ({
  feedback_first: t('难度自评优先'),
  unresolved_first: t('待巩固知识点优先'),
}))

export const trainingFeedbackRatingLabels = computed(() => ({
  too_easy: t('偏简单'),
  appropriate: t('合适'),
  too_hard: t('偏难'),
}))
