<script setup lang="ts">
import { computed } from 'vue'
import { discussionTagName } from '../api/community'

const props = defineProps<{ tag: string; selected?: boolean }>()
const defaults = new Map([
  ['solution', 'blue'],
  ['help', 'orange'],
  ['suggestion', 'green'],
  ['log', 'purple'],
  ['chat', 'teal'],
])
const palette = ['blue', 'orange', 'green', 'purple', 'teal', 'rose', 'indigo']
const tone = computed(() => {
  const semantic = defaults.get(props.tag)
  if (semantic) return semantic
  let hash = 2166136261
  for (const character of props.tag) {
    hash = Math.imul(hash ^ character.codePointAt(0)!, 16777619)
  }
  return palette[(hash >>> 0) % palette.length]
})
</script>

<template>
  <button type="button" class="discussion-tag" :data-tone="tone" :aria-pressed="selected">
    {{ discussionTagName(tag) }}
  </button>
</template>

<style scoped>
.discussion-tag {
  --tag-color: #2d72d2;
  display: inline-flex;
  align-items: center;
  min-height: 23px;
  padding: 2px 8px;
  border: 1px solid color-mix(in srgb, var(--tag-color) 29%, var(--surface));
  border-radius: 5px;
  background: color-mix(in srgb, var(--tag-color) 13%, var(--surface));
  color: color-mix(in srgb, var(--tag-color) 48%, var(--strong-ink));
  font: inherit;
  font-size: 12px;
  line-height: 1.4;
  text-align: start;
  cursor: pointer;
}
.discussion-tag[data-tone='orange'] {
  --tag-color: #c87619;
}
.discussion-tag[data-tone='green'] {
  --tag-color: #238551;
}
.discussion-tag[data-tone='purple'] {
  --tag-color: #8f398f;
}
.discussion-tag[data-tone='teal'] {
  --tag-color: #008075;
}
.discussion-tag[data-tone='rose'] {
  --tag-color: #c22762;
}
.discussion-tag[data-tone='indigo'] {
  --tag-color: #634dbf;
}
.discussion-tag:hover,
.discussion-tag[aria-pressed='true'] {
  border-color: var(--tag-color);
  background: color-mix(in srgb, var(--tag-color) 21%, var(--surface));
}
.discussion-tag:focus-visible {
  outline: 2px solid var(--tag-color);
  outline-offset: 2px;
}
</style>
