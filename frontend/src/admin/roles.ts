import type { components } from '../api/generated/schema'

export type AccountRole = NonNullable<components['schemas']['CurrentUser']['role']>
export const roleLabels: Record<AccountRole, string> = {
  user: '普通用户',
  problem_admin: '出题管理员',
  admin: '普通管理员',
  super_admin: '最高管理员',
}

export function canOpenSection(role: AccountRole | undefined, section: string) {
  if (!role || role === 'user') return false
  if (role === 'super_admin') return true
  if (['settings', 'notices', 'carousel'].includes(section)) return false
  return role === 'admin' || ['overview', 'problems'].includes(section)
}
