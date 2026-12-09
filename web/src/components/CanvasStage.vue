<script setup lang="ts">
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
  const base = (v: string) => String(v || '').split(/[\\/]/).pop()?.replace(/\.(safetensors|gguf|ckpt)$/i, '') || '—'
  const loras = Array.isArray(snap.loras) ? snap.loras.length : (s.loras ?? 0)
  return {
    unet: base(snap.unet || s.unet || ''),
    steps: snap.steps ?? s.steps ?? '—',
    cfg: snap.cfg ?? s.cfg ?? '—',
    sampler: snap.sampler || s.sampler || '—',
    scheduler: snap.scheduler || s.scheduler || '—',
    seed: im.seed ?? '—',
    size: `${im.w} × ${im.h}`,
    up: String(snap.upMode || s.upMode || 'latent') === 'direct' ? '单阶段直出' : `二阶段 ×${snap.up ?? s.up ?? 2}`,
    loras,
  }
})

function resetView() { mode.value = 'fit'; zoom.value = 1; panX.value = 0; panY.value = 0 }
watch(() => cur.value?.id, resetView)

function onWheel(e: WheelEvent) {
  if (!cur.value) return
  e.preventDefault()
  if (mode.value === 'fit') { mode.value = 'free'; zoom.value = 1 }
  zoom.value = Math.min(6, Math.max(0.1, zoom.value * (e.deltaY < 0 ? 1.12 : 0.89)))
}
function startPan(e: PointerEvent) {
  // 100% 原尺寸常常大于容器，也必须能拖动；只有适应窗口不拖
  if (mode.value !== 'free') return
  const sx = e.clientX - panX.value, sy = e.clientY - panY.value
  const move = (ev: PointerEvent) => { panX.value = ev.clientX - sx; panY.value = ev.clientY - sy }
  const up = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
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
  if (compareId.value) return
  const tag = (e.target as HTMLElement)?.tagName
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return
  if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1) }
  if (e.key === 'ArrowRight') { e.preventDefault(); go(1) }
}
window.addEventListener('keydown', key)
onUnmounted(() => window.removeEventListener('keydown', key))

const actions = [
  { k: 'reuse-prompt', t: '复用提示词' },
  { k: 'reuse-params', t: '复用参数' },
  { k: 'reuse-all', t: '复用提示词与参数' },
  { k: 'same-seed', t: '原 Seed 复现' },
  { k: 'new-seed', t: '换 Seed 再生成' },
  { k: 'upscale3', t: '继续高清（3 次）' },
  { k: 'gallery', t: '在作品画廊查看' },
  { k: 'matrix', t: '用作矩阵基础' },
] as const
</script>

<template>
  <section class="stage" aria-label="中央图像画布">
    <div class="bar">
      <b class="ttl">本批结果</b>
      <span class="mono dim">共 {{ total }} 张</span>
      <span v-if="cur" class="mono dim loaded">显示最近 {{ images.length }} 张</span>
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
        <button class="ghost tiny" aria-label="缩小" :disabled="!cur" @click="mode = 'free'; zoom = Math.max(0.1, zoom - 0.2)">−</button>
        <span class="mono dim">{{ mode === 'fit' ? '适应窗口' : zoomPct + '%' }}</span>
        <button class="ghost tiny" aria-label="放大" :disabled="!cur" @click="mode = 'free'; zoom = Math.min(6, zoom + 0.2)">+</button>
      </div>
      <button class="ghost" :aria-pressed="maximized" title="最大化中央画布（隐藏左右面板）" @click="emit('toggle-max')">
        <Icon :n="maximized ? 'list' : 'grid'" :s="15" />{{ maximized ? '退出最大化' : '最大化' }}
      </button>
      <button class="ghost" title="在作品画廊查看本批全部作品" @click="emit('gallery')">
        <Icon n="image" :s="15" />全部作品
      </button>
      <button class="ghost" title="重新读取本批结果" @click="emit('refresh')">
        <Icon n="layers" :s="15" />刷新
      </button>
    </div>

    <div class="vp" @wheel="onWheel" @pointerdown="startPan"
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
      <div v-else-if="showLive && live" class="livewrap" :style="{ aspectRatio: live.ratio.replace(':', ' / ') }">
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
      <div v-if="showLive && live" class="livebadge mono"><i></i>{{ live.label || '正在生成' }} STEP {{ live.step }}/{{ live.total }}</div>
    </div>

    <div v-if="cur && !showLive" class="meta">
      <div class="metarow mono">
        <span class="chip">{{ summary?.unet }}</span>
        <span class="chip">Steps {{ summary?.steps }}</span>
        <span class="chip">CFG {{ summary?.cfg }}</span>
        <span class="chip">{{ summary?.sampler }} · {{ summary?.scheduler }}</span>
        <span class="chip">{{ summary?.size }} · {{ summary?.up }}</span>
        <span class="chip">Seed {{ summary?.seed }}</span>
        <span v-if="summary?.loras" class="chip">LoRA {{ summary.loras }}</span>
      </div>
      <div class="acts" role="group" aria-label="对选中作品的操作">
        <span class="dim">仅浏览不会改动你的配置；下列动作需主动点击</span>
        <button class="ghost tiny" :disabled="images.length < 2" @click="compareId = cur.id">A/B 对比</button>
        <button v-for="a in actions" :key="a.k" class="ghost tiny" @click="emit('action', a.k, cur.id)">{{ a.t }}</button>
      </div>
    </div>

    <div ref="strip" class="strip" aria-label="本批缩略图">
      <button v-for="im in images" :key="im.id" type="button" class="th"
              :aria-current="im.id === cur?.id ? 'true' : undefined"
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
.stage{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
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
.vp{position:relative;flex:1;min-height:0;display:flex;align-items:center;justify-content:center;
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
