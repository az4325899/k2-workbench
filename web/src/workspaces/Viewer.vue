<script setup lang="ts">
import { aiName, colorSummary } from '../upscale'
// 审图与对比共用同一画布和缩放基准。评分、复用和回收始终作用于主图 A。
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, useTemplateRef, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { api, type ImageRow, type LoraPresetItem } from '../api'
import { copyOriginal, say } from '../stores/useApp'
import { useDialogFocus } from '../stores/useDialog'

const props = defineProps<{
  images: ImageRow[]; start: number; total?: number; hasMore?: boolean
  loadingMore?: boolean; moreError?: string; loadNextPage?: () => Promise<void>
  initialCompare?: boolean; readOnly?: boolean
  reviewRating?: (image: ImageRow, stars: number) => Promise<boolean>
  reviewFavorite?: (image: ImageRow) => Promise<boolean>
}>()
const emit = defineEmits<{
  close: [id?: number]; deleted: [id: number, trashIds: number[]]
}>()
const currentId = ref(props.images[props.start]?.id)
const index = computed(() => new Map(props.images.map((im, i) => [im.id, i])))
const idx = computed(() => index.value.get(currentId.value ?? -1) ?? 0)
const cur = computed(() => props.images[idx.value])
const imageCount = computed(() => props.hasMore ? Math.max(props.images.length, props.total ?? 0) : props.images.length)
const bg = ref<'black' | 'gray' | 'mid'>('black')
const bgColor = computed(() => ({ black: '#0B0B0C', gray: '#17181B', mid: '#3A3C40' }[bg.value]))
const compare = ref(!!props.initialCompare)
const showDiff = ref(false)
const split = ref(50)
const targetB = ref(true)
const choosingB = computed(() => compare.value && targetB.value)
const pickedB = ref<number>()
const dA = shallowRef<Detail>()
const dB = shallowRef<Detail>()
const sourceFailed = ref(false)
const detailFailed = ref(false)
const sourceId = computed(() => {
  const id = Number(dA.value?.sourceImageId || dA.value?.created_from?.sourceImageId)
  return id > 0 && id !== cur.value?.id ? id : undefined
})
// 即使源图不在当前筛选或已加载页里，也可用作品 ID 直接对比。
const otherId = computed(() => {
  if (!compare.value) return
  if (pickedB.value && pickedB.value !== cur.value?.id) return pickedB.value
  // 先确认来源，避免短暂显示并下载无关的邻图。
  if (!dA.value && !detailFailed.value) return
  if (sourceId.value && !sourceFailed.value) return sourceId.value
  if (props.images.length > 1) return (props.images[idx.value + 1] || (props.hasMore ? undefined : props.images[0]))?.id
})
const otherIdx = computed(() => index.value.get(otherId.value ?? -1) ?? -1)
const activeIdx = computed(() => choosingB.value && otherIdx.value >= 0 ? otherIdx.value : idx.value)
const strip = ref<HTMLElement>()
// Horizontal strip: 68px card plus 6px gap; keep the scroll extent even for very large selections.
const pitch = 74
const stripLeft = ref(0)
const stripStart = computed(() => Math.max(0, Math.floor(stripLeft.value / pitch) - 8))
const stripItems = computed(() => props.images.slice(stripStart.value, stripStart.value + 80)
  .map((im, i) => ({ im, i: i + stripStart.value })))
function updateStrip() { stripLeft.value = strip.value?.scrollLeft || 0 }

type Stage = {
  seed?: number; steps?: number; cfg?: number; sampler?: string; scheduler?: string
  denoise?: number; negativeMode?: 'text' | 'zero' | 'unknown' | 'seedvr2'
}
type Detail = {
  image: Pick<ImageRow, 'id' | 'w' | 'h' | 'seed'>
  params?: Stage & { unet?: string; ratio?: string; upMode?: string; up?: number; upSteps?: number
    upDen?: number; upCfg?: number; upSampler?: string; upScheduler?: string }
  hires?: { scaleMode?: string; scale?: number }; inpaint?: unknown; refine?: unknown; img2img?: { strength: number }
  prompts?: { final?: string; negative?: string; finalNegative?: string }
  loras?: LoraPresetItem[]; sourceImageId?: number; created_from?: { sourceImageId?: number }
  samplingStages?: Stage[]
}

watch([compare, () => cur.value?.id], async ([on, id], _, cleanup) => {
  dA.value = undefined
  sourceFailed.value = detailFailed.value = false
  if (!on || !id) return
  let stale = false
  cleanup(() => { stale = true })
  try {
    const info = await api.imageDetail(id)
    if (!stale) dA.value = info
  } catch { if (!stale) detailFailed.value = true }
}, { immediate: true })
watch([otherId, sourceFailed, detailFailed, dA], () => {
  if (compare.value && !otherId.value && (dA.value || detailFailed.value) &&
      props.hasMore && !props.moreError && !props.loadingMore) void props.loadNextPage?.()
})

