<script setup lang="ts">
import { t } from '../i18n'
import { computed, defineAsyncComponent, ref, watch, onMounted } from 'vue'
import { api } from '../api/client'
import { unwrap } from '../api/transport'
import {
  checkerLimitIssue,
  checkerSourceIssue,
  extraFile,
  languageNames,
  type CheckerSettings,
  type ProblemExtras,
  type ProblemLanguage,
} from './problemSettings'
import { editorLanguages } from '../composables/judgingLanguage'
import type { components } from '../api/generated/schema'
import EditorSkeleton from '../components/EditorSkeleton.vue'
import { useSiteTheme } from '../composables/useSiteTheme'
import { editorThemePresets } from '../lib/editorHighlighting'

const CodeEditor = defineAsyncComponent({
  loader: () => import('../components/CodeEditor.vue'),
  loadingComponent: EditorSkeleton,
  delay: 0,
})
const { theme } = useSiteTheme()
const checker = defineModel<CheckerSettings>('checker', { required: true })
const policy = ref<CheckerSettings['policy']>()
onMounted(async () => {
  try {
    policy.value = unwrap(await api.GET('/api/v1/admin/problem-checker-policy'))
  } catch {
    policy.value = null
  }
})
watch([checker, policy], () => {
  checker.value.policy = policy.value
  if (policy.value && checker.value.mode === 'standard') {
    checker.value.time = policy.value.default_time_ms
    checker.value.memory = policy.value.default_memory_mb
  }
})
const sources = new Map<CheckerSettings['mode'], string>()
watch(checker, () => sources.clear())

