<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'

type Settings = components['schemas']['AdminAssistantApi']
type Probe = components['schemas']['AssistantApiProbe']
type ApiType = Settings['api_type']
const paths = {
  openai_chat: '/chat/completions',
  openai_responses: '/responses',
  openai_compatible: '/responses',
  anthropic_messages: '/messages',
} as const satisfies Record<Exclude<ApiType, 'custom'>, string>
const presets = [
  ['DeepSeek', 'openai_chat', 'https://api.deepseek.com/v1', 'deepseek-chat', 'deepseek.png'],
  ['OpenAI Chat', 'openai_chat', 'https://api.openai.com/v1', 'gpt-4o-mini', 'openai.ico'],
  [
    'OpenAI Responses',
    'openai_responses',
    'https://api.openai.com/v1',
    'gpt-4.1-mini',
    'openai.ico',
  ],
  [
    'Anthropic Claude',
    'anthropic_messages',
    'https://api.anthropic.com/v1',
    'claude-sonnet-4-5',
    'anthropic.ico',
  ],
  [
    '通义千问 DashScope',
    'openai_chat',
    'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'qwen-plus',
    'qwen.png',
  ],
  ['智谱 GLM', 'openai_chat', 'https://open.bigmodel.cn/api/paas/v4', 'glm-4-plus', 'zhipu.ico'],
  ['月之暗面 Kimi', 'openai_chat', 'https://api.moonshot.cn/v1', 'moonshot-v1-8k', 'kimi.ico'],
  [
    '硅基流动 SiliconFlow',
    'openai_chat',
    'https://api.siliconflow.cn/v1',
    'deepseek-ai/DeepSeek-V3',
    'siliconflow.png',
  ],
] as const satisfies readonly (readonly [string, ApiType, string, string, string])[]
const endpoint = '/api/v1/admin/settings/assistant-api'
const draft = ref<Settings>()
const apiType = computed({
  get: () =>
    draft.value?.api_type === 'openai_compatible' ? 'openai_responses' : draft.value?.api_type,
  set: (value: ApiType) => {
    if (draft.value) draft.value.api_type = value
  },
})
const apiKey = ref('')
const clearKey = ref(false)
const canProbe = ref(false)
const busy = ref(false)
const probing = ref(false)
const error = useFeedback()
const status = useFeedback()
const probe = ref<Probe>()
const controller = new AbortController()
const { signal } = controller
const blocked = computed(() => busy.value || probing.value)
const probeLabel = computed(() => ({
  connected: t('模型连接成功'),
  unconfigured: t('请先保存服务地址和模型名称'),
  blocked: t('服务地址不允许连接'),
  timeout: t('模型连接超时'),
  unreachable: t('无法连接模型服务'),
  rejected: t('模型服务拒绝了请求，请核对地址、密钥和模型名称'),
  invalid_response: t('模型服务返回了无效响应，请核对接口类型'),
}))

function applyPreset(settings: Settings, [, api_type, base_url, model]: (typeof presets)[number]) {
  Object.assign(settings, { api_type, base_url, model })
}

