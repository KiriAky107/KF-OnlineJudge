<script setup lang="ts">
import { computed } from 'vue'
import { t } from '../i18n'
import { reviewProblemDraft } from '../lib/problemAuthoringReview'
import { encoder } from './problemAuthoring'
import {
  validChecker,
  validFileIO,
  languageNames,
  type CheckerSettings,
  type ProblemLanguage,
} from './problemSettings'

const props = defineProps<{
  title: string
  statement: string
  samples: number
  valid: boolean
  cases: number
  uploading: boolean
  languages: ProblemLanguage[]
  templates: number
  checker: CheckerSettings
  ioMode: string
  input: string
  output: string
  time: number | ''
  memory: number | ''
  changes?: string[]
}>()
const sections = computed(() => reviewProblemDraft(props.statement, []).sections)
const checks = computed(() => {
  const io = validFileIO(props.ioMode, props.input, props.output)
  const checker = validChecker(props.checker)
  return [
    { id: 'basic', label: t('题目标题'), ok: !!props.title.trim() },
    {
      id: 'statement',
      label: t('题面'),
      ok: !!props.statement.trim() && encoder.encode(props.statement).length <= 262144,
    },
    {
      id: 'statement',
      label: t('输入格式') + ' / ' + t('输出格式'),
      ok: sections.value.input && sections.value.output,
      warn: true,
    },
    {
      id: 'statement',
      label: t('公开样例') + ' · ' + props.samples,
      ok: props.valid && props.samples > 0,
      warn: props.valid,
    },
    {
      id: 'tests',
      label: t('隐藏测试数据') + ' · ' + props.cases,
      ok: !props.uploading && props.cases > 0 && props.cases <= 256,
    },
    {
      id: 'judging',
      label: t(
        '语言与模板 {0} · {1} 份模板',
        props.languages.map((l) => languageNames[l]).join(' / '),
        props.templates,
      ),
      ok: props.languages.length > 0,
    },
    {
      id: 'judging',
      label: [
        props.time ? props.time + ' ms' : t('时间限制（ms）'),
        props.memory ? props.memory + ' MiB' : t('内存限制（MiB）'),
      ].join(' · '),
      ok: [props.time, props.memory].every(
        (n, i) => n === '' || (Number.isInteger(n) && n >= 1 && n <= (i ? 2048 : 60000)),
      ),
    },
    {
      id: 'judging',
      label:
        props.checker.mode === 'interactive'
          ? t('当前部署不支持此评测模式。')
          : props.checker.mode === 'standard'
            ? t('标准评测')
            : t('特判（SPJ）') + ' · ' + t('核对源码与限制'),
      ok: checker,
    },
    {
      id: 'judging',
      label: !io
        ? t('文件名须不同，且不能使用路径、保留名或程序扩展名。')
        : props.ioMode === 'file'
          ? props.input + ' → ' + props.output
          : t('标准 IO'),
      ok: io,
    },
  ]
})
function jump(id: string) {
  document.getElementById('author-' + id)?.scrollIntoView({ block: 'center' })
}
</script>
<template>
  <section class="admin-real-panel">
    <h2>{{ t('发布前检查') }}</h2>
    <p v-if="changes">{{ t('相对当前版本的修改') }} · {{ changes.join(' / ') || t('无') }}</p>
    <div class="checks">
      <button
        v-for="item in checks"
        :key="item.label"
        type="button"
        :class="{ blocked: !item.ok && !item.warn }"
        @click="jump(item.id)"
      >
        <b>{{ item.ok ? '✓' : item.warn ? t('提醒') : t('阻止发布') }}</b> {{ item.label }}
      </button>
    </div>
  </section>
</template>
<style scoped>
.checks {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 245px), 1fr));
  gap: 8px;
}
.checks button {
  text-align: start;
  white-space: normal;
  overflow-wrap: anywhere;
}
b {
  margin-inline-end: 6px;
}
.blocked {
  color: var(--danger-ink);
  border-color: currentColor;
}
</style>
