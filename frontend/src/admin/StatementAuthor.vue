<script setup lang="ts">
import { computed, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import { t } from '../i18n'
import PreservedText from '../components/PreservedText.vue'
import MarkdownSplitEditor from '../components/MarkdownSplitEditor.vue'
import StatementFileAuthor from './StatementFileAuthor.vue'
import { decodeAuthoringSample } from '../lib/problemAuthoringReview'
import { encodeSample, encoder, type PublicSample } from './problemAuthoring'

const props = defineProps<{ disabled?: boolean }>()
const statement = defineModel<string>('statement', { required: true })
const samples = defineModel<PublicSample[]>('samples', { required: true })
const valid = defineModel<boolean>('valid', { required: true })
const headings = ['题目描述', '输入格式', '输出格式', '数据范围与提示'] as const
const blank = () => headings.map(() => '')
const markdown = new MarkdownIt('commonmark')

function compose(fields: string[]) {
  return fields
    .flatMap((field, index) => (field.trim() ? [`## ${headings[index]}\n\n${field}`] : []))
    .join('\n\n')
}

function split(source: string) {
  if (!source) return blank()
  const lines = source.split('\n')
  const fields = blank()
  const markers = markdown.parse(source, {}).flatMap((token) => {
    if (token.type !== 'heading_open' || token.tag !== 'h2' || token.level !== 0 || !token.map) {
      return []
    }
    const line = token.map[0]
    const field = headings.findIndex((heading) => lines[line] === `## ${heading}`)
    return field === -1 ? [] : [{ line, field }]
  })
  for (const [index, marker] of markers.entries()) {
    const end = markers[index + 1]?.line ?? lines.length
    fields[marker.field] = lines
      .slice(marker.line + 2, end - (end < lines.length ? 1 : 0))
      .join('\n')
  }
  // Round-trip before enabling the section editor for existing Markdown.
  return compose(fields) === source ? fields : undefined
}

const initial = split(statement.value)
const raw = ref(!initial)
const fields = ref(initial ?? blank())
const sampleError = ref('')
const size = computed(() => encoder.encode(statement.value).length)
const sampleSides = ['input', 'output'] as const
const sampleLabels = { input: '样例输入', output: '样例输出' } as const
const sampleKey = ref(0)
const editableSamples = ref(
  samples.value.map(({ input, output }) => ({
    key: sampleKey.value++,
    input: decodeAuthoringSample(input),
    output: decodeAuthoringSample(output),
    encoded: { input, output },
  })),
)

function setField(index: number, value: string) {
  fields.value[index] = value
  statement.value = compose(fields.value)
}

function useSections() {
  fields.value = split(statement.value) ?? [statement.value, '', '', '']
  statement.value = compose(fields.value)
  raw.value = false
}

function syncSamples() {
  try {
    samples.value = editableSamples.value.map((sample) => ({
      encoding: 'base64',
      input: sample.input === null ? sample.encoded.input : encodeSample(sample.input),
      output: sample.output === null ? sample.encoded.output : encodeSample(sample.output),
    }))
    sampleError.value = ''
    valid.value = true
  } catch (cause) {
    sampleError.value = (cause as Error).message
    valid.value = false
  }
}

function addSample() {
  editableSamples.value.push({
    key: sampleKey.value++,
    input: '',
    output: '',
    encoded: { input: '', output: '' },
  })
  syncSamples()
}

function removeSample(index: number) {
  editableSamples.value.splice(index, 1)
  syncSamples()
}
</script>

<template>
  <section class="admin-real-panel statement-fields">
    <div class="panel-title">
      <h2>{{ t('题面与样例') }}</h2>
      <button v-if="raw" type="button" :disabled="props.disabled" @click="useSections">
        {{ t('分段编辑') }}
      </button>
      <button v-else type="button" :disabled="props.disabled" @click="raw = true">
        {{ t('编辑 Markdown 原文') }}
      </button>
    </div>
    <StatementFileAuthor v-if="raw" v-model="statement" :disabled="props.disabled" publishing />
    <div v-else class="statement-sections">
      <MarkdownSplitEditor
        v-for="(heading, index) in headings"
        :key="heading"
        :model-value="fields[index] ?? ''"
        :label="t(heading)"
        :tall="index === 0"
        :placeholder="index === 0 ? t('支持 Markdown 和 KaTeX，如 $a + b$') : undefined"
        :disabled="props.disabled"
        @update:model-value="setField(index, $event)"
      />
      <span class="admin-muted">{{ (size / 1024).toFixed(1) }} / 256 KiB</span>
    </div>
    <div class="panel-title samples-title">
      <h3>{{ t('公开样例') }}</h3>
      <button
        type="button"
        :disabled="props.disabled || editableSamples.length >= 10"
        @click="addSample"
      >
        {{ t('添加样例') }}
      </button>
    </div>
    <section v-for="(sample, index) in editableSamples" :key="sample.key" class="sample-entry">
      <div class="panel-title">
        <strong>{{ t('样例 {0}', index + 1) }}</strong>
        <button type="button" :disabled="props.disabled" @click="removeSample(index)">
          {{ t('移除此样例') }}
        </button>
      </div>
      <div class="sample-pair">
        <label v-for="side in sampleSides" :key="side">
          {{ t(sampleLabels[side]) }}
          <textarea
            v-model="sample[side]"
            spellcheck="false"
            :readonly="sample[side] === null"
            :placeholder="sample[side] === null ? t('二进制数据') : undefined"
            :disabled="props.disabled"
            rows="2"
            @input="syncSamples"
          />
        </label>
      </div>
      <details class="sample-preview">
        <summary>{{ t('样例预览') }}</summary>
        <div class="sample-pair">
          <div v-for="side in sampleSides" :key="side">
            <div>{{ t(sampleLabels[side]) }}</div>
            <PreservedText
              v-if="sample[side] !== null"
              class="sample-block"
              :text="sample[side]"
              tabindex="0"
            />
            <p v-else class="admin-muted">{{ t('二进制数据') }}</p>
          </div>
        </div>
      </details>
    </section>
    <p v-if="sampleError" class="admin-feedback" role="alert">{{ sampleError }}</p>
  </section>
</template>

<style scoped>
.statement-fields,
.statement-sections {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 1rem;
  min-width: 0;
}
.statement-fields {
  justify-items: stretch;
}
.statement-fields .panel-title {
  flex-wrap: wrap;
  gap: 0.5rem 1rem;
  margin: 0;
}
.samples-title {
  padding-block-start: 0.35rem;
}
.sample-entry {
  display: grid;
  gap: 0.75rem;
  min-width: 0;
  padding: 0.8rem 1rem;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--surface-soft);
}
.sample-pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
  gap: 0.75rem;
}
.sample-pair label {
  display: grid;
  gap: 0.35rem;
  min-width: 0;
}
.sample-preview summary {
  cursor: pointer;
}
.sample-preview .sample-block {
  max-height: 12rem;
  overflow: auto;
  margin: 0.35rem 0 0;
}
.sample-pair textarea {
  width: 100%;
  min-width: 0;
  padding: 0.6rem;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--surface);
  color: var(--body-ink);
  resize: vertical;
  font-family: monospace;
}
</style>
