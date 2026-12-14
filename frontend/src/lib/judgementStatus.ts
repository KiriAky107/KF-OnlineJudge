import type { components } from '../api/generated/schema'

export const verdictLabels = {
  accepted: 'Accepted',
  wrong_answer: 'Wrong Answer',
  presentation_error: 'Presentation Error',
  compilation_error: 'Compile Error',
  runtime_error: 'Runtime Error',
  time_limit_exceeded: 'Time Limit Exceeded',
  memory_limit_exceeded: 'Memory Limit Exceeded',
  output_limit_exceeded: 'Output Limit Exceeded',
  cancelled: 'Cancelled',
  system_error: 'System Error',
} satisfies Record<components['schemas']['Verdict'], string>

const stateLabels: Record<string, string> = {
  queued: 'Pending',
  claimed: 'Compiling',
  compiling: 'Compiling',
  running: 'Running',
  cancelling: 'Cancelling',
  cancelled: 'Cancelled',
  failed: 'System Error',
  finished: 'Completed',
  unobserved: 'Unjudged',
}

export function judgementLabel(state: string, verdict?: string | null) {
  return (
    (verdict && verdictLabels[verdict as keyof typeof verdictLabels]) ||
    stateLabels[state] ||
    'Status Unavailable'
  )
}
