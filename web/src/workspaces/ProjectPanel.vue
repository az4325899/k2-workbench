<script setup lang="ts">
// 批次列表：右键菜单 / 多选 / 重命名·复制·归档·删除·导出参数·打开目录
import { computed, ref, watch } from 'vue'
import AutoGroups from '../components/AutoGroups.vue'
const organize = ref(false)
import Icon from '../components/Icon.vue'
import { S, refresh, say, selectBatch } from '../stores/useApp'
import { api, type Batch, type BatchGroup, type BatchDeletePreview, type BatchDeleteResult } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const props = defineProps<{ mode?: 'batch' | 'filter'; activeId?: number; activeProject?: number }>()
const emit = defineEmits<{ pick: [id: number, project?: number] }>()
const menu = ref<{ x: number; y: number; b?: Batch; group?: GroupRow } | null>(null)
const sel = ref<Set<number>>(new Set())
const multi = ref(false)
const search = ref('')
const folded = ref(new Set<number>())
let anchor = 0
type GroupRow = BatchGroup & { rows: Batch[]; count: number; images: number }
const editor = ref<{ mode: 'assign' | 'rename' | 'dissolve'; ids: number[]; project: number; parent: number; name: string; error: string }>()
const groupBusy = ref(false)
const groupPanel = ref<HTMLElement>()
useDialogFocus(computed(() => !!editor.value), groupPanel, () => {
  if (!groupBusy.value) editor.value = undefined
})
const confirmBox = ref<{ mode: 'keep' | 'files'; preview: BatchDeletePreview; result?: BatchDeleteResult } | null>(null)
const deleteBusy = ref(false)
const deletePanel = ref<HTMLElement>()
useDialogFocus(computed(() => !!confirmBox.value), deletePanel, () => {
  if (!deleteBusy.value) confirmBox.value = null
})
const showArchived = ref(false)

const roots = computed(() => S.projects.filter(p => p.id !== 1 && !p.parent_id).reverse())
const groups = computed<BatchGroup[]>(() => [
  ...roots.value.flatMap(p=>[p,...S.projects.filter(c=>c.parent_id===p.id).map(c=>({...c,label:p.name+' / '+c.name}))]),
  { id: 1, name: '未分组' },
])
const sections = computed<GroupRow[]>(() => {
  const q = search.value.trim().toLowerCase()
  const byId = new Map(groups.value.map(g => [g.id, { ...g, rows: [] as Batch[], count: 0, images: 0 }]))
  for (const b of S.batches) {
    const g = byId.get(b.project_id || 1) || byId.get(1)!
    g.count++
    g.images += b.n_images ?? 0
    if (b.archived && !showArchived.value) continue
    if (!q || g.name.toLowerCase().includes(q) || b.name.toLowerCase().includes(q)) g.rows.push(b)
  }
  for (const child of byId.values()) {
    const parent = byId.get(child.parent_id || 0)
    if(parent) { parent.count+=child.count; parent.images+=child.images }
  }
  return [...byId.values()].filter(g => q ? g.rows.length || g.name.toLowerCase().includes(q) :
    !g.parent_id || !folded.value.has(g.parent_id))
})
const isOpen = (id: number) => !!search.value.trim() || !folded.value.has(id)
const shown = computed(() => sections.value.flatMap(g => isOpen(g.id) ? g.rows : []))
const selected = computed(() => shown.value.filter(b => sel.value.has(b.id)).map(b => b.id))
const contextIds = computed(() => menu.value?.b && !sel.value.has(menu.value.b.id) ? [menu.value.b.id] : selected.value)
function clearSelection() {
  sel.value.clear()
  anchor = 0
}
function exitMulti() {
  multi.value = false
  clearSelection()
}
watch([search, showArchived], clearSelection, { flush: 'sync' })
function fold(g: GroupRow) {
  if (folded.value.delete(g.id)) return
  folded.value.add(g.id)
  const children = new Set(S.projects.filter(p=>p.parent_id===g.id).map(p=>p.id))
  for (const b of S.batches) if ((b.project_id||1)===g.id || children.has(b.project_id||1)) sel.value.delete(b.id)
}
function selectRows(rows: Batch[]) {
  multi.value = true
  clearSelection()
  for (const b of rows) sel.value.add(b.id)
  closeMenu()
}
function panelKey(e: KeyboardEvent) {
  if ((e.target as HTMLElement).matches('input[type=search]')) return
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
    e.preventDefault()
    selectRows(shown.value)
  } else if (e.key === 'Escape') {
    if (menu.value) closeMenu()
    else exitMulti()
  } else if (e.key === 'Delete' && multi.value && selected.value.length) {
    e.preventDefault()
    void askDelete()
  }
}
/** 有作品数就显示张数；旧后端没有该字段时退回任务进度 */
const countOf = (b: Batch) => b.n_images == null ? `${b.n_done}/${b.n_tasks}` : `${b.n_images} 张`

