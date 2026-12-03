<script setup lang="ts">
import RouteProgress from './components/RouteProgress.vue'
import RouteOutlet from './components/RouteOutlet.vue'
import AppLayout from './layouts/AppLayout.vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
</script>

<template>
  <el-config-provider :locale="zhCn">
    <RouteProgress />
    <AppLayout>
      <RouteOutlet />
    </AppLayout>
  </el-config-provider>
</template>
