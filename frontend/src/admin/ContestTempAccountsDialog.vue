<script setup lang="ts">
import { onBeforeUnmount, reactive, ref } from 'vue'
import { adminBulkApi } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, unwrap } from '../api/transport'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { displayTime } from '../lib/presentation'

const props = defineProps<{ contestKey: string }>()
const emit = defineEmits<{ close: [] }>()
const open = ref(true)
const busy = ref(false)
const form = reactive({
  prefix: '',
  count: 3,
  start: 1,
  width: 2,
  password_strategy: 'random' as 'random' | 'default',
  expires: '',
})
const result = ref<components['schemas']['ContestAccountBatch']>()
const controller = new AbortController()
const { signal } = controller
onBeforeUnmount(() => controller.abort())

async function generate() {
  busy.value = true
  try {
    const { expires, ...range } = form
    result.value = unwrap(
      await adminBulkApi.POST('/api/v1/admin/contests/{key}/temp-accounts', {
        params: { path: { key: props.contestKey } },
        headers: csrfHeaders(),
        body: { ...range, expires_at: expires ? new Date(expires).toISOString() : null },
        signal,
      }),
    )
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}

function download(batch: components['schemas']['ContestAccountBatch']) {
  const lines = [
    'username,password,expires_at',
    ...batch.accounts.map(({ username, initial_password }) =>
      [username, initial_password, batch.expires_at]
        .map((value) => '"' + value.replaceAll('"', '""') + '"')
        .join(','),
    ),
  ]
  const url = URL.createObjectURL(
    new Blob(['\uFEFF', lines.join('\r\n'), '\r\n'], { type: 'text/csv;charset=utf-8' }),
  )
  const link = document.createElement('a')
  link.href = url
  link.download = props.contestKey + '-temp-accounts.csv'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}
</script>

<template>
  <el-dialog
    v-model="open"
    :title="t('生成临时赛号')"
    width="min(92vw, 560px)"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @closed="emit('close')"
  >
    <section v-if="result">
      <p role="status">{{ t('已生成并报名 {0} 个临时赛号。', result.accounts.length) }}</p>
      <p>{{ t('有效期至 {0}', displayTime(result.expires_at)) }}</p>
      <p>{{ t('初始密码仅在本次提供，请在关闭前下载 CSV。') }}</p>
      <div class="admin-actions">
        <el-button type="primary" @click="download(result)">{{ t('下载 CSV') }}</el-button>
        <el-button @click="open = false">{{ t('关闭') }}</el-button>
      </div>
    </section>
    <form v-else class="admin-fields batch-fields" @submit.prevent="generate">
      <label>
        {{ t('前缀') }}
        <input v-model="form.prefix" required pattern="[a-z0-9_]{1,23}" maxlength="23" />
      </label>
      <label>
        {{ t('账号数量') }}
        <input v-model.number="form.count" type="number" min="1" max="200" required />
      </label>
      <label>
        {{ t('起始编号') }}
        <input v-model.number="form.start" type="number" min="0" max="999999999" required />
      </label>
      <label>
        {{ t('补零宽度') }}
        <input v-model.number="form.width" type="number" min="0" max="23" required />
      </label>
      <label>
        {{ t('密码策略') }}
        <select v-model="form.password_strategy">
          <option value="random">{{ t('每个账号使用随机密码') }}</option>
          <option value="default">{{ t('使用默认密码') }}</option>
        </select>
      </label>
      <label>
        {{ t('有效期至') }}
        <input v-model="form.expires" type="datetime-local" />
      </label>
      <p class="full">{{ t('留空时，临时赛号在比赛结束 24 小时后到期。') }}</p>
      <div class="admin-actions full">
        <el-button type="primary" native-type="submit" :loading="busy">{{
          t('生成临时赛号')
        }}</el-button>
        <el-button :disabled="busy" @click="open = false">{{ t('取消') }}</el-button>
      </div>
    </form>
  </el-dialog>
</template>

<style scoped>
.batch-fields {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr));
}
.full {
  grid-column: 1 / -1;
}
</style>
