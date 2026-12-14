<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { adminBulkApi, uploadFetch } from '../api/client'
import FilePicker from '../components/FilePicker.vue'
import type { components, operations } from '../api/generated/schema'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'

const props = defineProps<{ exportIds?: string[] }>()
const emit = defineEmits<{ close: []; imported: [count: number] }>()
const open = ref(true)
const busy = ref(false)
const dragging = ref(false)
const file = ref<File>()
const preview = ref<components['schemas']['ExchangePreview']>()
const visibility =
  ref<
    operations['confirm_exchange_api_v1_admin_problem_exchange_confirm_post']['parameters']['query']['visibility']
  >('private')
const format = ref<components['schemas']['ExportProblems']['format']>('hoj')
const error = ref('')
const controller = new AbortController()
const { signal } = controller
const ready = computed(() => preview.value?.problems.filter((item) => !item.conflict).length ?? 0)
const formatNames = { hoj: 'HOJ ZIP', fps: 'FPS XML', kf: 'KF ZIP' }

onBeforeUnmount(() => controller.abort())

const percent = ref(0)
function uploadOptions(file: File) {
  percent.value = 0
  return {
    body: file as unknown as string,
    fetch: uploadFetch(file, (value) => (percent.value = value)),
    bodySerializer: () => file,
    headers: { ...csrfHeaders(), 'Content-Type': 'application/octet-stream' },
    signal,
  }
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    if (!signal.aborted) error.value = errorText(cause)
  } finally {
    busy.value = false
  }
}

function select(files?: FileList | null) {
  if (!files?.length || busy.value) return
  preview.value = undefined
  file.value = undefined
  const picked = files[0]
  if (files.length !== 1 || !/\.(zip|xml)$/i.test(picked.name)) {
    error.value = t('请选择一个 ZIP 或 XML 题包。')
    return
  }
  if (!picked.size || picked.size > 64 * 1024 ** 2) {
    error.value = t('题包大小须为 1 字节至 64 MiB。')
    return
  }
  file.value = picked
  void checkPreview()
}

function checkPreview() {
  const picked = file.value
  if (!picked) return
  return run(async () => {
    preview.value = unwrap(
      await adminBulkApi.POST('/api/v1/admin/problem-exchange/preview', uploadOptions(picked)),
    )
  })
}

function choose(event: Event) {
  const input = event.target as HTMLInputElement
  select(input.files)
  input.value = ''
}

function drop(event: DragEvent) {
  dragging.value = false
  select(event.dataTransfer?.files)
}

function confirmImport() {
  const picked = file.value
  const token = preview.value?.preview_token
  if (!picked || !token) return
  return run(async () => {
    try {
      const options = uploadOptions(picked)
      const receipt = unwrap(
        await adminBulkApi.POST('/api/v1/admin/problem-exchange/confirm', {
          ...options,
          params: { query: { visibility: visibility.value }, header: { 'x-preview-token': token } },
        }),
      )
      if (signal.aborted) return
      emit('imported', receipt.slugs.length)
      open.value = false
    } catch (cause) {
      if (
        cause instanceof ApiError &&
        (cause.status === 409 || cause.reason === 'problem exchange preview expired or changed')
      ) {
        preview.value = undefined
        throw new Error(t('题包预检已过期或题号状态已变化，请重新预检。'), { cause })
      }
      throw cause
    }
  })
}

function download() {
  const problemIds = props.exportIds
  if (!problemIds?.length) return
  return run(async () => {
    const selected = format.value
    const blob = unwrap(
      await adminBulkApi.POST('/api/v1/admin/problem-exchange/export', {
        body: { format: selected, problem_ids: problemIds },
        headers: csrfHeaders(),
        parseAs: 'blob',
        signal,
      }),
    )
    if (signal.aborted) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = selected === 'hoj' ? 'problems-hoj.zip' : 'problems-fps.xml'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 0)
    open.value = false
  })
}
</script>

