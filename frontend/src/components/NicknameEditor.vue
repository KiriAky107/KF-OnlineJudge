<script setup lang="ts">
import { t } from '../i18n'
import { showActionError } from '../lib/actionError'
import { ref } from 'vue'
import { useSession } from '../composables/useSession'
const session = useSession()
const editing = ref(false)
const draft = ref('')
const busy = ref(false)
function edit() {
  draft.value = session.user.value?.nickname ?? ''
  editing.value = true
}
async function save() {
  busy.value = true
  try {
    await session.setNickname(draft.value.trim() || null)
    editing.value = false
  } catch (cause) {
    showActionError(cause)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <button v-if="!editing" class="text-link edit-name" @click="edit">{{ t('修改昵称') }}</button>
  <form v-else class="nickname-form" @submit.prevent="save">
    <label
      >{{ t('展示昵称')
      }}<input
        v-model="draft"
        maxlength="40"
        autocomplete="nickname"
        :placeholder="t('留空时展示账号')"
    /></label>
    <el-button native-type="submit" size="small" type="primary" :loading="busy">{{
      t('保存昵称')
    }}</el-button>
    <el-button size="small" :disabled="busy" @click="editing = false">{{ t('取消') }}</el-button>
  </form>
</template>
<style scoped>
.edit-name {
  border: 0;
  background: transparent;
  font: inherit;
  font-size: 0.85em;
}
.nickname-form {
  margin-top: 0.5rem;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}
.nickname-form input {
  margin-left: 0.4rem;
  max-width: 12em;
}
</style>
