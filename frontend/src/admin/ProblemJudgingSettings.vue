<script setup lang="ts">
import { t } from '../i18n'
import { defineAsyncComponent, watch } from 'vue'
import { languageNames, type CheckerSettings, type ProblemLanguage } from './problemSettings'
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
        <select v-model="checker.mode" :disabled="disabled">
          <option value="standard">{{ t('标准评测') }}</option>
          <option value="spj">{{ t('特判（SPJ）') }}</option>
          <option value="interactive">{{ t('交互评测') }}</option>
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
      {{ t('交互题需要标准 IO，交互评测尚未开放。') }}
    </p>
    <div v-if="checker.mode !== 'standard'" class="checker-settings">
      <div class="checker-toolbar">
        <h3>{{ t('Checker 源码（C++20）') }}</h3>
        <button
          type="button"
          :disabled="disabled || checker.mode === 'interactive' || !!checker.source.trim()"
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
          :aria-label="t('Checker 源码（C++20）')"
          :read-only="disabled"
        />
      </div>
      <div class="admin-fields">
        <label>
          {{ t('Checker 时间限制（ms）') }}
          <input
            v-model.number="checker.time"
            type="number"
            min="500"
            max="20000"
            step="1"
            placeholder="5000"
            :disabled="disabled"
          />
        </label>
        <label>
          {{ t('Checker 内存限制（MiB）') }}
          <input
            v-model.number="checker.memory"
            type="number"
            min="64"
            max="1024"
            step="1"
            placeholder="256"
            :disabled="disabled"
          />
        </label>
      </div>
    </div>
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
</style>
