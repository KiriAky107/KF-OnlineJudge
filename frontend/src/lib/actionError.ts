import { ElMessage } from 'element-plus'
import { errorText } from '../api/transport'

export function showActionError(cause: unknown) {
  ElMessage.error(typeof cause === 'string' ? cause : errorText(cause))
}
