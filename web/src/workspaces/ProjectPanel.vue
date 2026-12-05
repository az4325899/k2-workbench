<script setup lang="ts">
// 批次列表：右键菜单 / 多选 / 重命名·复制·归档·删除·导出参数·打开目录
import { computed, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, refresh, say, selectBatch } from '../stores/useApp'
import { api, type Batch, type BatchDeletePreview, type BatchDeleteResult } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const props = defineProps<{ mode?: 'batch' | 'filter'; activeId?: number }>()
const emit = defineEmits<{ pick: [id: number] }>()
const menu = ref<{ x: number; y: number; b: Batch } | null>(null)
const sel = ref<Set<number>>(new Set())
const confirmBox = ref<{ mode: 'keep' | 'files'; preview: BatchDeletePreview; result?: BatchDeleteResult } | null>(null)
const deleteBusy = ref(false)
const deletePanel = ref<HTMLElement>()
useDialogFocus(computed(() => !!confirmBox.value), deletePanel, () => {
  if (!deleteBusy.value) confirmBox.value = null
})
const showArchived = ref(false)

const shown = computed(() => S.batches.filter(b => showArchived.value || !b.archived))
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
  S.batches = (await api.boot()).batches
}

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
  sel.value = new Set([b.id])
  useForCreation(b.id).catch(e => say('切换批次失败，' + e.message))
}
function ctx(b: Batch, e: MouseEvent) {
  e.preventDefault()
  if (!sel.value.has(b.id)) sel.value = new Set([b.id])
  menu.value = { x: e.clientX, y: e.clientY, b }
}
function closeMenu() { menu.value = null }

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
  sel.value.clear()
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
async function askDelete(b?: Batch) {
  closeMenu()
  const ids = b ? [b.id] : [...sel.value]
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
      const active = props.activeId ?? 0
      emit('pick', result.deleted.includes(active) ? 0 : active)
    }
    if (result.deleted.includes(S.batch)) {
      const fallback = S.batches.find(b => !b.archived)
      await selectBatch(fallback?.id ?? 0)
      say(fallback ? `创作目标已切换为「${fallback.name}」` : '当前没有创作批次')
    } else if (result.items.some(b => b.id === S.batch && b.trashed)) {
      await refresh()
    }
    await refreshBatches()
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
  <aside class="proj scroll" @click="closeMenu">
    <div class="hd">
      <span class="grp" style="border:0;padding:0">批次</span>
      <span v-if="sel.size > 1" class="mono n">{{ sel.size }} 选中</span>
      <div class="grow"></div>
      <button class="ghost tiny" title="显示/隐藏归档" :class="{ on: showArchived }" @click.stop="showArchived = !showArchived">档</button>
      <button class="ghost tiny" title="新建批次" @click.stop="add"><Icon n="plus" :s="13" /></button>
    </div>

    <div v-if="sel.size > 1" class="bulk">
      <button class="ghost tiny" @click.stop="setArchive([...sel], true)">归档</button>
      <button v-if="showArchived && shown.some(b => b.archived && sel.has(b.id))" class="ghost tiny"
              @click.stop="setArchive(shown.filter(b => b.archived && sel.has(b.id)).map(b => b.id), false)">恢复归档</button>
      <button class="ghost tiny" @click.stop="askDelete()">删除</button>
      <button class="ghost tiny" @click.stop="sel.clear()">取消</button>
    </div>

    <div class="list">
      <div v-for="b in shown" :key="b.id" class="item" :class="{ on: b.id === (props.mode === 'filter' ? props.activeId : S.batch), multi: sel.has(b.id) }"
           @click="pick(b, $event)" @contextmenu="ctx(b, $event)">
        <span class="nm">{{ b.name }}<i v-if="b.archived" class="arc">归档</i>
          <i v-if="props.mode === 'filter' && b.id === S.batch" class="arc">创作目标</i></span>
        <span class="mono n" :title="`已完成 ${b.n_done} / 任务 ${b.n_tasks}`">{{ countOf(b) }}</span>
        <button v-if="props.mode === 'filter' && b.id === props.activeId && b.id !== S.batch"
                class="ghost tiny" @click.stop="useForCreation(b.id)">用于创作</button>
      </div>
      <div v-if="!shown.length" class="empty">还没有批次</div>
    </div>

    <!-- 右键菜单 -->
    <div v-if="menu" class="menu" :style="{ left: menu.x + 'px', top: menu.y + 'px' }" @click.stop>
      <button v-if="props.mode === 'filter' && menu.b.id !== S.batch" @click="useForCreation(menu.b.id)">用于创作</button>
      <button @click="rename(menu.b)">重命名</button>
      <button @click="copy(menu.b)">复制批次</button>
      <button @click="setArchive([menu.b.id], !menu.b.archived)">{{ menu.b.archived ? '恢复归档' : '归档' }}</button>
      <button @click="exportParams(menu.b)">导出参数</button>
      <button @click="openDir()">打开输出目录</button>
      <div class="sep"></div>
      <button class="danger" @click="askDelete(menu.b)">删除…</button>
    </div>

    <!-- 删除确认 -->
    <div v-if="confirmBox" class="mask" @click.self="!deleteBusy && (confirmBox = null)">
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
.hd{display:flex;align-items:center;gap:6px;padding:9px 10px 5px}
.grow{flex:1}
.bulk{display:flex;gap:4px;padding:0 8px 6px}
.list{flex:1;overflow:auto}
.item{display:flex;align-items:center;gap:8px;padding:7px 12px;cursor:pointer;
  border-left:2px solid transparent;transition:background var(--dur) var(--ease)}
.item:hover{background:var(--bg-hover)}
.item.on{background:var(--bg-selected);border-left-color:var(--accent);box-shadow:0 0 0 1px var(--border-selected) inset}
.item.multi{background:rgba(210,245,120,.06)}
.nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:var(--fs-12-5)}
.arc{font-size:var(--fs-9);color:var(--text-group);border:1px solid var(--border-subtle);border-radius:3px;padding:0 3px;margin-left:4px}
.n{color:var(--text-group)}
.empty{padding:12px;color:var(--text-group);font-size:var(--fs-12)}
.tiny{padding:0 5px;font-size:var(--fs-11);line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.menu{position:fixed;z-index:80;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-md);padding:4px;min-width:150px;box-shadow:0 16px 40px #000b}
.menu button{display:block;width:100%;text-align:left;padding:5px 9px;font-size:var(--fs-12);background:transparent;
  border:0;box-shadow:none;border-radius:3px}
.menu button:hover{background:var(--bg-selected)}
.menu .danger{color:var(--danger)}
.sep{height:1px;background:var(--border-subtle);margin:4px 0}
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
