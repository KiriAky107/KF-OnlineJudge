<script setup lang="ts">
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { computed, ref, watch } from 'vue'
import { useSession } from '../composables/useSession'
const session = useSession()
const draft = ref('')
const busy = ref(false)
const nickname = computed(() => session.user.value?.nickname ?? '')
watch(nickname, (value) => (draft.value = value), { immediate: true })

async function save() {
  if (busy.value || draft.value.trim() === nickname.value) return
  busy.value = true
  try {
    await session.setNickname(draft.value.trim() || null)
  } catch (cause) {
    showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <el-form label-position="top" :disabled="busy" @submit.prevent="save">
    <el-form-item :label="t('展示昵称')">
      <el-input
        v-model="draft"
        maxlength="40"
        autocomplete="nickname"
        :placeholder="t('留空时展示账号')"
      />
    </el-form-item>
    <el-button
      native-type="submit"
      type="primary"
      :loading="busy"
      :disabled="draft.trim() === nickname"
      >{{ t('保存昵称') }}</el-button
    >
    <el-button :disabled="draft === nickname" @click="draft = nickname">{{ t('取消') }}</el-button>
  </el-form>
</template>
