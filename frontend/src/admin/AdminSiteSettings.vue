<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, csrfHeaders, errorText, unwrap } from '../api/transport'
import { applySiteBranding, siteImageSrc } from '../composables/useSiteBranding'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'
import type { Message } from '../i18n/messages'

type Branding = components['schemas']['SiteBranding']
type Kind = (typeof imageControls)[number]['kind']
const draft = ref<Branding>()
const busy = ref(false)
const status = useFeedback()
const error = useFeedback()
const controller = new AbortController()
const { signal } = controller
const imageEndpoint = '/api/v1/admin/settings/site/{kind}'
const logo = computed(() => siteImageSrc(draft.value?.logo_url))
const favicon = computed(() => siteImageSrc(draft.value?.favicon_url ?? draft.value?.logo_url))
const imageControls = [
  {
    kind: 'logo',
    label: '站点 Logo',
    formats: 'PNG / SVG / WebP',
    accept: ['image/png', 'image/svg+xml', 'image/webp'],
    reset: '恢复默认 Logo',
  },
  {
    kind: 'favicon',
    label: '浏览器 Favicon',
    formats: 'PNG / SVG / ICO',
    accept: ['image/png', 'image/svg+xml', 'image/x-icon', 'image/vnd.microsoft.icon'],
    reset: '恢复默认 Favicon',
  },
] as const
const iconTypes = new Map([
  ['png', 'image/png'],
  ['svg', 'image/svg+xml'],
  ['webp', 'image/webp'],
  ['ico', 'image/x-icon'],
])

async function load() {
  busy.value = true
  error.value = ''
  try {
    draft.value = unwrap(await api.GET('/api/v1/admin/settings/site', { signal }))
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}

async function change(action: () => Promise<Branding>, message: Message, imageOnly = false) {
  busy.value = true
  error.value = status.value = ''
  try {
    const saved = await action()
    if (imageOnly && draft.value) {
      draft.value.logo_url = saved.logo_url
      draft.value.favicon_url = saved.favicon_url
    } else {
      draft.value = saved
    }
    applySiteBranding(saved)
    status.value = () => t(message)
  } catch (cause) {
    if (!signal.aborted) {
      error.value = () =>
        imageOnly && cause instanceof ApiError && cause.status === 422
          ? t('图片无法读取。SVG 仅支持内嵌的静态图形。')
          : errorText(cause)
    }
  } finally {
    busy.value = false
  }
}

function save(settings: Branding) {
  const {
    site_name,
    site_subtitle,
    footer_copyright,
    icp_number,
    police_filing_number,
    police_filing_url,
    footer_note,
    default_locale,
    public_registration_enabled,
  } = settings
  return change(
    async () =>
      unwrap(
        await api.PUT('/api/v1/admin/settings/site', {
          signal,
          headers: csrfHeaders(),
          body: {
            site_name,
            site_subtitle,
            footer_copyright: footer_copyright || null,
            icp_number,
            police_filing_number,
            police_filing_url: police_filing_url || null,
            footer_note,
            default_locale,
            public_registration_enabled,
          },
        }),
      ),
    '站点设置已保存。',
  )
}

function uploadImage(event: Event, control: (typeof imageControls)[number]) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  const media = file.type || iconTypes.get(file.name.split('.').pop()?.toLowerCase() ?? '') || ''
  if (file.size === 0 || file.size > 512 * 1024 || !control.accept.some((type) => type === media)) {
    status.value = ''
    error.value = () => t('请选择 512 KiB 以内的 {0} 图片。', control.formats)
    return
  }
  return change(
    async () =>
      unwrap(
        await api.PUT(imageEndpoint, {
          params: { path: { kind: control.kind } },
          signal,
          headers: { ...csrfHeaders(), 'Content-Type': media },
          body: file as unknown as string,
          bodySerializer: () => file,
        }),
      ),
    '站点图片已更新。',
    true,
  )
}

function resetImage(kind: Kind) {
  return change(
    async () =>
      unwrap(
        await api.DELETE(imageEndpoint, {
          params: { path: { kind } },
          signal,
          headers: csrfHeaders(),
        }),
      ),
    '站点图片已恢复默认。',
    true,
  )
}

