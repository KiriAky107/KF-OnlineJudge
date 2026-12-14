<script setup lang="ts">
import { useUnsavedChanges } from '../composables/useUnsavedChanges'
import ContestMessages from '../components/ContestMessages.vue'
import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { ElDialog, ElInputNumber, ElMessageBox } from 'element-plus'
import { Hide, View } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { adminProblems, type ManagedProblem } from '../api/adminProblems'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import { showActionError } from '../lib/actionError'
import { displayTime } from '../lib/presentation'
import { contestProblemLabel, useContestClock } from '../lib/contest'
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
const problemLimit = 24
const selected = ref<{ id: string; title: string; slug?: string }[]>([])
const selectedIds = computed(() => new Set(selected.value.map(({ id }) => id)))
const query = ref('')
const appliedQuery = ref('')
const matches = ref<ManagedProblem[]>([])
const cursors = ref<(string | undefined)[]>([undefined])
const next = ref<string | null>(null)
const searchError = useFeedback()
const creating = ref(false),
  busy = ref(false),
  loading = ref(Boolean(key)),
  searching = ref(false)
const error = useFeedback(),
  saved = useFeedback()
const fixed = computed(() =>
  Boolean(contest.value && Date.parse(contest.value.starts_at) <= now.value),
)
const draft = () => [
  event.value,
  settings.value,
  networks.value,
  password.value,
  noSemantic.value,
  noDiscussion.value,
  selected.value,
]
const { accept, status } = useUnsavedChanges(() => [JSON.stringify(draft())], busy)
const preview = ref(false)
const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone
const start = computed(() => Date.parse(event.value.starts))
const end = computed(() => Date.parse(event.value.ends))
const ended = computed(() => !!contest.value && now.value >= Date.parse(contest.value.ends_at))
function review() {
  if (creating.value || busy.value) return
  if (key) void save()
  else preview.value = true
}
const controller = new AbortController()
const { signal } = controller
let searchRequest: AbortController | undefined
onBeforeUnmount(() => {
  controller.abort()
  searchRequest?.abort()
})

