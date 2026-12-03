<script setup lang="ts">
import { showActionError } from '../lib/actionError'
import { onMounted, ref } from 'vue'
import { useSession } from '../composables/useSession'
import EmptyState from '../components/EmptyState.vue'
const done = ref(false)
const busy = ref(false)
const failed = ref(false)
async function logout() {
  if (busy.value) return
  busy.value = true
  failed.value = false
  try {
    await useSession().logout()
    done.value = true
  } catch (cause) {
    failed.value = true
    showActionError(cause)
  } finally {
    busy.value = false
  }
}
onMounted(logout)
</script>
<template>
  <div class="panel" style="max-width: 650px; margin: 50px auto">
    <EmptyState
      :title="done ? '已退出登录' : failed ? '退出登录失败' : '正在退出登录'"
      description="当前浏览器的题目草稿已保留。"
    >
      <el-button v-if="failed" :loading="busy" @click="logout">重试退出</el-button>
      <RouterLink to="/login"><el-button type="primary">去登录</el-button></RouterLink>
    </EmptyState>
  </div>
</template>
