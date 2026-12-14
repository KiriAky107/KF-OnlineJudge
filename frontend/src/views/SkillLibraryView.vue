<script setup lang="ts">
import HistoryPager from '../components/HistoryPager.vue'

import { useFeedback } from '../i18n/feedback'
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import LoginPrompt from '../components/LoginPrompt.vue'
import DisclosureHeading from '../components/DisclosureHeading.vue'
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { Star, StarFilled } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import type { components } from '../api/generated/schema'
import { createSkillDraft } from '../api/skillDrafts'
import { skillPurposes } from '../api/skillPurposes'
import { csrfHeaders, errorText, unwrap } from '../api/transport'
import PageHeading from '../components/PageHeading.vue'
import PanelCard from '../components/PanelCard.vue'
import SkillDeclaration from '../components/SkillDeclaration.vue'
import SkillRating from '../components/SkillRating.vue'
import SkillReporting from '../components/SkillReporting.vue'
import { useSession } from '../composables/useSession'
import { displayTime } from '../lib/presentation'

type Purpose = components['schemas']['AgentPurpose']
type Published = components['schemas']['PublishedSkill']
const offset = ref(0)
const { user, refresh } = useSession()
const router = useRouter()
const search = ref('')
const purpose = ref<Purpose | ''>('')
const favoritesOnly = ref(false)
const expanded = ref(new Set<string>())
const page = ref<components['schemas']['PublishedSkillPage'] | null>(null)
const error = useFeedback()
const loading = ref(false)
const copying = ref('')
const favoritePending = ref('')
let controller: AbortController | undefined
let copyController: AbortController | undefined
let favoriteController: AbortController | undefined

function filters() {
  return {
    search: search.value.trim(),
    purpose: purpose.value || undefined,
    favorites_only: favoritesOnly.value || undefined,
  }
}
let applied = filters()
async function load(start = 0) {
  if (!start) applied = filters()
  controller?.abort()
  page.value = null
  expanded.value.clear()
  error.value = ''
  loading.value = false
  if (!user.value) return
  controller = new AbortController()
  const { signal } = controller
  loading.value = true
  try {
    const result = unwrap(
      await api.GET('/api/v1/learning/agent/skill-library', {
        params: {
          query: {
            offset: start,
            ...applied,
          },
        },
        signal,
      }),
    )
    if (signal.aborted) return
    if (start && !result.items.length) {
      await load(start - 50)
      return
    }
    page.value = result
    offset.value = start
  } catch (cause) {
    if (!signal.aborted) error.value = () => errorText(cause)
  } finally {
    if (!signal.aborted) loading.value = false
  }
}
async function copy(versionId: string) {
  const owner = user.value?.id
  if (!owner || copying.value) return
  copyController = new AbortController()
  const { signal } = copyController
  copying.value = versionId
  try {
    const draft = await createSkillDraft({ source_version_id: versionId }, owner, signal)
    if (!signal.aborted) {
      await router.push({ path: '/trainings/skill-drafts', query: { draft: draft.draft_id } })
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) copying.value = ''
  }
}
function setExpanded(event: Event, version: string) {
  if ((event.currentTarget as HTMLDetailsElement).open) expanded.value.add(version)
  else expanded.value.delete(version)
}
async function toggleFavorite(item: Published) {
  const catalogRequest = controller
  if (!user.value || !catalogRequest || favoritePending.value) return
  const { signal } = (favoriteController = new AbortController())
  favoritePending.value = item.skill_id
  try {
    const result = unwrap(
      await api.PUT('/api/v1/learning/agent/skill-library/{skill_id}/favorite', {
        params: { path: { skill_id: item.skill_id } },
        body: { favorited: !item.favorited },
        headers: csrfHeaders(),
        signal,
      }),
    )
    if (signal.aborted) return
    if (controller !== catalogRequest || (favoritesOnly.value && !result.favorited)) {
      await load(offset.value)
    } else if (page.value) {
      page.value.items = page.value.items.map((entry) =>
        entry.skill_id === item.skill_id ? { ...entry, favorited: result.favorited } : entry,
      )
    }
  } catch (cause) {
    if (!signal.aborted) showActionError(cause)
  } finally {
    if (!signal.aborted) {
      favoritePending.value = ''
      favoriteController = undefined
    }
  }
}
watch(
  () => user.value?.id,
  () => {
    copyController?.abort()
    favoriteController?.abort()
    copying.value = ''
    favoritePending.value = ''
    void load()
  },
  { immediate: true, flush: 'sync' },
)
onMounted(async () => {
  if (user.value) return
  try {
    await refresh()
  } catch (cause) {
    showActionError(cause)
  }
})
onUnmounted(() => {
  controller?.abort()
  copyController?.abort()
  favoriteController?.abort()
})
</script>

