<script setup lang="ts">
import { computed } from 'vue'
import { t } from '../i18n'
import { diffOutput } from '../lib/selfTestOutput'

const props = defineProps<{ expected: string; actual: string; truncated: boolean }>()
const rows = computed(() => diffOutput(props.expected, props.actual))
const changed = computed(() => rows.value.filter((row) => row.changed).length)
const summary = computed(() => {
  if (props.truncated) {
    return t('可见部分有 {0} 处行差异。', changed.value)
  }
  return changed.value ? t('有 {0} 处行差异。', changed.value) : t('输出完全一致。')
})
function alignScroll(event: Event) {
  const source = event.currentTarget as HTMLElement
  const columns = source.closest('.diff-columns')
  if (!columns || getComputedStyle(columns).gridTemplateColumns.split(' ').length < 2) return
  for (const target of columns.querySelectorAll<HTMLElement>('.diff-scroll')) {
    if (target !== source) target.scrollTop = source.scrollTop
  }
}
const sides = { expected: 'Expected Output', actual: 'Actual Output' } as const
</script>

<template>
  <section class="output-diff" :aria-label="t('输出对比')">
    <p class="diff-summary">{{ summary }}</p>
    <div class="diff-columns">
      <section v-for="(label, side) in sides" :key="side" class="diff-column" :aria-label="label">
        <h4 lang="en">{{ label }}</h4>
        <div class="diff-scroll" tabindex="0" :aria-label="label" @scroll="alignScroll">
          <div class="diff-lines">
            <div
              v-for="(row, index) in rows"
              :key="index"
              class="diff-line"
              :class="{ changed: row.changed, missing: !row[side] }"
            >
              <span class="line-number" aria-hidden="true">{{ row[side]?.number }}</span>
              <code v-if="row[side]" class="line-content"
                ><span
                  v-for="(segment, position) in row[side].segments"
                  :key="position"
                  :class="{
                    'diff-change': segment.changed,
                    'diff-gap': segment.changed && !segment.text,
                  }"
                  v-text="segment.text" /><span
                  v-if="row[side].lineEndingChanged"
                  class="diff-change diff-gap"
                  :title="t('换行格式不同')"
              /></code>
              <code v-else class="line-content"
                ><span class="diff-change diff-gap" :title="t('此处缺少一行')"
              /></code>
            </div>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.output-diff {
  --diff-line-bg: color-mix(in srgb, var(--danger-ink) 13%, var(--surface));
  --diff-fragment-bg: color-mix(in srgb, var(--danger-ink) 38%, var(--surface));
  min-width: 0;
  container-type: inline-size;
}
.diff-summary {
  margin: 0 0 0.45rem;
  color: var(--secondary-ink);
  font-size: 0.8125rem;
}
.diff-columns {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.65rem;
}
.diff-column {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface-soft);
}
.diff-column h4 {
  margin: 0;
  padding: 0.45rem 0.65rem;
  border-bottom: 1px solid var(--line);
  font-size: 0.8125rem;
}
.diff-scroll {
  max-height: 16rem;
  overflow: auto;
}
.diff-lines {
  min-width: 100%;
  width: max-content;
}
.diff-line {
  display: grid;
  grid-template-columns: 4ch minmax(0, 1fr);
  min-height: 1.65em;
  font: 0.875rem / 1.65 var(--judge-sample-font, ui-monospace, monospace);
}
.diff-line.changed {
  background: var(--diff-line-bg);
}
.diff-line.missing {
  background: color-mix(in srgb, var(--danger-ink) 8%, var(--surface));
}
.line-number {
  padding-inline-end: 0.65ch;
  border-inline-end: 1px solid var(--line);
  color: var(--muted);
  text-align: end;
  user-select: none;
}
.line-content {
  padding-inline: 0.8ch;
  font: inherit;
  white-space: pre;
}
.diff-change {
  background: var(--diff-fragment-bg);
  border-radius: 2px;
}
.diff-gap {
  display: inline-block;
  width: 1ch;
  height: 1em;
  vertical-align: -0.14em;
}
@container (max-width: 28rem) {
  .diff-columns {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
