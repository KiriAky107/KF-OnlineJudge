import { ElMessage } from 'element-plus'
import { ApiError, errorText } from '../api/transport'

export function showActionError(cause: unknown) {
  if (cause instanceof ApiError && cause.reason === 'contest_ip_not_allowed') {
    ElMessage.warning(errorText(cause))
    return
  }
  ElMessage.error(typeof cause === 'string' ? cause : errorText(cause))
}
