<script setup lang="ts">
import { aiModel, seedColors } from '../upscale'
// 创作工作台：左侧只做创作输入，中央只看图，右侧是唯一参数与生成入口。
// 单击图片只选中预览，任何复用都必须从画布下方的显式按钮发起。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Composer from '../components/Composer.vue'
import CanvasStage from '../components/CanvasStage.vue'
import InspirationDrawer from '../components/InspirationDrawer.vue'
import { S, say, refresh, loadScope, openBatchTasks, openHires, selectBatch } from '../stores/useApp'
import { D, applyFill, loadDraft, pendingCount, queueMode, requestFill, flushDraft, settleParams } from '../stores/useDraft'
import { api, type ImageRow } from '../api'
import { P } from '../stores/useProgress'
import { useDialogFocus } from '../stores/useDialog'

const composer = ref<InstanceType<typeof Composer> | null>(null)
const creation = ref<InstanceType<typeof InspirationDrawer> | null>(null)
const selectedId = ref(0)
const leftOpen = ref(localStorage.getItem('ks_wb_left') !== '0')
const savedLeftW = Number(localStorage.getItem('ks_wb_leftW') || 0)
const leftW = ref(savedLeftW ? Math.min(480, Math.max(340, savedLeftW)) : 400)
const zen = ref(false)

const images = computed(() => S.images.slice(0, 60))
const running = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(queueMode.value))
const runningTask = computed(() => {
  if (!running.value || !S.stat.current) return null
  const match = S.tasks.find(task => task.id === S.stat.current && task.batch_id === S.batch)
  if (match) return match
  if ((S.stat.current_batch || S.stat.batch) !== S.batch) return null
  return { id: S.stat.current, name: '正在生成', ratio: '2:3' }
})
const live = computed(() => runningTask.value ? {
  ratio: String((runningTask.value as any).ratio || '2:3'),
  step: S.stat.prompt_id === P.pid ? P.step : 0,
  total: S.stat.prompt_id === P.pid ? P.total : 0,
  preview: S.stat.prompt_id === P.pid ? P.preview : '',
  label: String((runningTask.value as any).name || '正在生成'),
} : null)
const draftN = computed(() => S.tasks.filter(t => t.status === 'draft').length)

