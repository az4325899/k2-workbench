<script setup lang="ts">
// 音频机架式 LoRA 挂载栈：36px 行 + 24px 样图切片 + 权重槽 + 启停点 + 拖拽排序（方案 §1.4-3）
import { computed, ref } from 'vue'
import { S, say, setSetting } from '../stores/useApp'

const emit = defineEmits<{ (e: 'add'): void }>()
const dragIdx = ref(-1)

const list = computed(() => (S.settings.loraFixed || []) as any[])

function imgOf(n: string) {
  const note = S.notes[n] || {}
  return note.img ? `/api/lora_sample?f=${encodeURIComponent(note.img)}` : ''
}

async function commit(next: any[]) {
  S.settings.loraFixed = next
  await setSetting('loraFixed', next)
}

function setWeight(i: number, v: number) {
  const next = list.value.slice()
  next[i] = { ...next[i], weight: Math.max(0, Math.min(3, v)) }
  S.settings.loraFixed = next
}
function commitWeight() { commit(list.value.slice()) }

function toggleOn(i: number) {
  const next = list.value.slice()
  next[i] = { ...next[i], on: next[i].on === false }
  commit(next)
}
function remove(i: number) {
  const next = list.value.slice()
  next.splice(i, 1)
  commit(next)
  say('已移除 LoRA')
}
function onDrop(i: number) {
  if (dragIdx.value < 0 || dragIdx.value === i) return
  const next = list.value.slice()
  const [m] = next.splice(dragIdx.value, 1)
  next.splice(i, 0, m)
  dragIdx.value = -1
  commit(next)
  say('已调整 LoRA 顺序')
}
const pct = (w: number) => Math.min(100, (Number(w) / 1.5) * 100)
</script>

<template>
  <div class="stack">
    <div v-for="(l, i) in list" :key="l.name" class="lrow"
         :class="{ off: l.on === false, drag: dragIdx === i }"
         draggable="true"
         @dragstart="dragIdx = i" @dragover.prevent @drop="onDrop(i)" @dragend="dragIdx = -1">
      <span class="grip" title="拖拽调整执行顺序">⋮⋮</span>
      <img v-if="imgOf(l.name)" class="thumb" :src="imgOf(l.name)" alt="" />
      <span v-else class="thumb empty"></span>
      <span class="nm" :title="l.name">{{ S.notes[l.name]?.zh || l.name.replace('.safetensors', '') }}</span>
      <span class="w" :title="`权重 ${l.weight}`">
        <i :style="{ width: pct(l.weight) + '%' }"></i>
        <input type="number" step="0.05" min="0" max="3" :value="l.weight"
               @input="setWeight(i, +($event.target as HTMLInputElement).value)"
               @change="commitWeight" />
      </span>
      <button class="dot" :class="{ on: l.on !== false }" :title="l.on === false ? '已旁路' : '已启用'"
              @click="toggleOn(i)"></button>
      <button class="ghost x" title="移除" @click="remove(i)">×</button>
    </div>
    <div v-if="!list.length" class="none">
      还没有挂载 LoRA —— 点下面「添加 LoRA」从资产库挑选
    </div>
    <button class="add" @click="emit('add')">+ 添加 LoRA</button>
  </div>
</template>

<style scoped>
.stack{display:flex;flex-direction:column;gap:4px}
.lrow{display:grid;grid-template-columns:12px 24px minmax(0,1fr) 82px 12px 16px;align-items:center;gap:6px;
  height:36px;padding:0 4px;background:var(--bg-elevated);border:1px solid var(--border-subtle);
  border-radius:var(--r-sm);box-shadow:var(--highlight-top);transition:border-color var(--dur) var(--ease)}
.lrow:hover{border-color:var(--border-selected)}
.lrow.off{opacity:.5}
.lrow.drag{outline:1px dashed var(--accent)}
.grip{cursor:grab;color:var(--text-group);font-size:10px;line-height:1;letter-spacing:-1px;user-select:none}
.thumb{width:24px;height:24px;object-fit:cover;border-radius:2px;background:#000;display:block}
.thumb.empty{background:var(--bg-input);box-shadow:inset 0 0 0 1px var(--border-default)}
.nm{font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.w{position:relative;height:20px;background:var(--bg-input);border:1px solid var(--border-default);
  border-radius:3px;display:flex;align-items:center;overflow:hidden}
.w i{position:absolute;left:0;top:0;bottom:0;background:rgba(210,245,120,.22)}
.w input{position:relative;width:100%;border:0;background:transparent;text-align:right;font-family:var(--mono);
  font-size:10.5px;padding:0 5px;color:var(--text-primary)}
.w input::-webkit-outer-spin-button,.w input::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
.dot{width:9px;height:9px;padding:0;border-radius:50%;border:1px solid var(--border-default);
  background:transparent;box-shadow:none}
.dot.on{background:var(--accent);border-color:var(--accent)}
.x{padding:0 2px;font-size:13px;color:var(--text-group);line-height:1}
.none{font-size:11px;color:var(--text-group);padding:6px 2px}
.add{margin-top:4px;font-size:11.5px;padding:4px 8px;border-style:dashed;color:var(--text-secondary)}
</style>