async function search(pages: (string | undefined)[]) {
  searchRequest?.abort()
  const current = new AbortController()
  searchRequest = current
  searching.value = true
  searchError.value = ''
  try {
    const page = await adminProblems.page(current.signal, pages.at(-1), true, {
      limit: 8,
      search: appliedQuery.value || undefined,
    })
    if (current.signal.aborted) return
    matches.value = page.items.filter(
      (item) => item.active_version_id && item.visibility !== 'hidden',
    )
    cursors.value = pages
    next.value = page.next_after
  } catch (cause) {
    if (!current.signal.aborted) searchError.value = () => errorText(cause)
  } finally {
    if (!current.signal.aborted) searching.value = false
  }
}
function runSearch() {
  appliedQuery.value = query.value.trim()
  cursors.value = [undefined]
  next.value = null
  matches.value = []
  void search(cursors.value)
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
      selected.value = policy.version_ids.map((id) => ({
        id,
        title: policy.titles[id] ?? id,
        slug: policy.slugs?.[id],
      }))
      accept()
    } catch (cause) {
      if (!signal.aborted) error.value = () => errorText(cause)
    } finally {
      loading.value = false
    }
  }
  if (!fixed.value && !error.value && !signal.aborted) runSearch()
})
function add(item: ManagedProblem) {
  const id = item.active_version_id
  if (!id || selectedIds.value.has(id) || selected.value.length >= problemLimit) return
  selected.value.push({ id, title: item.title ?? item.slug, slug: item.slug })
  saved.value = ''
}
function remove(id: string) {
  selected.value = selected.value.filter((item) => item.id !== id)
  saved.value = ''
}
function move(i: number, offset: number) {
  const item = selected.value.splice(i, 1)[0]!
  selected.value.splice(i + offset, 0, item)
  saved.value = ''
}
function created(item: ManagedProblem) {
  add(item)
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
      accept(true)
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
      accept(true)
      preview.value = false
      await router.replace('/contests/' + result.key + '/edit')
    }
  } catch (cause) {
    preview.value = false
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
      <section v-if="contest" class="admin-real-panel">
        <h2>{{ t('赛事运营') }} · {{ ended ? t('已结束') : fixed ? t('进行中') : t('未开始') }}</h2>
        <nav class="admin-actions">
          <a :href="'/contests/' + key + '?tab=registrations'" target="_blank" rel="noopener">{{
            t('报名名单')
          }}</a>
          <a :href="'/contests/' + key + '?tab=standings'" target="_blank" rel="noopener">{{
            t('榜单与解封')
          }}</a>
          <RouterLink to="/contests">{{ t('比赛结算') }}</RouterLink>
          <RouterLink to="/judges">{{ t('判题节点与队列') }}</RouterLink>
        </nav>
        <ContestMessages
          v-if="fixed"
          :contest-key="key"
          admin
          :ended="ended"
          :problems="
            selected.map((p, i) => ({
              version_id: p.id,
              title: p.title,
              label: contestProblemLabel(i),
            }))
          "
        />
      </section>
      <p role="status">{{ status }}</p>
      <p>
        {{
          t(
            '创建后编号、名称和时间固定。开赛前可调整赛题顺序、版本、赛制和封榜设置。已有报名时不能切换参赛模式。',
          )
        }}
      </p>
      <p v-if="fixed">
        {{ t('开赛后赛题、参赛模式与计分规则锁定，仍可维护报名、网络和讨论策略。') }}
      </p>
      <form id="contest-form" class="admin-real-panel" :inert="busy" @submit.prevent="review">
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
      <section class="admin-real-panel" :inert="busy">
        <h2>{{ t('赛时防作弊') }}</h2>
        <div class="admin-actions contest-options">
          <label><input v-model="noSemantic" type="checkbox" />{{ t('禁用语义补全') }}</label>
          <label><input v-model="noDiscussion" type="checkbox" />{{ t('禁用讨论与题解') }}</label>
        </div>
      </section>
      <section class="admin-real-panel contest-problems" :inert="busy">
        <div class="panel-title">
          <h2>{{ t('赛题管理') }}</h2>
          <el-button
            v-if="!fixed && !creating"
            :disabled="selected.length >= problemLimit"
            @click="creating = true"
            >{{ t('赛内新建题目') }}</el-button
          >
        </div>
        <p v-if="fixed">{{ t('比赛已开始，赛题及顺序已锁定。') }}</p>
        <div class="problem-picker" :class="{ 'with-catalog': !fixed }">
          <section v-if="!fixed" aria-labelledby="contest-catalog-title">
            <h3 id="contest-catalog-title">{{ t('遴选已有题目') }}</h3>
            <form class="problem-search" @submit.prevent="runSearch">
              <el-input
                v-model="query"
                :aria-label="t('按题号或标题搜索')"
                :placeholder="t('题号或标题')"
                maxlength="80"
                clearable
              />
              <el-button native-type="submit" :loading="searching">{{ t('搜索') }}</el-button>
            </form>
            <p v-if="searchError" role="alert">{{ searchError }}</p>
            <p v-else-if="!searching && !matches.length" class="admin-muted">
              {{ t('本页没有可遴选的题目。') }}
            </p>
            <ul v-if="matches.length" class="problem-list" :aria-busy="searching">
              <li v-for="item in matches" :key="item.id">
                <div class="problem-name">
                  <strong>{{ item.title ?? item.slug }}</strong>
                  <small>{{ item.slug }}</small>
                </div>
                <el-button
                  v-if="item.active_version_id && selectedIds.has(item.active_version_id)"
                  size="small"
                  @click="remove(item.active_version_id)"
                  >{{ t('移除') }}</el-button
                >
                <el-button
                  v-else
                  size="small"
                  :disabled="creating || selected.length >= problemLimit"
                  @click="add(item)"
                  >{{ t('添加') }}</el-button
                >
              </li>
            </ul>
            <div class="problem-pagination">
              <el-button
                size="small"
                :disabled="searching || cursors.length === 1"
                @click="search(cursors.slice(0, -1))"
                >{{ t('上一页') }}</el-button
              >
              <span class="admin-muted" aria-live="polite">{{
                t('第 {0} 页', cursors.length)
              }}</span>
              <el-button
                size="small"
                :disabled="searching || !next"
                @click="next && search([...cursors, next])"
                >{{ t('下一页') }}</el-button
              >
            </div>
          </section>
          <section aria-labelledby="contest-selected-title">
            <h3 id="contest-selected-title">{{ t('已选赛题（{0} / 24）', selected.length) }}</h3>
            <p v-if="!selected.length" class="admin-muted">{{ t('尚未选择赛题。') }}</p>
            <ol v-else class="problem-list">
              <li v-for="(item, i) in selected" :key="item.id">
                <b class="contest-problem-label">{{ contestProblemLabel(i) }}</b>
                <div class="problem-name">
                  <strong>{{ item.title }}</strong>
                  <small v-if="item.slug">{{ item.slug }}</small>
                </div>
                <div v-if="!fixed" class="problem-row-actions">
                  <el-button size="small" :disabled="i === 0" @click="move(i, -1)">{{
                    t('上移')
                  }}</el-button>
                  <el-button
                    size="small"
                    :disabled="i === selected.length - 1"
                    @click="move(i, 1)"
                    >{{ t('下移') }}</el-button
                  >
                  <el-button size="small" @click="remove(item.id)">{{ t('移除') }}</el-button>
                </div>
              </li>
            </ol>
          </section>
        </div>
      </section>
      <AdminProblemCreate
        v-if="creating"
        in-contest
        @created="created"
        @cancel="creating = false"
      />
      <ElDialog
        v-model="preview"
        :title="t('发布前确认')"
        width="min(94vw,680px)"
        :show-close="!busy"
        :close-on-click-modal="false"
        :close-on-press-escape="!busy"
      >
        <template v-if="preview">
          <h3>{{ event.key }} · {{ event.title }}</h3>
          <p>
            {{ timezone }} · {{ event.starts.replace('T', ' ') }} →
            {{ event.ends.replace('T', ' ') }} · {{ t('{0} 分钟', (end - start) / 60000) }}
          </p>
          <p v-if="!(end > start)" role="alert">{{ t('结束时间须晚于开始时间。') }}</p>
          <p>
            {{ settings.format.toUpperCase() }}
            {{
              settings.format === 'oi'
                ? settings.oi_scoring_mode === 'best'
                  ? t('最高分')
                  : t('最后一次有效提交')
                : ''
            }}
            · {{ settings.is_rated ? 'Rated' : 'Unrated' }} ·
            {{ teamContest ? t('团队赛，最多 {0} 人', settings.max_team_size) : t('个人赛') }}
          </p>
          <p>
            {{
              settings.registration_mode === 'open'
                ? t('公开赛')
                : settings.registration_mode === 'password'
                  ? t('密码赛')
                  : t('专场赛')
            }}
            · {{ networks || t('不限网络') }}
          </p>
          <p>
            {{ settings.public_standings ? t('开启外榜') : t('关闭外榜') }} ·
            {{
              settings.freeze_minutes
                ? t(
                    '封榜开始 {0}',
                    new Date(
                      Math.max(start, end - settings.freeze_minutes * 60000),
                    ).toLocaleString(),
                  )
                : t('不封榜')
            }}
          </p>
          <h3>{{ t('已选赛题（{0} / 24）', selected.length) }}</h3>
          <p v-for="(item, i) in selected" :key="item.id">
            {{ contestProblemLabel(i) }} · {{ item.title }} <small>{{ item.id }}</small>
          </p>
          <p v-if="!selected.length">{{ t('尚未选择赛题。') }}</p>
          <p>
            {{
              t(
                '创建后编号、名称和时间固定。开赛前可调整赛题顺序、版本、赛制和封榜设置。已有报名时不能切换参赛模式。',
              )
            }}
          </p>
        </template>
        <template #footer
          ><el-button :disabled="busy" @click="preview = false">{{ t('取消') }}</el-button
          ><el-button type="primary" :loading="busy" :disabled="!(end > start)" @click="save">{{
            t('发布比赛')
          }}</el-button></template
        >
      </ElDialog>
      <p v-if="saved" class="admin-feedback" role="status">{{ saved }}</p>
      <div class="admin-actions">
        <el-button
          type="primary"
          native-type="submit"
          form="contest-form"
          :disabled="creating"
          :loading="busy"
          >{{ key ? t('保存比赛设置') : t('预览比赛') }}</el-button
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
.contest-problems {
  justify-items: stretch;
}
.problem-picker {
  display: grid;
  gap: 20px;
}
.problem-picker.with-catalog {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 390px), 1fr));
}
.problem-picker section {
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.problem-picker h3 {
  margin: 0 0 12px;
}
.problem-search,
.problem-pagination,
.problem-row-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.problem-search,
.problem-pagination {
  margin-block: 12px;
}
.problem-search :deep(.el-input__inner) {
  min-height: unset;
  padding: 0;
  border: 0;
  background: transparent;
}
.problem-pagination {
  justify-content: space-between;
  margin-bottom: 0;
}
.problem-list {
  list-style: none;
  padding: 0;
  margin: 0;
}
.problem-list li {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
  padding: 8px 0;
  border-top: 1px solid var(--line);
}
.problem-name {
  display: grid;
  flex: 1 1 110px;
  gap: 3px;
  min-width: 0;
}
.problem-name small {
  color: var(--muted);
}
.contest-problem-label {
  min-width: 28px;
  padding: 4px 6px;
  border-radius: 5px;
  color: var(--accent-ink);
  background: var(--accent-bg);
  text-align: center;
}
.problem-row-actions {
  flex-wrap: wrap;
  margin-inline-start: auto;
}
.problem-row-actions :deep(.el-button + .el-button) {
  margin-inline-start: 0;
}
.problem-picker :deep(.el-button--small) {
  min-height: 28px;
  padding: 4px 9px;
  font-size: 12px;
}
</style>
