import type { components } from '../api/generated/schema'

type FailureCode = components['schemas']['FailureCode']

const reasons = {
  artifact_unavailable: '评测所需文件不可用。',
  sandbox_unavailable: '评测运行环境不可用。',
  cleanup_failed: '评测环境清理失败。',
  lease_lost: '评测任务的执行许可已失效。',
  control_plane_unavailable: '无法与评测调度服务完成通信。',
  worker_shutdown: '评测节点关闭，任务已中断。',
  job_deadline: '评测任务超过总时限。',
} satisfies Record<FailureCode, string>

export function judgingFailure(reason: string): string {
  return Object.hasOwn(reasons, reason) ? reasons[reason as FailureCode] : '评测失败，原因未知。'
}
