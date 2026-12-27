<script setup lang="ts">
import { aiName } from '../upscale'
// 中央画布：只负责看当前生成、最新完成和本批结果；不承担画廊职责，也不改任何创作配置。
// 图片一律按真实画幅显示（object-fit: contain），缩略图可裁切但主画布不裁原图。
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import Viewfinder from './Viewfinder.vue'
import Viewer from '../workspaces/Viewer.vue'
import type { ImageRow } from '../api'

const props = defineProps<{
  images: ImageRow[]
  total: number
  live: { ratio: string; step: number; total: number; preview: string; label: string } | null
  selectedId: number
  maximized: boolean
  loading?: boolean
  error?: string
}>()
const emit = defineEmits<{
  (e: 'select', id: number): void
  (e: 'action', key: string, id: number): void
  (e: 'gallery'): void
  (e: 'toggle-max'): void
  (e: 'focus-prompt'): void
  (e: 'refresh'): void
}>()

const mode = ref<'fit' | 'free'>('fit')
const zoom = ref(1)
const panX = ref(0)
const panY = ref(0)

const cur = computed<ImageRow | undefined>(() => {
  const hit = props.images.find(im => im.id === props.selectedId)
  if (hit) return hit
  return props.images[0]
})
/** 没有手动选图时，生成中优先显示实时预览；用户点图后以选中作品为准 */
const showLive = computed(() => !!props.live && !props.selectedId)
const index = computed(() => (cur.value ? props.images.findIndex(im => im.id === cur.value!.id) : -1))
const zoomPct = computed(() => Math.round(zoom.value * 100))
const compareId = ref(0)
const menu = ref<'reuse' | 'more' | null>(null)
const actionBar = ref<HTMLElement>()
function closeOutside(e: Event) {
  if (menu.value && !actionBar.value?.contains(e.target as Node)) menu.value = null
}
function runAction(key: string) {
  menu.value = null
  if (cur.value) emit('action', key, cur.value.id)
}
watch([() => cur.value?.id, showLive], () => { menu.value = null })
const compareIndex = computed(() => props.images.findIndex(image => image.id === compareId.value))
watch(compareIndex, index => { if (index < 0) compareId.value = 0 })

/** 参数摘要：直接来自作品快照，不做任何推断 */
const summary = computed(() => {
  const im = cur.value
  if (!im) return null
  let snap: any = {}
  try { snap = JSON.parse(im.snapshot || '{}') } catch { snap = {} }
  // compact 轮询只有 summary；完整快照只在复用动作时按单张取
  const s = im.summary || {}
  const mode = snap.upMode || s.upMode || 'latent'
  const scaleMode = snap.hires?.scaleMode || s.scaleMode
  const kind = s.operation ?? (snap.hires ? 'hires' : snap.inpaint ? 'inpaint' : snap.refine ? 'refine' : snap.img2img ? 'img2img' : undefined)
  const base = (v: string) => String(v || '').split(/[\\/]/).pop()?.replace(/\.(safetensors|gguf|ckpt)$/i, '') || '—'
  const loras = Array.isArray(snap.loras) ? snap.loras.length : (s.loras ?? 0)
  return {
    unet: base(snap.unet || s.unet || ''),
    noSampling: scaleMode === 'kandinsky',
    steps: snap.steps ?? s.steps ?? '—',
    cfg: snap.cfg ?? s.cfg ?? '—',
    sampler: snap.sampler || s.sampler || '—',
    scheduler: snap.scheduler || s.scheduler || '—',
    seed: im.seed ?? '—',
    size: `${im.w} × ${im.h}`,
    up: kind ? { hires: aiName(scaleMode) ? aiName(scaleMode) + ' 放大' : '后置二采', inpaint: '局部重绘', refine: '精修', img2img: '图生图' }[kind]
      : mode === 'direct' ? '单阶段直出' : `${aiName(mode) || '二阶段'} ×${snap.up ?? s.up ?? 2}`,
    loras,
  }
})

