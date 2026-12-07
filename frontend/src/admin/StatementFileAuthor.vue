<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import { computed, ref } from 'vue'
import MarkdownSplitEditor from '../components/MarkdownSplitEditor.vue'
import { markdownImage } from '../lib/markdownFormat'

const limit = 256 * 1024
const encoder = new TextEncoder()
const props = defineProps<{ publishing?: boolean; disabled?: boolean }>()
const source = defineModel<string>({ default: '' })
const imageUrl = ref('')
const imageAlt = ref('')
const editor = ref<InstanceType<typeof MarkdownSplitEditor>>()
const error = useFeedback()
const size = computed(() => encoder.encode(source.value).byteLength)

function insertUrl() {
  if (props.disabled || !editor.value || editor.value.uploading) return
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
  const destination = `<${url.href.replaceAll('<', '%3C').replaceAll('>', '%3E')}>`
  if (!editor.value.insertText(`\n${markdownImage(destination, imageAlt.value)}\n`, limit)) {
    error.value = () => t('题面最多 256 KiB。请缩短正文后重试。')
    return
  }
  imageAlt.value = ''
  imageUrl.value = ''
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
          :disabled="disabled || !imageUrl.trim() || editor?.uploading"
          @click="insertUrl"
        >
          {{ t('插入网址图片') }}
        </button>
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
}
.author-body {
  display: grid;
  gap: 0.6rem;
  min-width: 0;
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
