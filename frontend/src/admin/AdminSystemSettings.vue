<script setup lang="ts">
import { computed, defineAsyncComponent } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { t } from '../i18n'
import AdminAssistantApi from './AdminAssistantApi.vue'
import AdminSiteSettings from './AdminSiteSettings.vue'

const AdminAgentSettings = defineAsyncComponent(() => import('./AdminAgentSettings.vue'))
const AdminSmtp = defineAsyncComponent(() => import('./AdminSmtp.vue'))
const route = useRoute()
const router = useRouter()
const tab = computed({
  get: () =>
    route.query.tab === 'smtp' || route.query.tab === 'assistant' || route.query.tab === 'agent'
      ? route.query.tab
      : 'site',
  set: (value) => {
    void router.replace({ query: { ...route.query, tab: value === 'site' ? undefined : value } })
  },
})
</script>

<template>
  <div class="admin-management">
    <header class="admin-page-heading">
      <h1>{{ t('系统设置') }}</h1>
    </header>
    <el-tabs v-model="tab">
      <el-tab-pane name="site" :label="t('站点与注册设置')" lazy>
        <AdminSiteSettings />
      </el-tab-pane>
      <el-tab-pane name="smtp" :label="t('注册邮件设置（SMTP）')" lazy>
        <AdminSmtp />
      </el-tab-pane>
      <el-tab-pane name="assistant" :label="t('学习助手 API 配置')" lazy>
        <AdminAssistantApi />
      </el-tab-pane>
      <el-tab-pane name="agent" :label="t('Agent 与 MCP')" lazy>
        <AdminAgentSettings />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>
