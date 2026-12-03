<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { showActionError } from '../lib/actionError'
import PageHeading from '../components/PageHeading.vue'
import { roleLabels, type AccountRole } from './roles'

const { user } = useSession()
const canEdit = computed(() => user.value?.role === 'super_admin')
const search = ref(''),
  applied = ref(''),
  role = ref<AccountRole | ''>('')
const offset = ref(0),
  reload = ref(0),
  busy = ref(false)
const page = ref<components['schemas']['ManagedAccounts']>()
const error = useFeedback()
const limit = 20
function filter() {
  applied.value = search.value.trim()
  offset.value = 0
  reload.value++
}
watch(
  [applied, role, offset, reload],
  async (_, __, cleanup) => {
    const request = new AbortController()
    cleanup(() => request.abort())
    page.value = undefined
    error.value = ''
    try {
      const data = unwrap(
        await api.GET('/api/v1/admin/accounts', {
          params: {
            query: {
              search: applied.value,
              role: role.value || undefined,
              offset: offset.value,
              limit,
            },
          },
          signal: request.signal,
        }),
      )
      if (!request.signal.aborted) page.value = data
    } catch (cause) {
      if (!request.signal.aborted) error.value = () => errorText(cause)
    }
  },
  { immediate: true },
)
async function change(accountId: string, body: components['schemas']['ChangeAuthority']) {
  if (busy.value) return
  busy.value = true
  try {
    unwrap(
      await api.PATCH('/api/v1/admin/accounts/{account_id}', {
        params: { path: { account_id: accountId } },
        headers: csrfHeaders(),
        body,
      }),
    )
    ElMessage.success(t('账号权限已更新'))
    reload.value++
  } catch (cause) {
    showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div class="admin-management">
    <PageHeading :title="t('账号与权限管理')" />
    <section class="admin-real-panel">
      <form class="admin-actions" @submit.prevent="filter">
        <label
          >{{ t('搜索账号') }}
          <input v-model="search" type="search" :placeholder="t('用户名或昵称')" maxlength="40"
        /></label>
        <label
          >{{ t('角色') }}
          <select v-model="role" @change="offset = 0">
            <option value="">{{ t('全部角色') }}</option>
            <option v-for="(label, key) in roleLabels" :key="key" :value="key">{{ label }}</option>
          </select></label
        >
        <button class="admin-primary">{{ t('搜索') }}</button>
      </form>
      <p v-if="error" role="alert">{{ error }}</p>
      <el-table :data="page?.items ?? []" :empty-text="page ? t('未找到账号') : t('正在读取账号…')">
        <el-table-column :label="t('账号')" min-width="160"
          ><template #default="{ row }"
            ><strong>{{ row.nickname || row.username }}</strong
            ><br /><small>@{{ row.username }}</small></template
          ></el-table-column
        >
        <el-table-column :label="t('角色')" min-width="150"
          ><template #default="{ row }"
            ><el-select
              v-if="canEdit"
              :aria-label="t('修改 {0} 的角色', row.username)"
              :model-value="row.role"
              :disabled="busy"
              @change="(value) => change(row.id, { role: value })"
              ><el-option
                v-for="(label, key) in roleLabels"
                :key="key"
                :value="key"
                :label="label" /></el-select
            ><span v-else>{{ roleLabels[row.role as AccountRole] }}</span></template
          ></el-table-column
        >
        <el-table-column :label="t('禁用')" width="94"
          ><template #default="{ row }"
            ><el-switch
              :model-value="row.disabled"
              :aria-label="t('禁用 {0}', row.username)"
              :disabled="!canEdit || busy"
              @change="(value) => change(row.id, { disabled: !!value })" /></template
        ></el-table-column>
        <el-table-column :label="t('禁言')" width="94"
          ><template #default="{ row }"
            ><el-switch
              :model-value="row.muted"
              :aria-label="t('禁言 {0}', row.username)"
              :disabled="!canEdit || busy"
              @change="(value) => change(row.id, { muted: !!value })" /></template
        ></el-table-column>
      </el-table>
      <div class="admin-actions pager">
        <button :disabled="!offset" @click="offset -= limit">{{ t('上一页') }}</button
        ><span>{{ t('第 {0} 页', offset / limit + 1) }}</span
        ><button :disabled="page?.next_offset == null" @click="offset += limit">
          {{ t('下一页') }}
        </button>
      </div>
    </section>
  </div>
</template>
<style scoped>
form {
  margin-bottom: 1rem;
}
.pager {
  margin-top: 1rem;
  justify-content: flex-end;
}
select,
input {
  background: var(--el-fill-color-blank);
  color: inherit;
  border: 1px solid var(--el-border-color);
  border-radius: 5px;
  padding: 0.45rem;
}
</style>
