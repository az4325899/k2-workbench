<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue'
import TopBar from './shell/TopBar.vue'
import NavRail from './shell/NavRail.vue'
import StatusBar from './shell/StatusBar.vue'
import ProjectPanel from './workspaces/ProjectPanel.vue'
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
import { S, boot, pullState, say, loadScope, toast, dismissToast } from './stores/useApp'
import { api } from './api'
import { connectWS, setClientId } from './stores/useProgress'
import { ref } from 'vue'
const wide = ref(true)
const pal = ref(false)
watch(() => S.ws, (v: string) => localStorage.setItem('ks_lastWs', v))
watch(() => S.batch, v => { if (v) localStorage.setItem('ks_batch', String(v)) })

let timer: number | undefined

onMounted(async () => {
  try { await boot() } catch (e: any) { console.error(e); S.log.push('启动失败：' + e.message) }
  timer = window.setInterval(pullState, 3000)
  try { S.caps = await api.caps() as any } catch { /* 离线也继续 */ }
  const lastWs = localStorage.getItem('ks_lastWs')
  if (lastWs && ['work', 'gallery', 'lora', 'library', 'matrix', 'queue'].includes(lastWs)) S.ws = lastWs as any
  if (S.stat.client_id) setClientId(S.stat.client_id)
  connectWS()
  // 窄视口自动折叠左侧项目栏（方案 §2.2）
  applyNarrow()
  window.addEventListener('resize', applyNarrow)
  window.addEventListener('keydown', hotkey)
  window.addEventListener('dragover', onDragOver)
  window.addEventListener('drop', onDrop)
})
onUnmounted(() => {
  if (timer) clearInterval(timer)
  window.removeEventListener('resize', applyNarrow)
  window.removeEventListener('keydown', hotkey)
  window.removeEventListener('dragover', onDragOver)
  window.removeEventListener('drop', onDrop)
})

/** 全局快捷键：Ctrl+K 命令面板 / Ctrl+Enter 生成 / Ctrl+I 导入 / Ctrl+F 搜索 / Ctrl+A 全选 */
function hotkey(e: KeyboardEvent) {
  const meta = e.ctrlKey || e.metaKey
  const tag = (e.target as HTMLElement)?.tagName
  const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)
  if (meta && e.key.toLowerCase() === 'k') { e.preventDefault(); pal.value = !pal.value; return }
  if (meta && e.key === 'Enter') { e.preventDefault(); runNow(); return }
  if (meta && e.key.toLowerCase() === 'i') { e.preventDefault(); S.drawer = 'import'; return }
  if (meta && e.key.toLowerCase() === 'f' && !typing) {
    e.preventDefault()
    const inp = (document.querySelector('.gfilter input') || document.querySelector('.filters input')) as HTMLInputElement | null
    inp?.focus()
    return
  }
  if (meta && e.key.toLowerCase() === 'a' && !typing) {
    e.preventDefault()
    window.dispatchEvent(new CustomEvent('ks:select-all'))
  }
}
async function runNow() {
  try {
    const r = await api.run(S.batch)
    say(r.ok ? '开始生成' : '无法开始：' + r.error)
    await pullState()
  } catch (err: any) { say('生成失败：' + err.message) }
}

/** 拖入历史 PNG：解析 iTXt 元数据 → 校验 → 应用参数 */
function onDragOver(e: DragEvent) { if (e.dataTransfer?.types.includes('Files')) e.preventDefault() }
async function onDrop(e: DragEvent) {
  const f = e.dataTransfer?.files?.[0]
  if (!f) return
  e.preventDefault()
  if (!f.name.toLowerCase().endsWith('.png')) return say('只支持拖入 PNG')
  try {
    const meta = await readKreaMeta(f)
    if (!meta) return say('这个 PNG 没有 krea_studio 元数据')
    const r = await api.pngApply(meta, S.batch, true, S.scope === 'global' ? 'global' : 'batch')
    if (r.warn.length) say('已解析，但存在缺失：' + r.warn.join('；') + '（未自动应用）')
    else { await loadScope(); say(`已回填 ${Object.keys(r.patch).length} 项参数（seed ${meta.seed ?? '-'}）`) }
  } catch (err: any) { say('回填失败：' + err.message) }
}

/** 读 PNG 里的 iTXt krea_studio 块（本项目写入时不压缩） */
function readKreaMeta(file: File): Promise<any | null> {
  return new Promise((resolve, reject) => {
    const fr = new FileReader()
    fr.onerror = () => reject(new Error('读取失败'))
    fr.onload = () => {
      try {
        const buf = new Uint8Array(fr.result as ArrayBuffer)
        const dv = new DataView(buf.buffer)
        let off = 8
        while (off + 8 <= buf.length) {
          const len = dv.getUint32(off)
          const type = String.fromCharCode(buf[off + 4], buf[off + 5], buf[off + 6], buf[off + 7])
          const data = buf.subarray(off + 8, off + 8 + len)
          if (type === 'iTXt') {
            let p = 0
            while (p < data.length && data[p] !== 0) p++
            const key = new TextDecoder().decode(data.subarray(0, p))
            p += 1
            const compFlag = data[p]; p += 1
            p += 1   // compression method，未使用
            while (p < data.length && data[p] !== 0) p++
            p += 1
            while (p < data.length && data[p] !== 0) p++
            p += 1
            if (compFlag === 1) return resolve(null)  // 压缩块暂不支持
            const val = new TextDecoder().decode(data.subarray(p))
            if (key === 'krea_studio') {
              const js = JSON.parse(val)
              return resolve(js.krea_studio || js)
            }
          }
          off += 12 + len
        }
        resolve(null)
      } catch (err) { reject(err) }
    }
    fr.readAsArrayBuffer(file)
  })
}

