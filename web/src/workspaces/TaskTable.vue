<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import type { Task } from '../api'
import { S, onSelectionChanged, say, refresh, pullState } from '../stores/useApp'
import { api } from '../api'

const props = defineProps<{ tasks: Task[] }>()
const emit = defineEmits<{ (e: 'retry', id: number): void; (e: 'resave', id: number): void }>()
const DELETABLE = ['pending', 'draft', 'failed', 'interrupted', 'save_failed', 'cancelled', 'recovery_required']

async function delSelected() {
  const ids = [...S.selTasks]
  if (!ids.length) return say('先勾选任务')
  try {
    await api.deleteTasks(ids)
    S.selTasks.clear()
    say(`已删除 ${ids.length} 个任务`)
    await refresh()
  } catch (e: any) { say('删除失败：' + e.message) }
}
async function delOne(id: number) {
  try {
    await api.deleteTasks([id])
    S.selTasks.delete(id)
    say('已删除任务 #' + id)
    await refresh()
  } catch (e: any) { say('删除失败：' + e.message) }
}
async function runSelected() {
  const ids = [...S.selTasks]
  if (!ids.length) return say('先勾选要生成的任务')
  try {
    // 运行中 → 切换派发范围（当前这张跑完并保存后，只跑选中的）
    // 空闲   → 直接只跑选中的
    const r = await api.run(S.batch, ids, 'switch')
    if (r.ok) {
      say(r.switching
        ? `已切换：当前任务完成后只生成选中的 ${ids.length} 个任务`
        : `开始生成选中的 ${ids.length} 个任务`)
      S.selTasks.clear()
      await pullState()
    } else say('无法开始：' + (r.error || '未知错误'))
  } catch (e: any) { say('开始失败：' + e.message) }
}

async function editPrompt(t: Task) {
  const v = prompt('编辑提示词（会重建该任务的参数快照）', t.prompt || '')
  if (v === null || v === t.prompt) return
  try {
    await api.updateTask(t.id, { prompt: v, refreeze: true })
    say('已更新提示词并重建快照')
    await refresh()
  } catch (e: any) { say('更新失败：' + e.message) }
}

async function refreezeSel() {
  const ids = [...S.selTasks]
  if (!ids.length) return say('先勾选任务')
  if (!confirm(`将用当前生效参数重建这 ${ids.length} 个任务的快照（清空已冻结参数），继续？`)) return
  try {
    const r = await api.refreeze(ids)
    say(`已重新冻结 ${r.frozen} 个任务`)
    S.selTasks.clear()
    await refresh()
  } catch (e: any) { say('重建失败：' + e.message) }
}

async function pauseAll() {
  try { await api.pause(); say('已暂停派发（当前那张会跑完）'); await pullState() } catch (e: any) { say('暂停失败：' + e.message) }
}

const ROW = 34
const body = ref<HTMLElement | null>(null)
const scrollTop = ref(0)
const viewH = ref(600)

const total = computed(() => props.tasks.length)
const start = computed(() => Math.max(0, Math.floor(scrollTop.value / ROW) - 6))
const end = computed(() => Math.min(total.value, Math.ceil((scrollTop.value + viewH.value) / ROW) + 6))
const slice = computed(() => props.tasks.slice(start.value, end.value))

function onScroll() {
  const el = body.value
  if (!el) return
  scrollTop.value = el.scrollTop
  viewH.value = el.clientHeight
}
function measure() { onScroll() }

onMounted(() => {
  measure()
  window.addEventListener('resize', measure)
})
watch(() => props.tasks.length, () => nextTick(measure))

function toggle(id: number) {
  S.selTasks.has(id) ? S.selTasks.delete(id) : S.selTasks.add(id)
  if (S.selTasks.size && S.scope === 'global') S.scope = 'task'
  if (!S.selTasks.size && S.scope === 'task') S.scope = 'batch'
  onSelectionChanged()
}

const ST: Record<string, string> = {
  pending: '等待', draft: '草稿', submitted: '已提交', running: '生成中', saving: '保存中',
  completed: '完成', failed: '失败', cancelled: '已取消', interrupted: '中断',
  recovery_required: '需人工对账', save_failed: '待补存',
}
</script>