function resetView() { mode.value = 'fit'; zoom.value = 1; panX.value = 0; panY.value = 0 }
watch(() => cur.value?.id, resetView)

const viewport = ref<HTMLElement>()
function zoomAt(factor: number, event?: WheelEvent) {
  const vp = viewport.value
  const im = cur.value
  if (!vp || !im || showLive.value || !im.w || !im.h) return
  const bounds = vp.getBoundingClientRect()
  const dx = event ? event.clientX - bounds.left - bounds.width / 2 : 0
  const dy = event ? event.clientY - bounds.top - bounds.height / 2 : 0
  const img = vp.querySelector('img.main')
  const before = mode.value === 'fit' && img ? Math.min(img.clientWidth / im.w, img.clientHeight / im.h) : zoom.value
  if (before <= 0) return
  const after = Math.min(6, Math.max(0.02, before * factor))
  panX.value = dx - (dx - panX.value) * after / before
  panY.value = dy - (dy - panY.value) * after / before
  mode.value = 'free'
  zoom.value = after
}
function onWheel(e: WheelEvent) {
  if (!cur.value || showLive.value) return
  e.preventDefault()
  if (e.deltaY) zoomAt(e.deltaY < 0 ? 1.12 : 1 / 1.12, e)
}
function startPan(e: PointerEvent) {
  // 100% 原尺寸常常大于容器，也必须能拖动；只有适应窗口不拖
  if (mode.value !== 'free' || e.button !== 0 || showLive.value) return
  const sx = e.clientX - panX.value, sy = e.clientY - panY.value
  const move = (ev: PointerEvent) => { panX.value = ev.clientX - sx; panY.value = ev.clientY - sy }
  const up = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', up)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  window.addEventListener('pointercancel', up)
}
function select(id: number) { emit('select', id) }
function go(d: number) {
  const n = props.images.length
  if (n < 2) return
  const at = index.value < 0 ? 0 : index.value
  const next = (at + d + n) % n
  emit('select', props.images[next]!.id)
  void nextTick(() => scrollStrip())
}
const strip = ref<HTMLElement>()
function scrollStrip() {
  strip.value?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}
watch(() => cur.value?.id, () => void nextTick(scrollStrip))

function key(e: KeyboardEvent) {
  if (compareId.value || e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey || e.altKey ||
      (e.target as HTMLElement)?.closest?.('[role=slider], [contenteditable=true], .seg') ||
      document.querySelector('dialog[open], [role=dialog], .card-mask')) return
  if (e.key === 'Escape' && menu.value) {
    actionBar.value?.querySelector<HTMLButtonElement>('button[aria-expanded=true]')?.focus()
    menu.value = null
    return
  }
  if (e.key === 'Escape' && props.maximized) { emit('toggle-max'); return }
  const tag = (e.target as HTMLElement)?.tagName
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return
  if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1) }
  if (e.key === 'ArrowRight') { e.preventDefault(); go(1) }
}
window.addEventListener('keydown', key)
document.addEventListener('pointerdown', closeOutside, true)
document.addEventListener('focusin', closeOutside)
onUnmounted(() => {
  window.removeEventListener('keydown', key)
  document.removeEventListener('pointerdown', closeOutside, true)
  document.removeEventListener('focusin', closeOutside)
})

const reuseActions = [
  { k: 'reuse-prompt', t: '复用提示词' },
  { k: 'reuse-params', t: '复用参数' },
  { k: 'reuse-all', t: '复用提示词与参数' },
] as const
const moreActions = [
  { k: 'same-seed', t: '原 Seed 复现' },
  { k: 'upscale3', t: '继续高清（3 次）' },
  { k: 'gallery', t: '在作品画廊查看' },
  { k: 'matrix', t: '用作矩阵基础' },
] as const
</script>

