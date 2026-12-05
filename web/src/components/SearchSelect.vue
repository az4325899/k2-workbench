<script setup lang="ts">
// 可搜索下拉：采样器 / 调度器（数据来自 ComfyUI object_info，断线用缓存并标记）
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

const props = withDefaults(defineProps<{
  modelValue: string; options: string[]; label?: string
  ckey?: string; stale?: boolean; disabled?: boolean; allowCustom?: boolean
  labels?: Record<string, string>
}>(), { label: '', ckey: 'sel', stale: false, disabled: false, allowCustom: true })

const emit = defineEmits<{ 'update:modelValue': [v: string] }>()

const open = ref(false)
const kw = ref('')
const cur = ref(0)
const box = ref<HTMLElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const recents = ref<string[]>([])

const storeKey = 'ks_recent_' + props.ckey
onMounted(() => {
  try { recents.value = JSON.parse(localStorage.getItem(storeKey) || '[]') } catch { /* ignore */ }
})
const list = computed(() => {
  const k = kw.value.trim().toLowerCase()
  const base = props.options.filter(o => !k || o.toLowerCase().includes(k))
  const recent = recents.value.filter(r => base.includes(r))
  return [...recent.map(r => ({ v: r, recent: true })), ...base.filter(o => !recent.includes(o)).map(o => ({ v: o, recent: false }))]
})
const invalid = computed(() => !!props.modelValue && props.options.length > 0 && !props.options.includes(props.modelValue))

function pick(v: string) {
  emit('update:modelValue', v)
  recents.value = [v, ...recents.value.filter(x => x !== v)].slice(0, 8)
  localStorage.setItem(storeKey, JSON.stringify(recents.value))
  open.value = false
  kw.value = ''
}
function key(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') { e.preventDefault(); cur.value = Math.min(list.value.length - 1, cur.value + 1) }
  if (e.key === 'ArrowUp') { e.preventDefault(); cur.value = Math.max(0, cur.value - 1) }
  if (e.key === 'Enter') {
    e.preventDefault()
    const item = list.value[cur.value]
    if (item) pick(item.v)
    else if (props.allowCustom && kw.value.trim()) pick(kw.value.trim())
  }
  if (e.key === 'Escape') open.value = false
}
function toggle() {
  if (props.disabled) return
  open.value = !open.value
  if (open.value) nextTick(() => { input.value?.focus(); cur.value = 0 })
}
function outside(e: MouseEvent) {
  if (open.value && box.value && !box.value.contains(e.target as Node)) open.value = false
}
watch(open, (v: boolean) => {
  if (v) {
    document.addEventListener('mousedown', outside)
  } else {
    document.removeEventListener('mousedown', outside)
  }
})
onUnmounted(() => document.removeEventListener('mousedown', outside))
</script>

<template>
  <div ref="box" class="ss" :class="{ disabled }">
    <span v-if="label" class="lbl">{{ label }}
      <i v-if="stale" class="stale mono" title="ComfyUI 离线，显示上次缓存">缓存</i>
      <i v-if="invalid" class="bad mono" title="当前值不在可用列表中">无效</i>
    </span>
    <button class="selbtn" :disabled="disabled" @click="toggle">
      <span class="mono ell" :title="modelValue">{{ labels?.[modelValue] || modelValue || '（未选择）' }}</span>
      <span class="caret">▾</span>
    </button>
    <div v-if="open" class="pop scroll">
      <input ref="input" v-model="kw" class="search" placeholder="搜索…（↑↓ 选择，Enter 确认）" @keydown="key" />
      <div v-for="(o, i) in list" :key="o.v" class="opt" :class="{ on: i === cur, active: o.v === modelValue }"
           @mouseenter="cur = i" @click="pick(o.v)">
        <span class="mono" :title="o.v">{{ labels?.[o.v] || o.v }}</span>
        <span v-if="o.recent" class="tag">最近</span>
      </div>
      <div v-if="!list.length" class="none mono">无匹配；可直接回车使用输入值</div>
    </div>
  </div>
</template>

<style scoped>
.ss{position:relative;display:flex;flex-direction:column;gap:4px}
.lbl{display:flex;gap:6px;align-items:baseline;font-size:var(--fs-12);color:var(--text-secondary)}
.stale{font-size:var(--fs-9-5);color:var(--warning);border:1px solid rgba(214,180,119,.4);border-radius:3px;padding:0 3px}
.bad{font-size:var(--fs-9-5);color:var(--danger);border:1px solid rgba(215,124,124,.45);border-radius:3px;padding:0 3px}
.selbtn{display:flex;align-items:center;justify-content:space-between;gap:6px;width:100%;height:28px;text-align:left;
  padding:0 8px;background:var(--bg-input);border:1px solid var(--border-default);border-radius:var(--r-sm);
  box-shadow:var(--highlight-top);color:var(--text-primary)}
.selbtn:hover{border-color:var(--border-selected)}
.ell{flex:1 1 auto;min-width:0;display:block;height:24px;line-height:24px;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:var(--fs-11-5)}
.caret{color:var(--text-group);font-size:var(--fs-10)}
.pop{position:absolute;top:calc(100% + 4px);left:0;right:0;z-index:30;max-height:260px;overflow:auto;
  background:var(--bg-elevated);border:1px solid var(--border-default);border-radius:var(--r-md);
  box-shadow:0 16px 40px #000b}
.search{margin:6px;width:calc(100% - 12px);height:26px;font-size:var(--fs-11-5)}
.opt{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 9px;font-size:var(--fs-11-5);cursor:pointer}
.opt.on{background:var(--bg-selected)}
.opt.active .mono{color:var(--accent)}
.tag{font-size:var(--fs-9-5);color:var(--text-group);border:1px solid var(--border-subtle);border-radius:3px;padding:0 3px}
.none{padding:10px;color:var(--text-group);font-size:var(--fs-11);text-align:center}
.disabled{opacity:.5}
</style>
