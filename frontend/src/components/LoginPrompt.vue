<script setup lang="ts">
import { t } from '../i18n'
import { useRoute } from 'vue-router'
import { Lock } from '@element-plus/icons-vue'
const route = useRoute()
</script>
<template>
  <span class="login-prompt"
    ><el-icon aria-hidden="true"><Lock /></el-icon>
    <span
      ><slot>{{ t('此操作需要登录') }}</slot></span
    >
    <RouterLink
      class="el-button el-button--primary el-button--small is-plain"
      :to="{ path: '/login', query: { next: route.fullPath } }"
      >{{ t('去登录') }}</RouterLink
    >
  </span>
</template>

<style scoped>
.login-prompt {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.5rem;
  color: var(--el-text-color-regular);
  font-size: 0.875rem;
}
.login-prompt > .el-icon {
  color: var(--el-color-primary);
}
</style>