async function useForCreation(id: number) {
  closeMenu()
  await selectBatch(id)
  if (props.mode === 'filter') {
    const name = S.batches.find(b => b.id === id)?.name
    if (name) say(`创作目标已切换为「${name}」`)
  }
}

async function refreshBatches() {
  const { batches, projects } = await api.batchCatalog()
  S.batches = batches
  S.projects = projects
}

function pick(b: Batch, e: MouseEvent) {
  if (multi.value || e.ctrlKey || e.metaKey || e.shiftKey) {
    const first = shown.value.findIndex(row => row.id === anchor)
    const last = shown.value.findIndex(row => row.id === b.id)
    if (!multi.value && first >= 0 && anchor !== b.id) sel.value.add(anchor)
    multi.value = true
    if (e.shiftKey && first >= 0 && last >= 0) {
      for (const row of shown.value.slice(Math.min(first, last), Math.max(first, last) + 1)) sel.value.add(row.id)
    } else {
      sel.value.has(b.id) ? sel.value.delete(b.id) : sel.value.add(b.id)
      anchor = b.id
    }
    return
  }
  anchor = b.id
  if (props.mode === 'filter') {
    emit('pick', b.id)
    return
  }
  useForCreation(b.id).catch(e => say('切换批次失败，' + e.message))
}
function ctx(e: MouseEvent, b?: Batch, group?: GroupRow) {
  e.preventDefault()
  menu.value = { x: Math.min(e.clientX, window.innerWidth - 184),
    y: Math.max(6, Math.min(e.clientY, window.innerHeight - (b ? 292 : 136))), b, group }
}
function closeMenu() { menu.value = null }

function manageGroup(mode: 'assign' | 'rename' | 'dissolve', ids: number[] = [], group?: BatchGroup) {
  closeMenu()
  const q = search.value.trim()
  const match = groups.value.find(g => g.name.toLowerCase() === q.toLowerCase())
  editor.value = { mode, ids, parent: 0, project: group?.id ?? (ids.length ? match?.id ?? 0 : 0),
    name: group?.name ?? (match ? '' : q), error: '' }
}
async function saveGroup() {
  const edit = editor.value
  if (!edit || groupBusy.value) return
  const action = edit.mode === 'assign' ? (edit.project ? 'move' : 'create') : edit.mode
  const name = edit.name.trim()
  if ((action === 'create' || action === 'rename') && !name) { edit.error = '请填写分组名称'; return }
  groupBusy.value = true
  try {
    const result = await api.changeBatchGroup({ action, project: edit.project, parent: edit.parent, name, ids: edit.ids })
    editor.value = undefined
    exitMulti()
    search.value = ''
    await refreshBatches()
    folded.value.delete(result.project)
    if (action === 'dissolve') {
      if (props.activeProject === edit.project) emit('pick', 0)
      say(`已解散分组，${result.count} 个批次已回到未分组`)
    } else if (action === 'rename') say('分组已改名')
    else {
      const target = groups.value.find(g => g.id === result.project)?.name || name
      if (result.count && props.mode === 'filter') emit('pick', 0, result.project)
      say(result.count ? `已将 ${result.count} 个批次移入「${target}」` : `已新建分组「${target}」`)
    }
  } catch (e: any) {
    if (editor.value) edit.error = e.message
    else say('分组已保存，刷新批次失败：' + e.message)
  } finally { groupBusy.value = false }
}

