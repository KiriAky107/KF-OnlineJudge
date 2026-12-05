<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import AdminMcpServers from './AdminMcpServers.vue'

type Settings = components['schemas']['AgentSettings']
const descriptions = {
  problem_detail: '读取公开题面与资源限制',
  problem_samples: '读取公开样例输入输出',
  latest_submissions: '查找本人最近提交',
  submission_detail: '读取本人提交详情与授权证据',
  problem_note: '读取本人题目笔记',
  training_progress: '读取本人题单进度与未完成题目',
  recent_practice: '读取本人近期练习概览',
  problem: '读取复盘对应版本的公开题面',
  evaluations: '读取本人复盘的评测统计',
  code: '读取本人提交的代码变更摘要',
  batch_diagnostics: '读取本人复盘的诊断选项与历史回执',
} as const
type ToolName = keyof typeof descriptions
const publicTools: ToolName[] = ['problem_detail', 'problem_samples', 'problem']
const endpoint = '/api/v1/admin/settings/agent'
const draft = ref<Settings>()
const busy = ref(false)
const error = useFeedback()
const status = useFeedback()
const controller = new AbortController()
const { signal } = controller
const tools = computed(() =>
  (Object.keys(descriptions) as ToolName[]).flatMap((name) => {
    const policy = draft.value?.builtin_tools[name]
    return policy ? [{ name, policy }] : []
  }),
)

async function load() {
  busy.value = true
  error.value = ''
  try {
    draft.value = unwrap(await api.GET(endpoint, { signal }))
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}

async function save(body: Settings) {
  busy.value = true
  error.value = status.value = ''
  try {
    draft.value = unwrap(await api.PUT(endpoint, { body, headers: csrfHeaders(), signal }))
    status.value = () => t('Agent 与内置工具策略已保存。')
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <div class="agent-settings">
    <form v-if="draft" class="agent-settings" @submit.prevent="save(draft)">
      <section class="admin-real-panel" aria-labelledby="agent-policy-heading">
        <h2 id="agent-policy-heading">{{ t('Agent 运行策略') }}</h2>
        <div class="policy-fields">
          <label>
            {{ t('单轮最大工具调用步数') }}
            <input
              v-model.number="draft.max_tool_steps"
              type="number"
              min="1"
              max="12"
              required
              :disabled="busy"
            />
          </label>
          <label>
            {{ t('默认提示层级上限') }}
            <select v-model="draft.default_hint_ceiling" :disabled="busy">
              <option v-for="level in ['L0', 'L1', 'L2', 'L3']" :key="level" :value="level">
                {{ level }}
              </option>
            </select>
          </label>
        </div>
        <label class="policy-constraints">
          {{ t('附加系统提示约束') }}
          <textarea
            v-model="draft.system_constraints"
            rows="3"
            maxlength="4000"
            :disabled="busy"
            :placeholder="t('可选')"
          />
        </label>
      </section>
      <section class="admin-real-panel" aria-labelledby="builtin-mcp-heading">
        <h2 id="builtin-mcp-heading">{{ t('内置 MCP 工具治理') }}</h2>
        <div class="admin-table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">{{ t('工具名称') }}</th>
                <th scope="col">{{ t('说明') }}</th>
                <th scope="col">{{ t('安全范围') }}</th>
                <th scope="col">{{ t('启用') }}</th>
                <th scope="col">{{ t('超时秒数') }}</th>
                <th scope="col">{{ t('输出上限（KiB）') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{ name, policy } in tools" :key="name">
                <td>
                  <code>{{ name }}</code>
                </td>
                <td>{{ t(descriptions[name]) }}</td>
                <td>
                  <div class="scope-tags">
                    <el-tag size="small" effect="plain">{{ t('只读') }}</el-tag>
                    <el-tag
                      v-if="!publicTools.includes(name)"
                      size="small"
                      type="info"
                      effect="plain"
                    >
                      {{ t('仅本人') }}
                    </el-tag>
                    <el-tag size="small" type="warning" effect="plain">{{
                      t('参赛中禁用')
                    }}</el-tag>
                  </div>
                </td>
                <td>
                  <el-switch
                    v-model="policy.enabled"
                    :aria-label="t('启用 {0}', name)"
                    :disabled="busy"
                  />
                </td>
                <td>
                  <input
                    v-model.number="policy.timeout_seconds"
                    type="number"
                    min="1"
                    max="60"
                    :aria-label="t('{0} 超时秒数', name)"
                    required
                    :disabled="busy"
                  />
                </td>
                <td>
                  <input
                    v-model.number="policy.output_limit_kib"
                    type="number"
                    min="1"
                    max="64"
                    :aria-label="t('{0} 输出上限（KiB）', name)"
                    required
                    :disabled="busy"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="admin-actions">
          <button type="submit" class="admin-primary" :disabled="busy">{{ t('保存策略') }}</button>
          <span v-if="status" role="status">{{ status }}</span>
        </div>
        <p v-if="error" role="alert">{{ error }}</p>
      </section>
    </form>
    <section v-else class="admin-real-panel">
      <p v-if="error" role="alert">{{ error }}</p>
      <button v-if="error" type="button" @click="load">{{ t('重试') }}</button>
      <p v-else role="status">{{ t('正在加载…') }}</p>
    </section>
    <AdminMcpServers />
  </div>
</template>

<style scoped>
.agent-settings {
  display: grid;
  gap: 16px;
  min-width: 0;
}
.admin-real-panel {
  gap: 14px;
}
.policy-fields {
  display: flex;
  flex-wrap: wrap;
  gap: 16px 28px;
}
input[type='number'] {
  width: 76px;
}
.policy-constraints {
  display: grid;
  width: min(640px, 100%);
  gap: 6px;
}
textarea {
  width: 100%;
  resize: vertical;
  padding: 8px 12px;
  color: var(--body-ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 7px;
  font: inherit;
}
table :is(th, td) {
  padding: 7px 12px;
}
td input[type='number'] {
  min-height: 32px;
  padding: 4px 8px;
}
.scope-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
