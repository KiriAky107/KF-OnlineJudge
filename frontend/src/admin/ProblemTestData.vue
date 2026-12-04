<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { api, adminBulkApi } from '../api/client'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import {
  byteCount,
  encodeBytes,
  maintenanceDetail,
  previewBytes,
  type FileCase,
  type TestDraft,
} from './problemAuthoring'

const props = defineProps<{ disabled?: boolean; versionId?: string }>()
const draft = defineModel<TestDraft>({ required: true })
const uploading = defineModel<boolean>('uploading', { required: true })
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())
const error = ref('')
const dragging = ref(false)
const activePreview = ref<{ row: FileCase; input?: string; output?: string }>()
const previewBusy = ref(false)
const maxBytes = 8 * 1024 * 1024
const visibleRows = computed(() =>
  draft.value.files.flatMap<{
    item: FileCase
    index: number
    inputName: string
    outputName: string
    inputBytes: number
    outputBytes: number
  }>((item, index) => {
    if ('case_id' in item) {
      return [
        {
          item,
          index,
          inputName: item.input_name,
          outputName: item.output_name,
          inputBytes: item.input_bytes,
          outputBytes: item.output_bytes,
        },
      ]
    }
    return draft.value.mode === 'manual'
      ? []
      : [
          {
            item,
            index,
            inputName: item.input_file.name,
            outputName: item.output_file.name,
            inputBytes: byteCount(item.input_file.data),
            outputBytes: byteCount(item.output_file.data),
          },
        ]
  }),
)
const manualLimit = computed(() => Math.min(16, 256 - visibleRows.value.length))

async function select(files: FileList | null) {
  if (!files?.length || props.disabled || uploading.value) return
  error.value = ''
  uploading.value = true
  try {
    const picked = Array.from(files)
    const archive = picked.length === 1 && /\.zip$/i.test(picked[0].name)
    if (
      !archive &&
      picked.some(
        (file) =>
          !/^[a-z\d][a-z\d_.-]{0,123}\.(in|out|ans)$/i.test(file.name) || file.name.length > 128,
      )
    ) {
      throw new Error(t('请选择单个 ZIP，或名称不含路径的 .in / .out / .ans 文件。'))
    }
    if (
      picked.length > 512 ||
      picked.reduce((size, file) => size + file.size, 0) > maxBytes ||
      (!archive && picked.some((file) => file.size > 1024 * 1024))
    ) {
      throw new Error(t('每个文件最多 1 MiB，整批最多 8 MiB、256 组。'))
    }
    const encoded = []
    for (const file of picked) {
      encoded.push({ name: file.name, data: encodeBytes(new Uint8Array(await file.arrayBuffer())) })
    }
    const result = await adminBulkApi.POST('/api/v1/admin/problem-test-files/prepare', {
      body: archive ? { archive: encoded[0].data, files: [] } : { files: encoded },
      headers: csrfHeaders(),
      signal: controller.signal,
    })
    maintenanceDetail(result)
    const rows = unwrap(result).cases
    const current = draft.value.files
    const names = new Set(
      current.flatMap((item) =>
        'case_id' in item
          ? []
          : [item.input_file.name.toLowerCase(), item.output_file.name.toLowerCase()],
      ),
    )
    const stems = new Set([...names].map((name) => name.slice(0, name.lastIndexOf('.'))))
    const repeated = rows.find(({ input_file }) =>
      stems.has(input_file.name.toLowerCase().slice(0, input_file.name.lastIndexOf('.'))),
    )
    if (repeated) throw new Error(t('已添加同名测试点 {0}。', repeated.input_file.name))
    const size = [...current, ...rows].reduce(
      (total, item) =>
        'case_id' in item
          ? total
          : total + byteCount(item.input_file.data) + byteCount(item.output_file.data),
      0,
    )
    if (current.length + rows.length > 256 || size > maxBytes) {
      throw new Error(t('每个文件最多 1 MiB，整批最多 8 MiB、256 组。'))
    }
    current.push(...rows)
  } catch (cause) {
    if (!controller.signal.aborted) error.value = errorText(cause)
  } finally {
    uploading.value = false
  }
}

