<script setup lang="ts">
import { t } from '../i18n'
import { computed } from 'vue'
import type { components } from '../api/generated/schema'
import { comparisonCaseLabels } from '../lib/submissionReview'

defineProps<{ code: components['schemas']['SubmissionCodeEvidence'] }>()
const kinds = computed(() => ({
  replace: t('修改'),
  insert: t('新增'),
  delete: t('删除'),
}))
const levels = computed(() => ({
  error: t('错误'),
  warning: t('警告'),
  note: t('说明'),
  location: t('诊断位置'),
}))
const controlKeywords = computed(() => ({
  branch_keywords: t('分支'),
  loop_keywords: t('循环'),
  return_keywords: t('返回'),
}))
function lines(start: number, count: number) {
  if (count === 0) return t('第 {0} 行前', start)
  if (count === 1) return t('第 {0} 行', start)
  return t('第 {0}–{1} 行', start, start + count - 1)
}
function changedCaseSummary(cases: components['schemas']['CodeBoundaryChange']['changed_cases']) {
  if (!cases?.length) return comparisonCaseLabels.value.equal
  return cases.map((relation) => comparisonCaseLabels.value[relation]).join('、')
}
</script>

<template>
  <div class="stack code-evidence">
    <h3>{{ t('本人代码证据') }}</h3>
    <p>
      <RouterLink :to="'/submissions/' + code.source.submission_id">{{
        t('打开本次提交')
      }}</RouterLink>
      <span v-if="code.line_count != null" class="small muted">
        {{ t('· 源码 {0} 行', code.line_count) }}</span
      >
    </p>
    <p v-if="!code.source_available" class="small muted">{{ t('当前无法读取该次提交的源码。') }}</p>
    <ul v-if="code.compiler_locations.length">
      <li v-for="item in code.compiler_locations" :key="`${item.line}:${item.column}:${item.kind}`">
        {{ levels[item.kind] }} · {{ t('第 {0} 行', item.line) }}
        {{ item.column ? t('第 {0} 列', item.column) : '' }}
      </li>
    </ul>
    <p v-if="code.diagnostics_truncated" class="small muted">
      {{ t('诊断位置仅展示可核对范围。') }}
    </p>
    <template v-if="code.comparison">
      <p>
        {{ t('对比') }}
        <RouterLink :to="'/submissions/' + code.comparison.earlier.submission_id">{{
          t('前次提交')
        }}</RouterLink>
        <span class="small muted"> {{ t('· 同一题目版本及语言') }}</span>
      </p>
      <ul v-if="code.comparison.regions.length">
        <li
          v-for="region in code.comparison.regions"
          :key="`${region.before_line}:${region.after_line}`"
        >
          {{
            t(
              '{0} · 前次 {1} → 本次 {2}',
              kinds[region.kind],
              lines(region.before_line, region.before_count),
              lines(region.after_line, region.after_count),
            )
          }}
        </li>
      </ul>
      <p v-else class="small muted">{{ t('所比较的行中没有文本变化。') }}</p>
      <section
        v-if="code.comparison.boundary_changes?.length"
        class="code-statistics boundary-changes"
      >
        <h4>{{ t('比较条件改动') }}</h4>
        <p class="small muted">{{ t('按普通有序值分析，用公开样例核对标出的取值关系。') }}</p>
        <ul>
          <li v-for="change in code.comparison.boundary_changes" :key="change.after_line">
            {{ t('前次第 {0} 行', change.before_line) }} <code>{{ change.before_operator }}</code>
            {{ t('→ 本次第 {0} 行', change.after_line) }} <code>{{ change.after_operator }}</code>
            <span class="small muted"> · {{ changedCaseSummary(change.changed_cases) }}</span>
          </li>
        </ul>
      </section>
      <section v-if="code.comparison.control_flow" class="code-statistics control-flow">
        <h4>{{ t('修改区段的关键字计数') }}</h4>
        <dl class="details-list">
          <div v-for="(label, key) in controlKeywords" :key="key">
            <dt>{{ label }}</dt>
            <dd>
              {{ code.comparison.control_flow.before[key] }} →
              {{ code.comparison.control_flow.after[key] }}
            </dd>
          </div>
        </dl>
      </section>
      <p v-if="code.comparison.truncated" class="small muted">
        {{ t('差异超出比较范围，仅展示部分行。') }}
      </p>
    </template>
  </div>
</template>

<style scoped>
.code-evidence {
  border-top: 1px solid var(--line);
  padding-top: 0.75rem;
}
.code-statistics {
  padding: 0.65rem 0.85rem;
  border-radius: var(--el-border-radius-base);
  background: var(--el-fill-color-lighter);
}
.code-statistics h4 {
  margin: 0;
  color: var(--el-text-color-primary);
}
.boundary-changes p {
  margin: 0.35rem 0;
}
ul {
  margin: 0;
  padding-left: 1.25rem;
}
a {
  color: var(--el-color-primary-dark-2);
}
</style>