<template>
  <div class="wrap">
    <div class="head">
      <span></span><span>#</span><span>名字</span><span>提示词</span><span>比例</span><span>种子</span><span>状态</span><span></span>
    </div>
    <div ref="body" class="body scroll" @scroll.passive="onScroll">
      <div class="spacer" :style="{ height: total * ROW + 'px' }">
        <div v-for="(t, i) in slice" :key="t.id" class="row"
             :style="{ top: (start + i) * ROW + 'px' }">
          <input type="checkbox" :checked="S.selTasks.has(t.id)" @change="toggle(t.id)" @click.stop />
          <span class="mono idx">{{ t.idx + 1 }}</span>
          <span class="nm">{{ t.name }}</span>
          <span class="p mono" :title="t.prompt" @dblclick="editPrompt(t)">{{ t.prompt }}</span>
          <span class="mono">{{ t.ratio }}</span>
          <span class="mono">{{ t.seed || '自动' }}</span>
          <span><b class="st" :class="t.status">{{ ST[t.status] || t.status }}</b>
            <i v-if="t.error" class="err" :title="t.error">!</i>
          </span>
          <span>
            <button v-if="t.status === 'save_failed'" class="ghost mini" title="成图已生成，只重新落盘"
                    @click="emit('resave', t.id)">补存</button>
            <button v-else-if="['failed', 'interrupted', 'recovery_required'].includes(t.status)"
                    class="ghost mini" @click="emit('retry', t.id)">重试</button>
            <button v-if="!['running', 'submitting', 'saving'].includes(t.status)" class="ghost mini"
                    title="编辑提示词（双击提示词也可）" @click="editPrompt(t)">改</button>
            <button v-if="DELETABLE.includes(t.status)" class="ghost mini danger" title="删除任务记录"
                    @click="delOne(t.id)">删</button>
          </span>
        </div>
      </div>
      <div v-if="!total" class="empty">这个批次还没有任务</div>
    </div>
    <div class="foot mono">
      <div class="tools">
        <button class="ghost tiny" @click="pauseAll">暂停全部</button>
        <button class="ghost tiny" :disabled="!S.selTasks.size" @click="runSelected">开始选中</button>
        <button class="ghost tiny" :disabled="!S.selTasks.size" @click="refreezeSel"
              title="用当前生效参数重建快照（改完参数后修复历史任务）">重新冻结</button>
      <button class="ghost tiny danger" :disabled="!S.selTasks.size" @click="delSelected">删除选中</button>
      </div>
      <span>共 {{ total }} 条 · 渲染 {{ end - start }} 行</span>
    </div>
  </div>
</template>

<style scoped>
.wrap{height:100%;display:flex;flex-direction:column;min-height:0}
.foot{display:flex;align-items:center;gap:10px;justify-content:space-between}
.tools{display:flex;gap:4px;align-items:center}
.tiny{padding:0 6px;font-size:var(--fs-10-5);line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.danger{color:var(--danger)}
.head,.row{display:grid;grid-template-columns:26px 46px 170px minmax(0,1fr) 60px 88px 140px 56px;
  gap:8px;align-items:center}
.head{padding:7px 12px;font-size:var(--fs-11);color:var(--text-group);border-bottom:1px solid var(--border-subtle);
  background:var(--bg-surface);position:sticky;top:0;z-index:2}
.body{flex:1;position:relative;overflow:auto;min-height:0}
.spacer{position:relative}
.row{position:absolute;left:0;right:0;height:34px;padding:0 12px;font-size:var(--fs-12);
  border-bottom:1px solid var(--border-subtle);transition:background var(--dur) var(--ease)}
.row:hover{background:var(--bg-hover)}
.idx{color:var(--text-group)}
.nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.p{color:var(--text-group);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.st{font-size:var(--fs-10-5);font-weight:400;padding:1px 6px;border:1px solid var(--border-default);
  border-radius:3px;color:var(--text-group)}
.st.completed{color:var(--success);border-color:rgba(119,185,154,.4)}
.st.failed,.st.interrupted,.st.recovery_required{color:var(--danger);border-color:rgba(215,124,124,.4)}
.st.running,.st.submitted,.st.saving{color:var(--accent);border-color:rgba(210,245,120,.35)}
.err{color:var(--danger);font-style:normal;margin-left:4px;cursor:help}
.mini{padding:0 6px;font-size:var(--fs-11)}
.empty{padding:40px;text-align:center;color:var(--text-group)}
.foot{padding:6px 12px;border-top:1px solid var(--border-subtle);background:var(--bg-surface)}
</style>