const otherFailed = ref(false)
watch([otherId, showDiff], async ([id, open], _, cleanup) => {
  dB.value = undefined
  otherFailed.value = false
  if (!id || !open) return
  let stale = false
  cleanup(() => { stale = true })
  try {
    const info = await api.imageDetail(id)
    if (!stale) dB.value = info
  } catch { if (!stale) otherFailed.value = true }
})
function toggleCompare() {
  compare.value = !compare.value
  if (!compare.value) showDiff.value = false
  targetB.value = true
}
function toggleDiff() {
  if (!compare.value) toggleCompare()
  showDiff.value = !showDiff.value
}
function compareSource() {
  pickedB.value = undefined
  sourceFailed.value = false
  targetB.value = true
}
const imageError = ref('')
watch([otherId, () => cur.value?.id], () => { imageError.value = '' })
function onImageError(id: number) {
  if (id === sourceId.value && id === otherId.value && !pickedB.value) {
    sourceFailed.value = true
  } else if (id === otherId.value || id === cur.value?.id) {
    imageError.value = `作品 #${id} 加载失败，请检查原图文件`
  }
}

const stageFields = [
  ['seed', 'Seed'], ['sampler', '采样器'], ['scheduler', '调度器'], ['steps', '步数'],
  ['cfg', 'CFG'], ['denoise', 'Denoise'], ['negativeMode', '负面条件'],
] as const
function isTwoPass(d: Detail) {
  return !d.hires && !d.inpaint && !d.refine && d.params?.upMode !== 'direct' && (d.params?.up ?? 0) > 1
}
function generation(d: Detail) {
  if (d.hires && aiName(d.hires.scaleMode)) return aiName(d.hires.scaleMode) + ' 放大 ×' + d.hires.scale
  if (d.hires) return d.hires.scaleMode === 'pixel' ? '后置二采 · 像素' : '后置二采 · 潜空间'
  if (d.img2img) return '图生图 · ' + Math.round(d.img2img.strength * 100) + '%'
  if (d.inpaint) return '局部重绘'
  if (d.refine) return '精修'
  if (d.params && aiName(d.params.upMode)) return '首采 + ' + aiName(d.params.upMode) + ' ×' + d.params.up
  if (isTwoPass(d)) return '放大 ×' + d.params?.up
  if (d.params?.up || d.params?.upMode) return '直出'
}
function stages(d: Detail): Stage[] {
  if (d.hires?.scaleMode === 'kandinsky') return []
  if (d.samplingStages?.length) return d.samplingStages
  const params = d.params
  const result: Stage[] = [{ ...params, seed: d.image.seed }]
  if (params && params.upMode !== 'kandinsky' && isTwoPass(d)) {
    result.push({ steps: params.upSteps, denoise: params.upDen, cfg: params.upCfg,
      sampler: params.upSampler, scheduler: params.upScheduler })
  }
  return result
}
const diffRows = computed(() => {
  const a = dA.value, b = dB.value
  if (!a || !b) return []
  const row = (label: string, left: unknown, right: unknown) =>
    ({ label, a: String(left ?? '—'), b: String(right ?? '—'), same: left === right })
  const result = [
    row('模型', a.params?.unet, b.params?.unet),
    row('比例', a.params?.ratio, b.params?.ratio),
    row('生成方式', generation(a), generation(b)),
    row('色彩保持', colorSummary(a), colorSummary(b)),
    row('尺寸', `${a.image.w}×${a.image.h}`, `${b.image.w}×${b.image.h}`),
  ]
  const left = stages(a), right = stages(b)
  const length = Math.max(left.length, right.length)
  for (let i = 0; i < length; i++) {
    for (const [key, label] of stageFields) {
      const read = (stage?: Stage) => key === 'negativeMode' && stage?.negativeMode
        ? ({ text: '文本', zero: '置零', unknown: '未知', seedvr2: 'SeedVR2 固定条件' })[stage.negativeMode] : stage?.[key]
      result.push(row(length > 1 ? `${i + 1} · ${label}` : label, read(left[i]), read(right[i])))
    }
  }
  result.push(row('负面词', a.prompts?.finalNegative ?? a.prompts?.negative,
    b.prompts?.finalNegative ?? b.prompts?.negative))
  return result.filter(r => r.a !== '—' || r.b !== '—')
})
const diffPrompts = computed(() => {
  const a = (dA.value?.prompts?.final || '').split(/,\s*/).filter(Boolean)
  const b = (dB.value?.prompts?.final || '').split(/,\s*/).filter(Boolean)
  return { onlyA: a.filter(x => !b.includes(x)), onlyB: b.filter(x => !a.includes(x)),
           common: a.filter(x => b.includes(x)) }
})
const diffLoras = computed(() => {
  // 以挂载位置为准，保留重名 LoRA 和真实顺序。
  const a = dA.value?.loras || [], b = dB.value?.loras || []
  return Array.from({ length: Math.max(a.length, b.length) }, (_, i) => {
    const left = a[i], right = b[i]
    return { items: [left, right], same: left?.name === right?.name && left?.weight === right?.weight
      && (left?.clipWeight ?? 0) === (right?.clipWeight ?? 0) }
  })
})

