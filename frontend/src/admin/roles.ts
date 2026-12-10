import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

export type AccountRole = NonNullable<components['schemas']['CurrentUser']['role']>
export const roleLabels = computed<Record<AccountRole, string>>(() => ({
  user: t('普通用户'),
  problem_admin: t('出题管理员'),
  admin: t('普通管理员'),
  super_admin: t('最高管理员'),
}))

export function canOpenSection(role: AccountRole | undefined, section: string) {
  if (section === 'telemetry') return role === 'admin' || role === 'super_admin'
  if (!role || role === 'user') return false
  if (role === 'super_admin') return true
  if (['settings', 'notices', 'carousel'].includes(section)) return false
  return role === 'admin' || ['overview', 'problems'].includes(section)
}
