<script setup lang="ts">
import { computed } from 'vue'
import { t } from '../i18n'
import type { MarkdownFormat } from '../lib/markdownFormat'
import UiIcon from './UiIcon.vue'

const props = withDefaults(
  defineProps<{ disabled?: boolean; label: string; extended?: boolean; imageLink?: boolean }>(),
  { imageLink: true },
)
const emit = defineEmits<{ format: [tool: MarkdownFormat] }>()
const tools = computed(() => [
  { label: t('标题'), glyph: 'H', before: '## ', after: '', placeholder: t('标题') },
  { label: t('粗体'), glyph: 'B', before: '**', after: '**', placeholder: t('重点') },
  { label: t('斜体'), glyph: 'I', before: '*', after: '*', placeholder: t('说明') },
  { label: t('无序列表'), glyph: '•≡', before: '- ', after: '', placeholder: t('列表项') },
  { label: t('有序列表'), glyph: '1≡', before: '1. ', after: '', placeholder: t('列表项') },
  { label: t('引用'), glyph: '❞', before: '> ', after: '', placeholder: t('引用') },
  ...(props.extended
    ? [{ label: t('行内代码'), glyph: '‹/›', before: '`', after: '`', placeholder: t('代码') }]
    : []),
  {
    label: t('代码块'),
    glyph: '{}',
    before: '```cpp\n',
    after: '\n```',
    placeholder: t('代码'),
    block: true,
  },
  { label: t('LaTeX 公式'), glyph: 'ƒx', before: '$', after: '$', placeholder: 'x^2' },
  ...(props.extended
    ? [
        {
          label: t('块级公式'),
          glyph: '∑',
          before: '$$\n',
          after: '\n$$',
          placeholder: 'x^2',
          block: true,
        },
      ]
    : []),
  {
    label: t('链接'),
    icon: 'connection',
    before: '[',
    after: '](https://)',
    placeholder: t('链接文字'),
  },
  ...(props.imageLink
    ? [
        {
          label: t('图片链接'),
          icon: 'picture',
          before: '![',
          after: '](https://)',
          placeholder: t('图片说明'),
        },
      ]
    : []),
  ...(props.extended
    ? [
        {
          label: t('表格'),
          icon: 'problems',
          before: '| ',
          after: ` | ${t('列名')} |\n| --- | --- |\n|   |   |`,
          placeholder: t('列名'),
          block: true,
        },
      ]
    : []),
])
</script>

<template>
  <div class="markdown-toolbar" role="group" :aria-label="label">
    <button
      v-for="tool in tools"
      :key="tool.label"
      type="button"
      :title="tool.label"
      :aria-label="tool.label"
      :disabled="disabled"
      @mousedown.prevent
      @click="emit('format', tool)"
    >
      <UiIcon v-if="tool.icon" :name="tool.icon" />
      <span v-else aria-hidden="true">{{ tool.glyph }}</span>
    </button>
    <slot />
  </div>
</template>

<style scoped>
.markdown-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.15rem;
}
.markdown-toolbar :deep(button) {
  min-width: 1.85rem;
  border: 0;
  border-radius: 5px;
  padding: 0.32rem 0.4rem;
  background: transparent;
  color: var(--secondary-ink);
  font: inherit;
  font-size: 0.85rem;
}
.markdown-toolbar :deep(button:not(:disabled):hover) {
  color: var(--accent-ink);
  background: var(--accent-bg);
}
</style>