<template>
  <el-dialog
    v-model="open"
    :title="exportIds ? t('导出题目') : t('导入题目')"
    :width="exportIds ? 'min(92vw, 480px)' : 'min(94vw, 760px)'"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @closed="emit('close')"
  >
    <template v-if="exportIds">
      <p>{{ t('导出 {0} 道题，包含隐藏测试点。', exportIds.length) }}</p>
      <fieldset class="exchange-form" :disabled="busy">
        <legend>{{ t('导出格式') }}</legend>
        <label><input v-model="format" type="radio" value="hoj" /> {{ t('HOJ 标准 ZIP') }}</label>
        <label
          ><input v-model="format" type="radio" value="fps" /> {{ t('FPS (HUSTOJ) XML') }}</label
        >
      </fieldset>
    </template>
    <template v-else>
      <div
        class="exchange-drop"
        :class="{ 'is-dragging': dragging }"
        @dragover.prevent="dragging = !busy"
        @dragleave="dragging = false"
        @drop.prevent="drop"
      >
        <p>{{ t('拖入 HOJ / KF ZIP 或 FPS XML，最多 64 MiB。') }}</p>
        <FilePicker :label="t('选择题包')" accept=".zip,.xml" :disabled="busy" @change="choose" />
        <span v-if="file" class="exchange-filename"
          >{{ file.name }} · {{ file.size.toLocaleString() }} B</span
        >
      </div>
      <p v-if="busy" role="status">
        <template v-if="percent < 100"
          >{{ t('正在上传 {0}%', percent) }} <progress max="100" :value="percent"
        /></template>
        <template v-else
          >{{ preview ? t('正在应用题包…') : t('正在预检题包…') }} <progress
        /></template>
      </p>
      <template v-if="preview">
        <p role="status">
          <strong>{{ formatNames[preview.format] }}</strong>
          · {{ t('共 {0} 道题，{1} 道可导入。', preview.problems.length, ready) }}
        </p>
        <div
          class="admin-table-scroll exchange-preview"
          role="region"
          :aria-label="t('题包预检结果')"
          tabindex="0"
        >
          <table>
            <thead>
              <tr>
                <th scope="col">{{ t('题目') }}</th>
                <th scope="col">{{ t('时空限制') }}</th>
                <th scope="col">{{ t('测试点') }}</th>
                <th scope="col">{{ t('标签') }}</th>
                <th scope="col">{{ t('预检状态') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(item, index) in preview.problems" :key="index">
                <td>
                  <strong>{{ item.title }}</strong
                  ><small>{{ item.slug }}</small>
                </td>
                <td>
                  {{ item.time_limit_ms }} ms ·
                  {{ Number((item.memory_limit_bytes / 1024 ** 2).toFixed(3)) }} MiB
                </td>
                <td>{{ item.case_count }}</td>
                <td>{{ item.tags.join('、') || '—' }}</td>
                <td>
                  {{
                    item.conflict === 'existing'
                      ? t('题号已存在')
                      : item.conflict === 'duplicate'
                        ? t('包内题号重复')
                        : t('可导入')
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <label class="exchange-visibility">
          {{ t('目标可见性') }}
          <select v-model="visibility" :disabled="busy">
            <option value="public">{{ t('公开') }}</option>
            <option value="private">{{ t('私有') }}</option>
            <option value="contest_only">{{ t('仅比赛') }}</option>
          </select>
        </label>
      </template>
    </template>
    <p v-if="error" class="admin-feedback" role="alert">{{ error }}</p>
    <template #footer>
      <el-button :disabled="busy" @click="open = false">{{ t('取消') }}</el-button>
      <el-button v-if="exportIds" type="primary" :loading="busy" @click="download">
        {{ t('下载') }}
      </el-button>
      <template v-else>
        <el-button v-if="file && !preview && !busy" @click="checkPreview">
          {{ t('重新预检') }}
        </el-button>
        <el-button
          type="primary"
          :disabled="!preview?.preview_token"
          :loading="busy && Boolean(preview)"
          @click="confirmImport"
        >
          {{ t('确认导入') }}
        </el-button>
      </template>
    </template>
  </el-dialog>
</template>

<style scoped>
.exchange-drop {
  display: grid;
  gap: 0.65rem;
  justify-items: start;
  padding: 1rem;
  border: 1px dashed var(--el-border-color);
  border-radius: 0.5rem;
}
.exchange-drop.is-dragging {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.exchange-drop p {
  margin: 0;
}
.exchange-filename {
  overflow-wrap: anywhere;
}
.exchange-preview {
  max-height: 45vh;
}
.exchange-preview table {
  width: 100%;
  border-collapse: collapse;
}
.exchange-preview :is(th, td) {
  padding: 0.55rem 0.7rem;
  border-bottom: 1px solid var(--el-border-color-lighter);
  text-align: start;
  overflow-wrap: anywhere;
}
.exchange-preview small {
  display: block;
  color: var(--el-text-color-secondary);
}
.exchange-visibility,
.exchange-form label {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin-top: 0.75rem;
}
</style>
