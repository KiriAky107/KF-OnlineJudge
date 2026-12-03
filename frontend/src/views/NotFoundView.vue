<script setup lang="ts">
import { t } from '../i18n'
import { ElButton, ElResult } from 'element-plus'
</script>

<template>
  <el-result icon="info" :title="t('页面不存在')">
    <template #extra>
      <RouterLink to="/">
        <el-button type="primary"> {{ t('返回首页') }} </el-button>
      </RouterLink>
    </template>
  </el-result>
</template>
