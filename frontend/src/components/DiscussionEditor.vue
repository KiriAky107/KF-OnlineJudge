<script setup lang="ts">
import { t } from '../i18n'
import { nextTick, onBeforeUnmount, ref } from 'vue'
import { Check, Position } from '@element-plus/icons-vue'
import { discussionImageSrc, discussionTagName, uploadDiscussionImage } from '../api/community'
import { errorText } from '../api/transport'
import { useDiscussionSubmit } from '../composables/useDiscussionSubmit'
import { useDiscussionTags } from '../composables/useDiscussionTags'
import { useFeedback } from '../i18n/feedback'
import { insertMarkdown, type MarkdownFormat } from '../lib/markdownFormat'
import MarkdownToolbar from './MarkdownToolbar.vue'
import StatementMarkdown from './StatementMarkdown.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  bodyLabel?: string
  initialTitle?: string
  initialBody?: string
  initialTags?: string[]
  submitLabel: string
  creationScope?: string
  cancelable?: boolean
  disabled?: boolean
  save: (
    title: string,
    body: string,
    key: string,
    signal: AbortSignal,
    tags: string[],
  ) => Promise<void>
}>()
defineEmits<{ cancel: [] }>()
const title = ref(props.initialTitle ?? '')
const body = ref(props.initialBody ?? '')
const tags = ref([...(props.initialTags ?? [])])
const { busy, send } = useDiscussionSubmit()
const tagPicker = props.initialTitle !== undefined ? useDiscussionTags() : undefined
const editor = ref<HTMLTextAreaElement>()
const preview = ref(false)
const fileInput = ref<HTMLInputElement>()
const uploading = ref(false)
const imageError = useFeedback()
const scope = new AbortController()
const postLimit = 10000
onBeforeUnmount(() => scope.abort())

async function format(tool: MarkdownFormat) {
  const input = editor.value!
  const insertion = insertMarkdown(body.value, input, tool, postLimit)
  if (!insertion) {
    imageError.value = () => t('正文最多 {0} 个字符。', postLimit)
    return
  }
  body.value = insertion.value
  await nextTick()
  input.focus()
  input.setSelectionRange(insertion.start, insertion.end)
}

async function pickImage(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  imageError.value = ''
  if (file.size > 5 * 1024 * 1024) {
    imageError.value = () => t('图片不能超过 5 MiB。')
    return
  }
  uploading.value = true
  try {
    const { image_url: url } = await uploadDiscussionImage(file, scope.signal)
    if (!scope.signal.aborted) {
      uploading.value = false
      await format({ before: '\n\n![', after: `](${url})\n\n`, placeholder: t('图片说明') })
    }
  } catch (cause) {
    if (!scope.signal.aborted) imageError.value = () => errorText(cause)
  } finally {
    uploading.value = false
  }
}