/* ---------------- 布局：左栏宽度、折叠、最大化 ---------------- */
function applyLeft() {
  document.documentElement.style.setProperty('--wb-left', (leftOpen.value ? leftW.value : 0) + 'px')
  localStorage.setItem('ks_wb_left', leftOpen.value ? '1' : '0')
  localStorage.setItem('ks_wb_leftW', String(leftW.value))
}
applyLeft()
function toggleLeft() { leftOpen.value = !leftOpen.value; applyLeft() }
function dragLeft(e: PointerEvent) {
  if (e.button !== 0) return
  const sx = e.clientX
  const base = leftW.value
  leftOpen.value = true
  const move = (ev: PointerEvent) => {
    leftW.value = Math.min(480, Math.max(340, base + (ev.clientX - sx)))
    applyLeft()
  }
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
function toggleMax() {
  zen.value = !zen.value
  S.zen = zen.value
}

/* ---------------- 画布动作（全部显式触发） ---------------- */
function gotoQueue(filter: string) { openBatchTasks(S.batch, filter) }
const batchSaving = ref(false)
const batchDialog = ref<HTMLElement>()
const batchForm = ref<{ id: number; name: string; old: string }>()
const batchError = ref('')
function closeBatch() { if (!batchSaving.value) batchForm.value = undefined }
useDialogFocus(computed(() => !!batchForm.value), batchDialog, closeBatch)
function editBatch(create: boolean) {
  const current = S.batches.find(batch => batch.id === S.batch)
  if (batchSaving.value || (!create && !current)) return
  batchError.value = ''
  const old = create ? '' : current?.name || ''
  batchForm.value = { id: create ? 0 : S.batch, name: create ? `批次 ${S.batches.length + 1}` : old, old }
}
async function saveBatch() {
  const form = batchForm.value
  if (!form || batchSaving.value) return
  const create = !form.id
  const name = form.name.trim()
  if (!name || name === form.old) return
  batchSaving.value = true
  try {
    if (create) {
      const { id } = await api.newBatch(name)
      await selectBatch(id)
    } else {
      await api.renameBatch(form.id, name)
    }
    batchForm.value = undefined
    try { S.batches = (await api.boot()).batches }
    catch { return say('批次已保存，列表读取失败，请刷新页面') }
    say(create ? `已新建批次「${name}」` : `已改名为「${name}」`)
  } catch (error) {
    batchError.value = '保存批次失败：' + (error as Error).message
  } finally { batchSaving.value = false }
}
function openGallery() {
  S.galleryBatch = S.batch || null
  S.galleryFocus = 0
  S.galleryFocusViewer = false
  S.ws = 'gallery'
}
const reuseBusy = ref(false)
let batchRevision = 0
watch(() => S.batch, () => { batchRevision++ }, { flush: 'sync' })
const reusableParams = [
  'unet', 'clip', 'clipType', 'vae', 'steps', 'cfg', 'sampler', 'scheduler', 'denoise',
  'up', 'upMode', 'upSteps', 'upDen', 'upCfg', 'upSampler', 'upScheduler', 'upMax',
  'upPasses', 'upPassFactor', 'upPassDenoise', 'upPassSteps', 'upPassMax',
  'pxScale', 'outW', 'outH', 'ratio', 'pre', 'post', 'injectTrigger', 'sharpen',
  'loraExclude', 'loraDisabled', 'loraMode', 'loraFixed', 'universalNeg',
]
async function snapshotOf(im: ImageRow) {
  // 按作品读取已核对工作流的快照。旧二采记录的任务摘要可能仍是源图参数。
  const { snapshot: raw } = await api.imageSnapshot(im.id)
  const snap = raw ? JSON.parse(raw) : null
  if (aiModel(snap?.hires?.scaleMode)) throw new Error('这张图片仅作 AI 放大，请从源作品复用生成参数')
  if (!snap?.unet || !snap.sampler || !snap.steps || !Array.isArray(snap.loras)) {
    throw new Error('这张作品没有完整的生成快照，无法按原参数出图')
  }
  return snap
}
function promptOf(im: ImageRow, snap: any) {
  const prompt = snap.rawPrompt ?? snap.finalPrompt ?? im.prompt ?? ''
  const neg = snap.rawNegative ?? snap.finalNegative ?? snap.negative ?? im.neg ?? ''
  return { prompt: String(prompt || ''), neg: String(neg || '') }
}
async function applyParams(batch: number, snap: any, isCurrent: () => boolean) {
  if (!await settleParams()) throw new Error('有参数未保存，请先重试')
  if (!isCurrent()) throw new Error('目标批次已切换，请重新选择作品复用')
  const patch: Record<string, any> = Object.fromEntries(
    reusableParams.filter(key => snap[key] != null).map(key => [key, snap[key]]))
  Object.assign(patch, {
    outW: snap.outW ?? 0, outH: snap.outH ?? 0, upMode: snap.upMode ?? 'latent',
    // 旧快照没有追加轮次字段时按默认 2 轮写回，避免目标批次残留 3/4 轮
    upPasses: snap.upPasses ?? 2, upPassFactor: snap.upPassFactor ?? 1.35,
    upPassDenoise: snap.upPassDenoise ?? 0.3, upPassSteps: snap.upPassSteps ?? 8,
    upPassMax: snap.upPassMax ?? 4096,
    // 快照里是 prefix/suffix，不是 pre/post；漏掉会把前后缀和触发词丢掉
    pre: snap.prefix ?? snap.pre ?? '', post: snap.suffix ?? snap.post ?? '',
    injectTrigger: Boolean(snap.injectTrigger ?? snap.injectedTriggers?.length),
    loraMode: snap.loras.length ? 'fixed' : 'none', loraFixed: snap.loras,
    // 源作品没声明的禁用/排除名单必须清空，否则目标批次的旧名单会静默滤掉复用的 LoRA
    loraExclude: snap.loraExclude ?? [], loraDisabled: snap.loraDisabled ?? [],
    // 目标批次若还挂着导入组预设或续采样源图，会覆盖掉刚写入的固定 LoRA/尺寸
    importLoraPresetId: 0, importLoraPresetName: '',
    initImage: '', srcW: 0, srcH: 0,
    ...(snap.img2img ? { denoise: 1 } : {}),
    upCfg: snap.upCfg ?? snap.cfg, upSampler: snap.upSampler ?? snap.sampler,
    upScheduler: snap.upScheduler ?? snap.scheduler,
  })
  if (snap.upMode === 'seedvr2') Object.assign(patch, seedColors({ ...snap.seedvr2, ...snap }, 'none'))
  if (aiModel(snap.upMode)) {
    // 放大模型的固定参数不能写回旧二段参数，否则切回潜空间模式将无法生成。
    for (const key of ['upSteps', 'upCfg', 'upDen', 'upSampler', 'upScheduler']) delete patch[key]
  }
  await api.batchOverrides(batch, patch)
  if (!isCurrent()) return
  S.scope = 'batch'
  S.selTasks.clear()
  await loadScope()
  if (isCurrent() && !S.scopeData) throw new Error('读取已保存的参数失败，请重试')
  if (isCurrent()) S.inspMode = 'config'
}

async function onAction(key: string, id: number) {
  const im = S.images.find(x => x.id === id)
  if (!im) return
  if (reuseBusy.value || (key.startsWith('reuse') && (D.loadingFill || D.busy))) return
  if (key === 'hires') return openHires([id])
  if (key === 'matrix') {
    S.matrixSource = { batch: S.batch, imageId: id }
    S.ws = 'matrix'
    return
  }
  if (key === 'gallery') {
    S.galleryFocus = id
    S.galleryFocusViewer = true
    S.ws = 'gallery'
    return
  }
  const batch = S.batch
  const revision = batchRevision
  const isCurrent = () => S.ws === 'work' && S.batch === batch && batchRevision === revision
  reuseBusy.value = true
  const loadingPrompt = key.startsWith('reuse')
  if (loadingPrompt) D.loadingFill = true
  try {
    if (key.startsWith('reuse')) {
      const snap = await snapshotOf(im)
      if (!isCurrent()) throw new Error('目标批次已切换，请重新选择作品复用')
      const { prompt, neg } = promptOf(im, snap)
      if (key !== 'reuse-params' && !prompt.trim()) throw new Error('快照中没有可用的正向提示词')
      if (key === 'reuse-params') {
        await applyParams(batch, snap, isCurrent)
        if (isCurrent()) say('已复用生成参数（写入本批次覆盖）')
        return
      }
      if (key === 'reuse-all') await applyParams(batch, snap, isCurrent)
      if (!isCurrent()) return
      D.pendingFill = null
      if (S.handoff?.batch === undefined || S.handoff.batch === batch) S.handoff = null
      applyFill(prompt, neg, { origin: 'result', imageId: id })
      if (!neg && (snap.disableNeg || snap.negDisabled)) D.negMode = 'off'
      if (!leftOpen.value) toggleLeft()
      say(key === 'reuse-prompt' ? '已复用提示词' : '已复用提示词与生成参数')
    } else if (key === 'same-seed' || key === 'new-seed') {
      const r = await api.regen(id, key === 'same-seed' ? 'same' : 'new', batch)
      const run = await api.run(batch, [r.task])
      if (!run.ok) say(`已创建任务 #${r.task}，但没有开始：${run.error || '队列未接受'}`)
      else say(`已按${key === 'same-seed' ? `原 Seed ${r.seed}` : '新 Seed'}创建任务 #${r.task} 并开始生成`)
      await refresh()
    } else if (key === 'upscale3') {
      const r = await api.imageUpscale(id, 3, S.batch)
      if (!r.ok) say(`已创建任务 #${r.task}，但没有开始：${r.error || '队列未接受'}`)
      else say(`已加入第 3 次采样（任务 #${r.task}）`)
      await refresh()
    }
  } catch (e: any) {
    say(`${key.startsWith('reuse') ? '复用' : '操作'}失败：${e.message}`)
  } finally {
    if (loadingPrompt) D.loadingFill = false
    reuseBusy.value = false
  }
}

/* ---------------- 交接与创作工具 ---------------- */
function onFill(prompt: string, neg: string, origin: any) {
  const applied = requestFill(prompt, neg, String(origin?.label || '创作工具'), origin)
  if (!applied) say('当前草稿非空：请在左侧确认替换或保留')
}
function restoreCreation(e: Event) {
  creation.value?.show('create', '', (e as CustomEvent).detail)
}
function openPanel(kind: 'ai' | 'draw' | 'recipe') { creation.value?.show(kind, '') }
async function applyHandoff() {
  const h = S.handoff
  if (!h || D.loadingFill || D.busy) return
  if (h.source === 'library' && h.prompt != null && (D.prompt.trim() || D.neg.trim())) {
    if (h.batch !== S.batch) return
    S.handoff = null
    if (!leftOpen.value) toggleLeft()
    requestFill(h.prompt, h.neg || '', h.label, { origin: 'library', label: h.label })
    return
  }
  const batch = S.batch
  if (h.batch !== undefined && h.batch !== batch) return say('请切回原目标批次后再应用')
  const revision = batchRevision
  const isCurrent = () => revision === batchRevision && S.ws === 'work' && S.batch === batch
  D.loadingFill = true
  S.handoff = null
  try {
    if (h.applyParams) {
      if (!await settleParams()) throw new Error('有参数未保存，请先重试')
      if (!isCurrent()) return
      await h.applyParams(batch)
      if (!isCurrent()) return
      S.scope = 'batch'
      S.selTasks.clear()
      await loadScope()
      if (!isCurrent()) return
      if (!S.scopeData) throw new Error('配置已写入，读取失败，请重试')
    }
    if (h.prompt !== undefined) {
      D.pendingFill = null
      applyFill(h.prompt, h.negDisabled ? '' : h.neg || '', { origin: h.source || 'gallery', label: h.label, imageId: h.imageId })
      if (h.negDisabled) D.negMode = 'off'
      if (h.seed != null) { D.seedMode = 'fixed'; D.seed = h.seed }
      if (!leftOpen.value) toggleLeft()
    }
    S.inspMode = 'config'
    say(`已应用 ${h.label}`)
  } catch (error) {
    if (isCurrent() && !S.handoff) S.handoff = { ...h, retry: true }
    say('应用失败：' + (error as Error).message)
  } finally { D.loadingFill = false }
}

function onSelect(id: number) {
  selectedId.value = id
  // 左侧「用选中作品」读的是 S.detailId；画布选中必须同步，否则按钮永远说没选图
  S.detailId = id
}
watch(() => S.batch, batch => { loadDraft(batch); onSelect(0); S.inspMode = 'config' })
// 右侧详情跟随实际画布，不沿用画廊里另一张作品的 ID。
watch([images, selectedId, runningTask], ([list, id, liveTask]) => {
  if (id && !list.some(im => im.id === id)) selectedId.value = 0
  S.detailId = selectedId.value || (liveTask ? 0 : list[0]?.id || 0)
}, { immediate: true })
let tick: number | undefined
let refreshLater: number | undefined
let refreshPending = false
function scheduleRefresh() {
  if (!S.ready || !S.batch || document.hidden) return
  if (S.resultsLoading) { refreshPending = true; return }
  if (refreshLater !== undefined) return
  refreshLater = window.setTimeout(() => {
    refreshLater = undefined
    if (document.hidden || S.resultsLoading) { refreshPending = true; return }
    refreshPending = false
    void refresh()
  }, 180)
}
watch(() => JSON.stringify(S.stat.counts || {}), scheduleRefresh)
watch(() => S.resultsLoading, loading => { if (!loading && refreshPending) scheduleRefresh() })
function onVisible() { if (!document.hidden) scheduleRefresh() }

onMounted(() => {
  S.inspMode = 'config'
  loadDraft(S.batch)
  if ((S.handoff?.source === 'gallery' || S.handoff?.source === 'library') && !S.handoff.retry) void applyHandoff()
  window.addEventListener('ks:restore-creation', restoreCreation)
  window.addEventListener('ks:wb-focus', focusPrompt as any)
  document.addEventListener('visibilitychange', onVisible)
  window.addEventListener('pagehide', flushDraft)
  tick = window.setInterval(scheduleRefresh, 30000)
  if (Date.now() - S.stateUpdatedAt > 4000) scheduleRefresh()
})
onUnmounted(() => {
  batchRevision++
  flushDraft()
  window.removeEventListener('pagehide', flushDraft)
  window.removeEventListener('ks:restore-creation', restoreCreation)
  window.removeEventListener('ks:wb-focus', focusPrompt as any)
  document.removeEventListener('visibilitychange', onVisible)
  window.clearInterval(tick)
  window.clearTimeout(refreshLater)
  S.zen = false
})
function focusPrompt() {
  leftOpen.value = true
  applyLeft()
  void composer.value?.focusPrompt()
}
</script>

<template>
  <main class="wb" :class="{ zen, 'left-off': !leftOpen }">
    <header class="wbh">
      <button class="ghost ic" :aria-pressed="leftOpen" :title="leftOpen ? '收起创作输入区（只看画布）' : '展开创作输入区'"
              @click="toggleLeft"><Icon :n="leftOpen ? 'chevron-left' : 'chevron-right'" :s="15" /></button>
      <b class="ttl">创作工作台</b>
      <button class="ghost statlink" title="查看本批等待任务" @click="gotoQueue('pending')">等待 {{ pendingCount }}</button>
      <button class="ghost statlink" title="查看本批作品" @click="openGallery">作品 {{ S.imgTotal }}</button>
      <div class="grow"></div>
      <button v-if="draftN" class="ghost tiny draftbtn" title="查看待修正任务" @click="gotoQueue('needs_fix')">待修正 {{ draftN }}</button>
      <button class="ghost" :disabled="batchSaving || !S.batch" @click="editBatch(false)">重命名批次</button>
      <button class="ghost" :disabled="batchSaving || !S.ready" @click="editBatch(true)">新建批次</button>
      <button class="ghost" title="查看排队、失败与日志" @click="gotoQueue('all')">任务中心</button>
    </header>

    <div v-if="S.handoff && (S.handoff.batch === undefined || S.handoff.batch === S.batch)" class="handoff">
      <b>{{ S.handoff.source === 'matrix' ? '来自矩阵' : S.handoff.source === 'library' ? '来自提示词库' : S.handoff.source === 'gallery' ? '来自画廊' : '图片参数' }}</b>
      <span class="mono ell">{{ S.handoff.label }}</span>
      <div class="grow"></div>
      <span v-if="S.handoff.applyParams" class="mono dim">应用到 {{ S.batches.find(batch => batch.id === S.handoff?.batch)?.name || '目标批次' }}</span>
      <button class="ghost tiny" @click="S.handoff = null">丢弃</button>
      <button class="primary tiny" @click="applyHandoff">{{ S.handoff.applyParams ? '应用到工作台' : '填入编辑器' }}</button>
    </div>

    <div class="wb-body">
      <aside v-if="leftOpen && !zen" class="wbleft" :style="{ width: `calc(${leftW}px * var(--ui-scale, 1))` }">
        <Composer ref="composer" @open-tool="openPanel" />
        <div class="lresize" role="separator" aria-orientation="vertical" aria-label="调整创作输入区宽度"
             title="拖动调整宽度" @pointerdown="dragLeft"></div>
      </aside>
      <CanvasStage :images="images" :total="S.imgTotal || S.images.length" :live="live" :selected-id="selectedId"
                   :maximized="zen" :loading="S.resultsLoading" :error="S.resultsError"
                   @select="onSelect" @action="onAction" @gallery="openGallery" @refresh="refresh"
                   @toggle-max="toggleMax" @focus-prompt="focusPrompt" />
    </div>

    <Teleport to="body">
      <div v-if="batchForm" class="batch-mask" @click.self="closeBatch">
        <form ref="batchDialog" role="dialog" aria-labelledby="batch-heading" aria-modal="true" @submit.prevent="saveBatch">
          <h3 id="batch-heading">{{ batchForm.id ? '重命名批次' : '新建批次' }}</h3>
          <label class="field">批次名称<input v-model="batchForm.name" autofocus :disabled="batchSaving" @focus="($event.target as HTMLInputElement).select()" /></label>
          <span v-if="batchError" role="alert">{{ batchError }}</span>
          <div class="row"><span class="hint">{{ batchForm.id ? '仅修改名称，作品和队列不变' : '创建后切换到新批次' }}</span><div class="grow"></div>
            <button type="button" class="ghost" :disabled="batchSaving" @click="closeBatch">取消</button>
            <button class="primary" :disabled="batchSaving || !batchForm.name.trim() || batchForm.name.trim() === batchForm.old">{{ batchSaving ? '保存中…' : batchForm.id ? '保存' : '创建' }}</button>
          </div>
        </form>
      </div>
    </Teleport>
    <InspirationDrawer ref="creation" @fill="onFill" />
  </main>
</template>

<style scoped>
.wb{grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas);
  container:workbench / inline-size}