<template>
  <PageHeading :title="t('技能目录')">
    <RouterLink class="el-button" to="/trainings/assistant">{{ t('学习助手') }}</RouterLink>
    <RouterLink class="el-button" to="/trainings/skill-drafts">{{ t('我的草稿') }}</RouterLink>
  </PageHeading>
  <p v-if="error" role="alert">{{ error }}</p>
  <LoginPrompt v-if="!user">{{ t('登录后查看已发布版本') }}</LoginPrompt>
  <PanelCard v-else :title="t('已发布技能')" icon="trainings">
    <form class="filters native-form" @submit.prevent="load()">
      <label>{{ t('名称') }} <input v-model="search" type="search" maxlength="80" /></label>
      <label
        >{{ t('用途') }}
        <select v-model="purpose">
          <option value="">{{ t('全部用途') }}</option>
          <option v-for="(label, value) in skillPurposes" :key="value" :value="value">
            {{ label }}
          </option>
        </select>
      </label>
      <label class="favorite-filter"
        ><input v-model="favoritesOnly" type="checkbox" @change="load()" /> {{ t('仅收藏') }}</label
      >
      <el-button native-type="submit" :loading="loading">{{ t('搜索') }}</el-button>
    </form>
    <p v-if="loading" role="status">{{ t('正在读取目录…') }}</p>
    <p v-else-if="page && !page.items.length">{{ t('没有符合条件的版本。') }}</p>
    <details
      v-for="item in page?.items ?? []"
      :key="item.version_id"
      class="result"
      @toggle="setExpanded($event, item.version_id)"
    >
      <DisclosureHeading icon="trainings"
        >{{ item.document.title }} · v{{ item.version }}</DisclosureHeading
      >
      <p class="small muted">
        {{ skillPurposes[item.document.purpose] }} · {{ item.author }} ·
        {{ displayTime(item.published_at) }}
      </p>
      <SkillDeclaration :declaration="item.document" />
      <RouterLink
        class="el-button"
        :to="{ path: '/trainings/assistant', query: { skill: item.version_id } }"
      >
        {{ t('配置此版本') }}
      </RouterLink>
      <el-button
        :disabled="!!copying"
        :loading="copying === item.version_id"
        @click="copy(item.version_id)"
      >
        {{ t('复制为私有草稿') }}
      </el-button>
      <el-button
        :icon="item.favorited ? StarFilled : Star"
        :type="item.favorited ? 'warning' : 'default'"
        plain
        :disabled="!!favoritePending"
        :loading="favoritePending === item.skill_id"
        :aria-pressed="item.favorited"
        @click="toggleFavorite(item)"
      >
        {{ item.favorited ? t('已收藏') : t('收藏') }}
      </el-button>
      <template v-if="expanded.has(item.version_id)">
        <SkillRating :version-id="item.version_id" />
        <SkillReporting :version-id="item.version_id" />
      </template>
    </details>
    <HistoryPager
      v-if="page"
      :offset="offset"
      :more="page.truncated"
      :busy="loading"
      @change="load()"
    />
  </PanelCard>
</template>

<style scoped>
.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 0.6rem;
}
.filters label {
  display: grid;
  gap: 0.3rem;
}
.filters .favorite-filter {
  display: inline-flex;
  align-items: center;
  align-self: center;
}
.result {
  border-top: 1px solid var(--line);
  margin-top: 0.8rem;
  padding-top: 0.8rem;
  overflow-wrap: anywhere;
}
.result summary {
  cursor: pointer;
  font-weight: 650;
}
</style>
