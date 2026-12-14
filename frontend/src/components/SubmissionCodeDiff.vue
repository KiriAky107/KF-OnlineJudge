<script setup lang="ts">
import { ElCheckbox } from 'element-plus'
import 'element-plus/es/components/checkbox/style/css'
import { t } from '../i18n'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as monaco from 'monaco-editor/editor/editor.api'
import EditorWorker from 'monaco-editor/editor/editor.worker?worker'
import { editorLanguages, type WireLanguage } from '../composables/judgingLanguage'
import { editorLanguage } from '../lib/editorHighlighting'
const props = defineProps<{
  before: string
  after: string
  beforeLanguage: WireLanguage
  afterLanguage: WireLanguage
}>()
const ignoreWhitespace = ref(false)
watch(ignoreWhitespace, (value) => editor?.updateOptions({ ignoreTrimWhitespace: value }))
const host = ref<HTMLDivElement>()
let editor: monaco.editor.IStandaloneDiffEditor | undefined
let original: monaco.editor.ITextModel | undefined
let modified: monaco.editor.ITextModel | undefined
;(
  globalThis as typeof globalThis & { MonacoEnvironment?: { getWorker: () => Worker } }
).MonacoEnvironment = { getWorker: () => new EditorWorker() }
onMounted(() => {
  if (!host.value) return
  original = monaco.editor.createModel(
    props.before,
    editorLanguage(editorLanguages[props.beforeLanguage]),
  )
  modified = monaco.editor.createModel(
    props.after,
    editorLanguage(editorLanguages[props.afterLanguage]),
  )
  editor = monaco.editor.createDiffEditor(host.value, {
    readOnly: true,
    originalEditable: false,
    automaticLayout: true,
    renderSideBySide: true,
    useInlineViewWhenSpaceIsLimited: true,
    renderSideBySideInlineBreakpoint: 760,
    minimap: { enabled: false },
    ignoreTrimWhitespace: false,
    ariaLabel: t('左侧为对比提交，右侧为当前提交'),
  })
  editor.setModel({ original, modified })
})
watch(
  () => t('左侧为对比提交，右侧为当前提交'),
  (ariaLabel) => editor?.updateOptions({ ariaLabel }),
)
onBeforeUnmount(() => {
  editor?.setModel(null)
  editor?.dispose()
  original?.dispose()
  modified?.dispose()
})
</script>
<template>
  <div class="diff-controls">
    <el-checkbox v-model="ignoreWhitespace">{{ t('忽略行首尾空白') }}</el-checkbox>
    <el-button size="small" @click="editor?.goToDiff('previous')">{{ t('上一处差异') }}</el-button>
    <el-button size="small" @click="editor?.goToDiff('next')">{{ t('下一处差异') }}</el-button>
  </div>
  <div ref="host" class="review-diff" />
</template>
<style scoped>
.diff-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.review-diff {
  min-width: 0;
  height: 28rem;
  border: 1px solid var(--el-border-color);
}
</style>
