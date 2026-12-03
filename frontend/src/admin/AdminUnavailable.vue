<script setup lang="ts">
import { t } from '../i18n'
import { useRoute } from 'vue-router'
const route = useRoute()
</script>
<template>
  <section class="admin-real-panel admin-access-panel">
    <h1>{{ route.path === '/forbidden' ? t('无题目维护权限') : t('身份服务暂时不可用') }}</h1>
    <div class="admin-actions">
      <RouterLink to="/login" class="admin-link-button">{{ t('更换账号') }}</RouterLink>
      <RouterLink to="/problems" class="admin-link-button">{{ t('重新验证') }}</RouterLink>
    </div>
  </section>
</template>