function selectPrimary(index: number) {
  const image = props.images[index]
  if (!image || image.id === cur.value?.id) return
  // 选中原 B 时交换两张，避免 A、B 重复。
  if (compare.value) pickedB.value = image.id === otherId.value ? cur.value?.id : otherId.value
  else pickedB.value = undefined
  currentId.value = image.id
}
function selectImage(index: number) {
  if (!choosingB.value) return selectPrimary(index)
  const id = props.images[index]?.id
  if (id && id !== cur.value?.id) pickedB.value = id
}
async function go(d: number) {
  const from = cur.value?.id, wasB = choosingB.value, before = activeIdx.value
  let next = before + d
  if (wasB && next === idx.value) next += d
  if (next >= props.images.length && props.hasMore) {
    if (props.loadingMore) return
    await props.loadNextPage?.()
    await nextTick()
    if (cur.value?.id !== from || choosingB.value !== wasB || activeIdx.value !== before) return
    if (next >= props.images.length && props.hasMore) return
  }
  const n = props.images.length
  if (n < 2 || (next < 0 && props.hasMore)) return
  next = (next + n) % n
  if (wasB && next === idx.value) next = (next + d + n) % n
  selectImage(next)
}
watch([strip, activeIdx, compare], () => {
  const el = strip.value
  if (!el) return
  const left = activeIdx.value * pitch
  const right = left + pitch + 18
  if (left < el.scrollLeft) el.scrollLeft = left
  else if (right > el.scrollLeft + el.clientWidth) el.scrollLeft = right - el.clientWidth
  updateStrip()
}, { flush: 'post' })
watch(() => props.start, selectPrimary)

const deleting = ref(false)
const confirmTrash = ref(false)
const trashPanel = ref<HTMLElement>()
useDialogFocus(confirmTrash, trashPanel, () => { confirmTrash.value = false })
const advance = ref(localStorage.getItem('ks_g_advance') === '1')
watch(advance, enabled => localStorage.setItem('ks_g_advance', enabled ? '1' : '0'))
let reviewRevision = 0
watch([currentId, compare, advance], () => { reviewRevision++ }, { flush: 'sync' })
const saving = ref(false)
async function mark(stars?: number) {
  const image = cur.value
  if (saving.value || !image || !primaryReady.value || deleting.value || props.readOnly) return
  const request = ++reviewRevision
  const auto = advance.value && !compare.value
  saving.value = true
  try {
    const ok = stars === undefined ? await props.reviewFavorite?.(image) : await props.reviewRating?.(image, stars)
    if (!ok || !auto || request !== reviewRevision || cur.value?.id !== image.id) return
    if (idx.value + 1 === props.images.length && !props.hasMore) say('选片已到最后一张')
    else await go(1)
  } finally { saving.value = false }
}
async function delCur() {
  const im = cur.value
  if (!im || !primaryReady.value || props.readOnly || deleting.value || saving.value) return
  confirmTrash.value = false
  deleting.value = true
  try {
    if (idx.value === props.images.length - 1 && props.hasMore) await props.loadNextPage?.()
    if (cur.value?.id !== im.id) return
    const result = await api.deleteImages([im.id], 'trash', im.batch_id)
    if (result.trashed !== 1 || result.failed.length) {
      throw new Error(result.failed[0]?.error || '作品未移入回收站，请刷新后重试')
    }
    if (pickedB.value === im.id) pickedB.value = undefined
    const next = props.images[idx.value + 1] || props.images[idx.value - 1]
    if (cur.value?.id === im.id && next) {
      if (compare.value) toggleCompare()
      selectPrimary(props.images.indexOf(next))
    }
    emit('deleted', im.id, result.trashIds || [])
    if (!next) emit('close')
  } catch (error) {
    say('移入回收站失败：' + (error as Error).message)
  } finally { deleting.value = false }
}

