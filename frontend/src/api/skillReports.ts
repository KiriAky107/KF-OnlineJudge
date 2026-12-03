import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from './generated/schema'

export type SkillReport = components['schemas']['SkillReportView']

export const skillReportReasons = computed<Record<SkillReport['reason'], string>>(() => ({
  incorrect_content: t('内容有误'),
  privacy: t('涉及个人信息'),
  licensing: t('许可或署名问题'),
  other: t('其他'),
}))

export const skillReportStates = computed<Record<SkillReport['state'], string>>(() => ({
  pending: t('待处理'),
  confirmed: t('已确认'),
  dismissed: t('未采纳'),
}))
