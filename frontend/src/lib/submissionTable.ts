export const submissionVerdicts = {
  AC: 'accepted',
  WA: 'wrong_answer',
  TLE: 'time_limit_exceeded',
  RE: 'runtime_error',
  CE: 'compilation_error',
  Pending: null,
} as const
export type Verdict = keyof typeof submissionVerdicts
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
