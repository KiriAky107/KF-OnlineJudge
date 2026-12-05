<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import type { Message } from '../i18n/messages'
import { useFeedback } from '../i18n/feedback'

type Server = components['schemas']['McpServerView']
type SaveServer = components['schemas']['SaveMcpServer']
type Probe = components['schemas']['McpProbe']
const endpoint = '/api/v1/admin/settings/agent/mcp-servers'
const serverPath = '/api/v1/admin/settings/agent/mcp-servers/{server_id}'
const labels = {
  connected: '已连接并读取工具列表',
  blocked: 'MCP 服务地址不允许连接',
  timeout: 'MCP 连接超时',
  unreachable: '无法连接 MCP 服务',
  rejected: 'MCP 服务拒绝了请求',
  invalid_response: 'MCP 服务返回了无效响应',
} as const satisfies Record<Probe['status'], Message>
const servers = ref<Server[]>()
const draft = ref<SaveServer>()
const editing = ref<Server>()
const deleting = ref<Server>()
const open = ref(false)
const confirmDelete = ref(false)
const probing = ref(false)
const saving = ref(false)
const probe = ref<Probe>()
const error = useFeedback()
const dialogError = useFeedback()
const controller = new AbortController()
const { signal } = controller
const busy = computed(() => probing.value || saving.value)
const probeNames = computed(() => new Set(probe.value?.tools?.map((tool) => tool.name)))

async function load() {
  error.value = ''
  try {
    servers.value = unwrap(await api.GET(endpoint, { signal }))
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  }
}

function edit(server?: Server) {
  editing.value = server
  const settings = server
    ? {
        name: server.name,
        endpoint: server.endpoint,
        transport: server.transport,
        timeout_seconds: server.timeout_seconds,
        enabled: server.enabled,
        allowed_tools: [...(server.allowed_tools ?? [])],
      }
    : {
        name: '',
        endpoint: '',
        transport: 'streamable_http' as const,
        timeout_seconds: 10,
        enabled: false,
        allowed_tools: [],
      }
  draft.value = { ...settings, bearer_token: '', clear_bearer_token: false }
  probe.value = undefined
  dialogError.value = ''
  open.value = true
}

function resetDiscovery(destinationChanged = false) {
  probe.value = undefined
  dialogError.value = ''
  if (destinationChanged && draft.value) draft.value.allowed_tools = []
}

function options<T extends { bearer_token?: string | null }>(body: T) {
  return {
    body: { ...body, bearer_token: body.bearer_token || null },
    headers: csrfHeaders(),
    signal,
  }
}

async function testConnection(body: SaveServer) {
  if (!body.endpoint || !body.timeout_seconds) return
  probing.value = true
  resetDiscovery()
  try {
    const { endpoint, transport, timeout_seconds, bearer_token, clear_bearer_token } = body
    probe.value = unwrap(
      await api.POST(
        '/api/v1/admin/settings/agent/mcp-servers/test',
        options({
          endpoint,
          transport,
          timeout_seconds,
          bearer_token,
          clear_bearer_token,
          server_id: editing.value?.id,
        }),
      ),
    )
    if (probe.value.status === 'connected') {
      const unsafe = new Set(
        (probe.value.tools ?? []).filter((tool) => !tool.read_only).map(({ name }) => name),
      )
      body.allowed_tools = (body.allowed_tools ?? []).filter((name) => !unsafe.has(name))
    }
  } catch (cause) {
    if (!signal.aborted) dialogError.value = () => errorText(cause)
  } finally {
    probing.value = false
  }
}

async function save(body: SaveServer) {
  saving.value = true
  dialogError.value = ''
  try {
    const id = editing.value?.id
    const response = id
      ? await api.PUT(serverPath, { ...options(body), params: { path: { server_id: id } } })
      : await api.POST(endpoint, options(body))
    unwrap(response)
    open.value = false
    await load()
  } catch (cause) {
    if (!signal.aborted) dialogError.value = () => errorText(cause)
  } finally {
    saving.value = false
  }
}

function requestDelete(server: Server) {
  deleting.value = server
  dialogError.value = ''
  confirmDelete.value = true
}

