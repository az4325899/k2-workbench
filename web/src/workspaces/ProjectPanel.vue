<script setup lang="ts">
// 批次列表：右键菜单 / 多选 / 重命名·复制·归档·删除·导出参数·打开目录
import { computed, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, refresh, say } from '../stores/useApp'
import { api, type Batch } from '../api'

const props = defineProps<{ mode?: 'batch' | 'filter'; activeId?: number }>()
const emit = defineEmits<{ pick: [id: number] }>()
const menu = ref<{ x: number; y: number; b: Batch } | null>(null)
const sel = ref<Set<number>>(new Set())
const confirmBox = ref<{ ids: number[]; mode: 'keep' | 'files'; tasks: number; imgs: number } | null>(null)
const showArchived = ref(false)

const shown = computed(() => S.batches.filter(b => showArchived.value || !(b as any).archived))

function pick(b: Batch, e: MouseEvent) {
  if (e.ctrlKey || e.metaKey) {
    sel.value.has(b.id) ? sel.value.delete(b.id) : sel.value.add(b.id)
    return
  }
  if (props.mode === 'filter') {
    sel.value = new Set([b.id])
    emit('pick', b.id)
    return
  }
  S.batch = b.id
  S.selTasks.clear()
  sel.value = new Set([b.id])
  refresh()
}
function ctx(b: Batch, e: MouseEvent) {
  e.preventDefault()
  if (!sel.value.has(b.id)) { sel.value = new Set([b.id]); if (props.mode !== 'filter') S.batch = b.id }
  menu.value = { x: e.clientX, y: e.clientY, b }
}
function closeMenu() { menu.value = null }

async function rename(b: Batch) {
  closeMenu()
  const name = prompt('重命名批次', b.name)
  if (!name || name === b.name) return
  await api.renameBatch(b.id, name)
  const boot = await api.boot(); S.batches = boot.batches
  say('已重命名')
}
async function copy(b: Batch) {
  closeMenu()
  const r = await api.copyBatch(b.id)
  const boot = await api.boot(); S.batches = boot.batches
  S.batch = r.id
  say(`已复制批次（${r.tasks} 个任务）`)
}
async function archive(b: Batch) {
  closeMenu()
  await api.archiveBatch([...sel.value.size ? [...sel.value] : [b.id]])
  const boot = await api.boot(); S.batches = boot.batches
  say('已归档（可在「显示归档」里找到）')
}
async function openDir() {
  closeMenu()
  try { await api.openPath(S.settings.outDir); say('已打开输出目录') } catch (e: any) { say('打开失败：' + e.message) }
}
async function exportParams(b: Batch) {
  closeMenu()
  const data = await api.exportBatch(b.id)
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `batch_${b.id}_${b.name}.json`
  a.click()
  URL.revokeObjectURL(a.href)
  say(`已导出 ${data.tasks.length} 条任务参数`)
}
async function askDelete(b?: Batch) {
  closeMenu()
  const ids = b ? [b.id] : [...sel.value]
  if (!ids.length) return say('先选择批次')
  let tasks = 0, imgs = 0
  for (const id of ids) {
    const s = await api.summary(id).catch(() => null as any)
    tasks += s?.total || 0
  }
  const im = await api.images(ids[0], { scope: 'batch' }).catch(() => ({ items: [] as any[] }))
  imgs = im.items.length
  confirmBox.value = { ids, mode: 'keep', tasks, imgs }
}
async function doDelete() {
  const c = confirmBox.value
  if (!c) return
  const r = await api.deleteBatches(c.ids, c.mode)
  confirmBox.value = null
  sel.value.clear()
  const boot = await api.boot(); S.batches = boot.batches
  S.batch = boot.batches[0]?.id || 0
  await refresh()
  say(`已删除 ${r.deleted.length} 个批次` + (r.blocked.length ? `，${r.blocked.length} 个被拒绝（有活跃任务）` : '') +
      (c.mode === 'keep' ? '，本地图片已保留' : '，本地文件已删除'))
}
async function bulkArchive() {
  if (!sel.value.size) return say('先选择批次')
  await api.archiveBatch([...sel.value])
  const boot = await api.boot(); S.batches = boot.batches
  say(`已归档 ${sel.value.size} 个批次`)
}
async function add() {
  const name = prompt('新批次名称', `批次 ${S.batches.length + 1}`)
  if (!name) return
  const r = await api.newBatch(name)
  const b = await api.boot(); S.batches = b.batches
  S.batch = r.id
  await refresh()
  say('已新建批次：' + name)
}
</script>

