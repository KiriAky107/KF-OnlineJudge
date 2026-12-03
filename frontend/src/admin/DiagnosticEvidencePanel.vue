<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { onBeforeUnmount, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, errorText, unwrap } from '../api/transport'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import UiIcon from '../components/UiIcon.vue'
import { displayTime } from '../lib/presentation'
import { diagnosticMethods } from './presentation'

const owner = ref('')
const requestId = ref('')
const evidence = ref<components['schemas']['DiagnosticExecutionEvidence']>()
const busy = ref(false)
const error = useFeedback()
const controller = new AbortController()
const uuid = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
function clear() {
  error.value = ''
  evidence.value = undefined
}
async function lookup() {
  clear()
  busy.value = true
  try {
    evidence.value = unwrap(
      await api.GET('/api/v1/admin/learning/diagnostics/{owner_id}/{request_id}', {
        params: { path: { owner_id: owner.value, request_id: requestId.value } },
        signal: controller.signal,
      }),
    )
  } catch (cause) {
    if (!controller.signal.aborted)
      error.value = () =>
        cause instanceof ApiError && cause.status === 404
          ? t('此账号和请求没有已结束的诊断记录。')
          : errorText(cause)
  } finally {
    busy.value = false
  }
}
onBeforeUnmount(() => controller.abort())
</script>
<template>
  <section class="admin-real-panel evidence-panel" :aria-label="t('单次诊断取证')">
    <h2><UiIcon name="search" /> {{ t('单次诊断取证') }}</h2>
    <form @submit.prevent="lookup" @input="clear">
      <label
        >{{ t('账号 ID')
        }}<input
          v-model.trim="owner"
          required
          :pattern="uuid"
          :placeholder="t('账号 UUID')"
          :disabled="busy"
      /></label>
      <label
        >{{ t('请求 ID')
        }}<input
          v-model.trim="requestId"
          required
          :pattern="uuid"
          :placeholder="t('诊断请求 UUID')"
          :disabled="busy"
      /></label>
      <button class="admin-primary" :disabled="busy">
        {{ busy ? t('正在查询…') : t('查询取证') }}
      </button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <article v-if="evidence">
      <h3>
        {{ diagnosticMethods[evidence.method] }}
        <span class="admin-status" :class="{ 'is-positive': evidence.state === 'observed' }">{{
          evidence.state === 'observed' ? t('已观测') : t('执行失败')
        }}</span>
      </h3>
      <dl>
        <dt>{{ t('执行结果') }}</dt>
        <dd v-if="typeof evidence.result === 'string'">{{ evidence.result }}</dd>
        <dd v-else-if="'o2' in evidence.result">
          O2 · {{ evidence.result.o2
          }}<template v-if="evidence.result.o0"> ／ O0 · {{ evidence.result.o0 }}</template>
        </dd>
        <dd v-else>
          {{ evidence.result.verdict
          }}<template v-if="evidence.result.finding">
            {{
              t(
                '· {0}（第 {1} 行，第 {2} 列）',
                evidence.result.finding.category,
                evidence.result.finding.line,
                evidence.result.finding.column,
              )
            }}</template
          >
        </dd>
        <dt>{{ t('领取至结束') }}</dt>
        <dd>
          {{
            evidence.claim_to_finish_ms === null ? t('未记录') : evidence.claim_to_finish_ms + ' ms'
          }}
        </dd>
        <dt>{{ t('运行工具') }}</dt>
        <dd>{{ evidence.execution_profile?.tool ?? t('未记录') }}</dd>
        <dt>{{ t('沙箱时限') }}</dt>
        <dd>
          {{
            evidence.execution_profile
              ? evidence.execution_profile.sandbox_wall_budget_us / 1000 + ' ms'
              : t('未记录')
          }}
        </dd>
      </dl>
      <details>
        <DisclosureHeading icon="document">{{ t('标识、配置与复盘记录') }}</DisclosureHeading>
        <dl>
          <dt>{{ t('请求 ID') }}</dt>
          <dd>{{ evidence.request_id }}</dd>
          <dt>{{ t('提交 ID') }}</dt>
          <dd>{{ evidence.submission_id }}</dd>
          <dt>{{ t('题目版本') }}</dt>
          <dd>{{ evidence.problem_version_id }}</dd>
          <template v-if="evidence.sample_ordinal !== null"
            ><dt>{{ t('公开样例') }}</dt>
            <dd>{{ t('样例 {0}', evidence.sample_ordinal + 1) }}</dd></template
          >
          <template v-if="evidence.batch_manifest_sha256"
            ><dt>{{ t('批次摘要') }}</dt>
            <dd>{{ evidence.batch_manifest_sha256 }}</dd></template
          >
          <dt>{{ t('领取时间') }}</dt>
          <dd>
            {{
              evidence.execution_started_at
                ? displayTime(evidence.execution_started_at)
                : t('未记录')
            }}
          </dd>
          <dt>{{ t('结束时间') }}</dt>
          <dd>{{ displayTime(evidence.finished_at) }}</dd>
          <template v-if="evidence.execution_profile">
            <dt>{{ t('执行配置摘要') }}</dt>
            <dd>{{ evidence.execution_profile.configuration_sha256 }}</dd>
            <dt>{{ t('工厂配置摘要') }}</dt>
            <dd>{{ evidence.execution_profile.factory_config_sha256 }}</dd>
            <dt>{{ t('准入配置摘要') }}</dt>
            <dd>{{ evidence.execution_profile.admission_sha256 }}</dd>
          </template>
          <template v-if="evidence.review_context">
            <dt>{{ t('复盘运行') }}</dt>
            <dd>{{ evidence.review_context.run_id }}</dd>
            <dt>{{ t('技能版本') }}</dt>
            <dd>{{ evidence.review_context.skill_version_id }}</dd>
            <dt>{{ t('复盘配置摘要') }}</dt>
            <dd>{{ evidence.review_context.configuration_sha256 }}</dd>
          </template>
          <template v-else
            ><dt>{{ t('关联复盘') }}</dt>
            <dd>{{ t('无关联记录') }}</dd></template
          >
        </dl>
      </details>
    </article>
  </section>
</template>
<style scoped>
.evidence-panel {
  justify-items: stretch;
}
form {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 12px;
}
form label {
  display: grid;
  gap: 4px;
  flex: 1 1 17rem;
}
article {
  border-top: 1px solid var(--line);
  padding-top: 12px;
}
dl {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 4px 16px;
  margin: 10px 0;
  font-size: 13px;
}
dt {
  color: var(--muted);
}
dd {
  margin: 0;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}
</style>
