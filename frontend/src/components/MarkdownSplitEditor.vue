<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId } from 'vue'
import { EditPen, FullScreen, Open, View, Close } from '@element-plus/icons-vue'
import { discussionImageSrc, uploadDiscussionImage } from '../api/community'
import { errorText } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import { showActionError } from '../lib/actionError'
import { insertMarkdown, markdownImage, type MarkdownFormat } from '../lib/markdownFormat'
import MarkdownToolbar from './MarkdownToolbar.vue'
import StatementMarkdown from './StatementMarkdown.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  label: string
  disabled?: boolean
  tall?: boolean
  placeholder?: string
}>()
const source = defineModel<string>({ required: true })
const inputId = useId()
const root = ref<HTMLElement>()
const textarea = ref<HTMLTextAreaElement>()
const imageInput = ref<HTMLInputElement>()
const uploading = ref(false)
const imageError = useFeedback()
const imageTypes = ['image/png', 'image/jpeg', 'image/webp', 'image/gif']
const imageLimit = 5 * 1024 * 1024
const statementLimit = 256 * 1024
const uploadScope = new AbortController()
onBeforeUnmount(() => uploadScope.abort())
const modes = [
  { key: 'edit', label: '仅编辑', icon: EditPen },
  { key: 'split', label: '双栏分屏', icon: Open },
  { key: 'preview', label: '仅预览', icon: View },
] as const
const mode = ref<(typeof modes)[number]['key']>('split')
const fullscreen = ref(false)
const encoder = new TextEncoder()

async function applyEdit({ value, start, end }: { value: string; start: number; end: number }) {
  source.value = value
  await nextTick()
  textarea.value?.focus()
  textarea.value?.setSelectionRange(start, end)
}

function format(tool: MarkdownFormat) {
  const input = textarea.value
  if (!input) return
  const leading = source.value.slice(0, input.selectionStart)
  const trailing = source.value.slice(input.selectionEnd)
  let { before, after } = tool
  if (tool.block) {
    if (leading && !leading.endsWith('\n\n'))
      before = (leading.endsWith('\n') ? '\n' : '\n\n') + before
    if (trailing && !trailing.startsWith('\n\n')) after += trailing.startsWith('\n') ? '\n' : '\n\n'
  } else if (after === '' && leading && !leading.endsWith('\n')) {
    before = '\n' + before
  }
  const edit = insertMarkdown(source.value, input, { ...tool, before, after }, Infinity)
  if (edit) void applyEdit(edit)
}

function insertText(
  text: string,
  byteLimit: number,
  selection:
    Pick<HTMLTextAreaElement, 'selectionStart' | 'selectionEnd'> | undefined = textarea.value,
) {
  const start = selection?.selectionStart ?? source.value.length
  const end = selection?.selectionEnd ?? start
  const value = source.value.slice(0, start) + text + source.value.slice(end)
  if (encoder.encode(value).byteLength > byteLimit) return false
  if (mode.value === 'preview') mode.value = 'split'
  void applyEdit({ value, start: start + text.length, end: start + text.length })
  return true
}

async function gifAsPng(file: File) {
  const image = await createImageBitmap(file).catch(() => {
    throw new Error(t('图片格式无效或文件已损坏。'))
  })
  const canvas = document.createElement('canvas')
  try {
    // The discussions endpoint accepts static rasters and normalizes them to WebP.
    const scale = Math.min(1, 1920 / Math.max(image.width, image.height))
    canvas.width = Math.max(1, Math.round(image.width * scale))
    canvas.height = Math.max(1, Math.round(image.height * scale))
    const context = canvas.getContext('2d')
    if (!context) throw new Error(t('无法读取图片。'))
    context.drawImage(image, 0, 0, canvas.width, canvas.height)
  } finally {
    image.close()
  }
  const png = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'))
  if (!png) throw new Error(t('无法读取图片。'))
  return new File([png], file.name, { type: png.type })
}

