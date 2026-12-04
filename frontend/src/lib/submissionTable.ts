import { t } from '../i18n/index.ts'
import { computed } from 'vue'
export type Verdict = 'AC' | 'WA' | 'TLE' | 'RE' | 'CE' | 'Pending'
export const verdictLabels = computed<Record<Verdict, string>>(() => ({
  AC: 'Accepted',
  WA: 'Wrong Answer',
  TLE: 'Time Limit Exceeded',
  RE: 'Runtime Error',
  CE: 'Compile Error',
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
