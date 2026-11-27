<script setup lang="ts">
// 沉浸式审图：中性灰底、可调亮度、缩放平移、A/B 分割对比、胶片条（方案 §1.5-3 / Phase 2）
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import type { ImageRow } from '../api'
import { api } from '../api'

const props = defineProps<{ images: ImageRow[]; start: number }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const idx = ref(props.start)
const zoom = ref(1)
const panX = ref(0)
const panY = ref(0)
const bg = ref<'black' | 'gray' | 'mid'>('black')
const compare = ref(false)
const split = ref(50)          // A/B 分割位置 %
const dragging = ref(false)
const showDiff = ref(false)
async function delCur() {
  const im = cur.value
  if (!im) return
  if (!confirm('把这张作品移入回收站？（可在画布工具栏「撤销删除」恢复）')) return
  try {
    await api.deleteImages([im.id], 'trash')
    emit('close')
  } catch (e: any) { alert('删除失败：' + e.message) }
}
const dA = ref<any>(null)
const dB = ref<any>(null)

/** A/B 参数差异：同项折叠、异项高亮 */
async function loadDiff() {
  if (!cur.value || !other.value) return
  try {
    dA.value = await api.imageDetail(cur.value.id)
    dB.value = await api.imageDetail(other.value.id)
  } catch { dA.value = dB.value = null }
}
function toggleDiff() {
  showDiff.value = !showDiff.value
  if (showDiff.value) loadDiff()
}
watch([() => cur.value?.id, () => showDiff.value], () => { if (showDiff.value) loadDiff() })

const KEYF = [
  ['seed', 'Seed'], ['unet', '模型'], ['sampler', '采样器'], ['scheduler', '调度器'],
  ['steps', 'Steps'], ['cfg', 'CFG'], ['denoise', 'Denoise'],
  ['up', '放大'], ['upSteps', '二段步数'], ['upDen', '二段 denoise'],
  ['upCfg', '二段 CFG'], ['ratio', '比例'],
]
function val(d: any, k: string) {
  if (!d) return '—'
  if (k === 'seed') return d.image?.seed ?? '—'
  if (k === 'ratio') return d.params?.ratio ?? '—'
  return d.params?.[k] ?? '—'
}
const diffRows = computed(() => KEYF.map(([k, label]) => {
  const a = val(dA.value, k), b = val(dB.value, k)
  return { k, label, a, b, same: JSON.stringify(a) === JSON.stringify(b) }
}))
const diffPrompts = computed(() => {
  const a: string[] = (dA.value?.prompts?.final || '').split(/,\s*/).filter(Boolean)
  const b: string[] = (dB.value?.prompts?.final || '').split(/,\s*/).filter(Boolean)
  return {
    onlyA: a.filter(x => !b.includes(x)),
    onlyB: b.filter(x => !a.includes(x)),
    common: a.filter(x => b.includes(x)),
  }
})
const diffLoras = computed(() => {
  const m = (d: any) => Object.fromEntries(((d?.loras || []) as any[]).map(l => [l.name, l.weight]))
  const A = m(dA.value), B = m(dB.value)
  const names = [...new Set([...Object.keys(A), ...Object.keys(B)])]
  return names.map(n => ({ n, a: A[n], b: B[n], same: A[n] === B[n] }))
})

const cur = computed(() => props.images[idx.value])
const other = computed(() => props.images[(idx.value + 1) % Math.max(1, props.images.length)])
const bgColor = computed(() => ({ black: '#0B0B0C', gray: '#17181B', mid: '#3A3C40' }[bg.value]))