async function uploadImages(files: File[]) {
  const input = textarea.value
  if (!input || !files.length || props.disabled || uploading.value || mode.value === 'preview')
    return

  const { selectionStart, selectionEnd } = input
  const images: string[] = []
  const errors: Array<() => string> = []
  const { signal } = uploadScope
  imageError.value = ''
  uploading.value = true
  try {
    for (const file of files) {
      try {
        if (!imageTypes.includes(file.type)) {
          throw new Error(t('请选择 PNG、JPEG、GIF 或 WebP 图片。'))
        }
        if (file.size > imageLimit) throw new Error(t('图片不能超过 5 MiB。'))
        const image = file.type === 'image/gif' ? await gifAsPng(file) : file
        if (image.size > imageLimit) throw new Error(t('图片不能超过 5 MiB。'))
        if (signal.aborted) return
        const { image_url } = await uploadDiscussionImage(image, signal)
        images.push(markdownImage(image_url, file.name))
      } catch (cause) {
        if (signal.aborted) return
        errors.push(() => t('图片“{0}”上传失败。{1}', file.name, errorText(cause)))
      }
    }
    if (signal.aborted) return
    if (
      images.length &&
      !insertText(images.join('\n'), statementLimit, { selectionStart, selectionEnd })
    ) {
      errors.push(() => t('题面最多 256 KiB。请缩短正文后重试。'))
    }
    if (errors.length) imageError.value = () => errors.map((message) => message()).join(' ')
  } finally {
    uploading.value = false
  }
}

function pickImage(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  void uploadImages(files)
}

function pasteImages(event: ClipboardEvent) {
  const files = Array.from(event.clipboardData?.files ?? []).filter((file) =>
    file.type.startsWith('image/'),
  )
  if (!files.length) return
  event.preventDefault()
  void uploadImages(files)
}

function allowImageDrop(event: DragEvent) {
  const transfer = event.dataTransfer
  if (!transfer?.types.includes('Files')) return
  event.preventDefault()
  transfer.dropEffect = props.disabled || uploading.value ? 'none' : 'copy'
}

function dropImages(event: DragEvent) {
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (!files.length) return
  event.preventDefault()
  void uploadImages(files)
}

async function toggleFullscreen() {
  try {
    if (fullscreen.value) await document.exitFullscreen()
    else await root.value?.requestFullscreen()
  } catch {
    showActionError(t('无法切换编辑器全屏。'))
  }
}

function updateFullscreen() {
  fullscreen.value = document.fullscreenElement === root.value
}

defineExpose({ insertText, uploading })
</script>

<template>
  <div class="markdown-split">
    <label class="field-label" :for="inputId">{{ label }}</label>
    <div ref="root" class="editor-shell" :class="{ tall }" @fullscreenchange="updateFullscreen">
      <div class="editor-toolbar">
        <MarkdownToolbar
          extended
          :label="t('Markdown 格式')"
          :disabled="disabled || uploading || mode === 'preview'"
          :image-link="false"
          @format="format"
        >
          <button
            type="button"
            :title="t('图片')"
            :aria-label="t('图片')"
            :disabled="disabled || uploading || mode === 'preview'"
            @mousedown.prevent
            @click="imageInput?.click()"
          >
            <UiIcon name="picture" />
          </button>
          <span v-if="uploading" role="status">{{ t('正在上传图片…') }}</span>
        </MarkdownToolbar>
        <input
          ref="imageInput"
          type="file"
          :accept="imageTypes.join(',')"
          hidden
          @change="pickImage"
        />
        <div class="editor-views" role="group" :aria-label="t('编辑器视图')">
          <button
            v-for="view in modes"
            :key="view.key"
            type="button"
            :title="t(view.label)"
            :aria-label="t(view.label)"
            :aria-pressed="mode === view.key"
            :disabled="uploading"
            @click="mode = view.key"
          >
            <component :is="view.icon" aria-hidden="true" />
          </button>
          <button
            type="button"
            :title="fullscreen ? t('退出全屏') : t('全屏')"
            :aria-label="fullscreen ? t('退出全屏') : t('全屏')"
            :aria-pressed="fullscreen"
            @click="toggleFullscreen"
          >
            <component :is="fullscreen ? Close : FullScreen" aria-hidden="true" />
          </button>
        </div>
      </div>
      <div class="editor-panes" :class="{ split: mode === 'split' }">
        <textarea
          v-show="mode !== 'preview'"
          :id="inputId"
          ref="textarea"
          v-model="source"
          :disabled="disabled"
          :readonly="uploading"
          :placeholder="placeholder"
          spellcheck="false"
          @paste="pasteImages"
          @dragover="allowImageDrop"
          @drop="dropImages"
        />
        <div
          v-if="mode !== 'edit'"
          class="editor-preview"
          role="region"
          :aria-label="t('题面预览')"
        >
          <StatementMarkdown
            v-if="source.trim()"
            :source="source"
            :image-source="discussionImageSrc"
          />
          <p v-else>{{ t('填写题面后在此预览。') }}</p>
        </div>
      </div>
    </div>
    <p v-if="imageError" class="field-error" role="alert">{{ imageError }}</p>
  </div>
