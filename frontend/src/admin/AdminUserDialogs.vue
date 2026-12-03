<script setup lang="ts">
import FilePicker from '../components/FilePicker.vue'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { View, Hide } from '@element-plus/icons-vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, unwrap } from '../api/transport'
import AccountBatchResult from './AccountBatchResult.vue'

type Schemas = components['schemas']
const props = defineProps<{ section: 'password' | 'import' | 'range' }>()
const emit = defineEmits<{ changed: []; close: [] }>()
const open = ref(true)
const titles = { password: '默认密码设置', import: '批量导入', range: '范围生成' } as const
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
const busy = ref(false)
const controller = new AbortController()
const { signal } = controller

async function perform(action: () => Promise<void>) {
  busy.value = true
  try {
    await action()
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
onMounted(
  () =>
    props.section === 'password' &&
    perform(async () => {
      const settings = unwrap(await api.GET('/api/v1/admin/accounts/default-password', { signal }))
      configured.value = settings.configured
      password.value = settings.password ?? ''
    }),
)
onBeforeUnmount(() => controller.abort())

function save() {
  return perform(async () => {
    configured.value = unwrap(
      await api.PUT('/api/v1/admin/accounts/default-password', {
        body: { password: password.value },
        signal,
        headers: csrfHeaders(),
      }),
    ).configured
    reveal.value = false
    passwordSaved.value = true
    emit('changed')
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
  return perform(async () => {
    csv.value = ''
    if (file.size > 256 * 1024) throw new Error(t('请选择不超过 256 KiB 的 UTF-8 CSV 文件。'))
    const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    if (content.length > 65536) throw new Error(t('每批 CSV 最多 65,536 个字符。'))
    csv.value = content
  })
}
function submitImport(inspect: boolean) {
  return perform(async () => {
    imported.value = unwrap(
      await api.POST('/api/v1/admin/accounts/import', {
        body: { csv_text: csv.value, preview: inspect },
        headers: csrfHeaders(),
        signal,
      }),
    )
    preview.value = inspect
    if (!inspect) {
      csv.value = ''
      emit('changed')
    }
  })
}
function generate() {
  return perform(async () => {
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
    emit('changed')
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
  <el-dialog
    v-model="open"
    :title="t(titles[section])"
    :width="section === 'password' ? 'min(92vw, 480px)' : 'min(92vw, 760px)'"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @closed="emit('close')"
  >
    <form v-if="section === 'password'" class="dialog-form" @submit.prevent="save">
      <p class="admin-muted">
        {{ t('批量建号与手动重置使用此密码。') }}
        <strong>{{
          configured === undefined ? t('尚未读取') : configured ? t('已设置') : t('未设置')
        }}</strong>
      </p>
      <label for="batch-default-password">{{ t('当前默认密码') }}</label>
      <div class="admin-actions">
        <div class="batch-password">
          <input
            id="batch-default-password"
            v-model="password"
            :type="reveal ? 'text' : 'password'"
            :disabled="busy"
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
        <el-button type="primary" native-type="submit" :loading="busy">{{
          t('保存默认密码')
        }}</el-button>
      </div>
      <p v-if="passwordSaved" role="status">{{ t('默认密码已保存。') }}</p>
    </form>
    <section v-else-if="section === 'import'" class="dialog-form">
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
          :disabled="busy"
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
          :disabled="busy"
          @input="editCsv"
        />
        <div>
          <el-button type="primary" :disabled="busy || !csv.trim()" @click="submitImport(true)">
            {{ t('预览名单') }}
          </el-button>
        </div>
      </template>
      <AccountBatchResult v-if="imported.length" :rows="imported" :preview="preview" />
      <div v-if="preview" class="admin-actions">
        <el-button
          type="primary"
          :disabled="busy || !imported.some((row) => row.status === 'ready')"
          @click="submitImport(false)"
        >
          {{ t('确认导入') }}
        </el-button>
        <el-button :disabled="busy" @click="editCsv">{{ t('修改名单') }}</el-button>
      </div>
    </section>
    <form v-else class="dialog-form" @submit.prevent="generate">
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
      </div>
      <label class="password-policy"
        >{{ t('密码策略')
        }}<select v-model="range.password_strategy">
          <option value="random">{{ t('每个账号使用随机密码') }}</option>
          <option value="default">{{ t('使用默认密码') }}</option>
        </select></label
      >
      <div class="admin-actions">
        <el-button type="primary" native-type="submit" :loading="busy">{{
          t('生成账号')
        }}</el-button
        ><span v-if="count >= 1 && count <= 100" class="admin-muted">{{
          t('共 {0} 个', count)
        }}</span>
      </div>
      <AccountBatchResult v-if="generated.length" :rows="generated" range />
      <div v-if="generated.length" class="admin-actions">
        <el-button v-if="created.length" @click="download">{{ t('下载 CSV') }}</el-button>
        <el-button @click="generated = []">{{ t('清除本次结果') }}</el-button>
      </div>
    </form>
  </el-dialog>
</template>
<style scoped>
.dialog-form {
  display: grid;
  gap: 16px;
}
.dialog-form p {
  margin: 0;
}
.dialog-form :is(input, select, textarea) {
  box-sizing: border-box;
  border: 1px solid var(--el-border-color);
  border-radius: var(--el-border-radius-base);
  padding: 7px 10px;
  background: var(--el-fill-color-blank);
  color: inherit;
  font: inherit;
}
.range-fields {
  width: 100%;
  display: grid;
  gap: 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 130px), 1fr));
}
.range-fields label,
.password-policy {
  display: grid;
  gap: 5px;
  min-width: 0;
}
.range-fields input {
  width: 100%;
  min-width: 0;
}
.password-policy select {
  justify-self: start;
  max-width: 100%;
}
textarea {
  width: 100%;
  resize: vertical;
}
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
