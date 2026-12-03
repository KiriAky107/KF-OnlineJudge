<script setup lang="ts">
import { t } from '../i18n'
import { ref, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import { csrfHeaders, unwrap } from '../api/transport'
import { showActionError } from '../lib/actionError'
import { newRequestId } from '../lib/requestCrypto'
import { visibilityNames, type Visibility, type ProblemLanguage } from './problemSettings'
import ProblemJudgingSettings from './ProblemJudgingSettings.vue'
import StatementAuthor from './StatementAuthor.vue'
import type { ManagedProblem } from '../api/adminProblems'

const props = defineProps<{ inContest?: boolean }>()
const emit = defineEmits<{ created: [problem: ManagedProblem]; cancel: [] }>()
const router = useRouter()
const slug = ref(''),
  title = ref(''),
  statement = ref('')
const visibility = ref<Visibility>(props.inContest ? 'contest_only' : 'public')
const languages = ref<ProblemLanguage[]>(['cpp20'])
const cases = ref([{ input: '', output: '' }])
const busy = ref(false)
const controller = new AbortController()
let intent = '',
  operation = ''
onBeforeUnmount(() => controller.abort())
async function publish() {
  if (busy.value || !languages.value.length) return
  busy.value = true
  try {
    const body = {
      slug: slug.value.trim(),
      title: title.value.trim(),
      statement: statement.value,
      visibility: visibility.value,
      languages: languages.value,
      cases: cases.value,
    }
    const fingerprint = JSON.stringify(body)
    if (intent !== fingerprint) {
      operation = newRequestId()
      intent = fingerprint
    }
    const receipt = unwrap(
      await api.POST('/api/v1/admin/problems', {
        body: { ...body, operation_id: operation },
        headers: csrfHeaders(),
        signal: controller.signal,
      }),
    )
    if (props.inContest) emit('created', receipt.problem)
    else await router.push({ name: 'admin-problem-editor', params: { id: receipt.problem.id } })
  } catch (cause) {
    if (!controller.signal.aborted) showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <form class="admin-management" @submit.prevent="publish">
    <header class="admin-page-heading">
      <h1>{{ inContest ? t('新建赛题') : t('新建题目') }}</h1>
    </header>
    <section class="admin-real-panel">
      <h2>{{ t('基本信息') }}</h2>
      <div class="admin-fields">
        <label
          >{{ t('题目标识')
          }}<input v-model="slug" required pattern="[a-z0-9][a-z0-9_\-]{0,63}" maxlength="64"
        /></label>
        <label>{{ t('题目标题') }}<input v-model="title" required maxlength="160" /></label>
        <label v-if="!inContest"
          >{{ t('可见性')
          }}<select v-model="visibility">
            <option v-for="(name, id) in visibilityNames" :key="id" :value="id">{{ name }}</option>
          </select></label
        >
      </div>
      <h3>{{ t('题目描述') }}</h3>
      <StatementAuthor v-model="statement" publishing />
    </section>
    <section class="admin-real-panel">
      <h2>{{ t('隐藏测试数据') }}</h2>
      <div v-for="(item, i) in cases" :key="i" class="admin-fields">
        <label
          >{{ t('测试 {0} 输入', i + 1)
          }}<textarea v-model="item.input" maxlength="65536" rows="3" />
        </label>
        <label
          >{{ t('期望输出') }}<textarea v-model="item.output" maxlength="65536" rows="3" />
        </label>
        <button v-if="cases.length > 1" type="button" @click="cases.splice(i, 1)">
          {{ t('移除测试') }}
        </button>
      </div>
      <button
        type="button"
        :disabled="cases.length >= 16"
        @click="cases.push({ input: '', output: '' })"
      >
        {{ t('添加测试点') }}
      </button>
    </section>
    <section class="admin-real-panel">
      <h2>{{ t('判题配置') }}</h2>
      <ProblemJudgingSettings v-model="languages" :disabled="busy" />
    </section>
    <div class="admin-actions">
      <button
        class="admin-link-button admin-primary"
        type="submit"
        :disabled="busy || !statement.trim() || !languages.length"
      >
        {{ inContest ? t('创建并加入赛题') : t('创建题目') }}
      </button>
      <button
        v-if="inContest"
        type="button"
        class="admin-link-button"
        :disabled="busy"
        @click="emit('cancel')"
      >
        {{ t('取消新建') }}
      </button>
    </div>
  </form>
</template>
