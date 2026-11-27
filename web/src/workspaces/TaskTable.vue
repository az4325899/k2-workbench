<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import type { Task } from '../api'
import { S, onSelectionChanged } from '../stores/useApp'

const props = defineProps<{ tasks: Task[] }>()
const emit = defineEmits<{ (e: 'retry', id: number): void; (e: 'resave', id: number): void }>()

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
          <span class="p mono" :title="t.prompt">{{ t.prompt }}</span>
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
          </span>
        </div>
      </div>
      <div v-if="!total" class="empty">这个批次还没有任务</div>
    </div>
    <div class="foot mono">
      共 {{ total }} 条 · 当前渲染 {{ end - start }} 行 DOM
    </div>
  </div>
</template>

<style scoped>
.wrap{height:100%;display:flex;flex-direction:column;min-height:0}
.head,.row{display:grid;grid-template-columns:26px 46px 170px minmax(0,1fr) 60px 88px 140px 56px;
  gap:8px;align-items:center}
.head{padding:7px 12px;font-size:11px;color:var(--text-group);border-bottom:1px solid var(--border-subtle);
  background:var(--bg-surface);position:sticky;top:0;z-index:2}
.body{flex:1;position:relative;overflow:auto;min-height:0}
.spacer{position:relative}
.row{position:absolute;left:0;right:0;height:34px;padding:0 12px;font-size:12px;
  border-bottom:1px solid var(--border-subtle);transition:background var(--dur) var(--ease)}
.row:hover{background:var(--bg-hover)}
.idx{color:var(--text-group)}
.nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.p{color:var(--text-group);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.st{font-size:10.5px;font-weight:400;padding:1px 6px;border:1px solid var(--border-default);
  border-radius:3px;color:var(--text-group)}
.st.completed{color:var(--success);border-color:rgba(119,185,154,.4)}
.st.failed,.st.interrupted,.st.recovery_required{color:var(--danger);border-color:rgba(215,124,124,.4)}
.st.running,.st.submitted,.st.saving{color:var(--accent);border-color:rgba(210,245,120,.35)}
.err{color:var(--danger);font-style:normal;margin-left:4px;cursor:help}
.mini{padding:0 6px;font-size:11px}
.empty{padding:40px;text-align:center;color:var(--text-group)}
.foot{padding:6px 12px;border-top:1px solid var(--border-subtle);background:var(--bg-surface)}
</style>
