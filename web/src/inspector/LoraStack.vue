<script setup lang="ts">
// LoRA 挂载栈：滑块 + 精确输入（双向）、恢复推荐权重、启停、拖拽排序、权重合计
import { computed, ref, watch } from 'vue'
import { S, say } from '../stores/useApp'
import Icon from '../components/Icon.vue'

const props = defineProps<{ list: any[] }>()
const emit = defineEmits<{ (e: 'add'): void; (e: 'commit', v: any[]): void }>()
const dragIdx = ref(-1)
const clipVisible = ref(localStorage.getItem('ks_loraClipVisible') !== '0')
watch(clipVisible, value => localStorage.setItem('ks_loraClipVisible', value ? '1' : '0'))

const list = computed(() => props.list || [])
const sumOn = computed(() => local.value.filter((l: any) => l.on !== false)
  .reduce((s: number, l: any) => s + Number(l.weight || 0), 0))

const broken = ref(new Set<string>())
const imgOf = (n: string) => {
  const img = S.notes[n]?.img
  return img && !broken.value.has(img) ? `/api/lora_sample?f=${encodeURIComponent(img)}` : ''
}
const recW = (n: string) => {
  const v = parseFloat(String((S.notes[n] || {}).weight ?? ''))
  return Number.isFinite(v) && v > 0 ? v : 0.8
}

function commit(next: any[]) {
  dirty.value = true
  emit('commit', next)
}
const local = ref<any[]>([])
const dirty = ref(false)
const shape = (rows: any[]) => JSON.stringify((rows || []).map((x: any) =>
  [x.name, Number(x.weight), Number(x.clipWeight || 0), x.on !== false]))
watch(list, v => {
  // 保存回包可能还是上一版：用户刚改的值不能被旧数据覆盖
  if (dirty.value) {
    if (shape(v) !== shape(local.value)) return
    dirty.value = false
  }
  local.value = (v || []).map((x: any) => ({ ...x }))
}, { immediate: true, deep: true })
function setW(i: number, v: number) {
  local.value[i] = { ...local.value[i], weight: Math.max(0, Math.min(3, +v.toFixed(3))) }
}
function commitW() { commit(local.value.slice()) }
function resetW(i: number) {
  setW(i, recW(local.value[i].name))
  commitW()
}
function resetClip(i: number) {
  setClip(i, 0)
  commitW()
}
function setClip(i: number, v: number) {
  // CLIP 强度允许负值（真实节点支持），不截断为 0
  local.value[i] = { ...local.value[i], clipWeight: Math.max(-1, Math.min(3, +v.toFixed(3))) }
}
function toggleOn(i: number) {
  const next = local.value.slice()
  next[i] = { ...next[i], on: next[i].on === false }
  commit(next)
}
function remove(i: number) {
  const next = local.value.slice()
  next.splice(i, 1)
  commit(next)
  say('已移除 LoRA')
}
function startDrag(i: number, e: DragEvent) {
  dragIdx.value = i
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(i))
  }
}
function onDrop(i: number) {
  if (dragIdx.value < 0 || dragIdx.value === i) return
  const next = local.value.slice()
  const [m] = next.splice(dragIdx.value, 1)
  next.splice(i, 0, m)
  dragIdx.value = -1
  commit(next)
  say('已调整 LoRA 顺序')
}
function key(i: number, e: KeyboardEvent) {
  const st = e.shiftKey ? 0.1 : 0.01
  if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { e.preventDefault(); setW(i, list.value[i].weight + st); commitW() }
  if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { e.preventDefault(); setW(i, list.value[i].weight - st); commitW() }
}
</script>