function choose(event: Event) {
  const input = event.target as HTMLInputElement
  void select(input.files)
  input.value = ''
}

function drop(event: DragEvent) {
  dragging.value = false
  void select(event.dataTransfer?.files ?? null)
}

function remove(index: number) {
  const [removed] = draft.value.files.splice(index, 1)
  if (activePreview.value?.row === removed) activePreview.value = undefined
}

function clearUploads() {
  draft.value.files = draft.value.files.filter((item) => 'case_id' in item)
  if (activePreview.value && !('case_id' in activePreview.value.row))
    activePreview.value = undefined
  error.value = ''
}

function move(from: number, to: number) {
  const list = draft.value.files
  const index = visibleRows.value[from].index
  const destination = visibleRows.value[to].index
  list.splice(destination, 0, list.splice(index, 1)[0])
}

async function preview(row: FileCase) {
  if (activePreview.value?.row === row) {
    activePreview.value = undefined
    return
  }
  if (!('case_id' in row)) {
    activePreview.value = {
      row,
      input: previewBytes(row.input_file.data),
      output: previewBytes(row.output_file.data),
    }
    return
  }
  if (!props.versionId) return
  previewBusy.value = true
  activePreview.value = { row }
  error.value = ''
  try {
    const value = unwrap(
      await api.GET('/api/v1/admin/problem-versions/{version_id}/test-cases/{case_id}/preview', {
        params: { path: { version_id: props.versionId, case_id: row.case_id } },
        signal: controller.signal,
      }),
    )
    if (activePreview.value?.row === row) {
      activePreview.value = {
        row,
        input: previewBytes(value.input_prefix),
        output: previewBytes(value.output_prefix),
      }
    }
  } catch (cause) {
    if (!controller.signal.aborted) error.value = errorText(cause)
    if (activePreview.value?.row === row) activePreview.value = undefined
  } finally {
    previewBusy.value = false
  }
}
</script>

