<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { adminProblems, type ManagedProblem } from '../api/adminProblems'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { showActionError } from '../lib/actionError'
import { displayTime } from '../lib/presentation'
import AdminProblemCreate from './AdminProblemCreate.vue'

const key = String(useRoute().params.key ?? '')
const router = useRouter()
const contest = ref<components['schemas']['ContestSchedule']>()
const event = ref({ key, title: '', starts: '', ends: '', format: 'ACM' as 'ACM' | 'OI' })
const noSemantic = ref(true),
  noAgent = ref(true),
  noDiscussion = ref(true)
const selected = ref<{ id: string; title: string }[]>([])
const query = ref(''),
  matches = ref<ManagedProblem[]>([]),
  next = ref<string | null>(null)
const creating = ref(false),
  busy = ref(false),
  loading = ref(Boolean(key)),
  searching = ref(false)
const error = useFeedback(),
  saved = useFeedback()
const fixed = computed(() =>
  Boolean(contest.value && Date.parse(contest.value.starts_at) <= Date.now()),
)
const controller = new AbortController()
const { signal } = controller
let searchRequest: AbortController | undefined
onBeforeUnmount(() => {
  controller.abort()
  searchRequest?.abort()
})

async function search(append = false) {
  searchRequest?.abort()
  const current = new AbortController()
  searchRequest = current
  searching.value = true
  try {
    const page = await adminProblems.page(
      current.signal,
      append ? (next.value ?? undefined) : undefined,
      true,
      { search: query.value.trim() || undefined },
    )
    const items = page.items.filter(
      (item) => item.active_version_id && item.visibility !== 'hidden',
    )
    matches.value = append ? [...matches.value, ...items] : items
    next.value = page.next_after
  } catch (cause) {
    if (!current.signal.aborted) showActionError(cause)
  } finally {
    if (!current.signal.aborted) searching.value = false
  }
}
onMounted(async () => {
  if (key) {
    try {
      const params = { path: { key } }
      const [schedule, policy] = await Promise.all([
        api.GET('/api/v1/contests/{key}', { params, signal }).then(unwrap),
        api
          .GET('/api/v1/admin/contest-schedules/{key}/editor-policy', { params, signal })
          .then(unwrap),
      ])
      contest.value = schedule
      noSemantic.value = !policy.semantic_completion_enabled
      noAgent.value = policy.agent_disabled ?? true
      noDiscussion.value = policy.discussion_disabled ?? true
      selected.value = policy.version_ids.map((id) => ({ id, title: policy.titles[id] ?? id }))
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    } finally {
      loading.value = false
    }
  }
  if (!fixed.value && !signal.aborted) await search()
})
function toggle(item: ManagedProblem) {
  const id = item.active_version_id!
  const i = selected.value.findIndex((v) => v.id === id)
  if (i !== -1) selected.value.splice(i, 1)
  else selected.value.push({ id, title: item.title ?? item.slug })
  saved.value = ''
}
function move(i: number, offset: number) {
  const item = selected.value.splice(i, 1)[0]!
  selected.value.splice(i + offset, 0, item)
  saved.value = ''
}
function created(item: ManagedProblem) {
  toggle(item)
  creating.value = false
  saved.value = () => t('已创建仅比赛可见的题目，并加入当前赛题列表。保存比赛后生效。')
}
async function save() {
  if (busy.value) return
  busy.value = true
  saved.value = ''
  try {
    const policy = {
      semantic_completion_enabled: !noSemantic.value,
      agent_disabled: noAgent.value,
      discussion_disabled: noDiscussion.value,
      version_ids: selected.value.map((p) => p.id),
    }
    const headers = csrfHeaders()
    if (key) {
      unwrap(
        await api.PUT('/api/v1/admin/contest-schedules/{key}/editor-policy', {
          body: policy,
          headers,
          params: { path: { key } },
          signal,
        }),
      )
      saved.value = () => t('比赛设置已保存。')
    } else {
      const form = event.value
      const result = unwrap(
        await api.POST('/api/v1/admin/contest-schedules', {
          body: {
            ...policy,
            key: form.key.trim(),
            title: form.title.trim(),
            starts_at: new Date(form.starts).toISOString(),
            ends_at: new Date(form.ends).toISOString(),
            contest_format: form.format,
          },
          headers,
          signal,
        }),
      )
      await router.replace('/contests/' + result.key + '/edit')
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ key ? t('管理比赛') : t('新建比赛') }}</h1>
    </header>
    <p v-if="loading" role="status">{{ t('正在读取比赛…') }}</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <template v-else>
      <form id="contest-form" class="admin-real-panel" @submit.prevent="save">
        <h2>{{ t('基本信息与时间赛制') }}</h2>
        <template v-if="contest"
          ><strong>{{ contest.title }} · {{ contest.contest_format }}</strong>
          <p>
            {{
              t(
                '{0} · {1} 至 {2}',
                contest.key,
                displayTime(contest.starts_at),
                displayTime(contest.ends_at),
              )
            }}
          </p></template
        >
        <div v-else class="admin-fields contest-fields">
          <label
            >{{ t('赛事编号')
            }}<input
              v-model="event.key"
              required
              maxlength="80"
              pattern="[a-z0-9][a-z0-9_\-]{0,79}"
          /></label>
          <label>{{ t('比赛名称') }}<input v-model="event.title" required maxlength="120" /></label>
          <label
            >{{ t('赛制')
            }}<select v-model="event.format">
              <option>ACM</option>
              <option>OI</option>
            </select></label
          >
          <label
            >{{ t('开始时间（设备时区）')
            }}<input v-model="event.starts" type="datetime-local" required
          /></label>
          <label
            >{{ t('结束时间（设备时区）')
            }}<input v-model="event.ends" type="datetime-local" required :min="event.starts"
          /></label>
        </div>
      </form>
      <section class="admin-real-panel">
        <h2>{{ t('赛时防作弊') }}</h2>
        <div class="admin-actions contest-options">
          <label><input v-model="noSemantic" type="checkbox" />{{ t('禁用语义补全') }}</label>
          <label><input v-model="noAgent" type="checkbox" />{{ t('禁用学习 Agent') }}</label>
          <label><input v-model="noDiscussion" type="checkbox" />{{ t('禁用讨论与题解') }}</label>
        </div>
      </section>
      <section class="admin-real-panel">
        <div class="panel-title">
          <h2>{{ t('赛题管理') }}</h2>
          <button
            v-if="!fixed && !creating"
            type="button"
            :disabled="selected.length >= 24"
            @click="creating = true"
          >
            {{ t('赛内新建题目') }}
          </button>
        </div>
        <p v-if="fixed">{{ t('比赛已开始，赛题及顺序已锁定。') }}</p>
        <form v-else class="admin-actions" @submit.prevent="search()">
          <label
            >{{ t('遴选已有题目')
            }}<input v-model="query" :placeholder="t('题号或标题')" maxlength="80"
          /></label>
          <button :disabled="searching">{{ t('搜索') }}</button>
        </form>
        <div v-if="!fixed" class="contest-candidates">
          <label v-for="p in matches" :key="p.id"
            ><input
              type="checkbox"
              :checked="selected.some((s) => s.id === p.active_version_id)"
              :disabled="
                selected.length >= 24 && !selected.some((s) => s.id === p.active_version_id)
              "
              @change="toggle(p)"
            />{{ p.title }} <small>{{ p.slug }}</small></label
          >
          <button v-if="next" :disabled="searching" @click="search(true)">
            {{ t('更多题目') }}
          </button>
          <p v-if="!searching && !matches.length">{{ t('本页没有可遴选的题目。') }}</p>
        </div>
        <h3>{{ t('已选赛题（{0} / 24）', selected.length) }}</h3>
        <ol class="selected-problems">
          <li v-for="(item, i) in selected" :key="item.id">
            <b>{{ String.fromCharCode(65 + i) }}</b
            ><strong>{{ item.title }}</strong>
            <div v-if="!fixed" class="admin-actions">
              <button :disabled="i === 0" @click="move(i, -1)">{{ t('上移') }}</button
              ><button :disabled="i === selected.length - 1" @click="move(i, 1)">
                {{ t('下移') }}</button
              ><button @click="selected.splice(i, 1)">{{ t('移除') }}</button>
            </div>
          </li>
        </ol>
      </section>
      <AdminProblemCreate
        v-if="creating"
        in-contest
        @created="created"
        @cancel="creating = false"
      />
      <p v-if="saved" class="admin-feedback" role="status">{{ saved }}</p>
      <div class="admin-actions">
        <el-button
          type="primary"
          native-type="submit"
          form="contest-form"
          :disabled="creating"
          :loading="busy"
          >{{ key ? t('保存比赛设置') : t('发布比赛') }}</el-button
        ><RouterLink to="/contests">{{ t('返回比赛列表') }}</RouterLink>
      </div>
    </template>
  </div>
</template>
<style scoped>
.contest-fields {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr));
}
.contest-options {
  gap: 24px;
}
.contest-candidates {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
}
.contest-candidates label {
  border: 1px solid var(--line);
  padding: 8px 12px;
  border-radius: 7px;
}
.contest-candidates small {
  color: var(--muted);
}
.selected-problems {
  list-style: none;
  padding: 0;
  margin: 0;
  width: 100%;
}
.selected-problems li {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
  padding: 8px 0;
  border-top: 1px solid var(--line);
}
.selected-problems b {
  color: var(--accent-ink);
  background: var(--accent-bg);
  padding: 5px 10px;
  border-radius: 5px;
}
.selected-problems .admin-actions {
  margin-left: auto;
}
</style>