<template>
  <div class="stack">
    <div v-for="(l, i) in local" :key="l.name" class="lrow"
         :class="{ off: l.on === false, drag: dragIdx === i }"
         @dragover.prevent @drop="onDrop(i)">
      <span class="grip" draggable="true" title="拖住这里调整执行顺序"
            @dragstart="startDrag(i, $event)" @dragend="dragIdx = -1">⋮⋮</span>
      <img v-if="imgOf(l.name)" class="thumb" :src="imgOf(l.name)" alt="" @error="broken.add(S.notes[l.name]?.img)" />
      <span v-else class="thumb empty" title="暂无可用样图"><Icon n="image" :s="15" /></span>

      <div class="main">
        <div class="top" draggable="false" @dragstart.stop.prevent>
          <span class="nm" :title="l.name">{{ S.notes[l.name]?.zh || l.name.replace('.safetensors', '') }}</span>
          <button class="ghost tiny" title="恢复推荐权重" @click="resetW(i)">↺</button>
          <input class="w mono" type="number" min="0" max="3" step="0.01" :value="l.weight" :aria-label="`${l.name} 模型权重`"
                 @input="setW(i, +($event.target as HTMLInputElement).value)" @change="commitW"
                 @keydown="key(i, $event)" />
          <button class="dot" :class="{ on: l.on !== false }" :title="l.on === false ? '已旁路' : '已启用'"
                  @click="toggleOn(i)"></button>
          <button class="ghost x" title="移除" @click="remove(i)">×</button>
        </div>
        <div class="slider" draggable="false" @dragstart.stop.prevent>
          <input type="range" min="0" max="3" step="0.01" :value="l.weight" :disabled="l.on === false"
                 @input="setW(i, +($event.target as HTMLInputElement).value)" @change="commitW" />
        </div>
        <div v-if="clipVisible" class="adv">
          <span class="mono">CLIP</span>
          <input class="w mono" type="number" min="-1" max="3" step="0.01" :value="l.clipWeight || 0"
                 :aria-label="`${l.name} CLIP 权重`" @input="setClip(i, +($event.target as HTMLInputElement).value)" @change="commitW" />
          <input class="advrange" type="range" min="-1" max="3" step="0.01" :value="l.clipWeight || 0"
                 :aria-label="`${l.name} CLIP 权重滑块`" @input="setClip(i, +($event.target as HTMLInputElement).value)" @change="commitW" />
          <button class="ghost tiny" :title="`${l.name} 重置 CLIP 权重`" @click="resetClip(i)">重置</button>
        </div>
      </div>
    </div>

    <div v-if="!local.length" class="none">还没有挂载 LoRA —— 点下面「添加 LoRA」从资产库挑选</div>

    <div class="foot">
      <button class="add" @click="emit('add')">+ 添加 LoRA</button>
      <span class="mono sum" :class="{ hot: sumOn > 1.5 }">合计 {{ sumOn.toFixed(2) }}</span>
      <button class="ghost tiny" :aria-expanded="clipVisible" @click="clipVisible = !clipVisible">{{ clipVisible ? '收起 CLIP' : '显示 CLIP' }}</button>
    </div>
  </div>
</template>

<style scoped>
.stack{display:flex;flex-direction:column;gap:6px}
.lrow{display:grid;grid-template-columns:12px 24px minmax(0,1fr);gap:6px;align-items:start;
  padding:6px;background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm);
  box-shadow:var(--highlight-top)}
.lrow:hover{border-color:var(--border-selected)}
.lrow.off{opacity:.5}
.lrow.drag{outline:1px dashed var(--accent)}
.grip{cursor:grab;color:var(--text-group);font-size:var(--fs-11);line-height:1;letter-spacing:-1px;user-select:none;
  padding:2px 1px 2px 0;border-radius:2px;touch-action:none}
.grip:hover{color:var(--text-primary);background:var(--bg-hover)}
.grip:active{cursor:grabbing}
.thumb{width:24px;height:24px;object-fit:cover;border-radius:2px;background:#000;display:block;margin-top:2px}
.thumb.empty{display:grid;place-items:center;color:var(--text-secondary);background:var(--bg-input);box-shadow:inset 0 0 0 1px var(--border-default)}
.main{min-width:0;display:flex;flex-direction:column;gap:4px}
.top{display:flex;align-items:center;gap:4px}
.nm{flex:1;min-width:0;font-size:var(--fs-11-5);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.w{width:52px;height:20px;padding:0 4px;font-size:var(--fs-10-5);text-align:right}
.w::-webkit-outer-spin-button,.w::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
.slider{display:flex;align-items:center}
.slider input{width:100%;height:16px}
.dot{width:9px;height:9px;padding:0;border-radius:50%;border:1px solid var(--border-default);background:transparent;box-shadow:none;flex:0 0 auto}
.dot.on{background:var(--accent);border-color:var(--accent)}
.x{padding:0 2px;font-size:var(--fs-13);color:var(--text-group);line-height:1}
.tiny{padding:0 5px;font-size:var(--fs-10);line-height:16px;background:transparent;border-color:var(--border-subtle);box-shadow:none;color:var(--text-group)}
.tiny.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.advrange{flex:1;min-width:40px}
.adv{display:flex;align-items:center;gap:6px;font-size:var(--fs-10);color:var(--text-group)}
.none{font-size:var(--fs-11);color:var(--text-group);padding:6px 2px}
.foot{display:flex;align-items:center;gap:8px}
.add{flex:1;font-size:var(--fs-11-5);padding:4px 8px;border-style:dashed;color:var(--text-secondary)}
.sum{font-size:var(--fs-10-5);color:var(--text-group)}
.sum.hot{color:var(--warning)}
</style>