async function submit() {
  const heading = title.value.trim()
  const text = body.value.trim()
  if (props.disabled || uploading.value || !text || (props.initialTitle !== undefined && !heading))
    return
  const selectedTags = [...tags.value]
  const saved = await send(props.creationScope, [heading, text, ...selectedTags], (key, signal) =>
    props.save(heading, text, key, signal, selectedTags),
  )
  if (saved) body.value = ''
}
</script>
<template>
  <el-form class="discussion-editor" label-position="top" :disabled="busy" @submit.prevent="submit">
    <slot />
    <el-form-item v-if="initialTitle !== undefined" :label="t('标题')">
      <el-input v-model="title" maxlength="120" />
    </el-form-item>
    <el-form-item v-if="tagPicker" :label="t('标签')">
      <el-select
        v-model="tags"
        multiple
        filterable
        allow-create
        remote
        default-first-option
        :reserve-keyword="false"
        :multiple-limit="8"
        :remote-method="tagPicker.find"
        :loading="tagPicker.loading.value"
        :placeholder="t('选择标签，或输入新标签后按回车')"
        @visible-change="
          (open: boolean) => {
            if (open) tagPicker?.find('')
          }
        "
      >
        <el-option
          v-for="tag in new Set([...tags, ...tagPicker.options.value])"
          :key="tag"
          :value="tag"
          :label="discussionTagName(tag)"
        />
      </el-select>
      <span v-if="tagPicker.error.value" role="alert">{{ tagPicker.error.value }}</span>
    </el-form-item>
    <el-form-item :label="bodyLabel ?? (initialTitle !== undefined ? t('正文') : t('评论内容'))">
      <div v-if="initialTitle !== undefined" class="post-editor">
        <div class="editor-header">
          <MarkdownToolbar
            :label="t('正文格式')"
            :disabled="busy || uploading || preview"
            @format="format"
          >
            <button
              type="button"
              :disabled="busy || uploading || preview"
              @mousedown.prevent
              @click="fileInput?.click()"
            >
              <UiIcon name="picture" /> {{ uploading ? t('正在上传图片…') : t('插入图片') }}
            </button>
          </MarkdownToolbar>
          <div class="editor-mode" role="group" :aria-label="t('正文编辑模式')">
            <button type="button" :aria-pressed="!preview" @click="preview = false">
              {{ t('编辑') }}
            </button>
            <button
              type="button"
              :aria-pressed="preview"
              :disabled="uploading"
              @click="preview = true"
            >
              {{ t('预览') }}
            </button>
          </div>
        </div>
        <input
          ref="fileInput"
          type="file"
          hidden
          accept="image/png,image/jpeg,image/webp,image/gif"
          @change="pickImage"
        />
        <textarea
          v-show="!preview"
          ref="editor"
          v-model="body"
          rows="8"
          :maxlength="postLimit"
          :disabled="busy || uploading"
          :aria-label="t('正文')"
          :placeholder="t('输入 Markdown，可直接写公式和代码块')"
        />
        <div v-if="preview" class="editor-preview">
          <StatementMarkdown
            v-if="body.trim()"
            :source="body"
            :image-source="discussionImageSrc"
            highlight-code
          />
          <p v-else class="muted">{{ t('暂无内容可预览。') }}</p>
        </div>
        <div class="editor-footer">
          <span v-if="imageError" role="alert">{{ imageError }}</span>
          <span class="muted">{{ body.length }} / {{ postLimit }}</span>
        </div>
      </div>
      <el-input v-else v-model="body" type="textarea" :rows="3" :maxlength="2000" show-word-limit />
    </el-form-item>
    <el-button
      type="primary"
      native-type="submit"
      :icon="creationScope ? Position : Check"
      :loading="busy"
      :disabled="
        disabled || uploading || !body.trim() || (initialTitle !== undefined && !title.trim())
      "
      >{{ submitLabel }}</el-button
    >
    <el-button v-if="cancelable" @click="$emit('cancel')">{{ t('取消') }}</el-button>
  </el-form>
</template>

<style scoped>
.discussion-editor :deep(.el-form-item) {
  margin-bottom: 20px;
}
.post-editor {
  width: 100%;
  border: 1px solid var(--line);
  border-radius: 6px;
  overflow: hidden;
}
.editor-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  background: var(--surface-soft);
  border-bottom: 1px solid var(--line);
}
.editor-mode {
  display: flex;
  margin-inline-start: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface);
}
.editor-mode button {
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--secondary-ink);
  padding: 4px 9px;
  font: inherit;
  font-size: 0.8rem;
  line-height: 1.4;
}
.editor-mode button[aria-pressed='true'],
.editor-mode button:not(:disabled):hover {
  background: var(--accent-bg);
  color: var(--accent-ink);
}
.editor-mode button:disabled,
.editor-header :deep(.markdown-toolbar button:disabled) {
  opacity: 0.55;
}
.editor-preview {
  min-height: 9rem;
  padding: 12px;
  background: var(--surface);
}
.post-editor textarea {
  display: block;
  width: 100%;
  min-height: 9rem;
  padding: 12px;
  border: 0;
  background: var(--surface);
  color: var(--strong-ink);
  font: 0.9rem/1.6 var(--font-mono, monospace);
  resize: vertical;
}
.post-editor textarea:focus-visible {
  outline-offset: -2px;
}
.editor-footer {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  padding-inline: 12px;
  font-size: 0.78rem;
}
.editor-footer .muted {
  margin-inline-start: auto;
}
</style>
