import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

type FailureCode = components['schemas']['FailureCode']

const reasons = computed(
  () =>
    ({
      artifact_unavailable: t('评测所需文件不可用。'),
      sandbox_unavailable: t('评测运行环境不可用。'),
      cleanup_failed: t('评测环境清理失败。'),
      lease_lost: t('评测任务的执行许可已失效。'),
      control_plane_unavailable: t('无法与评测调度服务完成通信。'),
      worker_shutdown: t('评测节点关闭，任务已中断。'),
      job_deadline: t('评测任务超过总时限。'),
    }) satisfies Record<FailureCode, string>,
)

export function judgingFailure(reason: string): string {
  return Object.hasOwn(reasons.value, reason)
    ? reasons.value[reason as FailureCode]
    : t('评测失败，原因未知。')
}
