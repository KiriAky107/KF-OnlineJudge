import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from './generated/schema'

export const skillPurposes = computed<Record<components['schemas']['AgentPurpose'], string>>(
  () => ({
    submission_review: t('提交复盘'),
    guided_help: t('渐进式答疑'),
    focused_training: t('专项训练'),
    periodic_review: t('阶段复习'),
  }),
)
