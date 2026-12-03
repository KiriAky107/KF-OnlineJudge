import type { Message } from '../i18n/messages.ts'
import { t } from '../i18n/index.ts'
const reasons = new Map<string, Message>([
  ['evidence_unavailable', '无法读取本次请求所需的记录。'],
  ['authorization_unavailable', '登录会话或技能授权已失效。'],
  ['contest_in_progress', '比赛开始后已停止本次学习任务。'],
  ['hint_level_unavailable', '提示等级超出允许范围。'],
  ['tool_unavailable', '当前技能未获所需工具的授权。'],
  ['tool_arguments_invalid', '学习工具参数未通过校验。'],
  ['tool_result_invalid', '学习工具结果未通过校验。'],
  ['tool_execution_failed', '学习工具执行失败。'],
  ['tool_budget_exhausted', '已用完学习工具的时间或调用额度。'],
  ['tool_timeout', '学习工具响应超时。'],
  ['learning_execution_interrupted', '上一次执行已中断。'],
  ['learning_attempts_exhausted', '学习任务已用完重试次数。'],
  ['model_unavailable', '模型服务不可用。'],
  ['model_timeout', '模型服务响应超时。'],
  ['model_rate_limited', '模型提供商限制了请求频率。'],
  ['model_provider_rejected', '模型提供商拒绝了请求。'],
  ['model_invalid_response', '模型返回内容无效。'],
  ['model_output_limit', '模型输出达到上限。'],
  ['model_context_limit', '本次输入超出模型上下文上限。'],
  ['model_budget_exhausted', '已用完模型调用额度。'],
])

export function learningFailure(code: string | null | undefined): string {
  return t((code && reasons.get(code)) || '学习任务失败，原因未知。')
}
