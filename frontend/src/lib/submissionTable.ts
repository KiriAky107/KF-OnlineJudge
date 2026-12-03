import { t } from '../i18n/index.ts'
import { computed } from 'vue'
export type Verdict = 'AC' | 'WA' | 'TLE' | 'RE' | 'CE' | 'Pending'
export const verdictLabels = computed<Record<Verdict, string>>(() => ({
  AC: t('通过'),
  WA: t('答案错误'),
  TLE: t('运行超时'),
  RE: t('运行错误'),
  CE: t('编译错误'),
  Pending: t('等待评测'),
}))
export interface SubmissionRow {
  id: string
  problemId: string
  problemTitle: string
  username: string
  verdict: Verdict
  language: string
  time: number | null
  memory: number | null
  created: string
}
