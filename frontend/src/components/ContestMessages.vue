<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElDialog, ElMessageBox } from 'element-plus'
import 'element-plus/es/components/dialog/style/css'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { ApiError, assertResponse, csrfHeaders, errorText, unwrap } from '../api/transport'
import { t } from '../i18n'
import { displayTime } from '../lib/presentation'

type Message = components['schemas']['ContestMessage']
const props = defineProps<{
  contestKey: string
  admin: boolean
  ended: boolean
  problems: { version_id: string; label: string; title: string }[]
}>()
const path = { key: props.contestKey }
const inbox = ref<components['schemas']['ContestInbox']>()
const opened = ref(false)
const page = ref(0)
const refresh = ref(0)
const version = ref('')
const status = ref<'' | 'announcements' | 'answered' | 'pending' | 'unread'>('')
const author = ref('')
const since = ref('')
const text = ref('')
const scope = ref('')
const pinned = ref(false)
const publish = ref(false)
const target = ref<Message>()
const replying = computed(() => target.value && !target.value.announcement)
const submitting = ref(false)
const error = ref('')
const formError = ref('')
const unread = computed(() => inbox.value?.messages.filter((m) => m.unread) ?? [])
const editor = ref<HTMLTextAreaElement>()
const lifetime = new AbortController()
let request: AbortController | undefined
let timer: number | undefined

function clearTimer() {
  window.clearTimeout(timer)
}
async function load() {
  clearTimer()
  if (lifetime.signal.aborted) return
  request?.abort()
  const current = new AbortController()
  request = current
  const { signal } = current
  try {
    const result = unwrap(
      await api.GET('/api/v1/contests/{key}/messages', {
        params: {
          path,
          query: {
            summary: !opened.value,
            page: page.value,
            status: status.value || undefined,
            version_id: version.value || undefined,
            author: author.value.trim() || undefined,
            since: since.value ? new Date(since.value).toISOString() : undefined,
          },
        },
        signal,
      }),
    )
    if (!signal.aborted) {
      inbox.value = result
      error.value = ''
    }
  } catch (cause) {
    if (!signal.aborted) {
      if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
        inbox.value = undefined
        reset()
      }
      error.value = errorText(cause)
    }
  } finally {
    if (!signal.aborted && !props.ended && !document.hidden) timer = window.setTimeout(load, 20000)
  }
}
function visibility() {
  if (document.hidden) clearTimer()
  else void load()
}
document.addEventListener('visibilitychange', visibility)
onBeforeUnmount(() => {
  request?.abort()
  lifetime.abort()
  clearTimer()
  document.removeEventListener('visibilitychange', visibility)
})
watch([version, status, author, since], () => {
  page.value = 0
})
watch(
  [opened, refresh, page, version, status, author, since, () => props.ended],
  (_, __, cleanup) => {
    request?.abort()
    clearTimer()
    const wait = window.setTimeout(load, author.value ? 300 : 0)
    cleanup(() => window.clearTimeout(wait))
  },
  { immediate: true },
)
function reset(m?: Message) {
  target.value = m
  publish.value = false
  scope.value = m?.version_id ?? ''
  text.value = m?.announcement ? m.text : ''
  pinned.value = m?.pinned ?? false
  formError.value = ''
  if (m) editor.value?.focus()
}
async function send() {
  if (submitting.value || !text.value.trim()) return
  submitting.value = true
  formError.value = ''
  try {
    const item = target.value
    const options = { headers: csrfHeaders(), signal: lifetime.signal, params: { path } }
    const body = { text: text.value.trim(), version_id: scope.value || null }
    if (!props.admin)
      unwrap(await api.POST('/api/v1/contests/{key}/clarifications', { ...options, body }))
    else if (item && !item.announcement) {
      if (publish.value)
        await ElMessageBox.confirm(
          t('所有参赛者将看到问题原文和回复。请先检查是否含有身份信息或代码。'),
          t('公开回复'),
          { type: 'warning' },
        )
      unwrap(
        await api.POST('/api/v1/admin/contests/{key}/clarifications/{message_id}/reply', {
          ...options,
          params: { path: { ...path, message_id: item.id } },
          body: { text: body.text, public: publish.value },
        }),
      )
    } else
      unwrap(
        await api.POST('/api/v1/admin/contests/{key}/announcements', {
          ...options,
          body: {
            ...body,
            pinned: pinned.value,
            edit_id: item?.id,
            expected_revision: item?.revision,
          },
        }),
      )
    reset()
    page.value = 0
    status.value = ''
    version.value = author.value = since.value = ''
    refresh.value++
  } catch (cause) {
    if (cause !== 'cancel' && cause !== 'close') formError.value = errorText(cause)
  } finally {
    submitting.value = false
  }
}
async function mark() {
  try {
    assertResponse(
      await api.POST('/api/v1/contests/{key}/messages/read', {
        params: { path },
        headers: csrfHeaders(),
        signal: lifetime.signal,
        body: unread.value.map(({ id, revision }) => ({ id, revision })),
      }),
    )
    await load()
  } catch (cause) {
    error.value = errorText(cause)
  }
}
</script>