// 100% 表示原图一个像素占一个 CSS 像素；适应模式随视口和差异栏尺寸改变。
const viewport = ref<HTMLElement>()
const width = ref(0), height = ref(0)
const manual = ref<number>()
const panX = ref(0), panY = ref(0)
// 保留正在显示的 DOM 图片，目标图在同一层隐藏解码。完成后直接显示该节点，不二次设置 src。
const warmIds = shallowRef<number[]>([])
function useImageLayer(wanted: () => number | undefined, primary: boolean) {
  const layer = useTemplateRef<HTMLElement>(primary ? 'layerA' : 'layerB')
  const shown = shallowRef<{ id: number; w: number; h: number }>()
  const ids = computed(() => {
    const id = wanted()
    if (!id) return []
    const visible = shown.value?.id
    return [...new Set([visible || id, id, ...(primary ? warmIds.value : [])])]
  })
  watch([layer, wanted], async ([el, id], _, cleanup) => {
    if (!el || !id) { shown.value = undefined; return }
    if (id === shown.value?.id) return
    const image = el.querySelector<HTMLImageElement>('img[data-id="' + id + '"]')
    if (!image) return
    let cancelled = false
    cleanup(() => { cancelled = true })
    try {
      await image.decode()
    } catch {
      if (!cancelled && id === wanted()) onImageError(id)
      return
    }
    if (cancelled || id !== wanted() || !image.isConnected) return
    if (primary && shown.value && !compare.value) fit()
    shown.value = { id, w: image.naturalWidth, h: image.naturalHeight }
  }, { flush: 'post' })
  return { shown, ids }
}
const { shown: frameA, ids: idsA } = useImageLayer(() => cur.value?.id, true)
const { shown: frameB, ids: idsB } = useImageLayer(() => otherId.value, false)
const primaryReady = computed(() => !!frameA.value && frameA.value.id === cur.value?.id)
const displayed = computed(() => primaryReady.value ? cur.value : props.images.find(im => im.id === frameA.value?.id) || cur.value)
const size = computed(() => frameA.value || cur.value)
const splitVisible = computed(() => !!(otherId.value && frameA.value && frameB.value && frameA.value.id !== frameB.value.id))
const loadingHint = ref('')
watch([() => cur.value?.id, otherId, frameA, frameB], ([a, b], _, cleanup) => {
  loadingHint.value = ''
  const pending = a !== frameA.value?.id ? a : b !== frameB.value?.id ? b : undefined
  if (!pending) return
  const timer = window.setTimeout(() => { loadingHint.value = '正在加载作品 #' + pending + '…' }, 240)
  cleanup(() => clearTimeout(timer))
}, { immediate: true })

// 停留后才低优先级预取相邻两张；快速翻页及 A/B 模式不额外下载。
watch([primaryReady, idx, compare, () => props.images.length], ([ready, index, comparing], _, cleanup) => {
  warmIds.value = []
  if (!ready || comparing) return
  const timer = window.setTimeout(() => {
    warmIds.value = [index + 1, index - 1].flatMap(i => {
      const im = props.images[i]
      return im && im.w * im.h <= 9_000_000 ? [im.id] : []
    })
  }, 160)
  cleanup(() => clearTimeout(timer))
})
const zoom = computed(() => manual.value ?? Math.min(1,
  (width.value || 1) / (size.value?.w || 1), (height.value || 1) / (size.value?.h || 1)))
const imageStyle = computed(() => ({
  width: (size.value?.w || 1) * zoom.value + 'px', height: (size.value?.h || 1) * zoom.value + 'px',
  transform: `translate(-50%, -50%) translate(${panX.value}px, ${panY.value}px)`,
}))
function fit() {
  manual.value = undefined
  panX.value = panY.value = 0
}
function zoomAt(next: number, e?: MouseEvent) {
  const rect = viewport.value?.getBoundingClientRect()
  if (!rect || !cur.value) return
  const x = e ? e.clientX - rect.left - rect.width / 2 : 0
  const y = e ? e.clientY - rect.top - rect.height / 2 : 0
  const z = Math.abs(next - 1) < 0.005 ? 1 : Math.max(0.02, Math.min(8, next))
  panX.value = x - (x - panX.value) * z / zoom.value
  panY.value = y - (y - panY.value) * z / zoom.value
  manual.value = z
}
function onWheel(e: WheelEvent) {
  if (e.deltaY) zoomAt(zoom.value * (e.deltaY < 0 ? 1.1 : 1 / 1.1), e)
}
const dragging = ref<'pan' | 'split'>()
let drag: { id: number; x: number; y: number } | undefined
function startDrag(e: PointerEvent) {
  const el = viewport.value
  if (!el || drag || (e.button !== 0 && e.button !== 1)) return
  e.preventDefault()
  const target = e.target as Element
  target.setPointerCapture(e.pointerId)
  dragging.value = target.closest('.divider') ? 'split' : 'pan'
  drag = { id: e.pointerId, x: e.clientX - panX.value, y: e.clientY - panY.value }
}
function moveDrag(e: PointerEvent) {
  if (!drag || drag.id !== e.pointerId || !viewport.value) return
  if (dragging.value === 'split') {
    const r = viewport.value.getBoundingClientRect()
    setSplit((e.clientX - r.left) / r.width * 100)
  } else {
    manual.value = zoom.value
    panX.value = e.clientX - drag.x
    panY.value = e.clientY - drag.y
  }
}
function stopDrag(e: PointerEvent) {
  if (drag?.id !== e.pointerId) return
  drag = dragging.value = undefined
}
function setSplit(percent: number) { split.value = Math.min(98, Math.max(2, percent)) }

