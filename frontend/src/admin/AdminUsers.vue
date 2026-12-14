<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import { useSession } from '../composables/useSession'
import { showActionError } from '../lib/actionError'
import PageHeading from '../components/PageHeading.vue'
import AdminUserDialogs from './AdminUserDialogs.vue'
import { roleLabels, type AccountRole } from './roles'

type Schemas = components['schemas']
type ResetTarget = Pick<Schemas['ManagedAccount'], 'id' | 'username'>
const { user } = useSession()
const canEdit = computed(() => user.value?.role === 'super_admin')
const tool = ref<'password' | 'import' | 'range'>()
const resetTarget = ref<ResetTarget>()
const resetOpen = ref(false)
const search = ref(''),
  applied = ref(''),
  role = ref<AccountRole | ''>('')
const offset = ref(0),
  reload = ref(0),
  busy = ref(false)
const page = ref<Schemas['ManagedAccounts']>()
const error = useFeedback()
const limit = 20
function filter() {
  applied.value = search.value.trim()
  offset.value = 0
  reload.value++
}
function refresh() {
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
const pending = ref(new Set<string>())
async function change(id: string, body: Schemas['ChangeAuthority']) {
  const account = page.value?.items.find((item) => item.id === id)
  if (!account || pending.value.has(id)) return
  const message = body.role
    ? t(
        '修改 {0} 的角色：{1} → {2}',
        account.username,
        roleLabels.value[account.role],
        roleLabels.value[body.role],
      )
    : body.disabled != null
      ? body.disabled
        ? t('禁用 {0} 后，该账号将无法登录或继续访问。', account.username)
        : t('确认恢复 {0} 的登录权限？', account.username)
      : body.muted
        ? t('确认禁言 {0}？', account.username)
        : t('确认解除 {0} 的禁言？', account.username)
  pending.value.add(id)
  try {
    await ElMessageBox.confirm(message, t('确认权限变更'), {
      type: 'warning',
      confirmButtonText: t('确认'),
      cancelButtonText: t('取消'),
    })
    const updated = unwrap(
      await api.PATCH('/api/v1/admin/accounts/{account_id}', {
        params: { path: { account_id: id } },
        headers: csrfHeaders(),
        body,
      }),
    )
    const rows = page.value?.items
    const index = rows?.findIndex((item) => item.id === id) ?? -1
    if (rows && index >= 0) {
      if (role.value && role.value !== updated.role) refresh()
      else rows.splice(index, 1, updated)
    }
    ElMessage.success(t('账号权限已更新'))
  } catch (cause) {
    if (cause !== 'cancel' && cause !== 'close') showActionError(cause)
  } finally {
    pending.value.delete(id)
  }
}
function confirmReset(id: string, username: string) {
  resetTarget.value = { id, username }
  resetOpen.value = true
}
async function reset(account: ResetTarget) {
  busy.value = true
  pending.value.add(account.id)
  try {
    assertResponse(
      await api.POST('/api/v1/admin/accounts/{account_id}/reset-default-password', {
        params: { path: { account_id: account.id } },
        headers: csrfHeaders(),
      }),
    )
    resetOpen.value = false
    ElMessage.success(t('已将 {0} 的密码重置为默认密码。', account.username))
  } catch (cause) {
    showActionError(cause)
  } finally {
    busy.value = false
    pending.value.delete(account.id)
  }
}
</script>
<template>
  <div class="admin-management">
    <div class="users-header">
      <PageHeading :title="t('用户管理')" />
      <div class="user-tools">
        <el-button v-if="canEdit" @click="tool = 'password'">{{ t('默认密码设置') }}</el-button>
        <el-button @click="tool = 'import'">{{ t('批量导入') }}</el-button>
        <el-button @click="tool = 'range'">{{ t('范围生成') }}</el-button>
      </div>
    </div>
    <section class="admin-real-panel">
      <form class="admin-actions" @submit.prevent="filter">
        <label
          >{{ t('搜索账号') }}
          <input
            v-model="search"
            type="search"
            :placeholder="t('用户名、昵称或邮箱')"
            maxlength="254"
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
      <el-table
        :data="page?.items ?? []"
        :empty-text="page || error ? t('未找到账号') : t('正在读取账号…')"
      >
        <el-table-column :label="t('账号')" min-width="160"
          ><template #default="{ row }">
            <el-tag v-if="pending.has(row.id)" size="small">{{ t('处理中') }}</el-tag>
            <strong>{{ row.nickname || row.username }}</strong>
            <el-tag v-if="row.contest_temp_key" size="small" effect="plain">
              {{ t('临时赛号') }}
            </el-tag>
            <br /><small>@{{ row.username }}</small>
          </template></el-table-column
        >
        <el-table-column :label="t('邮箱')" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">{{ row.email ?? '—' }}</template>
        </el-table-column>
        <el-table-column :label="t('角色')" min-width="150"
          ><template #default="{ row }"
            ><el-select
              v-if="canEdit"
              :aria-label="t('修改 {0} 的角色', row.username)"
              :model-value="row.role"
              :disabled="pending.has(row.id) || row.id === user?.id"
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
              :disabled="!canEdit || pending.has(row.id) || row.id === user?.id"
              @change="(value) => change(row.id, { disabled: !!value })" /></template
        ></el-table-column>
        <el-table-column :label="t('操作')" min-width="180">
          <template #default="{ row }">
            <RouterLink
              class="text-link"
              :to="{ path: '/telemetry', query: { account: row.id } }"
              >{{ t('管理审计') }}</RouterLink
            >
            <el-button
              v-if="canEdit && row.id !== user?.id"
              link
              type="danger"
              :disabled="pending.has(row.id)"
              @click="confirmReset(row.id, row.username)"
              >{{ t('重置为默认密码') }}</el-button
            >
          </template>
        </el-table-column>
        <el-table-column :label="t('禁言')" width="94"
          ><template #default="{ row }"
            ><el-switch
              :model-value="row.muted"
              :aria-label="t('禁言 {0}', row.username)"
              :disabled="!canEdit || pending.has(row.id)"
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
    <AdminUserDialogs v-if="tool" :section="tool" @changed="refresh" @close="tool = undefined" />
    <el-dialog
      v-model="resetOpen"
      :title="t('重置为默认密码')"
      width="min(92vw, 460px)"
      :close-on-click-modal="!busy"
      :close-on-press-escape="!busy"
      :show-close="!busy"
      @closed="resetTarget = undefined"
    >
      <template v-if="resetTarget">
        <p>
          {{
            t('将 {0} 的密码重置为当前默认密码？该账号的所有会话将立即退出。', resetTarget.username)
          }}
        </p>
      </template>
      <template #footer>
        <el-button :disabled="busy" @click="resetOpen = false">{{ t('取消') }}</el-button>
        <el-button v-if="resetTarget" type="danger" :loading="busy" @click="reset(resetTarget)">
          {{ t('确认重置') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
<style scoped>
.users-header,
.user-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
}
.users-header {
  justify-content: space-between;
}
.user-tools .el-button + .el-button {
  margin-left: 0;
}
form {
  margin-bottom: 1rem;
}
.pager {
  margin-top: 1rem;
  justify-content: flex-end;
}
input {
  background: var(--el-fill-color-blank);
  color: inherit;
  border: 1px solid var(--el-border-color);
  border-radius: 5px;
  padding: 0.45rem;
}
</style>