async function remove(server: Server) {
  saving.value = true
  dialogError.value = ''
  try {
    assertResponse(
      await api.DELETE(serverPath, {
        params: { path: { server_id: server.id } },
        headers: csrfHeaders(),
        signal,
      }),
    )
    confirmDelete.value = false
    await load()
  } catch (cause) {
    if (!signal.aborted) dialogError.value = () => errorText(cause)
  } finally {
    saving.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <section class="admin-real-panel registry" aria-labelledby="agent-registry-heading">
    <div class="registry-heading">
      <h2 id="agent-registry-heading">{{ t('外部 MCP Server 扩展注册表') }}</h2>
      <button v-if="servers" type="button" class="admin-primary" @click="edit()">
        {{ t('新增服务器') }}
      </button>
    </div>
    <p class="admin-muted">{{ t('此阶段支持只读工具发现。学习助手赛时会屏蔽全部外部服务。') }}</p>
    <div v-if="servers?.length" class="admin-table-scroll">
      <table>
        <thead>
          <tr>
            <th scope="col">{{ t('名称') }}</th>
            <th scope="col">{{ t('传输与服务地址') }}</th>
            <th scope="col">Bearer Token</th>
            <th scope="col">{{ t('状态') }}</th>
            <th scope="col">{{ t('工具白名单') }}</th>
            <th scope="col">{{ t('操作') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="server in servers" :key="server.id">
            <td>
              <strong>{{ server.name }}</strong>
            </td>
            <td>
              <code>{{ server.transport }}</code
              ><small>{{ server.endpoint }}</small>
            </td>
            <td>{{ server.has_bearer_token ? t('已加密保存') : t('未设置') }}</td>
            <td>
              <el-tag size="small" :type="server.enabled ? 'success' : 'info'" effect="plain">
                {{ server.enabled ? t('启用') : t('已停用') }}
              </el-tag>
            </td>
            <td>{{ server.allowed_tools?.length ?? 0 }}</td>
            <td>
              <div class="admin-actions">
                <button type="button" @click="edit(server)">{{ t('编辑') }}</button>
                <button type="button" class="admin-danger" @click="requestDelete(server)">
                  {{ t('删除') }}
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="servers" class="empty-registry">{{ t('尚未注册外部 MCP Server。') }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <button v-if="error" type="button" @click="load">{{ t('重试') }}</button>
    <p v-else-if="!servers" role="status">{{ t('正在加载…') }}</p>
  </section>

  <el-dialog
    v-model="open"
    :title="editing ? t('编辑 MCP Server') : t('新增 MCP Server')"
    width="min(92vw, 660px)"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @closed="draft = undefined"
  >
    <form v-if="draft" @submit.prevent="save(draft)">
      <fieldset class="mcp-form" :disabled="busy">
        <label
          >{{ t('名称') }}
          <input v-model.trim="draft.name" maxlength="96" autocomplete="off" required />
        </label>
        <div class="mcp-fields">
          <label
            >{{ t('传输类型') }}
            <select v-model="draft.transport" @change="resetDiscovery(true)">
              <option value="streamable_http">Streamable HTTP</option>
              <option value="sse">SSE</option>
            </select>
          </label>
          <label
            >{{ t('超时秒数') }}
            <input v-model.number="draft.timeout_seconds" type="number" min="1" max="60" required />
          </label>
        </div>
        <label
          >{{ t('服务地址') }}
          <input
            v-model.trim="draft.endpoint"
            type="url"
            required
            maxlength="512"
            placeholder="https://example.org/mcp"
            autocomplete="off"
            @input="resetDiscovery(true)"
          />
        </label>
        <label
          >Bearer Token
          <input
            v-model.trim="draft.bearer_token"
            type="password"
            maxlength="4096"
            autocomplete="new-password"
            :disabled="draft.clear_bearer_token"
            :placeholder="editing?.has_bearer_token ? '••••••••' : t('可选')"
            @input="resetDiscovery()"
          />
        </label>
        <label v-if="editing?.has_bearer_token" class="checkbox">
          <input
            v-model="draft.clear_bearer_token"
            type="checkbox"
            :disabled="!!draft.bearer_token"
            @change="resetDiscovery()"
          />{{ t('保存时清除 Bearer Token') }}
        </label>
        <label class="checkbox">
          <input v-model="draft.enabled" type="checkbox" />{{ t('启用此服务器') }}
        </label>
      </fieldset>
      <div class="discovery">
        <el-button
          :loading="probing"
          :disabled="busy || !draft.endpoint || !draft.timeout_seconds"
          @click="testConnection(draft)"
          >{{ t('测试连接并拉取工具列表') }}</el-button
        >
        <p v-if="probe" role="status">
          {{ t('{0}（{1} 毫秒）', t(labels[probe.status]), probe.elapsed_ms) }}
        </p>
        <p v-if="probe?.truncated" class="admin-muted">{{ t('已达到工具发现数量上限。') }}</p>
        <fieldset
          v-if="probe?.tools?.length || draft.allowed_tools?.length"
          :disabled="busy"
          class="tool-choices"
        >
          <legend>{{ t('工具白名单') }}</legend>
          <label v-for="tool in probe?.tools" :key="tool.name" class="checkbox">
            <input
              v-model="draft.allowed_tools"
              type="checkbox"
              :value="tool.name"
              :disabled="!tool.read_only"
            />
            <span
              ><code>{{ tool.name }}</code>
              <el-tag v-if="!tool.read_only" size="small" type="info" effect="plain">{{
                t('未声明只读')
              }}</el-tag>
              <small v-if="tool.description">{{ tool.description }}</small>
            </span>
          </label>
          <template v-for="name in draft.allowed_tools" :key="name">
            <label v-if="!probeNames.has(name)" class="checkbox">
              <input v-model="draft.allowed_tools" type="checkbox" :value="name" /><code>{{
                name
              }}</code>
            </label>
          </template>
        </fieldset>
      </div>
      <p v-if="dialogError" role="alert">{{ dialogError }}</p>
      <div class="admin-actions dialog-actions">
        <el-button :disabled="busy" @click="open = false">{{ t('取消') }}</el-button>
        <el-button native-type="submit" type="primary" :loading="saving" :disabled="busy">
          {{ t('保存设置') }}
        </el-button>
      </div>
    </form>
  </el-dialog>

  <el-dialog
    v-model="confirmDelete"
    :title="t('删除 MCP Server')"
    width="min(92vw, 440px)"
    :close-on-click-modal="false"
    :close-on-press-escape="!saving"
    :show-close="!saving"
  >
    <p v-if="deleting">{{ t('确定删除服务器「{0}」？', deleting.name) }}</p>
    <p v-if="dialogError" role="alert">{{ dialogError }}</p>
    <template #footer>
      <el-button :disabled="saving" @click="confirmDelete = false">{{ t('取消') }}</el-button>
      <el-button v-if="deleting" type="danger" :loading="saving" @click="remove(deleting)">
        {{ t('删除') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.registry {
  gap: 12px;
}
.registry-heading {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.empty-registry {
  width: 100%;
  padding: 16px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  color: var(--secondary-ink);
}
.mcp-form,
.tool-choices,
.mcp-form label:not(.checkbox),
.discovery {
  display: grid;
  gap: 8px;
}
.mcp-form {
  gap: 12px;
}
.mcp-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
}
fieldset {
  min-width: 0;
  border: 0;
  padding: 0;
  margin: 0;
}
.mcp-form select {
  width: 100%;
}
.mcp-form input:not([type='checkbox']) {
  width: 100%;
  padding: 8px 12px;
  color: var(--body-ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 7px;
  font: inherit;
}
.checkbox {
  display: flex;
  align-items: start;
  gap: 8px;
}
.checkbox input {
  margin-top: 3px;
}
.checkbox small {
  display: block;
  overflow-wrap: anywhere;
}
.checkbox .el-tag {
  margin-inline-start: 8px;
}
.discovery {
  justify-items: start;
  margin-block: 16px;
}
.tool-choices {
  width: 100%;
  max-height: 230px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px;
}
.dialog-actions {
  justify-content: end;
  margin-top: 16px;
}
</style>
