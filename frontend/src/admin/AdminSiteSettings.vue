<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { useFeedback } from '../i18n/feedback'

type Settings = components['schemas']['SiteSettings']
const draft = ref<Settings>()
const busy = ref(false)
const status = useFeedback()
const error = useFeedback()
const controller = new AbortController()
const { signal } = controller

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

async function save(body: Settings) {
  busy.value = true
  error.value = status.value = ''
  try {
    draft.value = unwrap(
      await api.PUT('/api/v1/admin/settings/site', { body, headers: csrfHeaders(), signal }),
    )
    status.value = () => t('站点设置已保存。')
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
  <form v-if="draft" class="admin-real-panel" @submit.prevent="save(draft)">
    <h2>{{ t('站点信息') }}</h2>
    <label class="site-name-field">
      {{ t('站点名称') }}
      <input v-model.trim="draft.site_name" maxlength="64" required :disabled="busy" />
    </label>
    <label class="admin-actions">
      <input v-model="draft.public_registration_enabled" type="checkbox" :disabled="busy" />
      {{ t('开放公开注册') }}
    </label>
    <p>{{ t('关闭后，访客无法自行创建账号。') }}</p>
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
.site-name-field {
  width: min(100%, 28rem);
  flex-direction: column;
  align-items: stretch;
}
</style>