function changeMode(event: Event) {
  const mode = (event.target as HTMLSelectElement).value as CheckerSettings['mode']
  sources.set(checker.value.mode, checker.value.source)
  checker.value.mode = mode
  checker.value.source = sources.get(mode) ?? ''
}
const extras = defineModel<ProblemExtras>('extras', { required: true })
const judgeProgram = computed(() =>
  checker.value.mode === 'interactive' ? 'Interactor' : 'Checker',
)
const sourceChecked = ref(false)
const sourceIssue = computed(
  () =>
    checkerSourceIssue(checker.value.source) ??
    (/\bmain\s*\([^;{}]*\)\s*(?:->\s*int\s*)?\{/.test(checker.value.source)
      ? undefined
      : '未找到常见的 main(...) 定义，请确认程序入口。'),
)
watch([() => checker.value.mode, () => checker.value.source], () => {
  sourceChecked.value = false
})
const fileGroups = [
  { enabled: 'userEnabled', files: 'userFiles', title: () => t('选手程序') },
  { enabled: 'judgeEnabled', files: 'judgeFiles', title: () => t('特殊或交互程序') },
] as const

function toggleTemplate(language: ProblemLanguage, event: Event) {
  if ((event.target as HTMLInputElement).checked) extras.value.templates[language] = ''
  else delete extras.value.templates[language]
}
const languages = defineModel<ProblemLanguage[]>({ required: true })
const time = defineModel<number | ''>('time', { required: true })
const memory = defineModel<number | ''>('memory', { required: true })
const ioMode = defineModel<NonNullable<components['schemas']['CreateProblem']['io_mode']>>(
  'ioMode',
  {
    required: true,
  },
)
const inputFile = defineModel<string>('inputFile', { required: true })
const outputFile = defineModel<string>('outputFile', { required: true })
defineProps<{ disabled?: boolean; timePlaceholder?: string; memoryPlaceholder?: string }>()
watch(
  () => checker.value.mode,
  (mode) => {
    if (mode === 'interactive') ioMode.value = 'stdio'
  },
)

function insertTemplate() {
  if (checker.value.mode === 'interactive') {
    checker.value.source = `#include "testlib.h"

int main(int argc, char* argv[]) {
    registerInteraction(argc, argv);
    const int target = inf.readInt(1, 100);
    std::cout << "Guess an integer from 1 to 100" << std::endl;
    const int guess = ouf.readInt(1, 100);
    tout << guess << std::endl;
    if (guess != target)
        quitf(_wa, "Incorrect guess");
    quitf(_ok, "Correct guess");
}
`
    return
  }
  checker.value.source = `#include "testlib.h"
#include <cmath>

int main(int argc, char* argv[]) {
    registerTestlibCmd(argc, argv);
    const double expected = ans.readDouble();
    const double actual = ouf.readDouble();
    if (std::abs(actual - expected) > 1e-6 * std::max(1.0, std::abs(expected)))
        quitf(_wa, "Outside the accepted tolerance");
    quitf(_ok, "Within the accepted tolerance");
}
`
}
</script>
<template>
  <section class="admin-real-panel">
    <h2>{{ t('评测配置') }}</h2>
    <div class="admin-fields">
      <label>
        {{ t('评测模式') }}
        <select :value="checker.mode" :disabled="disabled" @change="changeMode">
          <option value="standard">{{ t('标准评测') }}</option>
          <option value="spj" :disabled="!policy">{{ t('特判（SPJ）') }}</option>
          <option value="interactive" disabled>{{ t('交互判题（Interactive）') }}</option>
        </select>
      </label>
      <label
        >{{ t('时间限制（ms）')
        }}<input
          v-model.number="time"
          type="number"
          min="1"
          max="60000"
          step="1"
          :placeholder="timePlaceholder ?? t('节点默认值')"
          :disabled="disabled"
      /></label>
      <label>
        {{ t('IO 模式') }}
        <select
          v-model="ioMode"
          :aria-label="t('IO 模式')"
          :disabled="disabled || checker.mode === 'interactive'"
        >
          <option value="stdio">{{ t('标准 IO') }}</option>
          <option value="file">{{ t('文件 IO') }}</option>
        </select>
      </label>
      <template v-if="ioMode === 'file'">
        <label>
          {{ t('输入文件名') }}
          <input
            v-model="inputFile"
            required
            maxlength="64"
            pattern="[A-Za-z0-9._\-]{1,64}"
            placeholder="example.in"
            :disabled="disabled"
          />
        </label>
        <label>
          {{ t('输出文件名') }}
          <input
            v-model="outputFile"
            required
            maxlength="64"
            pattern="[A-Za-z0-9._\-]{1,64}"
            placeholder="example.out"
            :disabled="disabled"
          />
        </label>
      </template>
      <label
        >{{ t('内存限制（MB）')
        }}<input
          v-model.number="memory"
          type="number"
          min="1"
          max="2048"
          step="1"
          :placeholder="memoryPlaceholder ?? t('节点默认值')"
          :disabled="disabled"
      /></label>
    </div>
    <fieldset class="language-options" :disabled="disabled">
      <legend>{{ t('允许的编程语言') }}</legend>
      <label v-for="(name, id) in languageNames" :key="id">
        <input v-model="languages" type="checkbox" :value="id" />{{ name }}
      </label>
    </fieldset>
    <p v-if="checker.mode === 'interactive'" class="admin-muted" role="status">
      {{ t('交互器通过标准 IO 与选手程序通信。') }}
    </p>
    <div v-if="checker.mode !== 'standard'" class="checker-settings">
      <p v-if="policy" class="admin-muted">
        500–{{ policy.max_time_ms }} ms · 64–{{ policy.max_memory_mb }} MiB
      </p>
      <p v-if="checkerLimitIssue(checker)" role="alert">{{ t(checkerLimitIssue(checker)!) }}</p>
      <div class="checker-toolbar">
        <h3>{{ t('{0} 源码（C++20）', judgeProgram) }}</h3>
        <button
          type="button"
          :disabled="disabled || !!checker.source.trim()"
          @click="insertTemplate"
        >
          {{ t('插入 testlib.h 模板') }}
        </button>
      </div>
      <div class="checker-editor">
        <CodeEditor
          v-model="checker.source"
          language="cpp"
          :font-size="14"
          :theme="editorThemePresets['github-classic'][theme]"
          :aria-label="t('{0} 源码（C++20）', judgeProgram)"
          :read-only="disabled"
        />
      </div>
      <div class="checker-check">
        <div class="checker-check-action">
          <button type="button" :disabled="disabled" @click="sourceChecked = true">
            {{ t('检查源码结构') }}
          </button>
          <span class="admin-muted">{{
            t('仅在浏览器检查源码，实际编译和判定由判题机执行。')
          }}</span>
        </div>
        <p v-if="sourceChecked" class="checker-check-result" role="status">
          {{ t(sourceIssue ?? '源码通过基本结构检查。') }}
        </p>
        <p class="admin-muted">
          {{
            checker.mode === 'spj'
              ? t('发布后可在前台自测选手程序的输出。请通过正式提交验证 Checker。')
              : t('发布后可用在线自测验证交互器并查看通信记录。')
          }}
        </p>
      </div>
      <div class="admin-fields">
        <label>
          {{ t('OI 部分分单位（退出码 7）') }}
          <select v-model="checker.scoreUnit" :disabled="disabled">
            <option disabled value="">{{ t('请选择') }}</option>
            <option value="ratio">{{ t('比例制（0 到 1）') }}</option>
            <option value="percent">{{ t('百分制（0 到 100）') }}</option>
          </select>
        </label>
        <label>
          {{ t('{0} 时间限制（ms）', judgeProgram) }}
          <input
            v-model.number="checker.time"
            type="number"
            min="500"
            :max="policy?.max_time_ms"
            step="1"
            :placeholder="String(policy?.default_time_ms ?? '')"
            :disabled="disabled"
          />
        </label>
        <label>
          {{ t('{0} 内存限制（MiB）', judgeProgram) }}
          <input
            v-model.number="checker.memory"
            type="number"
            min="64"
            :max="policy?.max_memory_mb"
            step="1"
            :placeholder="String(policy?.default_memory_mb ?? '')"
            :disabled="disabled"
          />
        </label>
      </div>
    </div>
    <fieldset class="language-options" :disabled="disabled">
      <legend>{{ t('评测数据') }}</legend>
      <label
        ><input v-model="extras.mode" name="judge-case-mode" type="radio" value="all" />{{
          t('默认（全部评测）')
        }}</label
      >
      <label
        ><input v-model="extras.mode" name="judge-case-mode" type="radio" value="fail_fast" />{{
          t('遇错止评（顺序评测）')
        }}</label
      >
    </fieldset>
    <fieldset class="language-options" :disabled="disabled">
      <legend>{{ t('评测额外文件') }}</legend>
      <label v-for="group in fileGroups" :key="group.files">
        <input v-model="extras[group.enabled]" type="checkbox" />{{ group.title() }}
      </label>
    </fieldset>
    <section v-for="group in fileGroups" :key="group.files" class="extra-group">
      <template v-if="extras[group.enabled]">
        <p v-if="policy" class="admin-muted">
          500–{{ policy.max_time_ms }} ms · 64–{{ policy.max_memory_mb }} MiB
        </p>
        <p v-if="checkerLimitIssue(checker)" role="alert">{{ t(checkerLimitIssue(checker)!) }}</p>
        <div class="checker-toolbar">
          <h3>{{ group.title() }}</h3>
          <button
            type="button"
            :disabled="disabled || extras[group.files].length >= 16"
            @click="extras[group.files].push(extraFile())"
          >
            {{ t('添加文件') }}
          </button>
        </div>
        <div v-for="(file, index) in extras[group.files]" :key="file.id" class="extra-file">
          <label
            >{{ t('文件名') }}
            <input
              v-model="file.name"
              required
              maxlength="64"
              pattern="[A-Za-z0-9_][A-Za-z0-9._\-]{0,63}"
              :disabled="disabled"
            />
          </label>
          <button type="button" :disabled="disabled" @click="extras[group.files].splice(index, 1)">
            {{ t('删除文件') }}
          </button>
          <label class="extra-content"
            >{{ t('文件内容') }}
            <textarea v-model="file.content" rows="3" maxlength="32768" :disabled="disabled" />
          </label>
        </div>
      </template>
    </section>
    <fieldset class="language-options" :disabled="disabled">
      <legend>{{ t('代码模板') }}</legend>
      <label v-for="(name, id) in languageNames" :key="id">
        <input
          type="checkbox"
          :checked="id in extras.templates"
          @change="toggleTemplate(id, $event)"
        />{{ name }}
      </label>
    </fieldset>
    <template v-for="(name, id) in languageNames" :key="id">
      <div v-if="id in extras.templates" class="checker-settings">
        <p v-if="policy" class="admin-muted">
          500–{{ policy.max_time_ms }} ms · 64–{{ policy.max_memory_mb }} MiB
        </p>
        <p v-if="checkerLimitIssue(checker)" role="alert">{{ t(checkerLimitIssue(checker)!) }}</p>
        <div class="checker-toolbar">
          <h3>{{ name }}</h3>
        </div>
        <div class="checker-editor template-editor">
          <CodeEditor
            :model-value="extras.templates[id] ?? ''"
            :language="editorLanguages[id]"
            :font-size="14"
            :theme="editorThemePresets['github-classic'][theme]"
            :aria-label="t('{0} 代码模板', name)"
            :read-only="disabled"
            @update:model-value="extras.templates[id] = $event"
          />
        </div>
      </div>
    </template>
    <slot />
  </section>
</template>

<style scoped>
.checker-settings {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  justify-self: stretch;
  gap: 12px;
}
.checker-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.checker-toolbar h3 {
  margin: 0;
  font-size: 1rem;
}
.checker-editor {
  height: 296px;
  overflow: hidden;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
}
.checker-check {
  display: grid;
  gap: 6px;
  font-size: 0.875rem;
}
.checker-check-action {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.checker-check p {
  margin: 0;
}
.checker-check-result {
  font-weight: 600;
}
.extra-group:empty {
  display: none;
}
.extra-group {
  display: grid;
  gap: 8px;
}
.extra-file {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 8px;
  align-items: end;
}
.extra-file label {
  display: grid;
  gap: 4px;
}
.extra-content {
  grid-column: 1 / -1;
}
.extra-content textarea {
  font-family: monospace;
}
.template-editor {
  height: 200px;
}
</style>
