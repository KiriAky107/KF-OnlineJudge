<script setup lang="ts">
import FilePicker from '../components/FilePicker.vue'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { View, Hide } from '@element-plus/icons-vue'
import PageHeading from '../components/PageHeading.vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, unwrap } from '../api/transport'
import AccountBatchResult from './AccountBatchResult.vue'

import { useSession } from '../composables/useSession'
const { user } = useSession()
type Schemas = components['schemas']
type Section = 'password' | 'import' | 'range'
const configured = ref<boolean>()
const password = ref('')
const reveal = ref(false)
const passwordSaved = ref(false)
const csv = ref('')
const imported = ref<Schemas['AccountRow'][]>([])
const preview = ref(false)
const range = reactive({
  prefix: 'stu_',
  start: 1,
  end: 3,
  width: 2,
  password_strategy: 'random' as 'random' | 'default',
})
const generated = ref<Schemas['GeneratedAccountRow'][]>([])
const created = computed(() => generated.value.filter((row) => row.status === 'created'))
const count = computed(() => range.end - range.start + 1)
const busy = ref<Section>()
const controller = new AbortController()
const { signal } = controller

async function perform(section: Section, action: () => Promise<void>) {
  if (busy.value) return
  busy.value = section
  try {
    await action()
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = undefined
  }
}
onMounted(
  () =>
    user.value?.role === 'super_admin' &&
    perform('password', async () => {
      const settings = unwrap(await api.GET('/api/v1/admin/accounts/default-password', { signal }))
      configured.value = settings.configured
      password.value = settings.password ?? ''
    }),
)
onBeforeUnmount(() => controller.abort())

function save() {
  return perform('password', async () => {
    configured.value = unwrap(
      await api.PUT('/api/v1/admin/accounts/default-password', {
        body: { password: password.value },
        signal,
        headers: csrfHeaders(),
      }),
    ).configured
    reveal.value = false
    passwordSaved.value = true
  })
}

