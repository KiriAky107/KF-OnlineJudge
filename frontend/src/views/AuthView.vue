<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { type FormInstance, type FormRules } from 'element-plus'
import { useSession } from '../composables/useSession'
import { api } from '../api/client'
import { errorText, unwrap } from '../api/transport'
const route = useRoute()
const router = useRouter()
const registering = computed(() => route.path === '/register')
const form = ref<FormInstance>()
const model = reactive({ username: '', password: '' })
const busy = ref(false)
const registrationEnabled = ref<boolean>()
const createdUsername = ref('')
const error = ref(route.query.unavailable ? '无法连接登录服务。' : '')
const rules: FormRules<typeof model> = {
  username: [
    {
      required: true,
      pattern: /^[a-z0-9_]{3,24}$/,
      message: '使用 3 至 24 位小写字母、数字或下划线',
      trigger: 'blur',
    },
  ],
  password: [
    { required: true, min: 8, max: 128, message: '请输入 8 至 128 位密码', trigger: 'blur' },
  ],
}
onMounted(async () => {
  if (!registering.value) return
  try {
    registrationEnabled.value = unwrap(await api.GET('/api/v1/auth/register')).enabled
  } catch (cause) {
    error.value = errorText(cause)
  }
})

async function submit() {
  if (busy.value) return
  busy.value = true
  try {
    if (!(await form.value?.validate().catch(() => false))) return
    error.value = ''
    if (registering.value) {
      const account = unwrap(await api.POST('/api/v1/auth/register', { body: { ...model } }))
      model.password = ''
      createdUsername.value = account.username
      return
    }
    await useSession().login(model.username, model.password)
    model.password = ''
    const next =
      typeof route.query.next === 'string' &&
      route.query.next.startsWith('/') &&
      !route.query.next.startsWith('//')
        ? route.query.next
        : '/problems'
    await router.replace(next)
  } catch (cause) {
    error.value = errorText(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div class="auth-shell">
    <aside class="auth-art">
      <RouterLink to="/" class="brand"
        ><span class="brand-mark">KF.</span><span class="brand-name">OnlineJudge</span></RouterLink
      >
      <h1>写下思路，<br />开始这一题。</h1>
      <p>练习、竞赛、讨论。<br />每一步，都算数。</p>
    </aside>
    <section class="auth-form">
      <p class="eyebrow">WELCOME TO KF ONLINEJUDGE</p>
      <h2>{{ registering ? '创建你的账号' : '欢迎回来' }}</h2>
      <p v-if="!registering">继续你的算法练习之旅。</p>
      <p v-if="createdUsername" role="status" class="notice-strip">
        账号 {{ createdUsername }} 注册成功，请使用新账号登录。
      </p>
      <p v-else-if="registering && registrationEnabled === false" class="notice-strip">
        本站暂未开放公开注册。如需账号，请联系管理员。
      </p>
      <p v-else-if="registering && registrationEnabled === undefined && !error" role="status">
        正在读取注册设置…
      </p>
      <el-form
        v-else-if="!registering || registrationEnabled"
        ref="form"
        :model="model"
        :rules="rules"
        label-position="top"
        @submit.prevent="submit"
      >
        <el-form-item label="用户名" prop="username"
          ><el-input
            v-model="model.username"
            autocomplete="username"
            aria-label="用户名"
            :placeholder="registering ? '3 至 24 位小写字母、数字或下划线' : undefined"
        /></el-form-item>
        <el-form-item label="密码" prop="password"
          ><el-input
            v-model="model.password"
            type="password"
            :autocomplete="registering ? 'new-password' : 'current-password'"
            :placeholder="registering ? '8 至 128 个字符' : undefined"
            aria-label="密码"
        /></el-form-item>
        <el-button type="primary" native-type="submit" :loading="busy">{{
          registering ? '注册' : '登录'
        }}</el-button>
      </el-form>
      <p v-if="error" role="alert" class="notice-strip">{{ error }}</p>
      <p v-if="!registering" class="form-help" style="margin-top: 14px">
        草稿只保存在当前浏览器，重新登录后可继续编辑。
      </p>
      <div class="auth-links">
        <RouterLink to="/">← 返回首页</RouterLink
        ><RouterLink
          :to="{ path: registering ? '/login' : '/register', query: { next: route.query.next } }"
          >{{ registering ? '已有账号？去登录' : '还没有账号？去注册' }}</RouterLink
        >
      </div>
    </section>
  </div>
</template>
