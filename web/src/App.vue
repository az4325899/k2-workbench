<script setup lang="ts">
import { onMounted, onUnmounted, watch, defineAsyncComponent } from 'vue'
import TopBar from './shell/TopBar.vue'
import NavRail from './shell/NavRail.vue'
import StatusBar from './shell/StatusBar.vue'
import Workbench from './workspaces/Workbench.vue'
const Gallery = defineAsyncComponent(() => import('./workspaces/Gallery.vue'))
const LibraryWorkspace = defineAsyncComponent(() => import('./workspaces/LibraryWorkspace.vue'))
import Inspector from './inspector/Inspector.vue'
import InspectorDetail from './inspector/InspectorDetail.vue'
import ImportDrawer from './components/ImportDrawer.vue'
import LoraPicker from './components/LoraPicker.vue'
const ModelCenter = defineAsyncComponent(() => import('./workspaces/ModelCenter.vue'))
const QueueWorkspace = defineAsyncComponent(() => import('./workspaces/QueueWorkspace.vue'))
import SettingsPanel from './components/SettingsPanel.vue'
const MatrixWorkspace = defineAsyncComponent(() => import('./workspaces/MatrixWorkspace.vue'))
const RepaintWorkspace = defineAsyncComponent(() => import('./workspaces/RepaintWorkspace.vue'))
const Img2ImgWorkspace = defineAsyncComponent(() => import('./workspaces/Img2ImgWorkspace.vue'))
const HiresWorkspace = defineAsyncComponent(() => import('./workspaces/HiresWorkspace.vue'))
import CommandPalette from './components/CommandPalette.vue'
import Shortcuts from './components/Shortcuts.vue'
import Seg from './components/Seg.vue'
import { S, boot, pullState, say, loadScope, toast, dismissToast } from './stores/useApp'
import { api } from './api'
import { connectWS, setClientId } from './stores/useProgress'
import { ref, computed } from 'vue'
import { report } from './sharing'
const GalleryResults = defineAsyncComponent(() => import('./components/GalleryResults.vue'))
const pal = ref(false)
/* 右侧面板：生成配置 ↔ 作品详情。没有选中作品时详情不可用，回到配置。 */
const inspMode = computed({
  get: () => (S.detailId ? S.inspMode : 'config'),
  set: v => { S.inspMode = (v === 'detail' && !S.detailId ? 'config' : v) as 'config' | 'detail' },
})
watch(() => S.ws, v => {
  localStorage.setItem('ks_lastWs', v)
  if (v !== 'img2img') S.img2imgTarget = 0
})
watch(() => S.batch, v => { if (v) localStorage.setItem('ks_batch', String(v)) })

let timer: number | undefined

async function initialize() {
  await boot()
  if (!S.ready) return
  if (S.stat.client_id) setClientId(S.stat.client_id)
  connectWS()
  if (!timer) timer = window.setInterval(onVisible, 3000)
  api.caps().then(caps => { S.caps = caps as any }).catch(() => {})
}

function onVisible() { if (!document.hidden) void pullState() }

onMounted(() => {
  document.addEventListener('visibilitychange', onVisible)
  syncWidths()
  window.addEventListener('keydown', hotkey)
  window.addEventListener('dragover', onDragOver)
  window.addEventListener('drop', onDrop)
  void initialize()
})
onUnmounted(() => {
  document.removeEventListener('visibilitychange', onVisible)
  if (timer) clearInterval(timer)
  window.removeEventListener('keydown', hotkey)
  window.removeEventListener('dragover', onDragOver)
  window.removeEventListener('drop', onDrop)
})

/** 生成快捷键由提示词编辑器处理。 */
function hotkey(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing || (!pal.value && document.querySelector('[role=dialog], dialog[open], .vw, .card-mask'))) return
  const meta = e.ctrlKey || e.metaKey
  const tag = (e.target as HTMLElement)?.tagName
  const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)
  if ((e.key === '?' || (e.key === '/' && e.shiftKey)) && !typing && !pal.value && !S.settingsOpen && !S.drawer && !S.picker) {
    e.preventDefault(); S.shortcutsOpen = !S.shortcutsOpen; return
  }
  if (meta && e.key.toLowerCase() === 'k') { e.preventDefault(); pal.value = !pal.value; return }
  if (meta && e.key.toLowerCase() === 'i' && S.ready && S.batch && !pal.value && !S.settingsOpen && !S.picker) {
    e.preventDefault(); S.drawer = 'import'; return
  }
  if (meta && e.key.toLowerCase() === 'f' && !typing && !pal.value && !S.settingsOpen && !S.drawer) {
    const inp = document.querySelector<HTMLInputElement>('.gfilter input, .mc .filters input, .lib .srch, .queue .task-search')
    if (inp) { e.preventDefault(); inp.focus(); inp.select() }
  }
  if (meta && e.key.toLowerCase() === 'a' && !typing && S.ws === 'gallery' && !pal.value && !S.settingsOpen && !S.drawer) {
    e.preventDefault()
    window.dispatchEvent(new CustomEvent('ks:select-all'))
  }
}