<template>
  <section class="stage" aria-label="中央图像画布">
    <div class="bar">
      <b class="ttl">本批结果</b>
      <span class="mono dim" :title="`本批共 ${total} 张，显示最近 ${images.length} 张`">{{ showLive ? '生成中' : `${index + 1} / ${images.length}` }}</span>
      <span v-if="cur && total > images.length" class="dim loaded">本批共 {{ total }} 张</span>
      <div class="grow"></div>
      <div class="navg" role="group" aria-label="图片导航">
        <button class="ghost" aria-label="上一张" title="上一张（←）" :disabled="images.length < 2" @click="go(-1)">
          <Icon n="chevron-left" :s="16" />
        </button>
        <button class="ghost" aria-label="下一张" title="下一张（→）" :disabled="images.length < 2" @click="go(1)">
          <Icon n="chevron-right" :s="16" />
        </button>
      </div>
      <div class="zoomg" role="group" aria-label="缩放">
        <button class="ghost tiny" :aria-pressed="mode === 'fit'" @click="resetView">适应</button>
        <button class="ghost tiny" :aria-pressed="mode === 'free' && zoom === 1"
                @click="mode = 'free'; zoom = 1; panX = 0; panY = 0">100%</button>
        <button class="ghost tiny" aria-label="缩小" :disabled="!cur" @click="zoomAt(1 / 1.2)">−</button>
        <span class="mono dim">{{ mode === 'fit' ? '适应窗口' : zoomPct + '%' }}</span>
        <button class="ghost tiny" aria-label="放大" :disabled="!cur" @click="zoomAt(1.2)">+</button>
      </div>
      <button class="ghost" :aria-pressed="maximized" :aria-label="maximized ? '退出最大化' : '最大化'" :title="maximized ? '退出最大化（Esc）' : '最大化中央画布（隐藏左右面板）'" @click="emit('toggle-max')">
        <Icon :n="maximized ? 'list' : 'grid'" :s="15" /><span class="bar-label">{{ maximized ? '退出最大化' : '最大化' }}</span>
      </button>
      <button class="ghost" aria-label="全部作品" title="在作品画廊查看本批全部作品" @click="emit('gallery')">
        <Icon n="image" :s="15" /><span class="bar-label">全部作品</span>
      </button>
      <button class="ghost" aria-label="刷新" title="重新读取本批结果" @click="emit('refresh')">
        <Icon n="layers" :s="15" /><span class="bar-label">刷新</span>
      </button>
    </div>

    <div ref="viewport" class="vp" @wheel="onWheel" @pointerdown="startPan"
         @dblclick="mode === 'fit' ? (mode = 'free', zoom = 1) : resetView()">
      <template v-if="cur && !showLive">
        <img class="main" :src="`/api/full?id=${cur.id}`" alt=""
             :class="{ fit: mode === 'fit' }"
             :style="mode === 'free' ? {
               width: cur.w + 'px', height: cur.h + 'px',
               maxWidth: 'none', maxHeight: 'none',
               transform: `translate(${panX}px,${panY}px) scale(${zoom})`,
               cursor: 'grab',
             } : undefined" draggable="false" />
      </template>
      <div v-else-if="showLive && live" class="livewrap" :style="{ aspectRatio: live.ratio.replace(':', ' / '), width: `min(92%, 88cqh * ${live.ratio.replace(':', ' / ')}, 900px)` }">
        <Viewfinder :ratio="live.ratio" :step="live.step" :total="live.total"
                    :preview="live.preview" :label="live.label" />
      </div>
      <div v-else class="blank">
        <template v-if="error">
          <p role="alert">读取批次失败：{{ error }}</p>
          <button @click="emit('refresh')">重试</button>
        </template>
        <template v-else-if="loading">
          <p role="status">正在读取批次结果…</p>
        </template>
        <template v-else>
          <p>{{ live ? '正在生成，等待第一帧预览…' : '此批次还没有作品' }}</p>
          <button v-if="!live" @click="emit('focus-prompt')">写提示词</button>
        </template>
      </div>
      <div v-if="showLive && live" class="livebadge mono"><i></i>实时预览 · {{ live.ratio }}</div>
    </div>

    <div v-if="cur && !showLive" class="meta">
      <div class="metarow mono">
        <span class="chip" :title="summary?.unet">{{ summary?.unet }}</span>
        <template v-if="!summary?.noSampling">
          <span class="chip">Steps {{ summary?.steps }}</span>
          <span class="chip">CFG {{ summary?.cfg }}</span>
          <span class="chip">{{ summary?.sampler }} · {{ summary?.scheduler }}</span>
          <span class="chip">Seed {{ summary?.seed }}</span>
        </template>
        <span class="chip">{{ summary?.size }} · {{ summary?.up }}</span>
        <span v-if="summary?.loras" class="chip">LoRA {{ summary.loras }}</span>
      </div>
      <div ref="actionBar" class="acts" role="group" aria-label="对选中作品的操作">
        <div class="action-menu">
          <button class="ghost tiny reuse" :aria-expanded="menu === 'reuse'" @click="menu = menu === 'reuse' ? null : 'reuse'">
            复用 <span aria-hidden="true">▾</span>
          </button>
          <div v-if="menu === 'reuse'" class="options" role="group" aria-label="复用选项">
            <button v-for="a in reuseActions" :key="a.k" class="ghost" @click="runAction(a.k)">{{ a.t }}</button>
          </div>
        </div>
        <button v-if="!summary?.noSampling" class="ghost tiny" @click="runAction('new-seed')">换 Seed 再生成</button>
        <button class="ghost tiny" title="优先对比源图，也可选择本批其他作品" @click="menu = null; compareId = cur.id">A/B 对比</button>
        <button class="ghost tiny" @click="runAction('hires')">图片放大</button>
        <div class="action-menu">
          <button class="ghost tiny" :aria-expanded="menu === 'more'" @click="menu = menu === 'more' ? null : 'more'">
            更多操作 <span aria-hidden="true">▾</span>
          </button>
          <div v-if="menu === 'more'" class="options" role="group" aria-label="更多作品操作">
            <button v-for="a in moreActions" v-show="!summary?.noSampling || a.k === 'gallery'" :key="a.k" class="ghost" @click="runAction(a.k)">{{ a.t }}</button>
          </div>
        </div>
      </div>
    </div>

    <div ref="strip" class="strip" aria-label="本批缩略图">
      <button v-if="live" class="live-return" :aria-pressed="showLive" @click="select(0)">{{ showLive ? '实时预览' : '返回实时' }}</button>
      <button v-for="im in images" :key="im.id" type="button" class="th"
              :aria-current="!showLive && im.id === cur?.id ? 'true' : undefined"
              :aria-label="`第 ${images.indexOf(im) + 1} 张作品`" :title="`#${im.task_id} · ${im.w}×${im.h}`"
              @click="select(im.id)">
        <img :src="`/api/thumb?id=${im.id}&w=320`" loading="lazy" decoding="async" alt="" />
      </button>
      <p v-if="!images.length" class="stripempty">暂无缩略图</p>
    </div>
    <Teleport to="body">
      <Viewer v-if="compareId && compareIndex >= 0" :images="images" :start="compareIndex"
              initial-compare read-only @close="compareId = 0" />
    </Teleport>
  </section>