function key(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing || e.altKey ||
      (e.target as HTMLElement)?.closest?.('input, textarea, select, [contenteditable=true]') ||
      document.querySelector('dialog[open], [role=dialog][aria-modal=true]')) return
  if (e.ctrlKey || e.metaKey) {
    if (!e.repeat && !e.shiftKey && e.key.toLowerCase() === 'c' && !window.getSelection()?.toString() && primaryReady.value && cur.value) {
      e.preventDefault()
      void copyOriginal(cur.value.id)
    }
    return
  }
  if (!props.readOnly && primaryReady.value && cur.value && !deleting.value && !e.repeat) {
    if (/^[0-5]$/.test(e.key)) { e.preventDefault(); void mark(Number(e.key)); return }
    if (e.key.toLowerCase() === 'f') { e.preventDefault(); void mark(); return }
    if (e.key === 'Delete' && !saving.value) { e.preventDefault(); confirmTrash.value = true; return }
  }
  if (e.key === 'Escape') { compare.value ? toggleCompare() : emit('close', displayed.value?.id) }
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault()
    void go(e.key === 'ArrowLeft' ? -1 : 1)
  }
  if (e.repeat) return
  if (e.key.toLowerCase() === 'c') toggleCompare()
  if (e.key.toLowerCase() === 'd') toggleDiff()
  if (e.key.toLowerCase() === 'b') bg.value = bg.value === 'black' ? 'gray' : bg.value === 'gray' ? 'mid' : 'black'
}
let resize: ResizeObserver
onMounted(() => {
  window.addEventListener('keydown', key)
  resize = new ResizeObserver(([entry]) => {
    if (entry) { width.value = entry.contentRect.width; height.value = entry.contentRect.height }
  })
  if (viewport.value) {
    // 缓存命中时解码可能早于第一次 ResizeObserver 回调，避免首帧缩到 1px。
    width.value = viewport.value.clientWidth
    height.value = viewport.value.clientHeight
    resize.observe(viewport.value)
  }
})
onUnmounted(() => {
  reviewRevision++
  window.removeEventListener('keydown', key)
  resize.disconnect()
})
</script>