/** 拖入历史 PNG：解析 iTXt 元数据 → 校验 → 应用参数 */
function onDragOver(e: DragEvent) { if (e.dataTransfer?.types.includes('Files')) e.preventDefault() }
let handoffVersion = 0
watch(() => [S.batch, S.scope, S.ws], () => { handoffVersion++ }, { flush: 'sync' })
async function onDrop(e: DragEvent) {
  const f = e.dataTransfer?.files?.[0]
  if (!f) return
  e.preventDefault()
  // 源图仅用作像素输入，不触发全局 PNG 参数导入。
  if (S.ws === 'img2img' || S.ws === 'hires') return
  if (!f.name.toLowerCase().endsWith('.png')) return say('只支持拖入 PNG')
  try {
    // 四种来源统一由后端解析：studio / A1111 / ComfyUI / NovelAI
    const scope = S.scope === 'global' ? 'global' : 'batch'
    const batch = S.batch, version = ++handoffVersion
    const r = await api.metaFromFile(f, false, batch, scope)
    if (version !== handoffVersion) return say('已切换工作区或批次，未应用旧图片参数')
    const label = ({ studio: '本工作台', a1111: 'A1111 / Forge', comfyui: 'ComfyUI', novelai: 'NovelAI' } as any)[r.source] || r.source
    if (r.warn.length) {
      say(`识别为 ${label}，但缺少：${r.warn.join('；')}（未自动应用）`)
      return
    }
    const applied = await api.metaFromFile(f, true, batch, scope)
    if (version !== handoffVersion) return
    await loadScope()
    if (version !== handoffVersion) return
    if (r.prompt) S.handoff = { prompt: r.prompt, neg: r.negative, seed: r.seed ?? null, label: `来自 ${label} 的图` }
    say(`已回填 ${Object.keys(applied.patch).length} 项参数（${label}，seed ${r.seed ?? '-'}）` +
        (r.prompt ? '，提示词在顶部交接条' : ''))
  } catch (err: any) { say('回填失败：' + err.message) }
}


/** 1080P 下参数面板给 360px；用户拖过之后以保存值为准 */
function defaultRightW() {
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1920
  return Math.min(400, Math.max(340, Math.round(vw * 0.1875)))
}
const savedRightW = Number(localStorage.getItem('ks_rightW') || 0)
const rightW = ref(savedRightW ? Math.min(560, Math.max(320, savedRightW)) : defaultRightW())

