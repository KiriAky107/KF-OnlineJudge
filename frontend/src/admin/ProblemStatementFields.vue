<script setup lang="ts">
import { computed, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import { t } from '../i18n'
import StatementMarkdown from '../components/StatementMarkdown.vue'
import StatementAuthor from './StatementAuthor.vue'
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

function setField(index: number, event: Event) {
  fields.value[index] = (event.target as HTMLTextAreaElement).value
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
    <div class="statement-columns">
      <div class="statement-edit">
        <StatementAuthor v-if="raw" v-model="statement" publishing external-preview />
        <template v-else>
          <label v-for="(heading, index) in headings" :key="heading">
            {{ t(heading) }}
            <textarea
              :value="fields[index]"
              :rows="index === 0 ? 5 : 2"
              spellcheck="false"
              :placeholder="index === 0 ? t('支持 Markdown 和 KaTeX，如 $a + b$') : undefined"
              :disabled="props.disabled"
              @input="setField(index, $event)"
            />
          </label>
          <span class="admin-muted">{{ (size / 1024).toFixed(1) }} / 256 KiB</span>
        </template>
        <div class="panel-title">
          <h3>{{ t('公开样例') }}</h3>
          <button
            type="button"
            :disabled="props.disabled || editableSamples.length >= 10"
            @click="addSample"
          >
            {{ t('添加样例') }}
          </button>
        </div>
        <div v-for="(sample, index) in editableSamples" :key="sample.key" class="sample-entry">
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
        </div>
        <p v-if="sampleError" class="admin-feedback" role="alert">{{ sampleError }}</p>
      </div>
      <aside class="statement-preview" :aria-label="t('题面预览')">
        <h3>{{ t('题面预览') }}</h3>
        <StatementMarkdown v-if="statement.trim()" :source="statement" />
        <p v-else class="admin-muted">{{ t('填写题面后在此预览。') }}</p>
        <div v-for="(sample, index) in editableSamples" :key="sample.key" class="sample-pair">
          <div v-for="side in sampleSides" :key="side">
            <h4>
              {{ side === 'input' ? t('样例输入 {0}', index + 1) : t('样例输出 {0}', index + 1) }}
            </h4>
            <pre>{{ sample[side] ?? t('二进制数据') }}</pre>
          </div>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.statement-columns {
  display: grid;
  width: 100%;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-items: start;
  gap: 1.25rem;
}
.statement-edit,
.sample-entry {
  display: grid;
  gap: 0.75rem;
  min-width: 0;
}
.statement-edit label {
  display: grid;
  align-items: start;
  gap: 0.4rem;
}
.sample-entry {
  padding-block: 0.7rem;
  border-top: 1px solid var(--line);
}
.statement-edit textarea {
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
.sample-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.7rem;
}
.statement-preview {
  min-width: 0;
  padding: 1rem 1.15rem;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface-soft);
}
.statement-preview h3 {
  padding-block-end: 0.65rem;
  border-bottom: 1px solid var(--line);
  color: var(--accent-ink);
}
.statement-preview h4 {
  margin: 0.75rem 0 0.3rem;
}
.statement-preview pre {
  margin: 0;
  padding: 0.55rem;
  min-height: 2rem;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
@media (max-width: 850px) {
  .statement-columns {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