function editCsv() {
  preview.value = false
  imported.value = []
}
function loadFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  input.value = ''
  editCsv()
  return perform('import', async () => {
    csv.value = ''
    if (file.size > 256 * 1024) throw new Error(t('请选择不超过 256 KiB 的 UTF-8 CSV 文件。'))
    const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    if (content.length > 65536) throw new Error(t('每批 CSV 最多 65,536 个字符。'))
    csv.value = content
  })
}
function submitImport(inspect: boolean) {
  return perform('import', async () => {
    imported.value = unwrap(
      await api.POST('/api/v1/admin/accounts/import', {
        body: { csv_text: csv.value, preview: inspect },
        headers: csrfHeaders(),
        signal,
      }),
    )
    preview.value = inspect
    if (!inspect) csv.value = ''
  })
}
function generate() {
  return perform('range', async () => {
    const first = range.prefix + String(range.start).padStart(range.width, '0')
    const last = range.prefix + String(range.end).padStart(range.width, '0')
    if (count.value < 1 || count.value > 100 || first.length < 3 || last.length > 24)
      throw new Error(t('请检查范围与补零宽度，每批 1 至 100 个账号，用户名长度为 3 至 24 位。'))
    generated.value = unwrap(
      await api.POST('/api/v1/admin/accounts/generate', {
        body: range,
        headers: csrfHeaders(),
        signal,
      }),
    )
  })
}
function download() {
  const random = created.value.some((row) => row.initial_password)
  const lines = [
    random ? 'username,password' : 'username',
    ...created.value.map((row) =>
      random ? [row.username, row.initial_password].join(',') : row.username,
    ),
  ]
  const url = URL.createObjectURL(
    new Blob(['\uFEFF', lines.join('\r\n'), '\r\n'], { type: 'text/csv;charset=utf-8' }),
  )
  const a = document.createElement('a')
  a.href = url
  a.download = 'batch-accounts.csv'
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}
</script>
<template>
  <div class="admin-management">
    <PageHeading
      :title="t('批量账号管理')"
      :description="
        t('导入已有名单，或按连续编号创建普通账号。每批最多 100 个，已有账号保持原样。')
      "
    />
    <form v-if="user?.role === 'super_admin'" class="admin-real-panel" @submit.prevent="save">
      <h2>{{ t('默认密码设置') }}</h2>
      <p class="admin-muted">
        {{ t('仅用于之后创建的账号。当前状态：')
        }}<strong>{{
          configured === undefined ? t('尚未读取') : configured ? t('已设置') : t('未设置')
        }}</strong>
      </p>
      <div class="admin-actions">
        <label for="batch-default-password">{{ t('当前默认密码') }}</label>
        <div class="batch-password">
          <input
            id="batch-default-password"
            v-model="password"
            :type="reveal ? 'text' : 'password'"
            :disabled="!!busy"
            autocomplete="new-password"
            minlength="8"
            maxlength="128"
            :placeholder="t('8 至 128 个字符')"
            required
            @input="passwordSaved = false"
          /><button
            type="button"
            class="password-visibility"
            :aria-label="reveal ? t('隐藏默认密码') : t('显示默认密码')"
            :aria-pressed="reveal"
            @click="reveal = !reveal"
          >
            <el-icon><component :is="reveal ? Hide : View" /></el-icon>
          </button>
        </div>
        <button class="admin-primary" :disabled="!!busy">{{ t('保存默认密码') }}</button>
      </div>
      <p v-if="passwordSaved" role="status">{{ t('默认密码已保存。') }}</p>
    </form>
    <section class="admin-real-panel">
      <h2>{{ t('一键账号导入') }}</h2>
      <p class="admin-muted">
        {{
          t(
            '选择 UTF-8 CSV 或粘贴文本，每行一个账号。表头必须含 username，可选 nickname、email、password。密码留空时使用默认密码。',
          )
        }}
      </p>
      <template v-if="!preview">
        <FilePicker
          :label="t('选择 CSV 文件')"
          accept=".csv,text/csv,text/plain"
          :disabled="!!busy"
          @change="loadFile"
        />
        <textarea
          v-model="csv"
          :aria-label="t('CSV 文本')"
          rows="4"
          maxlength="65536"
          autocomplete="off"
          spellcheck="false"
          :placeholder="t('username,nickname,email,password\nstudent_01,小林,,')"
          :disabled="!!busy"
          @input="editCsv"
        />
        <button class="admin-primary" :disabled="!!busy || !csv.trim()" @click="submitImport(true)">
          {{ t('预览名单') }}
        </button>
      </template>
      <AccountBatchResult v-if="imported.length" :rows="imported" :preview="preview" />
      <div v-if="preview" class="admin-actions">
        <button
          class="admin-primary"
          :disabled="!!busy || !imported.some((row) => row.status === 'ready')"
          @click="submitImport(false)"
        >
          {{ t('确认导入') }}
        </button>
        <button :disabled="!!busy" @click="editCsv">{{ t('修改名单') }}</button>
      </div>
    </section>
    <form class="admin-real-panel" @submit.prevent="generate">
      <h2>{{ t('账号范围生成') }}</h2>
      <p class="admin-muted">
        {{ t('起止编号均计入。随机密码只在本次提供，请及时下载；使用默认密码时只导出用户名。') }}
      </p>
      <div class="range-fields">
        <label
          >{{ t('前缀')
          }}<input v-model="range.prefix" pattern="[a-z0-9_]+" maxlength="23" required
        /></label>
        <label
          >{{ t('起始编号')
          }}<input v-model.number="range.start" type="number" min="0" max="999999999" required
        /></label>
        <label
          >{{ t('结束编号')
          }}<input v-model.number="range.end" type="number" min="0" max="999999999" required
        /></label>
        <label
          >{{ t('补零宽度')
          }}<input v-model.number="range.width" type="number" min="0" max="23" required
        /></label>
        <label
          >{{ t('密码策略')
          }}<select v-model="range.password_strategy">
            <option value="random">{{ t('每个账号使用随机密码') }}</option>
            <option value="default">{{ t('使用默认密码') }}</option>
          </select></label
        >
      </div>
      <div class="admin-actions">
        <button class="admin-primary" :disabled="!!busy">{{ t('生成账号') }}</button
        ><span v-if="count >= 1 && count <= 100" class="admin-muted">{{
          t('共 {0} 个', count)
        }}</span>
      </div>
      <AccountBatchResult v-if="generated.length" :rows="generated" range />
      <div v-if="generated.length" class="admin-actions">
        <button v-if="created.length" type="button" @click="download">{{ t('下载 CSV') }}</button
        ><button type="button" @click="generated = []">{{ t('清除本次结果') }}</button>
      </div>
    </form>
  </div>
</template>
<style scoped>
.range-fields {
  width: 100%;
  display: grid;
  gap: 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 130px), 1fr));
}
.range-fields label {
  display: grid;
  gap: 5px;
}
textarea {
  width: 100%;
  resize: vertical;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 7px;
  font: inherit;
  color: var(--body-ink);
  background: var(--surface-soft);
}
</style>

<style scoped>
.batch-password {
  position: relative;
  display: inline-flex;
}
.batch-password input {
  padding-right: 2.5rem;
}
.batch-password .password-visibility {
  position: absolute;
  inset: 0 0 0 auto;
  display: grid;
  place-items: center;
  width: 2.25rem;
  padding: 0;
  color: var(--el-text-color-regular);
  background: transparent;
  border: 0;
}
</style>
