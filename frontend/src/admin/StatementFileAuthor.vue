<script setup lang="ts">
import FilePicker from '../components/FilePicker.vue'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import { computed, ref } from 'vue'
import MarkdownSplitEditor from '../components/MarkdownSplitEditor.vue'

const limit = 256 * 1024
const rasterTypes = ['image/png', 'image/jpeg', 'image/gif', 'image/webp']
const encoder = new TextEncoder()
const props = defineProps<{ publishing?: boolean; disabled?: boolean }>()
const source = defineModel<string>({ default: '' })
const imageUrl = ref('')
const imageAlt = ref('')
const editor = ref<InstanceType<typeof MarkdownSplitEditor>>()
const error = useFeedback()
const reading = ref(false)
const size = computed(() => encoder.encode(source.value).byteLength)

function insertImage(url: string, description: string) {
  if (props.disabled || !editor.value) return
  const alt = description
    .trim()
    .replace(/\s+/g, ' ')
    .replace(/[\\[\]]/g, '\\$&')
  const syntax = '\n![' + alt + '](<' + url + '>)\n'
  if (!editor.value.insertText(syntax, limit)) {
    throw new Error(t('含图片的题面最多 256 KiB。请压缩图片或使用图片网址。'))
  }
  imageAlt.value = ''
  imageUrl.value = ''
}

function insertUrl() {
  error.value = ''
  let url: URL
  try {
    url = new URL(imageUrl.value.trim())
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
      throw new Error()
    }
  } catch {
    error.value = () => t('请输入有效的 HTTP 或 HTTPS 图片网址。')
    return
  }
  try {
    insertImage(url.href.replaceAll('<', '%3C').replaceAll('>', '%3E'), imageAlt.value)
  } catch (cause) {
    showActionError((cause as Error).message)
  }
}

function asDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.addEventListener('load', () => resolve(String(reader.result)), { once: true })
    reader.addEventListener('error', () => reject(new Error(t('无法读取图片。'))), { once: true })
    reader.readAsDataURL(file)
  })
}

async function insertFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || reading.value) return
  error.value = ''
  if (!rasterTypes.includes(file.type)) {
    error.value = () => t('请选择 PNG、JPEG、GIF 或 WebP 图片。')
    return
  }
  if (Math.ceil(file.size / 3) * 4 >= limit) {
    error.value = () => t('图片超出题面容量。请压缩图片或使用图片网址。')
    return
  }
  reading.value = true
  try {
    const url = await asDataUrl(file)
    const image = new Image()
    image.src = url
    try {
      await image.decode()
    } catch {
      throw new Error(t('图片格式无效或文件已损坏。'))
    }
    insertImage(url, imageAlt.value || file.name)
  } catch (cause) {
    showActionError((cause as Error).message)
  } finally {
    reading.value = false
  }
}

function download() {
  if (!source.value.trim() || size.value > limit) return
  const url = URL.createObjectURL(new Blob([source.value], { type: 'text/markdown;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = 'statement.md'
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>

<template>
  <component :is="publishing ? 'div' : 'details'" :class="{ 'statement-file': !publishing }">
    <DisclosureHeading v-if="!publishing" icon="document" tone="accent">{{
      t('编辑题面和插入图片')
    }}</DisclosureHeading>
    <div class="author-body">
      <p v-if="!publishing" class="admin-muted">
        {{ t('编写并预览题面，下载后放入题目导入包。') }}
      </p>
      <MarkdownSplitEditor
        ref="editor"
        v-model="source"
        :label="t('Markdown 题面')"
        :disabled="disabled"
        tall
      />
      <div class="author-fields">
        <label
          >{{ t('图片说明')
          }}<input v-model="imageAlt" :disabled="disabled" :placeholder="t('例如：样例流程图')" />
        </label>
        <label
          >{{ t('图片网址')
          }}<input
            v-model="imageUrl"
            :disabled="disabled"
            inputmode="url"
            placeholder="https://"
            @keydown.enter.prevent="insertUrl"
          />
        </label>
        <button
          type="button"
          :disabled="disabled || !imageUrl.trim() || reading"
          @click="insertUrl"
        >
          {{ t('插入网址图片') }}
        </button>
        <FilePicker
          :label="t('插入本地图片')"
          :accept="rasterTypes.join(',')"
          :disabled="disabled || reading"
          @change="insertFile"
        />
      </div>
      <p v-if="error" class="field-error" role="alert">{{ error }}</p>
      <div class="author-actions">
        <span class="admin-muted">{{ (size / 1024).toFixed(1) }} / 256 KiB</span>
        <button
          v-if="!publishing"
          class="admin-primary"
          type="button"
          :disabled="!source.trim() || size > limit"
          @click="download"
        >
          {{ t('下载 statement.md') }}
        </button>
      </div>
    </div>
  </component>
</template>

<style scoped>
.statement-file {
  width: 100%;
  margin-block: 0.85rem;
  padding: 0.7rem;
  border: 1px solid var(--el-border-color);
  border-radius: var(--el-border-radius-base);
}
.statement-file > summary {
  cursor: pointer;
  font-weight: 600;
}
.author-body {
  display: grid;
  gap: 0.6rem;
  min-width: 0;
}
.statement-file .author-body {
  margin-block-start: 0.75rem;
}
.author-fields,
.author-actions {
  display: flex;
  align-items: end;
  flex-wrap: wrap;
  gap: 0.6rem 0.8rem;
}
.author-fields label {
  display: grid;
  min-width: 0;
  gap: 0.2rem;
}
.author-fields input {
  max-width: 100%;
}
</style>
