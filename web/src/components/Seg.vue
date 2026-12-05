<script setup lang="ts">
// 凹槽分段器（替代下拉，减少视觉打断）
const props = defineProps<{ modelValue: string; options: { v: string; t: string }[] }>()
const emit = defineEmits<{ 'update:modelValue': [v: string] }>()
</script>
<template>
  <div class="seg" role="group">
    <button v-for="o in props.options" :key="o.v" type="button" :aria-pressed="props.modelValue === o.v"
            @click="emit('update:modelValue', o.v)">{{ o.t }}</button>
  </div>
</template>
<style scoped>
.seg{display:flex;gap:2px;padding:2px;background:var(--bg-input);border:1px solid var(--border-default);
  border-radius:var(--r-sm);box-shadow:var(--highlight-top)}
.seg button{flex:1 1 0;min-width:0;border:0;background:transparent;padding:3px 6px;font-size:var(--fs-11-5);color:var(--text-secondary);
  border-radius:3px;box-shadow:none}
.seg button:hover{background:var(--bg-hover);color:var(--text-primary)}
.seg button[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);box-shadow:0 0 0 1px var(--border-selected) inset}
</style>