async function rename(b: Batch) {
  closeMenu()
  const name = prompt('重命名批次', b.name)
  if (!name || name === b.name) return
  await api.renameBatch(b.id, name)
  await refreshBatches()
  say('已重命名')
}
async function copy(b: Batch) {
  closeMenu()
  const r = await api.copyBatch(b.id)
  await refreshBatches()
  if (props.mode !== 'filter') await useForCreation(r.id)
  say(`已复制批次（${r.tasks} 个任务）`)
}
async function setArchive(ids: number[], archived: boolean) {
  closeMenu()
  await api.archiveBatch(ids, archived)
  await refreshBatches()
  exitMulti()
  say(archived ? `已归档 ${ids.length} 个批次` : `已恢复 ${ids.length} 个归档批次`)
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
async function askDelete(ids: number[] = selected.value) {
  closeMenu()
  if (!ids.length) return say('先选择批次')
  if (deleteBusy.value) return
  deleteBusy.value = true
  try {
    confirmBox.value = { mode: 'keep', preview: await api.previewDeleteBatches(ids) }
  } catch (e: any) {
    say('读取删除影响失败，' + e.message)
  } finally {
    deleteBusy.value = false
  }
}
async function doDelete() {
  const c = confirmBox.value
  if (!c || deleteBusy.value) return
  const ids = c.preview.items.filter(b => !b.error).map(b => b.id)
  if (!ids.length) return
  deleteBusy.value = true
  try {
    const result = await api.deleteBatches(ids, c.mode)
    c.result = result
    for (const id of result.deleted) sel.value.delete(id)
    S.batches = S.batches.filter(b => !result.deleted.includes(b.id))
    if (props.mode === 'filter') {
      if (result.deleted.length || result.items.some(b => b.trashed)) S.detailId = 0
      const active = props.activeId ?? 0
      emit('pick', result.deleted.includes(active) ? 0 : active, props.activeProject)
    }
    if (result.deleted.includes(S.batch)) {
      const fallback = S.batches.find(b => !b.archived)
      await selectBatch(fallback?.id ?? 0)
      say(fallback ? `创作目标已切换为「${fallback.name}」` : '当前没有创作批次')
    } else if (result.items.some(b => b.id === S.batch && b.trashed)) {
      await refresh()
    }
    await refreshBatches()
    if (!selected.value.length) exitMulti()
  } catch (e: any) {
    say((c.result ? '批次已处理，刷新失败，' : '删除批次失败，') + e.message)
  } finally {
    deleteBusy.value = false
  }
}
async function add() {
  const name = prompt('新批次名称', `批次 ${S.batches.length + 1}`)?.trim()
  if (!name) return
  const r = await api.newBatch(name)
  await refreshBatches()
  if (props.mode !== 'filter') await useForCreation(r.id)
  say(`已新建批次「${name}」`)
}
</script>

<template>
  <AutoGroups v-if="organize" :batches="shown.filter(b=>sel.has(b.id))" @close="organize=false"
              @done="organize=false; exitMulti(); refreshBatches()" />
  <aside class="proj scroll" aria-label="批次管理" @keydown.stop="panelKey">
    <div class="hd">
      <span class="grp">批次</span>
      <div class="grow"></div>
      <button class="ghost tiny" :class="{ on: multi }" :aria-pressed="multi"
              @click="multi ? exitMulti() : multi = true">{{ multi ? '完成' : '多选' }}</button>
      <button class="ghost tiny" title="显示/隐藏归档" :class="{ on: showArchived }"
              :aria-pressed="showArchived" @click="showArchived = !showArchived">档</button>
      <button class="ghost tiny" title="新建分组" aria-label="新建分组"
              @click="manageGroup('assign', selected)"><Icon n="folder" :s="15" /></button>
      <button class="ghost tiny" title="新建批次" aria-label="新建批次" @click="add"><Icon n="plus" :s="14" /></button>
    </div>
    <div class="find">
      <Icon n="search" :s="13" />
      <input v-model="search" type="search" aria-label="搜索批次或分组" placeholder="搜索批次或分组" />
    </div>

    <div v-if="multi" class="bulk">
      <label class="all">
        <input type="checkbox" :checked="!!shown.length && selected.length === shown.length"
               :indeterminate="!!selected.length && selected.length < shown.length" :disabled="!shown.length"
               @change="selected.length === shown.length ? clearSelection() : selectRows(shown)" />
        {{ search.trim() ? '全选搜索结果' : '全选可见批次' }}
        <span class="mono n">{{ selected.length }} / {{ shown.length }}</span>
      </label>
      <div class="commands">
        <button class="tiny group-action" :disabled="!selected.length" @click="manageGroup('assign', selected)">移入分组</button>
        <button class="tiny" :disabled="!selected.length" @click="organize = true">智能整理</button>
        <button class="tiny" :disabled="!selected.length" @click="setArchive(selected, true)">归档</button>
        <button class="tiny danger" :disabled="deleteBusy || !selected.length" @click="askDelete()">批量删除</button>
        <button v-if="showArchived && shown.some(b => b.archived && sel.has(b.id))" class="tiny"
                @click="setArchive(shown.filter(b => b.archived && sel.has(b.id)).map(b => b.id), false)">恢复归档</button>
      </div>
    </div>

    <div class="list scroll">
      <div v-for="g in sections" :key="g.id" class="group" :style="g.parent_id ? {marginLeft:'12px',borderLeft:'1px solid var(--border-default)'} : {}">
        <div class="ghead" :class="{ viewing: props.activeProject === g.id }" @contextmenu="ctx($event, undefined, g)">
          <button type="button" class="fold" :aria-expanded="isOpen(g.id)" :disabled="!!search.trim()"
                  :aria-label="(isOpen(g.id) ? '收起' : '展开') + g.name" @click="fold(g)">
            <Icon n="chevron-right" :s="12" />
          </button>
          <button type="button" class="gname" :aria-label="'查看分组 ' + g.name" :aria-pressed="props.activeProject === g.id"
                  :title="`${g.name} · ${g.count} 个批次 · ${g.images} 张作品（含归档），点击查看整组`"
                  @click="emit('pick', 0, g.id)">
            <Icon n="folder" :s="15" /><span>{{ g.name }}</span>
            <small class="mono">{{ g.count }} 批 · {{ g.images }} 张</small>
          </button>
          <button type="button" class="group-more" :aria-label="'管理分组 ' + g.name" title="分组操作"
                  @click="ctx($event, undefined, g)">•••</button>
        </div>
        <template v-if="isOpen(g.id)">
          <div v-for="b in g.rows" :key="b.id" class="item" :title="b.name"
               :class="{ on: b.id === (props.mode === 'filter' ? props.activeId : S.batch), multi: sel.has(b.id) }"
               @click="pick(b, $event)" @contextmenu="ctx($event, b)">
            <input v-if="multi" type="checkbox" :aria-label="'选择批次 ' + b.name" :checked="sel.has(b.id)"
                   @click.stop="pick(b, $event)" />
            <button class="nm" :title="b.name">{{ b.name }}<i v-if="b.archived" class="arc">归档</i></button>
            <span class="stats">
              <span class="mono n" :title="`已完成 ${b.n_done} / 任务 ${b.n_tasks}`">{{ countOf(b) }}</span>
              <i v-if="props.mode === 'filter' && b.id === S.batch" class="arc">创作目标</i>
              <button v-if="!multi && props.mode === 'filter' && b.id === props.activeId && b.id !== S.batch"
                      class="ghost tiny" @click.stop="useForCreation(b.id)">用于创作</button>
            </span>
          </div>
          <div v-if="!g.rows.length" class="empty">{{ g.count ? '没有可见批次' : '暂无批次' }}</div>
        </template>
      </div>
      <div v-if="!sections.length" class="empty">没有匹配的批次或分组</div>
    </div>

    <div v-if="menu" class="menu-mask" @click.self="closeMenu" @contextmenu.prevent.self="closeMenu">
      <div class="menu" :style="{ left: menu.x + 'px', top: menu.y + 'px' }">
        <template v-if="menu.b">
          <button v-if="props.mode === 'filter' && menu.b.id !== S.batch" @click="useForCreation(menu.b.id)">用于创作</button>
          <button @click="rename(menu.b)">重命名</button>
          <button @click="copy(menu.b)">复制批次</button>
          <button @click="setArchive([menu.b.id], !menu.b.archived)">{{ menu.b.archived ? '恢复归档' : '归档' }}</button>
          <button @click="exportParams(menu.b)">导出参数</button>
          <button @click="openDir()">打开输出目录</button>
          <div class="sep"></div>
          <button @click="manageGroup('assign', contextIds)">移入分组（{{ contextIds.length }}）…</button>
          <button class="danger" @click="askDelete(contextIds)">删除 {{ contextIds.length }} 个批次…</button>
        </template>
        <template v-else-if="menu.group">
          <button :disabled="!menu.group.rows.length"
                  @click="folded.delete(menu.group.id); selectRows(menu.group.rows)">选择组内可见批次（{{ menu.group.rows.length }}）</button>
          <button v-if="menu.group.id !== 1" @click="manageGroup('rename', [], menu.group)">重命名分组</button>
          <button v-if="menu.group.id !== 1" @click="manageGroup('dissolve', [], menu.group)">解散分组…</button>
        </template>
      </div>
    </div>

    <div v-if="editor" class="mask" @click.self="!groupBusy && (editor = undefined)" @keydown.stop>
      <form ref="groupPanel" class="dlg group-dlg" role="dialog" aria-modal="true" aria-labelledby="batch-group-title"
            @submit.prevent="saveGroup">
        <h4 id="batch-group-title">{{ editor.mode === 'dissolve' ? '解散分组' : editor.mode === 'rename' ? '重命名分组' :
          editor.ids.length ? `移动 ${editor.ids.length} 个批次` : '新建分组' }}</h4>
        <p v-if="editor.mode === 'dissolve'">解散「{{ editor.name }}」后，直接归属的批次将回到「未分组」，子组保留并升为一级。不会删除批次、任务或原图。</p>
        <template v-else>
          <label v-if="editor.ids.length">目标分组
            <select v-model.number="editor.project" :disabled="groupBusy">
              <option :value="0">＋ 新建分组</option>
              <option v-for="g in groups" :key="g.id" :value="g.id">{{ g.label || g.name }}</option>
            </select>
          </label>
          <label v-if="!editor.project && roots.length">上级分组
            <select v-model.number="editor.parent" :disabled="groupBusy">
              <option :value="0">无 · 一级分组</option>
              <option v-for="g in roots" :key="g.id" :value="g.id">{{g.name}}</option>
            </select>
          </label>
          <label v-if="!editor.project || editor.mode === 'rename'">分组名称
            <input v-model="editor.name" autofocus maxlength="60" placeholder="例如 EVA" :disabled="groupBusy" />
          </label>
          <p v-if="editor.ids.length">只改变批次归属，不移动本地文件，也不更改生成参数。</p>
        </template>
        <p v-if="editor.error" class="warn" role="alert">{{ editor.error }}</p>
        <div class="acts">
          <button type="button" class="ghost" :disabled="groupBusy" @click="editor = undefined">取消</button>
          <button type="submit" class="primary" :disabled="groupBusy">{{ editor.mode === 'dissolve' ? '确认解散' : '保存' }}</button>
        </div>
      </form>
    </div>

    <!-- 删除确认 -->
    <div v-if="confirmBox" class="mask" @click.self="!deleteBusy && (confirmBox = null)" @keydown.stop>
      <div ref="deletePanel" class="dlg" role="dialog" aria-modal="true" aria-labelledby="batch-delete-title" tabindex="-1">
        <h4 id="batch-delete-title">{{ confirmBox.result ? '删除结果' : `删除 ${confirmBox.preview.items.length} 个批次` }}</h4>
        <template v-if="confirmBox.result">
          <p>已删除 {{ confirmBox.result.deleted.length }} 个批次</p>
          <ul class="affected">
            <li v-for="b in confirmBox.preview.items.filter(b => b.error)" :key="b.id">{{ b.name }} · 未处理 · {{ b.error }}</li>
            <li v-for="b in confirmBox.result.items" :key="b.id">
              <strong>{{ b.name }}</strong> · {{ b.deleted ? '已删除' : b.error }}
              <span v-if="b.keptFiles"> · 保留 {{ b.keptFiles }} 张作品</span>
              <span v-if="b.trashed"> · {{ b.trashed }} 张作品已移入回收站</span>
              <ul v-if="b.failed.length">
                <li v-for="f in b.failed" :key="`${f.id}:${f.file}`">作品 #{{ f.id }} · {{ f.file }} · {{ f.error }}</li>
              </ul>
            </li>
          </ul>
        </template>
        <template v-else>
          <p class="mono">合计 {{ confirmBox.preview.totals.tasks }} 个任务 · {{ confirmBox.preview.totals.images }} 张作品</p>
          <ul class="affected">
            <li v-for="b in confirmBox.preview.items" :key="b.id">
              <strong>{{ b.name }}</strong> · {{ b.tasks }} 个任务 · {{ b.images }} 张作品
              <span v-if="b.error" class="warn"> · {{ b.error }}</span>
            </li>
          </ul>
          <label class="opt"><input type="radio" value="keep" v-model="confirmBox.mode" :disabled="deleteBusy" />
            删除批次和任务，保留作品及本地文件（默认）</label>
          <label class="opt"><input type="radio" value="files" v-model="confirmBox.mode" :disabled="deleteBusy" />
            删除批次和任务，将作品与本地文件移入回收站</label>
        </template>
        <div class="acts">
          <button class="ghost" :disabled="deleteBusy" @click="confirmBox = null">{{ confirmBox.result ? '关闭' : '取消' }}</button>
          <button v-if="!confirmBox.result" class="primary"
                  :disabled="deleteBusy || confirmBox.preview.totals.blocked === confirmBox.preview.items.length"
                  @click="doDelete">{{ deleteBusy ? '删除中…' : '删除可处理批次' }}</button>
        </div>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.proj{grid-row:2;width:100%;min-width:0;background:var(--bg-surface);border-right:1px solid var(--border-subtle);
  display:flex;flex-direction:column;overflow:hidden;position:relative}
.hd{display:flex;align-items:center;gap:5px;padding:6px 9px}
.hd .grp{font-size:var(--fs-12);font-weight:600}
.grow{flex:1}
.find{position:relative;margin:0 9px 8px}
.find svg{position:absolute;inset:8px auto auto 8px;color:var(--text-secondary);pointer-events:none}
.proj .find input[type=search]{min-height:29px;height:29px;padding:0 6px 0 26px;font-size:var(--fs-11-5)}
.bulk{display:grid;gap:7px;padding:2px 9px 8px}
.all{display:flex;align-items:center;font-size:var(--fs-11-5);cursor:pointer}
.all .n{margin-left:auto}
.commands{display:flex;gap:4px;flex-wrap:wrap}
.commands .tiny{flex:auto}
.commands .group-action{color:var(--accent);border-color:var(--border-selected)}
.commands .danger{color:var(--danger)}
.list{flex:1;overflow:auto;min-height:0}
.ghead,.item,.stats{display:flex;align-items:center}
.ghead{background:var(--bg-elevated);border-block:1px solid var(--border-subtle);padding:2px 5px;gap:2px}
.ghead.viewing{background:var(--bg-selected);border-color:var(--border-selected)}
.ghead button,.item .nm{padding:0;background:none;box-shadow:none;border:0;color:var(--text-secondary)}
.ghead button{height:28px;font-size:var(--fs-12);min-width:21px}
.fold[aria-expanded=true] svg{transform:rotate(90deg)}
.ghead .gname{display:flex;flex:1;min-width:0;gap:5px;font-weight:600;justify-content:start;color:var(--text-primary)}
.gname svg,.gname small{flex:none}
.gname span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.gname small{margin-left:auto;font-size:var(--fs-10);font-weight:400;color:var(--text-secondary);white-space:nowrap}
.ghead button:hover,.ghead.viewing .gname,.gname svg{color:var(--accent)}
.ghead .group-more{font-size:10px;letter-spacing:1px}
.item{gap:7px;padding:7px 10px;cursor:pointer;border-left:2px solid transparent;
  transition:background var(--dur) var(--ease)}
.item:hover{background:var(--bg-hover)}
.item.on{background:var(--bg-selected);border-left-color:var(--accent);box-shadow:0 0 0 1px var(--border-selected) inset}
.item.multi{background:color-mix(in srgb,var(--accent) 10%,transparent)}
.item input{flex:none;margin:0;cursor:pointer}
.item .nm{flex:1;min-width:0;height:auto;text-align:left;font:400 var(--fs-12)/1.45 var(--sans);
  overflow-wrap:anywhere;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;
  white-space:normal;color:var(--text-primary)}
.stats{flex-direction:column;align-items:end;gap:3px;flex:none}
.arc{font-style:normal;font-size:var(--fs-9);color:var(--text-group);border:1px solid var(--border-subtle);border-radius:3px;padding:0 3px;margin-left:4px}
.n{color:var(--text-group);font-size:var(--fs-10-5);white-space:nowrap}
.empty{padding:12px;color:var(--text-group);font-size:var(--fs-12)}
.proj .tiny{height:25px;min-height:0;padding:0 5px;font-size:var(--fs-11);line-height:18px;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{color:var(--accent);border-color:var(--border-selected)}
.menu-mask{position:fixed;inset:0;z-index:79}
.menu{position:fixed;z-index:80;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-md);padding:4px;min-width:160px;max-height:calc(100vh - 16px);overflow:auto;box-shadow:0 16px 40px #000b}
.menu button{display:block;width:100%;height:31px;text-align:left;padding:5px 9px;font-size:var(--fs-12);background:transparent;
  border:0;box-shadow:none;border-radius:3px}
.menu button:hover{background:var(--bg-selected)}
.menu .danger{color:var(--danger)}
.sep{height:1px;background:var(--border-subtle);margin:4px 0}
.group-dlg label{display:grid;gap:5px;font-size:var(--fs-12);color:var(--text-secondary)}
.group-dlg .warn{color:var(--warning)}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:90;display:flex;align-items:center;justify-content:center}
.dlg{width:min(460px,92vw);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);padding:14px;display:flex;flex-direction:column;gap:8px}
.dlg h4{margin:0;font-size:var(--fs-13)}
.dlg p{margin:0;font-size:var(--fs-11-5);color:var(--text-secondary)}
.affected{margin:0;max-height:40vh;overflow:auto;padding-left:21px;font-size:var(--fs-12);overflow-wrap:anywhere}
.affected li+li{margin-top:4px}
.opt{display:flex;gap:8px;align-items:center;font-size:var(--fs-12)}
.opt input{width:auto}
.warn{color:var(--warning)}
.acts{display:flex;justify-content:flex-end;gap:8px;margin-top:6px}
</style>