</template>

<style scoped>
.stage{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas);container:canvas / inline-size}
.live-return{position:sticky;left:0;flex:none;z-index:1;font-size:var(--fs-12);background:var(--bg-elevated)}
.live-return[aria-pressed=true]{border-color:var(--border-selected)}
.action-menu{position:relative}
.options{position:absolute;bottom:calc(100% + 4px);z-index:8;width:max-content;padding:4px;
  display:grid;gap:2px;background:var(--bg-elevated);border:1px solid var(--border-subtle);
  border-radius:6px;box-shadow:0 6px 20px #0005}
.action-menu:last-child .options{right:0}
.acts .options button{height:30px;justify-content:flex-start;font-size:var(--fs-12)}
.acts .reuse{color:var(--text-primary);background:var(--bg-selected);border-color:var(--border-selected)}
@container canvas (max-width:820px){
  .meta .metarow{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:thin}
  .metarow .chip:first-child{max-width:130px;overflow:hidden;text-overflow:ellipsis;flex:none}
  .bar .loaded,.bar .ttl{display:none}
}
@container canvas (max-width:405px){
  .action-menu:last-child{margin-left:auto}
}
@container canvas (max-width:630px){
  .bar .bar-label,.bar .zoomg .mono{display:none}
  .stage .bar{gap:4px;padding-inline:6px}
  .stage .bar button,.stage .acts button{padding-inline:5px}
  .stage .meta{padding:6px 8px}
}
.bar{display:flex;align-items:center;gap:var(--sp2);flex:0 0 auto;flex-wrap:wrap;
  min-height:var(--studio-toolbar);padding:var(--sp1) var(--studio-gutter);background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.ttl{font-size:var(--fs-13);font-weight:600}
.bar button{height:var(--studio-control);padding:0 var(--sp2);font-size:var(--fs-12)}
/* 窄屏优先保住导航与缩放：隐藏次要计数，避免工具条折行压住画布 */
@media (max-width:1560px){ .bar .ttl{display:none} }
@media (max-width:1420px){ .bar .loaded{display:none} }
.navg,.zoomg{display:flex;align-items:center;gap:2px}
.zoomg .mono{min-width:5ch;text-align:center}
/* 用 flex 而不是 grid：grid 的 auto 行会被图片宽度撑成正方形，height:100% 失效后上下被裁 */
.vp{position:relative;flex:1;min-height:0;container-type:size;display:flex;align-items:center;justify-content:center;
  overflow:hidden;padding:var(--sp3);background:var(--bg-canvas)}
.main{display:block;flex:none;object-fit:contain;user-select:none}
.main.fit{width:100%;height:100%}
.livewrap{width:min(420px,70%);min-height:0}
.blank{display:flex;flex-direction:column;align-items:center;gap:var(--sp2);color:var(--text-secondary);font-size:var(--fs-12)}
.blank button{height:var(--studio-control);padding:0 var(--sp3)}
.livebadge{position:absolute;left:var(--sp3);top:var(--sp3);display:flex;align-items:center;gap:6px;
  padding:2px 8px;background:var(--bg-surface);border:1px solid var(--border-subtle);border-radius:var(--r-sm);
  color:var(--text-secondary)}
.livebadge i{width:6px;height:6px;border-radius:50%;background:var(--accent)}
.meta{flex:0 0 auto;display:flex;flex-direction:column;gap:var(--sp1);padding:var(--sp2) var(--studio-gutter);
  border-top:1px solid var(--border-subtle);background:var(--bg-surface)}
.metarow{display:flex;flex-wrap:wrap;gap:var(--sp1);min-width:0}
.chip{padding:1px 6px;border:1px solid var(--border-subtle);border-radius:3px;color:var(--text-secondary);
  white-space:nowrap;font-size:var(--fs-10-5)}
.acts{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap}
.acts .dim{font-size:var(--fs-10-5);color:var(--text-group);margin-inline-end:var(--sp1)}
.acts button{height:24px;padding:0 var(--sp2);font-size:var(--fs-11)}
.strip{flex:0 0 auto;display:flex;gap:6px;align-items:center;padding:6px var(--studio-gutter);
  overflow-x:auto;overflow-y:hidden;background:var(--bg-surface);border-top:1px solid var(--border-subtle)}
.th{flex:none;width:72px;height:50px;padding:2px;display:grid;place-items:center;cursor:pointer;
  border:1px solid transparent;border-radius:2px;background:var(--bg-canvas);box-shadow:none;opacity:.75}
.th:hover{opacity:1;background:var(--bg-hover)}
.th[aria-current=true]{opacity:1;border-color:var(--border-selected);box-shadow:inset 0 0 0 1px var(--text-secondary)}
.th img{display:block;width:100%;height:100%;object-fit:contain}
.stripempty{margin:0;color:var(--text-group);font-size:var(--fs-11)}
.grow{flex:1}
.dim{color:var(--text-group);font-size:var(--fs-10-5)}
.tiny{padding:0 6px;font-size:var(--fs-10-5);line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
</style>