<template>
  <div class="vw review-surface" :class="{ 'with-diff': showDiff }" :style="{ background: bgColor }">
    <header>
      <span class="mono" aria-label="浏览进度">{{ idx + 1 }} / {{ imageCount }}</span>
      <span v-if="displayed" class="mono">{{ compare ? 'A · ' : '' }}#{{ displayed.id }} · {{ size?.w }}×{{ size?.h }} <span v-if="displayed.seed != null" class="seed">· S:{{ displayed.seed }}</span></span>
      <div class="grow"></div>
      <button v-if="cur" class="ghost" :disabled="!primaryReady" title="复制原图 (Ctrl+C)" @click="copyOriginal(cur.id)">{{ compare ? '复制 A' : '复制原图' }}</button>
      <div v-if="displayed" class="review-tools" :inert="!primaryReady">
        <slot name="review" :image="displayed" :mark="mark" />
      </div>
      <button v-if="!readOnly" class="ghost" :aria-pressed="advance" :disabled="compare"
              :title="compare ? '对比时不自动翻页' : '评分或切换收藏成功后自动看下一张'" @click="advance = !advance">
        自动下一张 · {{ compare ? '暂停' : advance ? '开' : '关' }}
      </button>
      <button v-if="!readOnly" class="ghost recycle" :disabled="saving || deleting || !primaryReady" :title="`移入回收站 · #${cur?.id}`"
              @click="delCur">{{ deleting ? '移动中…' : compare ? '回收 A' : '移入回收站' }}</button>
      <button class="ghost" :aria-pressed="compare" title="A/B 对比 (C)" @click="toggleCompare">A/B</button>
      <button class="ghost" :aria-pressed="showDiff" title="参数差异 (D)" @click="toggleDiff">差异</button>
      <button class="ghost" title="背景亮度 (B)" @click="bg = bg === 'black' ? 'gray' : bg === 'gray' ? 'mid' : 'black'">亮度</button>
      <div class="zoom-tools" role="group" aria-label="画布缩放">
        <button class="ghost" :aria-pressed="manual === undefined" @click="fit">适应</button>
        <button class="ghost" :aria-pressed="manual === 1" :title="compare ? '按 A 的原始像素对齐两张图' : '查看原始像素'" @click="zoomAt(1)">100%</button>
        <button class="ghost" aria-label="缩小" @click="zoomAt(zoom / 1.25)">−</button>
        <span class="mono zoom-value" aria-label="当前缩放">{{ Math.round(zoom * 100) }}%</span>
        <button class="ghost" aria-label="放大" @click="zoomAt(zoom * 1.25)">+</button>
      </div>
      <button class="ghost" aria-label="关闭大图" @click="emit('close', displayed?.id)"><Icon n="x" /></button>
    </header>

    <div v-if="confirmTrash && cur" class="trash-overlay" @click.self="confirmTrash = false">
      <div ref="trashPanel" class="trash-prompt" role="dialog" aria-modal="true" aria-labelledby="trash-title" tabindex="-1">
        <img :src="'/api/thumb?id=' + cur.id" alt="" />
        <strong id="trash-title">将作品 #{{ cur.id }} 移入回收站？</strong>
        <div><button @click="confirmTrash = false">取消</button>
          <button class="primary" @click="delCur">确认移入回收站</button></div>
      </div>
    </div>
    <div class="stage" @wheel.prevent="onWheel">
      <div ref="viewport" :class="[compare ? 'ab' : 'single', dragging]" @pointerdown="startDrag" @pointermove="moveDrag"
           @pointerup="stopDrag" @pointercancel="stopDrag" @lostpointercapture="stopDrag"
           @dblclick="manual === undefined ? zoomAt(1, $event) : fit()">
        <div ref="layerA" class="layer" :style="{ clipPath: splitVisible ? `inset(0 ${100 - split}% 0 0)` : undefined }">
          <img v-for="id in idsA" :key="id" :data-id="id" :class="id === frameA?.id ? 'a' : 'buffer'"
               :style="imageStyle" :src="'/api/full?id=' + id" :fetchpriority="id === cur?.id ? 'high' : 'low'"
               decoding="async" draggable="false" alt="" />
        </div>
        <div v-if="otherId" ref="layerB" class="layer" :style="{ clipPath: `inset(0 0 0 ${split}%)` }">
          <img v-for="id in idsB" :key="id" :data-id="id" :class="splitVisible && id === frameB?.id ? 'b' : 'buffer'"
               :style="imageStyle" :src="'/api/full?id=' + id" decoding="async" draggable="false" alt="" />
        </div>
        <div v-if="splitVisible" role="slider" tabindex="0" aria-label="A/B 分割线" aria-valuemin="2"
             aria-valuemax="98" :aria-valuenow="Math.round(split)" class="divider" :style="{ left: split + '%' }"
             @dblclick.stop="setSplit(50)" @keydown.left.stop.prevent="setSplit(split - 2)"
             @keydown.right.stop.prevent="setSplit(split + 2)" @keydown.home.prevent="setSplit(2)" @keydown.end.prevent="setSplit(98)"></div>
        <template v-if="compare">
          <span class="tag a"><Icon v-if="targetB" n="lock" :s="12" />A · #{{ displayed?.id }}</span>
          <span v-if="splitVisible" class="tag b"><Icon v-if="!targetB" n="lock" :s="12" />B · {{ frameB?.id === sourceId ? '源图 ' : '' }}#{{ frameB?.id }}</span>
        </template>
      </div>
      <div v-if="imageError || loadingHint || (compare && ((sourceFailed && !pickedB) || !otherId))" class="notice" role="status">
        {{ imageError || loadingHint || (sourceFailed ? '源图不可用' : loadingMore || (!dA && !detailFailed) ? '正在加载…' : '暂无其他作品可对比') }}
      </div>
      <template v-if="imageCount > 1">
        <button class="nav nav-prev" type="button" aria-label="上一张" title="上一张（←）"
                :disabled="hasMore && activeIdx === 0" @click="go(-1)">
          <Icon n="chevron-left" :s="22" />
        </button>
        <button class="nav nav-next" type="button" aria-label="下一张" title="下一张（→）"
                :disabled="loadingMore && activeIdx >= images.length - 1" @click="go(1)">
          <Icon n="chevron-right" :s="22" />
        </button>
      </template>
    </div>

    <aside v-if="showDiff" class="diff scroll">
      <h5>参数差异</h5>
      <p v-if="detailFailed || otherFailed" role="status">作品参数读取失败</p>
      <p v-else-if="!dA || !dB">{{ otherId ? '读取参数中…' : '请选择另一张作品' }}</p>
      <template v-else>
        <div class="drow legend"><span>参数</span><b>A · #{{ dA.image.id }}</b><b>B · #{{ dB.image.id }}</b></div>
        <div v-for="r in diffRows" :key="r.label" class="drow" :class="{ changed: !r.same }">
          <span>{{ r.label }}</span>
          <span class="mono" :title="r.a">{{ r.a }}</span>
          <span class="mono" :title="r.b">{{ r.b }}</span>
        </div>
        <h5>LoRA · 挂载顺序</h5>
        <div v-if="!diffLoras.length" class="dim">均未挂载</div>
        <div v-for="(l, i) in diffLoras" :key="i" class="drow lora" :class="{ changed: !l.same }">
          <span>{{ i + 1 }}</span>
          <div v-for="(item, j) in l.items" :key="j">
            <template v-if="item">
              <span :title="item.name">{{ item.name?.replace(/\.safetensors$/i, '') || '未知 LoRA' }}</span>
              <small class="mono">M {{ item.weight }} · CLIP {{ item.clipWeight ?? 0 }}</small>
            </template>
            <span v-else>—</span>
          </div>
        </div>
        <h5>提示词差异</h5>
        <div class="pgroup">
          <div>仅 A <span class="mono">{{ diffPrompts.onlyA.join(', ') || '—' }}</span></div>
          <div>仅 B <span class="mono">{{ diffPrompts.onlyB.join(', ') || '—' }}</span></div>
          <div class="dim">共有 {{ diffPrompts.common.length }} 段</div>
        </div>
      </template>
    </aside>

    <footer v-if="imageCount > 1">
      <div v-if="compare" class="pick" role="group" aria-label="选择要切换的图片">
        <button class="tiny" :aria-pressed="!targetB" @click="targetB = false">换 A</button>
        <button class="tiny" :aria-pressed="targetB" title="锁定 A，点击缩略图或按方向键切换 B" @click="targetB = true">
          换 B
        </button>
        <button v-if="sourceId" class="tiny" :aria-pressed="otherId === sourceId"
                :title="`将源图 #${sourceId} 设为 B`" @click="compareSource">对比源图</button>
      </div>
      <div ref="strip" class="strip" aria-label="作品缩略图" @scroll="updateStrip">
        <i v-if="stripStart" :style="{ flex: '0 0 ' + (stripStart * pitch - 6) + 'px' }" aria-hidden="true"></i>
        <button v-for="{ im, i } in stripItems" :key="im.id" type="button"
                :aria-label="`第 ${i + 1} 张作品`" :aria-current="i === activeIdx ? 'true' : undefined"
                :title="`#${im.id} · ${im.w}×${im.h}`" @click="selectImage(i)">
          <img :src="`/api/thumb?id=${im.id}`" loading="lazy" decoding="async" alt="" />
          <b v-if="compare && (i === idx || im.id === otherId)">{{ i === idx ? 'A' : 'B' }}</b>
        </button>
        <i v-if="stripStart + stripItems.length < images.length" aria-hidden="true"
           :style="{ flex: '0 0 ' + ((images.length - stripStart - stripItems.length) * pitch - 6) + 'px' }"></i>
        <span v-if="moreError" class="strip-error" role="alert">{{ moreError }}</span>
        <button v-if="hasMore" class="strip-more" type="button" :disabled="loadingMore" @click="loadNextPage?.()">
          {{ loadingMore ? '正在加载…' : moreError ? '重试加载' : '加载更多' }}
        </button>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.vw{position:fixed;inset:0;z-index:80;display:grid;grid-template-rows:auto minmax(0,1fr) auto;
  grid-template-columns:minmax(0,1fr);transition:background var(--dur) var(--ease)}
