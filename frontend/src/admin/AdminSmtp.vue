<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, unwrap } from '../api/transport'

type Settings = components['schemas']['AdminSmtp']
const draft = ref<Settings>()
const password = ref('')
const clearPassword = ref(false)
const recipient = ref('')
const previewing = ref(false)
const previewHtml = computed(() => {
  const settings = draft.value
  if (!settings) return ''
  const siteName = settings.sender_name || 'KF OnlineJudge'
  return settings.html_template
    .replaceAll('{{site_name}}', siteName)
    .replaceAll('{{code}}', '482913')
    .replaceAll('{{expires_minutes}}', '10')
})
const savedEnabled = ref(false)
const busy = ref(false)
const status = useFeedback()
const controller = new AbortController()
const { signal } = controller

function accept(settings: Settings) {
  draft.value = settings
  savedEnabled.value = settings.enabled
  password.value = ''
  clearPassword.value = false
}
async function perform(action: () => Promise<void>) {
  busy.value = true
  status.value = ''
  try {
    await action()
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
function save(settings: Settings) {
  return perform(async () => {
    const {
      enabled,
      verification_required,
      host,
      port,
      encryption,
      sender_name,
      sender_email,
      username,
      html_template,
    } = settings
    accept(
      unwrap(
        await api.PUT('/api/v1/admin/smtp', {
          headers: csrfHeaders(),
          signal,
          body: {
            enabled,
            verification_required: enabled && verification_required,
            host,
            port,
            encryption,
            sender_name,
            sender_email: sender_email || null,
            username,
            html_template,
            password: password.value || null,
            clear_password: clearPassword.value,
          },
        }),
      ),
    )
    status.value = () => t('邮件设置已保存。')
  })
}
function sendTest() {
  return perform(async () => {
    assertResponse(
      await api.POST('/api/v1/admin/smtp/test', {
        body: { email: recipient.value },
        headers: csrfHeaders(),
        signal,
      }),
    )
    status.value = () => t('测试邮件已由 SMTP 服务器接收，请检查收件箱。')
  })
}
onMounted(() =>
  perform(async () => accept(unwrap(await api.GET('/api/v1/admin/smtp', { signal })))),
)
onBeforeUnmount(() => controller.abort())
const codeToken = '{{ code }}'
const expiryToken = '{{ expires_minutes }}'
</script>
<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ t('注册邮件设置') }}</h1>
      <p>{{ t('配置注册、绑定邮箱和修改密码的验证码投递。') }}</p>
    </header>
    <form v-if="draft" class="admin-real-panel mail-form" @submit.prevent="save(draft)">
      <h2>{{ t('发件服务') }}</h2>
      <div class="admin-actions">
        <label><input v-model="draft.enabled" type="checkbox" />{{ t('启用 SMTP') }}</label>
        <label
          ><input
            v-model="draft.verification_required"
            type="checkbox"
            :disabled="!draft.enabled"
          />{{ t('启用邮箱验证') }}</label
        >
      </div>
      <div class="mail-fields">
        <label
          >{{ t('SMTP 主机')
          }}<input
            v-model.trim="draft.host"
            maxlength="253"
            :required="draft.enabled"
            placeholder="smtp.example.org"
        /></label>
        <label
          >{{ t('端口')
          }}<input v-model.number="draft.port" type="number" min="1" max="65535" required
        /></label>
        <label
          >{{ t('加密方式')
          }}<select v-model="draft.encryption">
            <option value="starttls">STARTTLS</option>
            <option value="tls">{{ t('隐式 TLS') }}</option>
            <option value="none">{{ t('无加密（仅无认证中继）') }}</option>
          </select></label
        >
        <label
          >{{ t('发件人名称') }}<input v-model.trim="draft.sender_name" maxlength="100"
        /></label>
        <label
          >{{ t('发件人邮箱')
          }}<input
            v-model.trim="draft.sender_email"
            type="email"
            maxlength="254"
            :required="draft.enabled"
        /></label>
        <label
          >{{ t('SMTP 用户名')
          }}<input v-model.trim="draft.username" autocomplete="off" maxlength="254"
        /></label>
        <label
          >{{ t('SMTP 密码')
          }}<input
            v-model="password"
            type="password"
            autocomplete="new-password"
            maxlength="1024"
            :disabled="clearPassword"
            :placeholder="
              draft.password_configured ? t('已设置，留空保留') : t('使用 SMTP 认证时填写')
            "
        /></label>
        <label v-if="draft.password_configured" class="clear-password"
          ><input v-model="clearPassword" type="checkbox" />{{ t('清除已保存的密码') }}</label
        >
      </div>
      <div class="mail-template-head">
        <h2>{{ t('验证码邮件模板') }}</h2>
        <div class="mail-template-tabs" role="tablist">
          <button
            type="button"
            :class="{ 'admin-primary': !previewing }"
            @click="previewing = false"
          >
            {{ t('编辑') }}
          </button>
          <button
            type="button"
            :class="{ 'admin-primary': previewing }"
            @click="previewing = true"
          >
            {{ t('预览') }}
          </button>
        </div>
      </div>
      <p class="admin-muted">
        {{ t('保留 {0} 以插入验证码。{1} 会替换为有效分钟数。', codeToken, expiryToken) }}
      </p>
      <iframe
        v-if="previewing"
        class="mail-preview-frame"
        sandbox=""
        :srcdoc="previewHtml"
        :title="t('预览')"
      />
      <textarea
        v-else
        v-model="draft.html_template"
        :aria-label="t('HTML 邮件模板')"
        rows="8"
        maxlength="16384"
        required
        spellcheck="false"
      />
      <button class="admin-primary" :disabled="busy">{{ t('保存邮件设置') }}</button>
    </form>
    <form v-if="draft" class="admin-real-panel" @submit.prevent="sendTest">
      <h2>{{ t('发送测试邮件') }}</h2>
      <p class="admin-muted">
        {{ t('使用已保存的发件服务与模板。测试邮件中的验证码不能用于注册。') }}
      </p>
      <div class="admin-actions">
        <label
          >{{ t('收件邮箱') }}<input v-model.trim="recipient" type="email" maxlength="254" required
        /></label>
        <button :disabled="busy || !savedEnabled">{{ t('发送测试邮件') }}</button>
      </div>
    </form>
    <p v-if="status" role="status" class="notice-strip">{{ status }}</p>
  </div>
</template>
<style scoped>
.mail-fields {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr));
  gap: 14px;
}
.mail-fields label:not(.clear-password) {
  display: grid;
  gap: 4px;
}
.mail-form input[type='checkbox'] {
  min-height: auto;
}
.mail-form textarea {
  width: 100%;
  padding: 12px;
  resize: vertical;
  background: var(--surface-soft);
  color: var(--body-ink);
  border: 1px solid var(--line);
  border-radius: 7px;
  font: inherit;
}
.mail-form textarea:focus-visible {
  outline: 2px solid var(--accent-border);
}
.mail-template-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.mail-template-tabs {
  display: flex;
  gap: 8px;
}
.mail-preview-frame {
  width: 100%;
  min-height: 440px;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: #f4f7fb;
}
</style>