function accept(settings: Settings) {
  draft.value = settings
  canProbe.value = !!(settings.base_url && settings.model)
  apiKey.value = ''
  clearKey.value = false
}
async function load() {
  busy.value = true
  error.value = ''
  try {
    accept(unwrap(await api.GET(endpoint, { signal })))
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}
async function save(settings: Settings) {
  busy.value = true
  error.value = status.value = ''
  probe.value = undefined
  try {
    const { enabled, api_type, base_url, model, temperature, max_tokens, timeout_seconds } =
      settings
    const response = await api.PUT(endpoint, {
      signal,
      headers: csrfHeaders(),
      body: {
        enabled,
        api_type,
        base_url,
        model,
        temperature: typeof temperature === 'number' ? temperature : null,
        max_tokens,
        timeout_seconds,
        api_key: apiKey.value || null,
        clear_api_key: clearKey.value,
      },
    })
    if (response.response.status === 409) {
      error.value = () => t('更改接口地址或类型时，请更换或清除已保存的 API Key。')
      return
    }
    accept(unwrap(response))
    status.value = () => t('学习助手 API 配置已保存。')
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}

async function testConnection() {
  probing.value = true
  error.value = status.value = ''
  probe.value = undefined
  try {
    probe.value = unwrap(
      await api.POST('/api/v1/admin/settings/assistant-api/test', {
        signal,
        headers: csrfHeaders(),
      }),
    )
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    probing.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <form v-if="draft" class="admin-real-panel" @submit.prevent="save(draft)">
    <h2>{{ t('模型服务') }}</h2>
    <div class="model-presets">
      <h3 id="model-presets-label">{{ t('常用服务预设') }}</h3>
      <div class="admin-actions" role="group" aria-labelledby="model-presets-label">
        <button
          v-for="preset in presets"
          :key="preset[0]"
          type="button"
          :aria-pressed="
            apiType === preset[1] && draft.base_url === preset[2] && draft.model === preset[3]
          "
          :disabled="blocked"
          @click="applyPreset(draft, preset)"
        >
          <img :src="`/images/providers/${preset[4]}`" alt="" width="16" height="16" />
          {{ t(preset[0]) }}
        </button>
      </div>
    </div>
    <label class="admin-actions">
      <input v-model="draft.enabled" type="checkbox" :disabled="blocked" />
      {{ t('启用学习助手模型') }}
    </label>
    <p v-if="!draft.configured">
      {{ t('尚未保存后台配置，学习助手使用部署环境中的模型设置。') }}
    </p>
    <div class="model-fields">
      <label>
        {{ t('接口类型') }}
        <select v-model="apiType" :disabled="blocked">
          <option value="openai_chat">OpenAI Chat Completions</option>
          <option value="openai_responses">OpenAI Responses</option>
          <option value="anthropic_messages">Anthropic Messages</option>
          <option value="custom">{{ t('自定义 Responses 地址') }}</option>
        </select>
      </label>
      <label>
        {{ t('API Base URL') }}
        <input
          v-model.trim="draft.base_url"
          type="url"
          autocomplete="off"
          maxlength="512"
          :required="draft.enabled"
          :disabled="blocked"
          :placeholder="
            draft.api_type === 'custom'
              ? 'https://example.com/generate'
              : 'https://api.openai.com/v1'
          "
        />
        <small>{{
          draft.api_type === 'custom'
            ? t('填写完整的 Responses 兼容接口地址。')
            : t('请求会发送到此地址下的 {0}。', paths[draft.api_type])
        }}</small>
      </label>
      <label>
        {{ t('模型名称') }}
        <input
          v-model.trim="draft.model"
          autocomplete="off"
          maxlength="96"
          :required="draft.enabled"
          :disabled="blocked"
        />
      </label>
      <label>
        {{ t('API Key') }}
        <input
          v-model.trim="apiKey"
          type="password"
          autocomplete="new-password"
          maxlength="4096"
          :placeholder="draft.api_key_hint ?? ''"
          :disabled="blocked || clearKey"
        />
        <small>{{ draft.has_api_key ? t('已保存密钥，留空保留。') : t('尚未保存密钥。') }}</small>
      </label>
    </div>
    <label v-if="draft.has_api_key" class="admin-actions">
      <input v-model="clearKey" type="checkbox" :disabled="blocked || !!apiKey" />
      {{ t('保存时清除已保存的 API Key') }}
    </label>
    <div class="model-limits">
      <label>
        {{ t('温度（Temperature）') }}
        <input
          v-model.number="draft.temperature"
          type="number"
          min="0"
          :max="apiType === 'anthropic_messages' ? 1 : 2"
          step="any"
          :placeholder="t('使用模型默认值')"
          :disabled="blocked"
        />
      </label>
      <label>
        {{ t('最大输出 Token 数') }}
        <input
          v-model.number="draft.max_tokens"
          type="number"
          min="16"
          max="65536"
          required
          :disabled="blocked"
        />
      </label>
      <label>
        {{ t('超时秒数') }}
        <input
          v-model.number="draft.timeout_seconds"
          type="number"
          min="1"
          max="120"
          required
          :disabled="blocked"
        />
      </label>
    </div>
    <div class="admin-actions">
      <button type="submit" class="admin-primary" :disabled="blocked">{{ t('保存设置') }}</button>
      <button type="button" :disabled="blocked || !canProbe" @click="testConnection">
        {{ probing ? t('正在测试…') : t('测试模型连接') }}
      </button>
      <small>{{ t('连接测试使用已保存的配置。') }}</small>
    </div>
    <p v-if="status" role="status">{{ status }}</p>
    <p v-if="probe" role="status">
      {{ t('{0}（{1} 毫秒）', probeLabel[probe.status], probe.elapsed_ms) }}
    </p>
    <p v-if="error" role="alert">{{ error }}</p>
  </form>
  <div v-else class="admin-real-panel">
    <p v-if="error" role="alert">{{ error }}</p>
    <button v-if="error" type="button" @click="load">{{ t('重试') }}</button>
    <p v-else role="status">{{ t('正在加载…') }}</p>
  </div>
</template>

<style scoped>
.model-presets {
  display: grid;
  gap: 10px;
}
.model-presets button {
  border-radius: 999px;
}
.model-presets img {
  flex: none;
  object-fit: contain;
}
.model-presets button[aria-pressed='true'] {
  border-color: var(--el-color-primary);
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.model-fields,
.model-limits {
  display: grid;
  width: 100%;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
  align-items: start;
  gap: 1rem;
}
.model-fields {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
@media (max-width: 700px) {
  .model-fields {
    grid-template-columns: 1fr;
  }
}
.model-fields label,
.model-limits label {
  flex-direction: column;
  align-items: stretch;
}
.model-fields small {
  color: var(--el-text-color-secondary);
}
</style>
