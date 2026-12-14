<script setup lang="ts">
// 沉浸式审图：中性灰底、可调亮度、缩放平移、A/B 分割对比、胶片条（方案 §1.5-3 / Phase 2）
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import type { ImageRow } from '../api'
import { api } from '../api'

const props = defineProps<{
  images: ImageRow[]; start: number; total?: number; hasMore?: boolean
  loadingMore?: boolean; moreError?: string; loadNextPage?: () => Promise<void>
  initialCompare?: boolean; readOnly?: boolean
}>()
const emit = defineEmits<{ close: []; deleted: [id: number]; rate: [image: ImageRow, stars: number]; fav: [image: ImageRow] }>()

const currentId = ref(props.images[props.start]?.id)
const idx = computed(() => Math.max(0, props.images.findIndex(im => im.id === currentId.value)))
const imageCount = computed(() => props.hasMore ? Math.max(props.images.length, props.total ?? 0) : props.images.length)
const zoom = ref(1)
const panX = ref(0)
const panY = ref(0)
const bg = ref<'black' | 'gray' | 'mid'>('black')
const compare = ref(!!props.initialCompare)
const split = ref(50)          // A/B 分割位置 %
const dragging = ref(false)
const showDiff = ref(false)
const deleting = ref(false)
async function delCur() {
  const im = cur.value
  if (!im || props.readOnly || deleting.value) return
  const next = props.images[idx.value + 1] ?? props.images[idx.value - 1]
  deleting.value = true
  try {
    const result = await api.deleteImages([im.id], 'purge', im.batch_id)
    if (result.purged !== 1 || result.failed.length) {
      throw new Error(result.failed[0]?.error || '作品未删除，请刷新后重试')
    }
    if (currentId.value === im.id && next) selectImage(props.images.indexOf(next))
    emit('deleted', im.id)
    if (!next) emit('close')
  } catch (error) {
    alert('删除失败：' + (error as Error).message)
  } finally { deleting.value = false }
}
const dA = ref<any>(null)
const dB = ref<any>(null)

/** A/B 参数差异：同项折叠、异项高亮 */
async function loadDiff() {
  const a = cur.value?.id, b = other.value?.id
  dA.value = dB.value = null
  if (!a || !b) return
  try {
    const [left, right] = await Promise.all([api.imageDetail(a), api.imageDetail(b)])
    if (cur.value?.id === a && other.value?.id === b) {
      dA.value = left
      dB.value = right
    }
  } catch { /* 参数暂不可用时保留空状态 */ }
}
function toggleDiff() { showDiff.value = !showDiff.value }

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
const other = computed(() => props.images[idx.value + 1] ?? (props.hasMore ? undefined : props.images[0]))
watch([() => cur.value?.id, () => other.value?.id, showDiff], () => { if (showDiff.value) void loadDiff() })
watch([compare, showDiff, () => other.value?.id], () => {
  if ((compare.value || showDiff.value) && !other.value && props.hasMore && !props.moreError) {
    void props.loadNextPage?.()
  }
})
const bgColor = computed(() => ({ black: '#0B0B0C', gray: '#17181B', mid: '#3A3C40' }[bg.value]))

function selectImage(index: number) {
  const image = props.images[index]
  if (!image) return
  currentId.value = image.id
  zoom.value = 1; panX.value = 0; panY.value = 0
}
async function go(d: number) {
  const from = cur.value?.id
  let next = idx.value + d
  if (d > 0 && next >= props.images.length && props.hasMore) {
    if (props.loadingMore) return
    await props.loadNextPage?.()
    await nextTick()
    if (cur.value?.id === from) selectImage(idx.value + d)
    return
  }
  if (props.images.length < 2 || (next < 0 && props.hasMore)) return
  next = (next + props.images.length) % props.images.length
  selectImage(next)
}

const strip = ref<HTMLElement>()
watch([strip, idx], () => {
  strip.value?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}, { flush: 'post' })