.trash-overlay{position:absolute;inset:0;z-index:5;display:grid;place-items:center;background:#0009}
.trash-prompt{display:grid;gap:16px;justify-items:center;padding:20px;background:var(--bg-surface);border:1px solid var(--border-default);border-radius:8px}
.trash-prompt img{width:200px;height:150px;object-fit:contain}
.trash-prompt div{display:flex;gap:12px}
.vw.with-diff{grid-template-columns:minmax(0,1fr) min(350px,36vw)}
.vw header,footer{grid-column:1/-1;display:flex;align-items:center;background:var(--bg-app);min-width:0}
.vw header{flex-wrap:wrap;gap:var(--sp2);height:auto;min-height:40px;padding:var(--sp2) var(--studio-gutter);
  border-bottom:1px solid var(--border-subtle)}
header .mono{color:var(--text-mono)}
.grow{flex:1}
.review-tools{display:contents}
.vw header button{font-size:var(--fs-card);height:var(--ctl-h-sm);white-space:nowrap}
.vw header button.recycle{color:var(--danger)}
.zoom-tools,.pick{display:flex;align-items:center;gap:2px}
.zoom-tools{padding-left:6px;border-left:1px solid var(--border-default)}
.zoom-value{min-width:42px;text-align:center}
header button[aria-pressed=true],.pick button[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary)}
.stage{position:relative;overflow:hidden;min-width:0;min-height:0}
.single,.ab{position:absolute;inset:6px 56px;overflow:hidden;cursor:grab;touch-action:none;user-select:none}
.pan{cursor:grabbing}
.layer{position:absolute;inset:0;pointer-events:none}
.layer img{display:block;position:absolute;top:50%;left:50%;max-width:none;max-height:none;object-fit:contain;pointer-events:auto}
.layer img.buffer{visibility:hidden;pointer-events:none}
.divider{position:absolute;top:0;bottom:0;width:28px;transform:translateX(-50%)}
.divider,.split{cursor:ew-resize}
.divider::before,.divider::after{position:absolute;content:'';left:50%;transform:translateX(-50%)}
.divider::before{top:0;bottom:0;width:1px;background:#fff;box-shadow:0 0 3px #000}
.divider::after{content:'↔';top:50%;margin-top:-15px;width:25px;height:30px;display:grid;place-items:center;
  color:#fff;background:#18191c;border-radius:7px;border:1px solid #ffffff80}
.divider:hover::after,.divider:focus-visible::after{border-color:#fff}
.tag,.notice,.strip b{position:absolute;color:#fff;background:#000000b8;padding:2px 6px;border-radius:3px;pointer-events:none}
.tag{top:8px;font-size:var(--fs-11);display:flex;align-items:center;gap:4px}
.tag.a{left:8px}
.tag.b{right:8px}
.notice{bottom:12px;left:50%;transform:translateX(-50%);padding:5px 10px}
.nav{position:absolute;top:50%;transform:translateY(-50%);display:grid;place-items:center;
  width:42px;height:64px;padding:0;border:1px solid rgba(255,255,255,.12);border-radius:6px;
  background:#18191C;color:#E4E5E7}
.nav:hover,.nav:focus-visible{background:#303237;color:#FFF}
.nav-prev{left:8px}
.nav-next{right:8px}
.diff{min-width:0;overflow:auto;background:#121315;border-left:1px solid var(--border-subtle);padding:0 12px 12px}
.diff h5{margin:14px 0 6px;font-size:var(--fs-11);color:var(--text-group);letter-spacing:.06em}
.drow{display:grid;grid-template-columns:76px repeat(2,minmax(0,1fr));gap:6px;font-size:var(--fs-11);padding:5px 3px;
  overflow-wrap:anywhere;border-bottom:1px solid #ffffff0a;color:var(--text-secondary)}
.drow.legend{position:sticky;top:0;background:#121315;color:var(--text-primary)}
.drow.lora{grid-template-columns:20px repeat(2,minmax(0,1fr))}
.lora small{display:block;margin-top:3px;font-size:var(--fs-hint)}
.drow.changed{background:var(--bg-selected);color:var(--text-primary)}
.pgroup{display:flex;flex-direction:column;gap:4px;font-size:var(--fs-11);overflow-wrap:anywhere}
.dim{color:var(--text-group)}
footer{border-top:1px solid var(--border-subtle)}
.pick{flex:none;padding:6px 10px}
.strip{display:flex;gap:6px;align-items:center;padding:5px 12px;
  overflow-x:auto;overflow-y:hidden;scrollbar-width:thin;scrollbar-color:#46484D #121315}
.strip button{position:relative;flex:none;width:68px;height:46px;padding:2px;display:block;cursor:pointer;
  border:1px solid transparent;border-radius:3px;background:#0B0B0C;opacity:.7}
.strip button:hover,.strip button:focus-visible,.strip button[aria-current=true]{opacity:1}
.strip button[aria-current=true]{border-color:#B9BBC0}
.strip img{display:block;width:100%;height:100%;object-fit:contain}
.strip button.strip-more{width:auto;padding-inline:10px;color:#E4E5E7;border-color:#46484D}
.strip-error{flex:none;color:var(--text-secondary);font-size:var(--fs-12)}
.strip b{left:2px;top:2px;padding:0 3px;font-size:var(--fs-11)}
@media(max-width:1450px){
  .seed{display:none}
  .vw header{gap:4px}
  .vw header button{padding-inline:6px}
  .vw header .mono{font-size:var(--fs-hint)}
}
</style>
