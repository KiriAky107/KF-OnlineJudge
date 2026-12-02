<script setup lang="ts">
import { ref } from 'vue'
import { Check, Position } from '@element-plus/icons-vue'
import { useDiscussionSubmit } from '../composables/useDiscussionSubmit'

const props = defineProps<{
  bodyLabel?: string
  initialTitle?: string
  initialBody?: string
  submitLabel: string
  creationScope?: string
  cancelable?: boolean
  disabled?: boolean
  save: (title: string, body: string, key: string, signal: AbortSignal) => Promise<void>
}>()
defineEmits<{ cancel: [] }>()
const title = ref(props.initialTitle ?? '')
const body = ref(props.initialBody ?? '')
const { busy, error, send } = useDiscussionSubmit()

async function submit() {
  const heading = title.value.trim()
  const text = body.value.trim()
  if (props.disabled || !text || (props.initialTitle !== undefined && !heading)) return
  const saved = await send(props.creationScope, [heading, text], (key, signal) =>
    props.save(heading, text, key, signal),
  )
  if (saved) body.value = ''
}
</script>
<template>
  <el-form label-position="top" :disabled="busy" @submit.prevent="submit">
    <slot />
    <el-form-item v-if="initialTitle !== undefined" label="标题">
      <el-input v-model="title" maxlength="120" />
    </el-form-item>
    <el-form-item :label="bodyLabel ?? (initialTitle !== undefined ? '正文' : '评论内容')">
      <el-input
        v-model="body"
        type="textarea"
        :rows="initialTitle !== undefined ? 7 : 3"
        :maxlength="initialTitle !== undefined ? 10000 : 2000"
        show-word-limit
      />
    </el-form-item>
    <p v-if="error" role="alert">{{ error }}</p>
    <el-button
      type="primary"
      native-type="submit"
      :icon="creationScope ? Position : Check"
      :loading="busy"
      :disabled="disabled || !body.trim() || (initialTitle !== undefined && !title.trim())"
      >{{ submitLabel }}</el-button
    >
    <el-button v-if="cancelable" @click="$emit('cancel')">取消</el-button>
  </el-form>
</template>
