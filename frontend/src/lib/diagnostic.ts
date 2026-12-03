import { t } from '../i18n/index.ts'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'

export const diagnosticCategories = computed<
  Record<components['schemas']['UbsanFinding']['category'], string>
>(() => ({
  signed_integer_overflow: t('有符号整数溢出'),
  division_by_zero: t('除以零'),
  index_out_of_bounds: t('数组下标越界'),
  invalid_shift: t('非法位移'),
}))