</template>

<style scoped>
.markdown-split {
  min-width: 0;
}
.field-label {
  display: block;
  margin-block-end: 0.45rem;
  color: var(--strong-ink);
  font-weight: 600;
}
.editor-shell {
  container-type: inline-size;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--surface);
  box-shadow: 0 1px 2px rgb(0 0 0 / 5%);
}
.editor-shell:focus-within {
  border-color: var(--el-color-primary-light-5);
}
.editor-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.25rem 0.75rem;
  padding: 0.35rem 0.55rem;
  border-bottom: 1px solid var(--line);
  background: var(--surface);
}
.editor-toolbar :deep(button) {
  display: grid;
  place-items: center;
  width: 2rem;
  height: 1.9rem;
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--secondary-ink);
}
.editor-toolbar :deep(button:not(:disabled):hover),
.editor-toolbar button[aria-pressed='true'] {
  color: var(--accent-ink);
  background: var(--accent-bg);
}
.editor-toolbar :deep(button:disabled) {
  opacity: 0.45;
}
.editor-views {
  display: flex;
  gap: 0.15rem;
  margin-inline-start: auto;
}
.editor-views svg {
  width: 1rem;
  height: 1rem;
}
.editor-panes {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  height: 248px;
}
.editor-panes.split {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.tall .editor-panes {
  height: 304px;
}
.editor-panes textarea,
.editor-preview {
  min-width: 0;
  min-height: 0;
  overflow: auto;
  padding: 0.85rem 1rem;
}
.editor-panes textarea {
  width: 100%;
  resize: none;
  border: 0;
  border-radius: 0;
  background: var(--surface);
  color: var(--body-ink);
  font: 0.9rem/1.75 var(--mono, monospace);
}
.editor-panes textarea:focus {
  outline-offset: -2px;
}
.editor-preview {
  background: var(--surface-soft);
  color: var(--body-ink);
}
.split .editor-preview {
  border-inline-start: 1px solid var(--line);
}
.editor-preview > p {
  margin: 0;
  color: var(--secondary-ink);
}
.editor-preview :deep(.statement-markdown > :first-child) {
  margin-block-start: 0;
}
@container (max-width: 600px) {
  .editor-panes.split {
    height: 340px;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: repeat(2, minmax(0, 1fr));
  }
  .split .editor-preview {
    border-inline-start: 0;
    border-block-start: 1px solid var(--line);
  }
}
.editor-shell:fullscreen {
  display: flex;
  flex-direction: column;
  border: 0;
  border-radius: 0;
}
.editor-shell:fullscreen .editor-panes {
  flex: 1;
  min-height: 0;
}
</style>
