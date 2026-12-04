<script setup lang="ts">
import { t } from '../i18n'
import { languageNames, type ProblemLanguage } from './problemSettings'
const languages = defineModel<ProblemLanguage[]>({ required: true })
const time = defineModel<number | ''>('time', { required: true })
const memory = defineModel<number | ''>('memory', { required: true })
defineProps<{ disabled?: boolean; timePlaceholder?: string; memoryPlaceholder?: string }>()
</script>
<template>
  <section class="admin-real-panel">
    <h2>{{ t('评测配置') }}</h2>
    <div class="admin-fields">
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
    <slot />
  </section>
</template>