function go(d: number) {
  idx.value = (idx.value + d + props.images.length) % props.images.length
  zoom.value = 1; panX.value = 0; panY.value = 0
}
function onWheel(e: WheelEvent) {
  e.preventDefault()
  zoom.value = Math.min(6, Math.max(0.4, zoom.value * (e.deltaY < 0 ? 1.1 : 0.9)))
}
function startPan(e: PointerEvent) {
  if (zoom.value <= 1) return
  dragging.value = true
  const sx = e.clientX - panX.value, sy = e.clientY - panY.value
  const move = (ev: PointerEvent) => { panX.value = ev.clientX - sx; panY.value = ev.clientY - sy }
  const up = () => { dragging.value = false; window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
function startSplit(e: PointerEvent) {
  const el = e.currentTarget as HTMLElement | null
  if (!el) return
  const r = el.getBoundingClientRect()          // 只在按下时取一次，避免 currentTarget 失效
  const set = (cx: number) => {
    split.value = Math.min(98, Math.max(2, ((cx - r.left) / (r.width || 1)) * 100))
  }
  set(e.clientX)
  const move = (ev: PointerEvent) => set(ev.clientX)
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
function key(e: KeyboardEvent) {
  if (e.key === 'Escape') { compare.value ? (compare.value = false) : emit('close') }
  if (e.key === 'ArrowLeft') go(-1)
  if (e.key === 'ArrowRight') go(1)
  if (e.key.toLowerCase() === 'c') compare.value = !compare.value
  if (e.key.toLowerCase() === 'd') toggleDiff()
  if (e.key.toLowerCase() === 'b') bg.value = bg.value === 'black' ? 'gray' : bg.value === 'gray' ? 'mid' : 'black'
}
onMounted(() => window.addEventListener('keydown', key))
onUnmounted(() => window.removeEventListener('keydown', key))
watch(() => props.start, v => { idx.value = v })
</script>

<template>
  <div class="vw" :style="{ background: bgColor }">
    <header>
      <span class="mono">{{ idx + 1 }} / {{ images.length }}</span>
      <span class="mono" v-if="cur">{{ cur.w }}×{{ cur.h }} · S:{{ cur.seed }}</span>
      <div class="grow"></div>
      <button class="ghost" :class="{ on: compare }" title="A/B 对比 (C)" @click="compare = !compare">A/B</button>
      <button class="ghost" :class="{ on: showDiff }" title="参数差异 (D)" @click="toggleDiff">差异</button>
      <button class="ghost" title="移入回收站 (Delete)" @click="delCur">删除</button>
      <button class="ghost" title="背景亮度 (B)" @click="bg = bg === 'black' ? 'gray' : bg === 'gray' ? 'mid' : 'black'">亮度</button>
      <span class="mono">{{ Math.round(zoom * 100) }}%</span>
      <button class="ghost" @click="zoom = Math.max(0.4, zoom - 0.25)">−</button>
      <button class="ghost" @click="zoom = Math.min(6, zoom + 0.25)">+</button>
      <button class="ghost" @click="emit('close')"><Icon n="x" /></button>
    </header>

    <div class="stage" @wheel="onWheel">
      <div v-if="!compare" class="single" @pointerdown="startPan"
           :style="{ transform: `translate(${panX}px,${panY}px) scale(${zoom})`, cursor: zoom > 1 ? 'grab' : 'default' }">
        <img v-if="cur" :src="`/api/full?id=${cur.id}`" alt="" draggable="false" />
      </div>

      <div v-else class="ab" @pointerdown="startSplit">
        <img v-if="cur" class="a" :src="`/api/full?id=${cur.id}`" alt="" />
        <img v-if="other" class="b" :src="`/api/full?id=${other.id}`" alt=""
             :style="{ clipPath: `inset(0 0 0 ${split}%)` }" />
        <div class="divider" :style="{ left: split + '%' }"></div>
        <span class="tag a">A · #{{ cur?.id }}</span>
        <span class="tag b">B · #{{ other?.id }}</span>
      </div>

      <div class="nav">
        <button class="ghost" @click="go(-1)">←</button>
        <button class="ghost" @click="go(1)">→</button>
      </div>
    </div>

    <aside v-if="showDiff" class="diff scroll">
      <h5>参数差异</h5>
      <div v-for="r in diffRows" :key="r.k" class="drow" :class="{ diff: !r.same }">
        <span class="k">{{ r.label }}</span>
        <span class="a mono">{{ r.a }}</span>
        <span class="b mono">{{ r.b }}</span>
      </div>
      <h5>提示词差异</h5>
      <div class="pgroup">
        <div class="pl">仅 A <span class="mono">{{ diffPrompts.onlyA.join(', ') || '—' }}</span></div>
        <div class="pl">仅 B <span class="mono">{{ diffPrompts.onlyB.join(', ') || '—' }}</span></div>
        <div class="pl dim">共有 {{ diffPrompts.common.length }} 段</div>
      </div>
      <h5>LoRA</h5>
      <div v-for="l in diffLoras" :key="l.n" class="drow" :class="{ diff: !l.same }">
        <span class="k">{{ l.n.replace('.safetensors', '') }}</span>
        <span class="a mono">{{ l.a ?? '—' }}</span>
        <span class="b mono">{{ l.b ?? '—' }}</span>
      </div>
    </aside>

    <footer class="strip">
      <img v-for="(im, i) in images" :key="im.id" :src="`/api/thumb?id=${im.id}`" alt=""
           :class="{ on: i === idx }" @click="idx = i; zoom = 1; panX = 0; panY = 0" />
    </footer>
  </div>
</template>

<style scoped>
.vw{position:fixed;inset:0;z-index:80;display:grid;grid-template-rows:40px minmax(0,1fr) 74px;
  grid-template-columns:minmax(0,1fr);
  transition:background var(--dur) var(--ease)}
header{display:flex;align-items:center;gap:10px;padding:0 12px;background:rgba(12,12,14,.86);
  border-bottom:1px solid var(--border-subtle);backdrop-filter:blur(6px)}
header .mono{color:var(--text-mono)}
header button.on{background:var(--bg-selected);color:var(--text-primary)}
.stage{position:relative;display:flex;align-items:center;justify-content:center;overflow:hidden}
.single img{max-width:92vw;max-height:calc(100vh - 130px);display:block;user-select:none}
.ab{position:relative;width:min(92vw,1500px);height:calc(100vh - 140px);overflow:hidden;cursor:ew-resize}
.ab img{position:absolute;inset:0;margin:auto;max-width:100%;max-height:100%;object-fit:contain}
.ab .b{clip-path:inset(0 0 0 50%)}
.divider{position:absolute;top:0;bottom:0;width:1px;background:var(--accent);box-shadow:0 0 6px #d2f57866}
.tag{position:absolute;top:8px;font-size:10.5px;color:#fff;background:#000000a8;padding:1px 6px;border-radius:3px}
.tag.a{left:8px}
.tag.b{right:8px}
.nav{position:absolute;bottom:10px;display:flex;gap:8px;opacity:.5;transition:opacity var(--dur) var(--ease)}
.stage:hover .nav{opacity:1}
.diff{position:absolute;right:0;top:40px;bottom:74px;width:320px;overflow:auto;z-index:5;
  background:rgba(14,14,16,.94);border-left:1px solid var(--border-subtle);padding:10px 12px;backdrop-filter:blur(8px)}
.diff h5{margin:10px 0 6px;font-size:11px;color:var(--text-group);letter-spacing:.06em;text-transform:uppercase}
.drow{display:grid;grid-template-columns:88px 1fr 1fr;gap:6px;font-size:11px;padding:3px 0;
  border-bottom:1px solid rgba(255,255,255,.04);color:var(--text-group)}
.drow.diff{background:rgba(210,245,120,.06);color:var(--text-primary)}
.drow .a,.drow .b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pgroup{display:flex;flex-direction:column;gap:4px;font-size:11px}
.pl{color:var(--text-secondary)}
.pl.dim{color:var(--text-group)}
.strip{display:flex;gap:6px;align-items:center;padding:8px 12px;overflow:auto;
  background:rgba(12,12,14,.86);border-top:1px solid var(--border-subtle)}
.strip img{height:56px;width:auto;object-fit:cover;opacity:.55;cursor:pointer;border-radius:2px;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.1);transition:opacity var(--dur) var(--ease)}
.strip img:hover{opacity:.85}
.strip img.on{opacity:1;box-shadow:0 0 0 1px var(--accent)}
</style>