function onWheel(e: WheelEvent) {
  e.preventDefault()
  zoom.value = Math.min(6, Math.max(0.4, zoom.value * (e.deltaY < 0 ? 1.1 : 0.9)))
}
function startPan(e: PointerEvent) {
  // 放大或缩小后都能拖动；只有刚好回到初始 100% 时不进入拖动态
  if (zoom.value === 1 || e.button !== 0) return
  e.preventDefault()
  dragging.value = true
  const sx = e.clientX - panX.value, sy = e.clientY - panY.value
  const move = (ev: PointerEvent) => { panX.value = ev.clientX - sx; panY.value = ev.clientY - sy }
  const up = () => {
    dragging.value = false
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', up)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  window.addEventListener('pointercancel', up)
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
  if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey || e.altKey ||
      (e.target as HTMLElement)?.closest?.('input, textarea, select, [contenteditable=true]') ||
      document.querySelector('dialog[open], [role=dialog][aria-modal=true]')) return
  if (!props.readOnly && cur.value && !deleting.value && !e.repeat) {
    if (/^[0-5]$/.test(e.key)) { e.preventDefault(); emit('rate', cur.value, Number(e.key)); return }
    if (e.key.toLowerCase() === 'f') { e.preventDefault(); emit('fav', cur.value); return }
  }
  if (e.key === 'Escape') { compare.value ? (compare.value = false) : emit('close') }
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault()
    go(e.key === 'ArrowLeft' ? -1 : 1)
  }
  if (e.key.toLowerCase() === 'c') compare.value = !compare.value
  if (e.key.toLowerCase() === 'd') toggleDiff()
  if (e.key.toLowerCase() === 'b') bg.value = bg.value === 'black' ? 'gray' : bg.value === 'gray' ? 'mid' : 'black'
}
onMounted(() => window.addEventListener('keydown', key))
onUnmounted(() => window.removeEventListener('keydown', key))
watch(() => props.start, selectImage)
</script>

<template>
  <div class="vw review-surface" :class="{ 'with-diff': showDiff }" :style="{ background: bgColor }">
    <header>
      <span class="mono" aria-label="浏览进度">{{ idx + 1 }} / {{ imageCount }}</span>
      <span class="mono" v-if="cur">{{ cur.w }}×{{ cur.h }} · S:{{ cur.seed }}</span>
      <div class="grow"></div>
      <slot v-if="cur" name="review" :image="cur" />
      <button class="ghost" :class="{ on: compare }" title="A/B 对比 (C)" @click="compare = !compare">A/B</button>
      <button class="ghost" :class="{ on: showDiff }" title="参数差异 (D)" @click="toggleDiff">差异</button>
      <button v-if="!readOnly" class="ghost" :disabled="deleting" title="永久删除当前作品" @click="delCur">{{ deleting ? '删除中…' : '永久删除' }}</button>
      <button class="ghost" title="背景亮度 (B)" @click="bg = bg === 'black' ? 'gray' : bg === 'gray' ? 'mid' : 'black'">亮度</button>
      <span class="mono">{{ Math.round(zoom * 100) }}%</span>
      <button class="ghost" @click="zoom = Math.max(0.4, zoom - 0.25)">−</button>
      <button class="ghost" @click="zoom = Math.min(6, zoom + 0.25)">+</button>
      <button class="ghost" aria-label="关闭大图" @click="emit('close')"><Icon n="x" /></button>
    </header>

    <div class="stage" @wheel="onWheel">
      <div v-if="!compare" class="single" @pointerdown="startPan"
           :style="{ transform: `translate(${panX}px,${panY}px) scale(${zoom})`, cursor: zoom === 1 ? 'default' : dragging ? 'grabbing' : 'grab' }">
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

      <template v-if="imageCount > 1">
        <button class="nav nav-prev" type="button" aria-label="上一张" title="上一张（←）"
                :disabled="hasMore && idx === 0" @click="go(-1)">
          <Icon n="chevron-left" :s="22" />
        </button>
        <button class="nav nav-next" type="button" aria-label="下一张" title="下一张（→）"
                :disabled="loadingMore && idx >= images.length - 1" @click="go(1)">
          <Icon n="chevron-right" :s="22" />
        </button>
      </template>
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

    <footer v-if="imageCount > 1" ref="strip" class="strip" aria-label="作品缩略图">
      <button v-for="(im, i) in images" :key="im.id" type="button"
              :aria-label="`第 ${i + 1} 张作品`" :aria-current="i === idx ? 'true' : undefined"
              @click="selectImage(i)">
        <img :src="`/api/thumb?id=${im.id}`" loading="lazy" decoding="async" alt="" />
      </button>
      <span v-if="moreError" class="strip-error" role="alert">{{ moreError }}</span>
      <button v-if="hasMore" class="strip-more" type="button" :disabled="loadingMore" @click="loadNextPage?.()">
        {{ loadingMore ? '正在加载…' : moreError ? '重试加载' : '加载更多' }}
      </button>
    </footer>
  </div>
