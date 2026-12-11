<script setup lang="ts">
import { ref } from 'vue'
import { api, ApiError, type LoraPreset } from '../api'
import { S } from '../stores/useApp'

const props = defineProps<{ preset: LoraPreset; editing: boolean; disabled?: boolean }>()
const emit = defineEmits<{ saved: [preset: LoraPreset]; cancel: []; saving: [value: boolean] }>()
const items = ref(props.preset.items.map(item => ({ ...item, clipWeight: item.clipWeight ?? 0 })))
const saving = ref(false)
const error = ref('')

async function save() {
  if (saving.value || props.disabled) return
  const names = new Set(items.value.map(item => item.name))
  if (!items.value.length || names.has('') || names.size !== items.value.length) {
    error.value = '请至少选择一个 LoRA，同组内不能重复'
    return
  }
  saving.value = true
  emit('saving', true)
  error.value = ''
  try {
    const { preset } = await api.loraPresetUpdate(props.preset.id, items.value)
    emit('saved', preset)
  } catch (cause) {
    error.value = cause instanceof ApiError && cause.status === 404 && cause.message === 'Not Found'
      ? '重启 Studio 后可保存预设' : '保存预设失败：' + (cause as Error).message
  } finally {
    saving.value = false
    emit('saving', false)
  }
}
</script>

<template>
  <form v-if="editing" class="member-form" @submit.prevent="save">
    <fieldset :disabled="saving || disabled">
      <div v-for="(item, index) in items" :key="index" class="member-edit-row">
        <select v-model="item.name" :aria-label="`LoRA ${index + 1}`" required>
          <option value="" disabled>选择 LoRA</option>
          <option v-if="item.name && !S.lib.includes(item.name)" :value="item.name">{{ item.name }}</option>
          <option v-for="name in S.lib" :key="name" :value="name" :title="name"
                  :disabled="items.some((other, i) => i !== index && other.name === name)">
            {{ S.notes[name]?.zh || name }}
          </option>
        </select>
        <div class="member-values">
          <label>模型 <input v-model.number="item.weight" type="number" min="0" max="3" step="any" required /></label>
          <label>CLIP <input v-model.number="item.clipWeight" type="number" min="-1" max="3" step="any" required /></label>
          <button type="button" class="ghost tiny" :aria-label="`移除 LoRA ${index + 1}`" @click="items.splice(index, 1)">移除</button>
        </div>
      </div>
      <div class="member-values">
        <button type="button" class="ghost tiny" @click="items.push({ name: '', weight: 0.6, clipWeight: 0 })">添加 LoRA</button>
        <button type="submit" class="tiny" :disabled="!items.length">保存预设</button>
        <button type="button" class="ghost tiny" @click="emit('cancel')">取消</button>
      </div>
      <p v-if="error" role="alert" class="member-error">{{ error }}</p>
    </fieldset>
  </form>
  <ul v-else class="preset-members" aria-label="LoRA 与权重">
    <li v-for="(item, index) in preset.items" :key="index">
      <b>{{ S.notes[item.name]?.zh || item.name }}</b>
      <span v-if="S.notes[item.name]?.zh" class="member-file">{{ item.name }}</span>
      <span class="member-weights mono">模型 {{ item.weight }} · CLIP {{ item.clipWeight ?? 0 }}</span>
    </li>
  </ul>
</template>

<style scoped>
.preset-members{list-style:none;margin:0;padding:0;display:grid;gap:var(--sp1);min-width:0}
.preset-members li{display:grid;gap:2px;padding-block:var(--sp1);border-top:1px solid var(--border-subtle);overflow-wrap:anywhere}
.preset-members b{font-size:var(--fs-body);font-weight:500}
.member-file{font-size:var(--fs-hint);color:var(--text-secondary)}
.member-weights{font-size:var(--fs-card);color:var(--text-primary);font-variant-numeric:tabular-nums}
.member-form fieldset{min-width:0;border:0;margin:0;padding:0;display:grid;gap:var(--sp2)}
.member-edit-row{display:grid;gap:var(--sp1);min-width:0}
.member-edit-row select{width:100%;min-width:0}
.member-values{display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.member-values label{display:flex;align-items:center;gap:4px;font-size:var(--fs-hint)}
.member-values input{width:68px;font-variant-numeric:tabular-nums}
.member-error{margin:0;color:var(--danger);font-size:var(--fs-hint)}
</style>