function syncWidths() {
  document.documentElement.style.setProperty('--right-w', rightW.value + 'px')
}
function startDrag(e: PointerEvent) {
  const sx = e.clientX
  const base = rightW.value
  const move = (ev: PointerEvent) => {
    rightW.value = Math.min(560, Math.max(320, base - (ev.clientX - sx)))
    syncWidths()
  }
  const up = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    localStorage.setItem('ks_rightW', String(rightW.value))
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
</script>

<template>
  <div class="shell" :class="[S.ws, { 'task-inspector': S.ws === 'queue' && S.scope === 'task' && S.selTasks.size, zen: S.zen }]">
    <TopBar @import="S.drawer = 'import'" @commands="pal = true" />
    <NavRail />
    <main v-if="!S.ready" class="startup" aria-live="polite">
      <template v-if="S.bootError">
        <b>工作台连接失败</b>
        <span>{{ S.bootError }}</span>
        <button @click="initialize">重新连接</button>
      </template>
      <span v-else>正在读取 Studio 数据…</span>
    </main>
    <Workbench v-else-if="S.ws === 'work'" />
    <Gallery v-else-if="S.ws === 'gallery'" />
    <Img2ImgWorkspace v-else-if="S.ws === 'img2img'" />
    <HiresWorkspace v-else-if="S.ws === 'hires'" />
    <RepaintWorkspace v-else-if="S.ws === 'repaint'" />
    <LibraryWorkspace v-else-if="S.ws === 'library'" />
    <ModelCenter v-else-if="S.ws === 'lora'" />
    <QueueWorkspace v-else-if="S.ws === 'queue'" />
    <MatrixWorkspace v-else-if="S.ws === 'matrix'" />
    <template v-if="S.ready && S.ws === 'work' && !S.zen">
      <div class="rz rz-r" @pointerdown="startDrag"></div>
      <section class="rightcol" aria-label="生成配置与作品详情">
        <div class="rmode">
          <Seg v-model="inspMode" :options="[{ v: 'config', t: '生成配置' }, { v: 'detail', t: '作品详情' }]" />
        </div>
        <InspectorDetail v-if="S.inspMode === 'detail' && S.detailId" />
        <Inspector v-else />
      </section>
    </template>
    <Inspector v-else-if="S.ready && S.ws === 'queue' && S.scope === 'task' && S.selTasks.size" task-repair />
    <StatusBar />

    <div v-if="toast.show" class="toast" :class="{ 'with-import': S.drawer === 'import' }" role="status">
      <span class="tmsg">{{ toast.msg }}</span>
      <button v-if="toast.action" class="tact" @click="toast._fn && toast._fn(); dismissToast()">{{ toast.action }}</button>
      <button class="tclose" title="关闭" @click="dismissToast()">×</button>
    </div>
  </div>
  <ImportDrawer v-if="S.ready && S.drawer === 'import'" />
  <LoraPicker v-if="S.picker" @close="S.picker = false" />
  <SettingsPanel v-if="S.settingsOpen" />
  <CommandPalette v-if="pal" @close="pal = false" />
  <Shortcuts v-if="S.shortcutsOpen" />
  <GalleryResults v-if="report" />
</template>

<style scoped>
.startup{grid-column:2/-1;display:grid;align-content:center;justify-items:center;gap:10px;color:var(--text-secondary)}
.shell{height:100vh;display:grid;
  grid-template-columns:calc(var(--nav-w,152px) * var(--ui-scale)) minmax(0,1fr)
    calc(var(--right-w,360px) * var(--ui-scale));
  grid-template-rows:var(--top-h,46px) minmax(0,1fr) var(--status-h,34px)}
.shell.lora,.shell.queue,.shell.matrix,.shell.gallery,.shell.library,.shell.repaint,.shell.hires,.shell.img2img{grid-template-columns:calc(var(--nav-w,152px) * var(--ui-scale)) minmax(0,1fr)}
.shell.queue.task-inspector{grid-template-columns:calc(var(--nav-w,152px) * var(--ui-scale)) minmax(0,1fr)
    min(calc(360px * var(--ui-scale)),32vw)}
.shell.zen{grid-template-columns:calc(var(--nav-w,152px) * var(--ui-scale)) minmax(0,1fr)}
/* 右侧面板：顶部固定「生成配置 / 作品详情」切换，内容区独立滚动 */
.rightcol{display:flex;flex-direction:column;min-height:0;min-width:0;
  background:var(--bg-surface);border-left:1px solid var(--border-subtle)}
.rightcol>.rmode{padding:var(--sp2);border-bottom:1px solid var(--border-subtle);flex:none}
.rightcol>:not(.rmode){flex:1 1 auto;min-height:0;border-left:0}
.toast{position:fixed;right:16px;bottom:42px;z-index:120;display:flex;align-items:center;gap:10px;
  max-width:min(560px,72vw);padding:8px 10px 8px 12px;background:var(--bg-elevated);
  border:1px solid var(--border-default);border-left:2px solid var(--accent);border-radius:6px;
  box-shadow:0 16px 40px #000c;font-size:var(--fs-12);color:var(--text-primary);animation:tin .16s var(--ease)}
@keyframes tin{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.shell.work .toast{right:calc(var(--right-w) * var(--ui-scale) + 14px);bottom:calc(var(--status-h) + 78px);max-width:min(430px,36vw)}
.shell.repaint .toast,.shell.img2img .toast{right:calc(clamp(286px,21vw,330px) + 14px);bottom:calc(var(--status-h,34px) + 14px);max-width:min(440px,38vw)}
.shell .toast.with-import{top:8px;right:16px;bottom:auto}
@media(max-height:760px){.shell.work .toast:not(.with-import){bottom:calc(var(--status-h) + 8px)}}
.toast .tmsg{min-width:0;overflow-wrap:anywhere;max-height:6em;overflow:auto}
.toast .tact{padding:2px 8px;font-size:var(--fs-11);background:transparent;border:1px solid var(--border-selected);
  color:var(--accent);box-shadow:none;flex:none}
.toast .tact:hover{background:var(--bg-hover)}
.toast .tclose{padding:0 4px;background:transparent;border:0;box-shadow:none;color:var(--text-group);flex:none;font-size:var(--fs-13)}
.toast .tclose:hover{color:var(--text-primary)}
.rz{position:absolute;top:var(--top-h,46px);bottom:var(--status-h,34px);width:7px;cursor:col-resize;z-index:20}
.rz:hover{background:color-mix(in srgb,var(--accent) 30%,transparent)}
.rz-l{left:calc((var(--nav-w,152px) + var(--left-w,400px)) * var(--ui-scale) - 4px)}
.rz-r{right:calc(var(--right-w,360px) * var(--ui-scale) - 4px)}
</style>
