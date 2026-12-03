<script setup lang="ts">
import RouteProgress from './components/RouteProgress.vue'
import RouteOutlet from './components/RouteOutlet.vue'
import AppLayout from './layouts/AppLayout.vue'
import { elementLocale } from './i18n/element'
</script>

<template>
  <el-config-provider :locale="elementLocale">
    <RouteProgress />
    <AppLayout>
      <RouteOutlet />
    </AppLayout>
  </el-config-provider>
</template>