.wbh{display:flex;align-items:center;flex-wrap:wrap;gap:var(--sp1) var(--sp3);flex:0 0 auto;
  min-height:var(--studio-toolbar);padding:var(--sp1) var(--studio-gutter);white-space:nowrap;
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle)}
.wbh button{height:var(--studio-control);padding:0 var(--sp2);font-size:var(--fs-card)}
.wbh .ic{display:grid;place-items:center;width:var(--studio-control);padding:0}
.ttl{font-size:var(--fs-section);font-weight:600;letter-spacing:-.01em}
.state{display:flex;align-items:center;gap:var(--sp1);color:var(--text-secondary);font-size:var(--fs-card)}
.state i{width:6px;height:6px;border-radius:50%;background:var(--text-group)}
.state.running i,.state.paused i{background:var(--accent)}
.state.paused{color:var(--warning)}
.queue-run{background:var(--bg-input);color:var(--text-primary);box-shadow:none}
.draftbtn{color:var(--warning)}
.handoff{display:flex;align-items:center;flex-wrap:wrap;gap:var(--sp2);padding:var(--sp1) var(--studio-gutter);
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle);font-size:var(--fs-12);flex:0 0 auto}
.wb-body{flex:1;min-height:0;display:grid;grid-template-columns:calc(var(--wb-left,400px) * var(--ui-scale)) minmax(0,1fr)}
.wb.zen .wb-body,.wb.left-off .wb-body{grid-template-columns:minmax(0,1fr)}
.wbleft{position:relative;min-width:0;min-height:0;display:flex;background:var(--bg-surface);
  border-right:1px solid var(--border-subtle)}