<template>
  <section class="admin-real-panel">
    <div class="panel-title">
      <h2>{{ t('隐藏测试数据') }}</h2>
      <button
        v-if="draft.mode === 'files' && draft.files.some((item) => !('case_id' in item))"
        type="button"
        :disabled="props.disabled || uploading"
        @click="clearUploads"
      >
        {{ t('清空已上传文件') }}
      </button>
    </div>
    <fieldset class="data-modes" :disabled="props.disabled || uploading">
      <legend>{{ t('测试数据录入方式') }}</legend>
      <label><input v-model="draft.mode" type="radio" value="files" />{{ t('文件上传') }}</label>
      <label><input v-model="draft.mode" type="radio" value="manual" />{{ t('手动输入') }}</label>
    </fieldset>
    <div
      v-if="draft.mode === 'files'"
      class="test-drop"
      :class="{ dragging }"
      @dragover.prevent="dragging = !props.disabled"
      @dragleave="dragging = false"
      @drop.prevent="drop"
    >
      <label>
        <input
          type="file"
          multiple
          accept=".zip,.in,.out,.ans"
          :disabled="props.disabled || uploading"
          @change="choose"
        />
        <strong>{{ t('选择或拖入测试点文件') }}</strong>
      </label>
      <p>{{ t('单个 ZIP（文件位于根目录），或批量选择同名的 .in 和 .out / .ans。') }}</p>
      <p class="admin-muted">{{ t('每个文件最多 1 MiB，整批最多 8 MiB、256 组。') }}</p>
    </div>
    <p v-if="uploading" role="status">{{ t('正在检查并配对测试点…') }}</p>
    <p v-if="error" class="admin-feedback" role="alert">{{ error }}</p>
    <div v-if="visibleRows.length" class="test-table">
      <table>
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col">{{ t('输入文件') }}</th>
            <th scope="col">{{ t('输出文件') }}</th>
            <th scope="col">{{ t('状态') }}</th>
            <th scope="col">{{ t('操作') }}</th>
          </tr>
        </thead>
        <tbody>
          <template
            v-for="(row, index) in visibleRows"
            :key="'case_id' in row.item ? row.item.case_id : row.inputName"
          >
            <tr>
              <td>{{ index + 1 }}</td>
              <td>
                {{ row.inputName }} <small>{{ row.inputBytes }} B</small>
              </td>
              <td>
                {{ row.outputName }} <small>{{ row.outputBytes }} B</small>
              </td>
              <td>{{ 'case_id' in row.item ? t('已保存') : t('已配对') }}</td>
              <td>
                <div class="row-actions">
                  <button type="button" :disabled="previewBusy" @click="preview(row.item)">
                    {{ t('预览') }}
                  </button>
                  <button
                    type="button"
                    :aria-label="t('上移测试点 {0}', index + 1)"
                    :disabled="props.disabled || index === 0 || uploading"
                    @click="move(index, index - 1)"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    :aria-label="t('下移测试点 {0}', index + 1)"
                    :disabled="props.disabled || index === visibleRows.length - 1 || uploading"
                    @click="move(index, index + 1)"
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    :disabled="props.disabled || uploading"
                    @click="remove(row.index)"
                  >
                    {{ t('删除') }}
                  </button>
                </div>
              </td>
            </tr>
            <tr v-if="activePreview?.row === row.item">
              <td colspan="5">
                <p v-if="previewBusy" role="status">{{ t('正在读取测试点…') }}</p>
                <template v-else>
                  <p class="admin-muted">{{ t('每个文件仅预览前 512 字节。') }}</p>
                  <div class="admin-fields test-preview">
                    <div>
                      <strong>{{ row.inputName }}</strong>
                      <pre>{{ activePreview?.input }}</pre>
                    </div>
                    <div>
                      <strong>{{ row.outputName }}</strong>
                      <pre>{{ activePreview?.output }}</pre>
                    </div>
                  </div>
                </template>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <template v-if="draft.mode === 'manual'">
      <div v-for="(item, index) in draft.manual" :key="index" class="manual-entry">
        <div class="admin-fields">
          <label
            >{{ t('测试 {0} 输入', index + 1)
            }}<textarea
              v-model="item.input"
              maxlength="65536"
              rows="3"
              :disabled="props.disabled"
            />
          </label>
          <label
            >{{ t('期望输出')
            }}<textarea
              v-model="item.output"
              maxlength="65536"
              rows="3"
              :disabled="props.disabled"
            />
          </label>
        </div>
        <button type="button" :disabled="props.disabled" @click="draft.manual.splice(index, 1)">
          {{ t('移除测试') }}
        </button>
      </div>
      <button
        type="button"
        :disabled="props.disabled || draft.manual.length >= manualLimit"
        @click="draft.manual.push({ input: '', output: '' })"
      >
        {{ t('添加测试点') }}
      </button>
    </template>
  </section>
</template>

<style scoped>
.data-modes,
.row-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.55rem;
}
.data-modes {
  border: 0;
  padding: 0;
  margin: 0;
}
.data-modes label {
  border: 1px solid var(--line);
  border-radius: 7px;
  padding: 0.45rem 0.75rem;
  cursor: pointer;
}
.data-modes label:has(:checked),
.test-drop.dragging {
  border-color: var(--accent);
  background: var(--surface-soft);
  color: var(--accent-ink);
}
.test-drop {
  width: 100%;
  padding: 1.2rem;
  border: 1px dashed var(--line);
  border-radius: 8px;
  text-align: center;
  background: var(--surface-soft);
}
.test-drop label {
  display: inline-flex;
  position: relative;
  padding: 0.45rem 0.8rem;
  border: 1px solid var(--accent);
  border-radius: 7px;
  background: var(--surface);
  cursor: pointer;
}
.test-drop input {
  position: absolute;
  width: 1px;
  height: 1px;
  clip-path: inset(50%);
}
.test-drop label:focus-within {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.test-drop p {
  margin: 0.45rem 0 0;
}
.test-table {
  width: 100%;
  overflow-x: auto;
}
.test-table button {
  min-height: 2rem;
  padding: 0.2rem 0.5rem;
}
.test-preview pre {
  max-height: 11rem;
  overflow: auto;
  margin: 0.3rem 0;
  padding: 0.6rem;
  background: var(--surface-soft);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.manual-entry > button {
  margin-block-start: 0.45rem;
}
.manual-entry {
  width: 100%;
}
</style>