<template>
  <aside class="proj scroll" @click="closeMenu">
    <div class="hd">
      <span class="grp" style="border:0;padding:0">批次</span>
      <span v-if="sel.size > 1" class="mono n">{{ sel.size }} 选中</span>
      <div class="grow"></div>
      <button class="ghost tiny" title="显示/隐藏归档" :class="{ on: showArchived }" @click.stop="showArchived = !showArchived">档</button>
      <button class="ghost tiny" title="新建批次" @click.stop="add"><Icon n="plus" :s="13" /></button>
    </div>

    <div v-if="sel.size > 1" class="bulk">
      <button class="ghost tiny" @click.stop="bulkArchive">归档</button>
      <button class="ghost tiny" @click.stop="askDelete()">删除</button>
      <button class="ghost tiny" @click.stop="sel.clear()">取消</button>
    </div>

    <div class="list">
      <div v-for="b in shown" :key="b.id" class="item" :class="{ on: b.id === (props.mode === 'filter' ? props.activeId : S.batch), multi: sel.has(b.id) }"
           @click="pick(b, $event)" @contextmenu="ctx(b, $event)">
        <span class="nm">{{ b.name }}<i v-if="(b as any).archived" class="arc">归档</i></span>
        <span class="mono n">{{ b.n_done }}/{{ b.n_tasks }}</span>
      </div>
      <div v-if="!shown.length" class="empty">还没有批次</div>
    </div>

    <!-- 右键菜单 -->
    <div v-if="menu" class="menu" :style="{ left: menu.x + 'px', top: menu.y + 'px' }" @click.stop>
      <button @click="rename(menu.b)">重命名</button>
      <button @click="copy(menu.b)">复制批次</button>
      <button @click="archive(menu.b)">归档</button>
      <button @click="exportParams(menu.b)">导出参数</button>
      <button @click="openDir()">打开输出目录</button>
      <div class="sep"></div>
      <button class="danger" @click="askDelete(menu.b)">删除…</button>
    </div>

    <!-- 删除确认 -->
    <div v-if="confirmBox" class="mask" @click.self="confirmBox = null">
      <div class="dlg">
        <h4>删除 {{ confirmBox.ids.length }} 个批次</h4>
        <p class="mono">影响范围：{{ confirmBox.tasks }} 个任务记录 · 首个批次 {{ confirmBox.imgs }} 张作品</p>
        <label class="opt"><input type="radio" value="keep" v-model="confirmBox.mode" />
          仅删除记录，保留本地图片（默认）</label>
        <label class="opt"><input type="radio" value="files" v-model="confirmBox.mode" />
          同时删除关联记录与本地生成文件</label>
        <p class="warn">提交中 / 运行中 / 保存中的任务会阻止删除。</p>
        <div class="acts">
          <button class="ghost" @click="confirmBox = null">取消</button>
          <button class="primary" @click="doDelete">确认删除</button>
        </div>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.proj{grid-row:2;width:100%;min-width:0;background:var(--bg-surface);border-right:1px solid var(--border-subtle);
  display:flex;flex-direction:column;overflow:hidden;position:relative}
.hd{display:flex;align-items:center;gap:6px;padding:9px 10px 5px}
.grow{flex:1}
.bulk{display:flex;gap:4px;padding:0 8px 6px}
.list{flex:1;overflow:auto}
.item{display:flex;align-items:center;gap:8px;padding:7px 12px;cursor:pointer;
  border-left:2px solid transparent;transition:background var(--dur) var(--ease)}
.item:hover{background:var(--bg-hover)}
.item.on{background:var(--bg-selected);border-left-color:var(--accent);box-shadow:0 0 0 1px var(--border-selected) inset}
.item.multi{background:rgba(210,245,120,.06)}
.nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px}
.arc{font-size:9px;color:var(--text-group);border:1px solid var(--border-subtle);border-radius:3px;padding:0 3px;margin-left:4px}
.n{color:var(--text-group)}
.empty{padding:12px;color:var(--text-group);font-size:12px}
.tiny{padding:0 5px;font-size:11px;line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.menu{position:fixed;z-index:80;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-md);padding:4px;min-width:150px;box-shadow:0 16px 40px #000b}
.menu button{display:block;width:100%;text-align:left;padding:5px 9px;font-size:12px;background:transparent;
  border:0;box-shadow:none;border-radius:3px}
.menu button:hover{background:var(--bg-selected)}
.menu .danger{color:var(--danger)}
.sep{height:1px;background:var(--border-subtle);margin:4px 0}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:90;display:flex;align-items:center;justify-content:center}
.dlg{width:min(460px,92vw);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);padding:14px;display:flex;flex-direction:column;gap:8px}
.dlg h4{margin:0;font-size:13px}
.dlg p{margin:0;font-size:11.5px;color:var(--text-secondary)}
.opt{display:flex;gap:8px;align-items:center;font-size:12px}
.opt input{width:auto}
.warn{color:var(--warning)}
.acts{display:flex;justify-content:flex-end;gap:8px;margin-top:6px}
</style>