<template>
  <div class="messages-bar" aria-live="polite">
    <el-button @click="opened = true">{{ t('公告与答疑') }}</el-button>
    <el-tag v-if="inbox?.unread_announcements" type="warning">{{
      t('未读公告 {0}', inbox.unread_announcements)
    }}</el-tag>
    <el-tag v-if="inbox?.unread_replies">{{ t('新回复 {0}', inbox.unread_replies) }}</el-tag>
    <el-tag v-if="admin && inbox?.pending" type="danger">{{
      t('待答复 {0}', inbox.pending)
    }}</el-tag>
    <small v-if="error">{{ error }}</small>
  </div>
  <ElDialog v-model="opened" :title="t('公告与答疑')" width="min(94vw, 780px)" append-to-body>
    <div class="feed">
      <form v-if="!ended" @submit.prevent="send">
        <fieldset :disabled="submitting">
          <div class="tools">
            <strong>{{
              replying ? t('回复提问') : target ? t('修订公告') : admin ? t('发布公告') : t('提问')
            }}</strong>
            <select v-if="!replying" v-model="scope" :aria-label="t('提问范围')">
              <option value="">{{ t('整场比赛') }}</option>
              <option v-for="p in problems" :key="p.version_id" :value="p.version_id">
                {{ p.label }} · {{ p.title }}
              </option>
            </select>
            <label v-if="replying"
              ><input v-model="publish" type="checkbox" /> {{ t('公开回复') }}</label
            >
            <label v-else-if="admin"
              ><input v-model="pinned" type="checkbox" /> {{ t('置顶') }}</label
            >
          </div>
          <blockquote v-if="replying">{{ target?.text }}</blockquote>
          <textarea
            ref="editor"
            v-model="text"
            :aria-label="t('消息内容')"
            rows="3"
            maxlength="3000"
            required
          />
          <div class="tools">
            <small v-if="!admin">{{ t('裁判可匿名公开原文，请勿提交个人信息或代码。') }}</small>
            <el-button v-if="target" @click="reset()">{{ t('取消') }}</el-button>
            <el-button
              type="primary"
              native-type="submit"
              :loading="submitting"
              :disabled="!text.trim()"
              >{{
                replying
                  ? publish
                    ? t('公开回复')
                    : t('私密回复')
                  : admin
                    ? t('发布公告')
                    : t('提问')
              }}</el-button
            >
          </div>
        </fieldset>
      </form>
      <p v-if="formError || error" role="alert">{{ formError || error }}</p>
      <div class="tools">
        <select v-model="version" :aria-label="t('题号')">
          <option value="">{{ t('全部题目') }}</option>
          <option v-for="p in problems" :key="p.version_id" :value="p.version_id">
            {{ p.label }}
          </option>
        </select>
        <select v-model="status" :aria-label="t('状态')">
          <option value="">{{ t('全部') }}</option>
          <option value="unread">{{ t('未读') }}</option>
          <option value="announcements">{{ t('公告') }}</option>
          <option value="pending">{{ t('待答复') }}</option>
          <option value="answered">{{ t('已答复') }}</option>
        </select>
        <template v-if="admin"
          ><input
            v-model="author"
            type="search"
            maxlength="80"
            :placeholder="t('搜索选手或队伍')" /><input
            v-model="since"
            type="datetime-local"
            :aria-label="t('开始时间（设备时区）')"
        /></template>
        <el-button size="small" @click="load">{{ t('刷新') }}</el-button>
        <el-button v-if="unread.length" size="small" @click="mark">{{
          t('本页标为已读')
        }}</el-button>
      </div>
      <article v-for="m in inbox?.messages" :key="m.id" :class="{ fresh: m.unread }">
        <div class="tools">
          <strong>{{
            m.version_id
              ? (problems.find((p) => p.version_id === m.version_id)?.label ?? m.version_id)
              : t('整场比赛')
          }}</strong>
          <span v-if="m.pinned">{{ t('置顶') }}</span>
          <span>{{
            m.announcement
              ? t('公告')
              : !m.reply
                ? t('待答复')
                : m.public
                  ? t('公开回复')
                  : t('私密回复')
          }}</span>
          <small v-if="admin">{{ m.team }} {{ m.author }}</small>
          <small
            >{{ displayTime(m.created_at) }}
            <template v-if="m.revision > 1">
              · {{ m.announcement ? t('已修订') : t('已答复') }}
              {{ displayTime(m.updated_at) }}</template
            ></small
          >
          <el-tag v-if="m.unread" size="small">{{ t('未读') }}</el-tag>
        </div>
        <p>{{ m.text }}</p>
        <blockquote v-if="m.reply">{{ m.reply }}</blockquote>
        <el-button
          v-else-if="admin && !ended"
          size="small"
          :disabled="submitting || !!text.trim()"
          @click="reset(m)"
          >{{ m.announcement ? t('修订公告') : t('回复提问') }}</el-button
        >
      </article>
      <p v-if="inbox && !inbox.messages.length && !error">{{ t('暂无记录') }}</p>
      <div v-if="page || inbox?.more" class="tools">
        <el-button :disabled="!page" @click="page--">{{ t('上一页') }}</el-button
        >{{ page + 1
        }}<el-button :disabled="!inbox?.more" @click="page++">{{ t('下一页') }}</el-button>
      </div>
    </div>
  </ElDialog>
</template>

<style scoped>
.messages-bar,
.tools {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  margin-block: 8px;
}
.feed {
  display: grid;
  gap: 12px;
  overflow: auto;
  max-height: 64vh;
  overflow-wrap: anywhere;
}
article,
fieldset {
  border: 1px solid var(--line);
  padding: 12px;
  border-radius: 8px;
  min-width: 0;
  margin: 0;
}
.fresh {
  border-inline-start: 4px solid var(--accent-ink);
}
textarea,
select,
input:not([type='checkbox']) {
  color: inherit;
  background: transparent;
  border: 1px solid var(--line);
  padding: 7px;
  border-radius: 5px;
  max-width: 100%;
}
textarea {
  width: 100%;
  box-sizing: border-box;
  resize: vertical;
}
p,
blockquote {
  white-space: pre-wrap;
  margin: 8px 0;
}
blockquote {
  background: var(--accent-bg);
  padding: 10px;
  border-radius: 6px;
}
small {
  color: var(--muted);
}
</style>
