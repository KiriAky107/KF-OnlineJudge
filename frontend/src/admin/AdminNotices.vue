<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { useRoute } from 'vue-router'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import UiIcon from '../components/UiIcon.vue'
import { displayTime } from '../lib/presentation'
import { newRequestId } from '../lib/requestCrypto'

type Notice = components['schemas']['AdminNotice']
type Content = components['schemas']['SaveNotice']
const page = ref<components['schemas']['AdminNoticePage']>()
const offset = ref(0)
const limit = 20
const draft = ref<Content>()
const editing = ref(false)
let noticeId = ''
const busy = ref(false)
const status = ref('')
const error = useFeedback()
const controller = new AbortController()
const { signal } = controller

async function load(start: number) {
  busy.value = true
  error.value = ''
  try {
    page.value = unwrap(
      await api.GET('/api/v1/admin/notices', {
        params: { query: { offset: start, limit } },
        signal,
      }),
    )
    offset.value = start
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    busy.value = false
  }
}
function edit(row?: Notice) {
  editing.value = !!row
  noticeId = row?.id ?? newRequestId()
  draft.value = row
    ? { title: row.title, category: row.category, body: row.body, visible: row.visible }
    : { title: '', category: '站务', body: '', visible: true }
  status.value = error.value = ''
}
async function save(id: string, body: Content, message: string, start: number) {
  busy.value = true
  status.value = error.value = ''
  try {
    assertResponse(
      await api.PUT('/api/v1/admin/notices/{notice_id}', {
        params: { path: { notice_id: id } },
        headers: csrfHeaders(),
        body,
        signal,
      }),
    )
    draft.value = undefined
    status.value = message
    await load(start)
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
function toggle({ id, title, category, body, visible }: Notice) {
  return save(
    id,
    { title, category, body, visible: !visible },
    visible ? t('公告已隐藏。') : t('公告已发布。'),
    offset.value,
  )
}
const route = useRoute()
onMounted(() => {
  if (route.query.new) edit()
  void load(0)
})
onBeforeUnmount(() => controller.abort())
</script>
<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ t('站点公告') }}</h1>
      <p>{{ t('首页按创建时间展示最近三条已发布公告。') }}</p>
    </header>
    <section class="admin-real-panel" :aria-label="t('公告管理')">
      <div class="admin-actions">
        <h2>{{ t('公告列表') }}</h2>
        <button v-if="!draft" class="admin-primary" :disabled="busy" @click="edit()">
          <UiIcon name="bell" />{{ t('发布公告') }}
        </button>
      </div>
      <p v-if="status" role="status">{{ status }}</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <form
        v-if="draft"
        class="notice-form"
        @submit.prevent="
          save(
            noticeId,
            draft,
            editing ? t('公告已保存。') : t('公告已发布。'),
            editing ? offset : 0,
          )
        "
      >
        <h3>{{ editing ? t('编辑公告') : t('新公告') }}</h3>
        <label>{{ t('标题') }}<input v-model.trim="draft.title" required maxlength="120" /></label>
        <label
          >{{ t('类别') }}<input v-model.trim="draft.category" required maxlength="32"
        /></label>
        <label
          >{{ t('正文')
          }}<textarea v-model="draft.body" required maxlength="4000" rows="5"></textarea>
        </label>
        <div class="admin-actions">
          <button class="admin-primary" :disabled="busy">
            {{ editing ? t('保存修改') : t('确认发布') }}
          </button>
          <button type="button" :disabled="busy" @click="draft = undefined">{{ t('取消') }}</button>
        </div>
      </form>
      <p v-if="busy" role="status">{{ t('正在处理公告…') }}</p>
      <p v-else-if="page && !page.items.length" class="admin-empty">{{ t('暂无公告') }}</p>
      <div v-if="page?.items.length" class="admin-table-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ t('标题 / 类别') }}</th>
              <th>{{ t('创建时间') }}</th>
              <th>{{ t('状态') }}</th>
              <th>{{ t('操作') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in page.items" :key="row.id">
              <td>
                <strong>{{ row.title }}</strong
                ><small>{{ row.category }}</small>
              </td>
              <td>
                <time :datetime="row.created_at">{{ displayTime(row.created_at) }}</time>
              </td>
              <td>
                <span class="admin-status" :class="{ 'is-positive': row.visible }">{{
                  row.visible ? t('已发布') : t('已隐藏')
                }}</span>
              </td>
              <td>
                <div class="admin-actions">
                  <button :disabled="busy || !!draft" @click="edit(row)">{{ t('编辑') }}</button>
                  <button :disabled="busy || !!draft" @click="toggle(row)">
                    {{ row.visible ? t('隐藏') : t('重新发布') }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <nav
        v-if="page && (offset || page.next_offset !== null)"
        class="admin-actions"
        :aria-label="t('公告分页')"
      >
        <button :disabled="busy || !!draft || offset === 0" @click="load(offset - limit)">
          {{ t('上一页') }}
        </button>
        <button
          :disabled="busy || !!draft || page.next_offset === null"
          @click="page.next_offset !== null && load(page.next_offset)"
        >
          {{ t('下一页') }}
        </button>
      </nav>
    </section>
  </div>
</template>
<style scoped>
.notice-form {
  display: grid;
  gap: 16px;
  width: 100%;
  padding: 16px;
  border-radius: 8px;
  background: var(--surface-soft);
}
.notice-form label {
  display: grid;
  gap: 8px;
  min-width: 0;
}
.notice-form textarea {
  resize: vertical;
  padding: 10px;
  font: inherit;
  color: var(--body-ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 7px;
}
</style>
