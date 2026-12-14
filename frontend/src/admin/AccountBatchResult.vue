<script setup lang="ts">
import { t } from '../i18n'
import { computed, ref, watch } from 'vue'
import type { components } from '../api/generated/schema'

type Row = components['schemas']['AccountRow']
const props = defineProps<{ rows: Row[]; preview?: boolean; range?: boolean }>()
const labels = computed(() => ({
  ready: t('格式通过'),
  created: t('创建成功'),
  skipped: t('已跳过'),
  error: t('错误'),
}))
const reasons = computed<Record<NonNullable<Row['reason']>, string>>(() => ({
  invalid_columns: t('数据列多于表头'),
  invalid_csv: t('CSV 引号或换行格式有误'),
  invalid_username: t('用户名须为 3 至 24 位小写字母、数字或下划线'),
  invalid_password: t('密码长度须为 8 至 128 个字符'),
  invalid_nickname: t('昵称最多 40 个字符且不能含控制字符'),
  invalid_email: t('邮箱格式无效'),
  missing_default: t('此行密码为空，请先设置默认密码'),
  username_taken: t('用户名已存在'),
  email_taken: t('邮箱已被使用'),
}))
const filter = ref<Row['status'] | ''>('')
watch(
  () => props.rows,
  () => (filter.value = ''),
)
const visible = computed(() =>
  props.rows.filter((row) => !filter.value || row.status === filter.value),
)
const summary = computed(() =>
  Object.entries(labels.value)
    .map(([key, label]) => {
      const n = props.rows.filter((row) => row.status === key).length
      return n ? label + ' ' + n : null
    })
    .filter(Boolean)
    .join(' · '),
)
</script>

<template>
  <p class="batch-summary" role="status">
    <strong>{{ preview ? t('格式预览') : t('处理结果') }}</strong> · {{ summary }}
    <select v-model="filter" :aria-label="t('状态')">
      <option value="">{{ t('全部') }}</option>
      <option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option>
    </select>
  </p>
  <div class="admin-table-scroll batch-results">
    <table>
      <thead>
        <tr>
          <th>{{ range ? t('编号') : t('CSV 行号') }}</th>
          <th>{{ t('用户名') }}</th>
          <th>{{ t('状态') }}</th>
          <th>{{ t('说明') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in visible" :key="row.row">
          <td>{{ row.row }}</td>
          <td>{{ row.username ?? '—' }}</td>
          <td>
            <span
              class="admin-status"
              :class="{ 'is-positive': row.status === 'created' || row.status === 'ready' }"
              >{{ labels[row.status] }}</span
            >
          </td>
          <td>
            {{
              row.reason
                ? reasons[row.reason]
                : row.status === 'ready'
                  ? t('提交时检查重名')
                  : t('普通账号')
            }}
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
<style scoped>
.batch-results {
  max-height: 25rem;
}
.batch-summary {
  color: var(--strong-ink);
}
</style>