onMounted(load)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <form v-if="draft" class="admin-real-panel" @submit.prevent="save(draft)">
    <h2>{{ t('站点信息') }}</h2>
    <div class="site-settings-grid">
      <label>
        {{ t('站点名称') }}
        <input v-model.trim="draft.site_name" maxlength="64" required :disabled="busy" />
      </label>
      <label>
        {{ t('站点副标题') }}
        <input v-model.trim="draft.site_subtitle" maxlength="120" :disabled="busy" />
      </label>
    </div>
    <div class="site-settings-grid">
      <section v-for="control in imageControls" :key="control.kind" class="site-image-card">
        <h3>{{ t(control.label) }}</h3>
        <div v-if="control.kind === 'logo'" class="site-logo-previews">
          <figure class="site-logo-preview site-logo-preview--light">
            <figcaption>{{ t('浅色顶栏') }}</figcaption>
            <img :src="logo" alt="" width="158" height="36" />
          </figure>
          <figure class="site-logo-preview site-logo-preview--dark">
            <figcaption>{{ t('深色顶栏') }}</figcaption>
            <img :src="logo" alt="" width="158" height="36" />
          </figure>
        </div>
        <div v-else class="site-favicon-preview">
          <img :src="favicon" alt="" width="16" height="16" />
          <span>{{ draft.site_name }}</span>
        </div>
        <label>
          {{ t('上传 {0}', t(control.label)) }}
          <input
            type="file"
            :accept="control.accept.join(',')"
            :disabled="busy"
            @change="uploadImage($event, control)"
          />
        </label>
        <small>{{ control.formats }} · {{ t('最大 512 KiB，上传后立即生效。') }}</small>
        <div class="admin-actions">
          <button
            type="button"
            :disabled="busy || !draft[`${control.kind}_url`]"
            @click="resetImage(control.kind)"
          >
            {{ t(control.reset) }}
          </button>
          <small v-if="control.kind === 'favicon' && !draft.favicon_url">{{
            t('跟随站点 Logo')
          }}</small>
        </div>
      </section>
    </div>
    <h3>{{ t('页脚与备案信息') }}</h3>
    <div class="site-settings-grid">
      <label>
        {{ t('版权声明') }}
        <input
          v-model.trim="draft.footer_copyright"
          :placeholder="`© 2026 ${draft.site_name}`"
          maxlength="160"
          :disabled="busy"
        />
      </label>
      <label>
        {{ t('ICP 备案号') }}
        <input v-model.trim="draft.icp_number" maxlength="64" :disabled="busy" />
      </label>
      <label>
        {{ t('公安联网备案号') }}
        <input v-model.trim="draft.police_filing_number" maxlength="64" :disabled="busy" />
      </label>
      <label>
        {{ t('公安联网备案链接') }}
        <input
          v-model.trim="draft.police_filing_url"
          type="url"
          maxlength="2083"
          placeholder="https://"
          :disabled="busy"
        />
      </label>
      <label class="site-footer-note">
        {{ t('页脚附加说明') }}
        <textarea v-model.trim="draft.footer_note" maxlength="320" rows="2" :disabled="busy" />
      </label>
    </div>
    <h3>{{ t('语言与注册') }}</h3>
    <div class="site-settings-grid">
      <label>
        {{ t('默认界面语言') }}
        <select v-model="draft.default_locale" :disabled="busy">
          <option value="zh-CN">简体中文</option>
          <option value="en-US">English (US)</option>
        </select>
      </label>
    </div>
    <label class="admin-actions">
      <input v-model="draft.public_registration_enabled" type="checkbox" :disabled="busy" />
      {{ t('开放公开注册') }}
      <small>{{ t('关闭后，访客无法自行创建账号。') }}</small>
    </label>
    <div class="admin-actions">
      <button type="submit" class="admin-primary" :disabled="busy">{{ t('保存设置') }}</button>
      <span v-if="status" role="status">{{ status }}</span>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </form>
  <div v-else class="admin-real-panel">
    <p v-if="error" role="alert">{{ error }}</p>
    <button v-if="error" type="button" @click="load">{{ t('重试') }}</button>
    <p v-else role="status">{{ t('正在加载…') }}</p>
  </div>
</template>

<style scoped>
.site-settings-grid {
  display: grid;
  width: 100%;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.site-settings-grid label {
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
}
.site-footer-note {
  grid-column: 1 / -1;
}
.site-footer-note textarea {
  padding: 8px 12px;
  color: var(--body-ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 7px;
  font: inherit;
  resize: vertical;
}
.site-image-card {
  display: grid;
  align-content: start;
  gap: 10px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 8px;
}
h3 {
  margin: 0;
  font-size: 1rem;
}
.site-image-card small {
  color: var(--muted);
}
.site-logo-previews {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.site-logo-preview,
.site-favicon-preview {
  margin: 0;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px 10px;
  min-height: 70px;
}
.site-logo-preview--light {
  color: #26344b;
  background: #fff;
}
.site-logo-preview--dark {
  color: #e5edf8;
  background: #141b27;
}
.site-logo-preview figcaption {
  margin-bottom: 3px;
  font-size: 0.75rem;
}
.site-logo-preview img {
  display: block;
  max-width: 100%;
  object-fit: contain;
  object-position: left center;
}
.site-favicon-preview {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  background: var(--surface-soft);
}
.site-favicon-preview img {
  object-fit: contain;
}
.site-favicon-preview span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
@media (max-width: 760px) {
  .site-settings-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
