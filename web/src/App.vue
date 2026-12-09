<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue'
import TopBar from './shell/TopBar.vue'
import NavRail from './shell/NavRail.vue'
import StatusBar from './shell/StatusBar.vue'
import Workbench from './workspaces/Workbench.vue'
import Gallery from './workspaces/Gallery.vue'
import LibraryWorkspace from './workspaces/LibraryWorkspace.vue'
import Inspector from './inspector/Inspector.vue'
import InspectorDetail from './inspector/InspectorDetail.vue'
import ImportDrawer from './components/ImportDrawer.vue'
import LoraPicker from './components/LoraPicker.vue'
import ModelCenter from './workspaces/ModelCenter.vue'
import QueueWorkspace from './workspaces/QueueWorkspace.vue'
import SettingsPanel from './components/SettingsPanel.vue'
import MatrixWorkspace from './workspaces/MatrixWorkspace.vue'
import CommandPalette from './components/CommandPalette.vue'
import Shortcuts from './components/Shortcuts.vue'
import { S, boot, pullState, say, loadScope, toast, dismissToast } from './stores/useApp'
import { api } from './api'
import { connectWS, setClientId } from './stores/useProgress'
import { ref } from 'vue'
const pal = ref(false)
watch(() => S.ws, v => localStorage.setItem('ks_lastWs', v))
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
    const inp = document.querySelector<HTMLInputElement>('.gfilter input, .mc .filters input')
    if (inp) { e.preventDefault(); inp.focus() }
  }
  if (meta && e.key.toLowerCase() === 'a' && !typing && S.ws === 'gallery' && !pal.value && !S.settingsOpen && !S.drawer) {
    e.preventDefault()
    window.dispatchEvent(new CustomEvent('ks:select-all'))
  }
}

/** 拖入历史 PNG：解析 iTXt 元数据 → 校验 → 应用参数 */
function onDragOver(e: DragEvent) { if (e.dataTransfer?.types.includes('Files')) e.preventDefault() }
async function onDrop(e: DragEvent) {
  const f = e.dataTransfer?.files?.[0]
  if (!f) return
  e.preventDefault()
  if (!f.name.toLowerCase().endsWith('.png')) return say('只支持拖入 PNG')
  try {
    // 四种来源统一由后端解析：studio / A1111 / ComfyUI / NovelAI
    const scope = S.scope === 'global' ? 'global' : 'batch'
    const r = await api.metaFromFile(f, false, S.batch, scope)
    const label = ({ studio: '本工作台', a1111: 'A1111 / Forge', comfyui: 'ComfyUI', novelai: 'NovelAI' } as any)[r.source] || r.source
    if (r.warn.length) {
      say(`识别为 ${label}，但缺少：${r.warn.join('；')}（未自动应用）`)
      return
    }
    const applied = await api.metaFromFile(f, true, S.batch, scope)
    await loadScope()
    if (r.prompt) S.handoff = { prompt: r.prompt, neg: r.negative, seed: r.seed ?? null, label: `来自 ${label} 的图` }
    say(`已回填 ${Object.keys(applied.patch).length} 项参数（${label}，seed ${r.seed ?? '-'}）` +
        (r.prompt ? '，提示词在顶部交接条' : ''))
  } catch (err: any) { say('回填失败：' + err.message) }
}


/** 2K 屏默认给参数面板更多宽度；用户拖过之后以保存值为准 */
function defaultRightW() {
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1920
  return Math.min(520, Math.max(320, Math.round(vw * 0.17)))
}
const savedRightW = Number(localStorage.getItem('ks_rightW') || 0)
const rightW = ref(savedRightW ? Math.min(560, Math.max(260, savedRightW)) : defaultRightW())

function syncWidths() {
  document.documentElement.style.setProperty('--right-w', rightW.value + 'px')
}
function startDrag(e: PointerEvent) {
  const sx = e.clientX
  const base = rightW.value
  const move = (ev: PointerEvent) => {
    rightW.value = Math.min(560, Math.max(260, base - (ev.clientX - sx)))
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
    <TopBar @import="S.drawer = 'import'" />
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
    <LibraryWorkspace v-else-if="S.ws === 'library'" />
    <ModelCenter v-else-if="S.ws === 'lora'" />
    <QueueWorkspace v-else-if="S.ws === 'queue'" />
    <MatrixWorkspace v-else-if="S.ws === 'matrix'" />
    <template v-if="S.ready && S.ws === 'work' && !S.zen">
      <div class="rz rz-r" @pointerdown="startDrag"></div>
      <InspectorDetail v-if="S.inspMode === 'detail' && S.detailId" />
      <Inspector v-else />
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
</template>

<style scoped>
.startup{grid-column:2/-1;display:grid;align-content:center;justify-items:center;gap:10px;color:var(--text-secondary)}
.shell{height:100vh;display:grid;
  grid-template-columns:var(--nav-w,176px) minmax(0,1fr) var(--right-w,320px);
  grid-template-rows:44px minmax(0,1fr) 30px}
.shell.lora,.shell.queue,.shell.matrix,.shell.gallery,.shell.library{grid-template-columns:var(--nav-w,176px) minmax(0,1fr)}
.shell.queue.task-inspector{grid-template-columns:var(--nav-w,176px) minmax(0,1fr) min(340px,30vw)}
.shell.zen{grid-template-columns:var(--nav-w,176px) minmax(0,1fr)}
.toast{position:fixed;right:16px;bottom:42px;z-index:120;display:flex;align-items:center;gap:10px;
  max-width:min(560px,72vw);padding:8px 10px 8px 12px;background:var(--bg-elevated);
  border:1px solid var(--border-default);border-left:2px solid var(--accent);border-radius:6px;
  box-shadow:0 16px 40px #000c;font-size:var(--fs-12);color:var(--text-primary);animation:tin .16s var(--ease)}
@keyframes tin{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.toast.with-import{top:8px;bottom:auto}
.toast .tmsg{min-width:0;overflow-wrap:anywhere;max-height:6em;overflow:auto}
.toast .tact{padding:2px 8px;font-size:var(--fs-11);background:transparent;border:1px solid var(--border-selected);
  color:var(--accent);box-shadow:none;flex:none}
.toast .tact:hover{background:var(--bg-hover)}
.toast .tclose{padding:0 4px;background:transparent;border:0;box-shadow:none;color:var(--text-group);flex:none;font-size:var(--fs-13)}
.toast .tclose:hover{color:var(--text-primary)}
.rz{position:absolute;top:44px;bottom:30px;width:5px;cursor:col-resize;z-index:20}
.rz:hover{background:rgba(210,245,120,.25)}
.rz-l{left:calc(var(--nav-w,176px) + var(--left-w,196px) - 3px)}
.rz-r{right:calc(var(--right-w,320px) - 3px)}
</style>