.wbleft :deep(.comp){flex:1;min-width:0;background:var(--bg-surface)}
.lresize{position:absolute;right:-3px;top:0;bottom:0;width:6px;cursor:col-resize;z-index:6}
.lresize:hover,.lresize:focus-visible{background:rgba(255,255,255,.14)}
.grow{flex:1}
.dim{color:var(--text-group)}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}
.tiny{height:calc(28px * var(--ui-scale));padding:0 9px;font-size:var(--fs-hint)}
@container workbench (max-width:640px){
  .wb-body{grid-template-columns:minmax(0,1fr)}
  .wbleft{display:none}
}
.wbh{gap:var(--sp2);background:var(--bg-surface);box-shadow:var(--highlight-top)}
.wbh .statlink{height:var(--ctl-h-sm);color:var(--text-secondary);padding-inline:6px}
.wbh .ttl{margin-right:var(--sp2)}
.batch-mask{position:fixed;inset:0;z-index:102;display:grid;place-items:center;background:#050507a6}
.batch-mask form{width:min(450px,90vw);display:grid;gap:var(--sp4);padding:var(--sp5);border:1px solid var(--border-default);border-radius:var(--r-lg);background:var(--bg-surface)}
.batch-mask [role=alert]{color:var(--danger)}
.batch-mask button{flex:none}
.wb-body{grid-template-columns:min(calc(var(--wb-left,400px) * var(--ui-scale)),45%) minmax(0,1fr)}
.wbleft{max-width:100%}
.wb.zen .wb-body,.wb.left-off .wb-body{grid-template-columns:minmax(0,1fr)}
@container workbench (max-width:740px){.wbh .statlink{display:none}}
@container workbench (max-width:640px){.wb:not(.zen,.left-off) .wb-body{grid-template-columns:minmax(0,1fr);position:relative}.wbleft{display:flex;position:absolute;inset:0 auto 0 0;z-index:8;box-shadow:10px 0 24px #0004}}
</style>