const leftW = ref(Number(localStorage.getItem('ks_leftW') || 196))
const rightW = ref(Number(localStorage.getItem('ks_rightW') || 320))

function applyNarrow() {
  wide.value = window.innerWidth >= 1440
  S.wide = wide.value
  if (!wide.value) syncWidths()
  syncWidths()
}
function syncWidths() {
  const l = wide.value ? leftW.value : 0
  document.documentElement.style.setProperty('--left-w', l + 'px')
  document.documentElement.style.setProperty('--right-w', rightW.value + 'px')
}
function startDrag(which: 'left' | 'right', e: PointerEvent) {
  const sx = e.clientX
  const base = which === 'left' ? leftW.value : rightW.value
  const move = (ev: PointerEvent) => {
    const dx = ev.clientX - sx
    if (which === 'left') leftW.value = Math.min(360, Math.max(180, base + dx))
    else rightW.value = Math.min(460, Math.max(260, base - dx))
    syncWidths()
  }
  const up = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    localStorage.setItem('ks_leftW', String(leftW.value))
    localStorage.setItem('ks_rightW', String(rightW.value))
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
</script>

<template>
  <div class="shell" :class="S.ws">
    <TopBar @import="S.drawer = 'import'" />
    <NavRail />
    <ProjectPanel v-if="wide && S.ws === 'work'" />
    <div v-if="wide && S.ws === 'work'" class="rz rz-l" @pointerdown="startDrag('left', $event)"></div>
    <Workbench v-if="S.ws === 'work'" />
    <Gallery v-else-if="S.ws === 'gallery'" />
    <LibraryWorkspace v-else-if="S.ws === 'library'" />
    <ModelCenter v-else-if="S.ws === 'lora'" />
    <QueueWorkspace v-else-if="S.ws === 'queue'" />
    <MatrixWorkspace v-else-if="S.ws === 'matrix'" />
    <template v-if="S.ws === 'work'">
      <div class="rz rz-r" @pointerdown="startDrag('right', $event)"></div>
      <InspectorDetail v-if="S.inspMode === 'detail' && S.detailId" />
      <Inspector v-else />
    </template>
    <StatusBar />

    <div v-if="toast.show" class="toast" role="status">
      <span class="tmsg">{{ toast.msg }}</span>
      <button v-if="toast.action" class="tact" @click="toast._fn && toast._fn(); dismissToast()">{{ toast.action }}</button>
      <button class="tclose" title="关闭" @click="dismissToast()">×</button>
    </div>
  </div>
  <!-- 窄屏项目抽屉：折叠后可重新呼出 -->
  <div v-if="!S.wide && S.panel" class="panel-mask" @click.self="S.panel = false">
    <div class="panel-drawer"><ProjectPanel /></div>
  </div>
  <ImportDrawer v-if="S.drawer === 'import'" />
  <LoraPicker v-if="S.picker" @close="S.picker = false" />
  <SettingsPanel v-if="S.settingsOpen" />
  <CommandPalette v-if="pal" @close="pal = false" />
</template>

<style scoped>
.panel-mask{position:fixed;inset:0;background:rgba(6,6,7,.55);z-index:70;display:flex}
.panel-drawer{width:260px;height:100%;background:var(--bg-surface);border-right:1px solid var(--border-default);
  box-shadow:16px 0 40px #000a}
.panel-drawer :deep(.proj){width:100%;height:100%;border-right:0}
.shell{height:100vh;display:grid;
  grid-template-columns:var(--nav-w,176px) var(--left-w,196px) minmax(0,1fr) var(--right-w,320px);
  grid-template-rows:44px minmax(0,1fr) 30px}
.shell.lora,.shell.queue,.shell.matrix,.shell.gallery,.shell.library{grid-template-columns:var(--nav-w,176px) minmax(0,1fr)}
@media (max-width:1439px){
  .shell{grid-template-columns:var(--nav-w,176px) minmax(0,1fr) var(--right-w,320px)}
}
.toast{position:fixed;right:16px;bottom:42px;z-index:120;display:flex;align-items:center;gap:10px;
  max-width:min(560px,72vw);padding:8px 10px 8px 12px;background:var(--bg-elevated);
  border:1px solid var(--border-default);border-left:2px solid var(--accent);border-radius:6px;
  box-shadow:0 16px 40px #000c;font-size:12px;color:var(--text-primary);animation:tin .16s var(--ease)}
@keyframes tin{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.toast .tmsg{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.toast .tact{padding:2px 8px;font-size:11px;background:transparent;border:1px solid var(--border-selected);
  color:var(--accent);box-shadow:none;flex:none}
.toast .tact:hover{background:var(--bg-hover)}
.toast .tclose{padding:0 4px;background:transparent;border:0;box-shadow:none;color:var(--text-group);flex:none;font-size:13px}
.toast .tclose:hover{color:var(--text-primary)}
.rz{position:absolute;top:44px;bottom:30px;width:5px;cursor:col-resize;z-index:20}
.rz:hover{background:rgba(210,245,120,.25)}
.rz-l{left:calc(var(--nav-w,176px) + var(--left-w,196px) - 3px)}
.rz-r{right:calc(var(--right-w,320px) - 3px)}
</style>
