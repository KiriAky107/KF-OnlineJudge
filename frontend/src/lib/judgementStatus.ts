import { locale } from '../i18n'
import type { components } from '../api/generated/schema'

export const verdictLabels = {
  get accepted() {
    return locale.value === 'zh-CN' ? 'AC · 通过' : 'Accepted'
  },
  get wrong_answer() {
    return locale.value === 'zh-CN' ? 'WA · 答案错误' : 'Wrong Answer'
  },
  get presentation_error() {
    return locale.value === 'zh-CN' ? 'PE · 格式错误' : 'Presentation Error'
  },
  get compilation_error() {
    return locale.value === 'zh-CN' ? 'CE · 编译错误' : 'Compile Error'
  },
  get runtime_error() {
    return locale.value === 'zh-CN' ? 'RE · 运行错误' : 'Runtime Error'
  },
  get time_limit_exceeded() {
    return locale.value === 'zh-CN' ? 'TLE · 超出时间限制' : 'Time Limit Exceeded'
  },
  get memory_limit_exceeded() {
    return locale.value === 'zh-CN' ? 'MLE · 超出内存限制' : 'Memory Limit Exceeded'
  },
  get output_limit_exceeded() {
    return locale.value === 'zh-CN' ? 'OLE · 超出输出限制' : 'Output Limit Exceeded'
  },
  get cancelled() {
    return locale.value === 'zh-CN' ? '已取消' : 'Cancelled'
  },
  get system_error() {
    return locale.value === 'zh-CN' ? '系统错误' : 'System Error'
  },
} satisfies Record<components['schemas']['Verdict'], string>

const stateLabels: Record<string, string> = {
  get queued() {
    return locale.value === 'zh-CN' ? '等待评测' : 'Pending'
  },
  get claimed() {
    return locale.value === 'zh-CN' ? '正在编译' : 'Compiling'
  },
  get compiling() {
    return locale.value === 'zh-CN' ? '正在编译' : 'Compiling'
  },
  get running() {
    return locale.value === 'zh-CN' ? '正在运行' : 'Running'
  },
  get cancelling() {
    return locale.value === 'zh-CN' ? '正在取消' : 'Cancelling'
  },
  get cancelled() {
    return locale.value === 'zh-CN' ? '已取消' : 'Cancelled'
  },
  get failed() {
    return locale.value === 'zh-CN' ? '系统错误' : 'System Error'
  },
  get finished() {
    return locale.value === 'zh-CN' ? '已完成' : 'Completed'
  },
  get unobserved() {
    return locale.value === 'zh-CN' ? '未评测' : 'Unjudged'
  },
}

export function judgementLabel(state: string, verdict?: string | null) {
  return (
    (verdict && verdictLabels[verdict as keyof typeof verdictLabels]) ||
    stateLabels[state] ||
    (locale.value === 'zh-CN' ? '状态不可用' : 'Status Unavailable')
  )
}
