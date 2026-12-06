<script setup lang="ts">
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { ElInputNumber, ElMessageBox } from 'element-plus'
import { Hide, View } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { adminProblems, type ManagedProblem } from '../api/adminProblems'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { showActionError } from '../lib/actionError'
import { displayTime } from '../lib/presentation'
import { useContestClock } from '../lib/contest'
import AdminProblemCreate from './AdminProblemCreate.vue'
import ContestTempAccountsDialog from './ContestTempAccountsDialog.vue'

const key = String(useRoute().params.key ?? '')
const router = useRouter()
const contest = ref<components['schemas']['ContestSchedule']>()
const event = ref({ key, title: '', starts: '', ends: '' })
const settings = ref({
  format: 'acm' as 'acm' | 'oi',
  participation_mode: 'individual' as 'individual' | 'team',
  max_team_size: 3,
  is_rated: false,
  oi_scoring_mode: 'best' as 'best' | 'last',
  freeze_minutes: 0,
  public_standings: true,
  registration_mode: 'open' as NonNullable<
    components['schemas']['ContestSchedule']['registration_mode']
  >,
  allow_upsolving: true,
  judge_node_group: '',
})
const teamContest = computed(() => settings.value.participation_mode === 'team')
watch(teamContest, (team) => {
  if (!team) return
  settings.value.format = 'acm'
  if (settings.value.registration_mode === 'contest_accounts_only') {
    settings.value.registration_mode = 'open'
  }
})
const networks = ref('')
const password = ref('')
let savedPassword = ''
const reveal = ref(false)
const tempAccounts = ref(false)
const disabling = ref(false)
const now = useContestClock()
const noSemantic = ref(true),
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
  Boolean(contest.value && Date.parse(contest.value.starts_at) <= now.value),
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
      settings.value = {
        format: policy.format ?? 'acm',
        participation_mode: policy.participation_mode ?? 'individual',
        max_team_size: policy.max_team_size ?? 3,
        is_rated: policy.is_rated ?? false,
        oi_scoring_mode: policy.oi_scoring_mode ?? 'best',
        freeze_minutes: policy.freeze_minutes ?? 0,
        public_standings: policy.public_standings ?? true,
        registration_mode: policy.registration_mode ?? 'open',
        allow_upsolving: policy.allow_upsolving ?? true,
        judge_node_group: policy.judge_node_group ?? '',
      }
      savedPassword = password.value = policy.password ?? ''
      networks.value = (policy.allowed_ip_cidrs ?? []).join('\n')
      noSemantic.value = !policy.semantic_completion_enabled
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
      ...settings.value,
      judge_node_group: settings.value.judge_node_group.trim() || null,
      password:
        settings.value.registration_mode === 'password' && password.value !== savedPassword
          ? password.value
          : undefined,
      allowed_ip_cidrs: networks.value
        .split(/\r?\n/)
        .map((entry) => entry.trim())
        .filter(Boolean),
      semantic_completion_enabled: !noSemantic.value,
      agent_disabled: true,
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
      if (signal.aborted) return
      if (policy.registration_mode !== 'password') password.value = ''
      savedPassword = password.value
      reveal.value = false
      saved.value = () => t('比赛设置已保存。')
    } else {
      const form = event.value
      const result = unwrap(
        await api.POST('/api/v1/admin/contest-schedules', {
          body: {
            ...policy,
            contest_format: policy.format === 'oi' ? 'OI' : 'ACM',
            key: form.key.trim(),
            title: form.title.trim(),
            starts_at: new Date(form.starts).toISOString(),
            ends_at: new Date(form.ends).toISOString(),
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
async function disableTempAccounts() {
  disabling.value = true
  try {
    await ElMessageBox.confirm(t('确认禁用本场全部临时赛号？'), t('禁用临时赛号'), {
      type: 'warning',
      confirmButtonText: t('确认'),
      cancelButtonText: t('取消'),
    })
    const { disabled } = unwrap(
      await api.POST('/api/v1/admin/contests/{key}/temp-accounts/disable', {
        params: { path: { key } },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (!signal.aborted) saved.value = () => t('已禁用 {0} 个临时赛号。', disabled)
  } catch (cause) {
    if (cause !== 'cancel' && cause !== 'close' && !signal.aborted) showActionError(cause)
  } finally {
    disabling.value = false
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
          ><strong>{{ contest.title }}</strong>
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
            >{{ t('开始时间（设备时区）')
            }}<input v-model="event.starts" type="datetime-local" required
          /></label>
          <label
            >{{ t('结束时间（设备时区）')
            }}<input v-model="event.ends" type="datetime-local" required :min="event.starts"
          /></label>
        </div>
        <div class="contest-settings">
          <el-form-item :label="t('参赛模式')">
            <el-select
              v-model="settings.participation_mode"
              :aria-label="t('参赛模式')"
              :disabled="fixed"
            >
              <el-option :label="t('个人赛')" value="individual" />
              <el-option :label="t('团队赛')" value="team" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="teamContest" :label="t('队伍人数上限')">
            <ElInputNumber
              v-model="settings.max_team_size"
              :aria-label="t('队伍人数上限')"
              :min="2"
              :max="5"
              :precision="0"
              :value-on-clear="3"
              :disabled="fixed"
            />
          </el-form-item>
          <el-form-item :label="t('赛制')">
            <el-select
              v-model="settings.format"
              :aria-label="t('赛制')"
              :disabled="fixed || teamContest"
            >
              <el-option label="ACM" value="acm" />
              <el-option label="OI" value="oi" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="settings.format === 'oi'" :label="t('OI 取分策略')">
            <el-select
              v-model="settings.oi_scoring_mode"
              :aria-label="t('OI 取分策略')"
              :disabled="fixed"
            >
              <el-option :label="t('最高分')" value="best" />
              <el-option :label="t('最后一次有效提交')" value="last" />
            </el-select>
          </el-form-item>
          <el-form-item :label="t('封榜时长（分钟）')">
            <ElInputNumber
              v-model="settings.freeze_minutes"
              :aria-label="t('封榜时长（分钟）')"
              :min="0"
              :max="2147483647"
              :precision="0"
              :value-on-clear="0"
              :disabled="fixed"
            />
            <span class="contest-field-hint">{{ t('0 表示不封榜') }}</span>
          </el-form-item>
        </div>
        <div class="contest-settings">
          <el-form-item :label="t('计入 CF 评分（Rated）')">
            <el-switch v-model="settings.is_rated" :aria-label="t('计入 CF 评分（Rated）')" />
          </el-form-item>
          <el-form-item :label="t('开启外榜')">
            <el-switch v-model="settings.public_standings" :aria-label="t('开启外榜')" />
          </el-form-item>
          <el-form-item :label="t('专用判题节点组')">
            <el-input
              v-model="settings.judge_node_group"
              maxlength="32"
              :placeholder="t('填写 Worker 标签，留空使用共享节点')"
            />
          </el-form-item>
          <el-form-item :label="t('允许赛后补题')">
            <el-switch v-model="settings.allow_upsolving" :aria-label="t('允许赛后补题')" />
          </el-form-item>
        </div>
        <div class="admin-fields contest-fields">
          <label>
            {{ t('报名模式') }}
            <select v-model="settings.registration_mode" @change="reveal = false">
              <option value="open">{{ t('公开赛') }}</option>
              <option value="password">{{ t('密码赛') }}</option>
              <option v-if="!teamContest" value="contest_accounts_only">{{ t('专场赛') }}</option>
            </select>
          </label>
          <div v-if="settings.registration_mode === 'password'">
            <label for="contest-password">{{ t('比赛密码') }}</label>
            <div class="contest-password">
              <input
                id="contest-password"
                v-model="password"
                :type="reveal ? 'text' : 'password'"
                required
                maxlength="128"
                autocomplete="new-password"
              />
              <el-button
                native-type="button"
                :icon="reveal ? Hide : View"
                :aria-label="reveal ? t('隐藏比赛密码') : t('显示比赛密码')"
                :aria-pressed="reveal"
                @click="reveal = !reveal"
              />
            </div>
          </div>
        </div>
        <el-form-item :label="t('赛时 IP / CIDR 白名单')">
          <el-input
            v-model="networks"
            :aria-label="t('赛时 IP / CIDR 白名单')"
            type="textarea"
            :rows="3"
          />
          <span class="contest-field-hint">{{
            t('每行填写一个 IP 地址或 CIDR 网段，留空不限。')
          }}</span>
        </el-form-item>
        <p v-if="fixed" class="contest-field-hint">
          {{ t('开赛后，赛制、取分策略和封榜时长已锁定。') }}
        </p>
      </form>
      <section v-if="contest && !teamContest" class="admin-real-panel">
        <h2>{{ t('临时赛号') }}</h2>
        <div class="admin-actions">
          <el-button @click="tempAccounts = true">{{ t('生成临时赛号') }}</el-button>
          <el-button type="danger" plain :loading="disabling" @click="disableTempAccounts">
            {{ t('禁用临时赛号') }}
          </el-button>
        </div>
        <ContestTempAccountsDialog
          v-if="tempAccounts"
          :contest-key="key"
          @close="tempAccounts = false"
        />
      </section>
      <section class="admin-real-panel">
        <h2>{{ t('赛时防作弊') }}</h2>
        <div class="admin-actions contest-options">
          <label><input v-model="noSemantic" type="checkbox" />{{ t('禁用语义补全') }}</label>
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
.contest-password {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}
.contest-password input {
  flex: 1;
  min-width: 0;
}
.contest-settings {
  display: grid;
  gap: 0 1rem;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr));
}
.contest-field-hint {
  color: var(--muted);
  font-size: 0.85rem;
  margin-inline-start: 0.5rem;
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