</template>

<style scoped>
.vw{position:fixed;inset:0;z-index:80;display:grid;grid-template-rows:auto minmax(0,1fr) auto;
  grid-template-columns:minmax(0,1fr);transition:background var(--dur) var(--ease)}
.vw.with-diff{grid-template-columns:minmax(0,1fr) min(320px,36vw)}
header{grid-column:1/-1;display:flex;align-items:center;flex-wrap:wrap;gap:4px 10px;min-height:40px;
  padding:3px 12px;background:#121315;border-bottom:1px solid var(--border-subtle)}
header .mono{color:var(--text-mono)}
header button.on{background:var(--bg-selected);color:var(--text-primary)}
.stage{position:relative;display:flex;align-items:center;justify-content:center;overflow:hidden}
.single{position:absolute;inset:6px 56px;display:flex;align-items:center;justify-content:center}
.single img{max-width:100%;max-height:100%;display:block;user-select:none}
.ab{position:relative;width:min(calc(100% - 112px),1500px);height:calc(100% - 12px);overflow:hidden;cursor:ew-resize}
.ab img{position:absolute;inset:0;margin:auto;max-width:100%;max-height:100%;object-fit:contain}
.ab .b{clip-path:inset(0 0 0 50%)}
.divider{position:absolute;top:0;bottom:0;width:1px;background:var(--accent)}
.tag{position:absolute;top:8px;font-size:var(--fs-10-5);color:#fff;background:#000000a8;padding:1px 6px;border-radius:3px}
.tag.a{left:8px}
.tag.b{right:8px}
.nav{position:absolute;top:50%;transform:translateY(-50%);display:grid;place-items:center;
  width:42px;height:64px;padding:0;border:1px solid rgba(255,255,255,.12);border-radius:6px;
  background:#18191C;color:#E4E5E7}
.nav:hover,.nav:focus-visible{background:#303237;color:#FFF}
.nav-prev{left:8px}
.nav-next{right:8px}
.diff{min-width:0;overflow:auto;background:#121315;border-left:1px solid var(--border-subtle);padding:10px 12px}
.diff h5{margin:10px 0 6px;font-size:var(--fs-11);color:var(--text-group);letter-spacing:.06em;text-transform:uppercase}
.drow{display:grid;grid-template-columns:88px 1fr 1fr;gap:6px;font-size:var(--fs-11);padding:3px 0;
  border-bottom:1px solid rgba(255,255,255,.04);color:var(--text-group)}
.drow.diff{background:var(--bg-selected);color:var(--text-primary)}
.drow .a,.drow .b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pgroup{display:flex;flex-direction:column;gap:4px;font-size:var(--fs-11)}
.pl{color:var(--text-secondary)}
.pl.dim{color:var(--text-group)}
.strip{grid-column:1/-1;display:flex;gap:6px;align-items:center;padding:5px 12px;
  overflow-x:auto;overflow-y:hidden;scrollbar-width:thin;scrollbar-color:#46484D #121315;
  background:#121315;border-top:1px solid var(--border-subtle)}
.strip button{flex:none;width:68px;height:46px;padding:2px;display:block;cursor:pointer;
  border:1px solid transparent;border-radius:3px;background:#0B0B0C;opacity:.7}
.strip button:hover,.strip button:focus-visible,.strip button[aria-current=true]{opacity:1}
.strip button[aria-current=true]{border-color:#B9BBC0}
.strip img{display:block;width:100%;height:100%;object-fit:contain}
.strip button.strip-more{width:auto;padding-inline:10px;color:#E4E5E7;border-color:#46484D}
.strip-error{flex:none;color:var(--text-secondary);font-size:var(--fs-12)}
.vw header{min-width:0;flex-wrap:wrap;gap:var(--sp2);padding:var(--sp2) var(--studio-gutter);height:auto;flex:none;background:var(--bg-app)}
.vw header button{font-size:var(--fs-card);height:var(--ctl-h-sm);white-space:nowrap}
.vw header button[title="永久删除当前作品"]{color:var(--danger);border-left:1px solid var(--border-default);margin-left:var(--sp2)}
.vw header button.on{background:var(--bg-selected);color:var(--text-primary)}
@media(max-width:1450px){.vw header{gap:4px}.vw header button{padding-inline:6px}.vw header .mono{font-size:var(--fs-hint)}}
</style>
