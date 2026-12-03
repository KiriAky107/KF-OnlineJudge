<script setup lang="ts">
import { t } from '../i18n'
import { languageNames, type ProblemLanguage } from './problemSettings'
const languages = defineModel<ProblemLanguage[]>({ required: true })
defineProps<{ disabled?: boolean }>()
</script>
<template>
  <div class="stack">
    <fieldset class="language-options" :disabled="disabled">
      <legend>{{ t('允许的编程语言') }}</legend>
      <label v-for="(name, id) in languageNames" :key="id">
        <input v-model="languages" type="checkbox" :value="id" />{{ name }}
      </label>
    </fieldset>
    <section class="spj-status">
      <h3>Special Judge（SPJ）</h3>
      <p>{{ t('当前使用标准文本比对（逐字节匹配）。SPJ 暂未启用。') }}</p>
      <label>{{ t('自定义检查器') }} <input disabled :placeholder="t('预留配置位')" /></label>
    </section>
  </div>
</template>
