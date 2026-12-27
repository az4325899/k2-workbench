<script setup lang="ts">
// 命令面板（Ctrl+K）：工作区切换、生成控制、常用动作
import { computed, nextTick, onMounted, watch, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say, refresh, pullState, loadScope, selectBatch } from '../stores/useApp'
import { api } from '../api'

const emit = defineEmits<{ (e: 'close'): void }>()
const q = ref('')
const cur = ref(0)
const input = ref<HTMLInputElement | null>(null)

type Cmd = { id: string; t: string; hint?: string; run: () => any | Promise<any> }

const cmds = computed<Cmd[]>(() => [
  { id: 'ws-work', t: '创作工作台', run: () => (S.ws = 'work') },
  { id: 'ws-gallery', t: '作品画廊与批次管理', run: () => (S.ws = 'gallery') },
  { id: 'ws-img2img', t: '图生图 · 上传图片或选择画廊作品', run: () => (S.ws = 'img2img') },
  { id: 'ws-hires', t: '图片放大 · SeedVR2 / Kandinsky / 二采重绘', run: () => (S.ws = 'hires') },
  { id: 'ws-repaint', t: '图片重绘 · 涂抹局部重构', run: () => (S.ws = 'repaint') },
  { id: 'ws-lora', t: '模型资源中心 · LoRA', run: () => (S.ws = 'lora') },
  { id: 'ws-library', t: '标签与提示词库', run: () => (S.ws = 'library') },
  { id: 'ws-matrix', t: '风格实验室 · X/Y 矩阵', run: () => (S.ws = 'matrix') },
  { id: 'ws-queue', t: '任务中心', run: () => (S.ws = 'queue') },
  { id: 'appearance', t: '系统设置 · 界面外观与配色', run: () => (S.settingsOpen = true) },
  { id: 'import', t: '导入提示词', hint: 'Ctrl+I', run: () => (S.drawer = 'import') },
  { id: 'shortcuts', t: '快捷键一览', hint: '?', run: () => (S.shortcutsOpen = true) },
  { id: 'run', t: '运行当前批次队列', run: async () => { const r = await api.run(S.batch); say(r.ok ? '已启动队列' : '无法开始：' + r.error); await pullState() } },
  { id: 'pause', t: '暂停派发', run: async () => { await api.pause(); say('暂停派发'); await pullState() } },
  { id: 'resume', t: '继续派发', run: async () => { await api.resume(); say('继续'); await pullState() } },
  { id: 'stop', t: '停止派发', run: async () => { const r = await api.stop(false); say(r.note || '已停止'); await pullState() } },
  { id: 'free', t: '释放显存（卸载模型）', run: async () => { const r = await api.freeVram(true); say(r.ok ? '已释放显存' : '未释放：' + r.error) } },
  { id: 'reload', t: '刷新任务与作品', run: async () => { await refresh(); say(S.resultsError || S.stateError || '已刷新') } },
  { id: 'preset-speed', t: '预设：速度优先', run: async () => { const r = await api.preset('speed'); Object.assign(S.settings, r.settings); await loadScope(); say('已应用 速度优先') } },
  { id: 'preset-bal', t: '预设：均衡', run: async () => { const r = await api.preset('balanced'); Object.assign(S.settings, r.settings); await loadScope(); say('已应用 均衡') } },
  { id: 'preset-q', t: '预设：画质优先', run: async () => { const r = await api.preset('quality'); Object.assign(S.settings, r.settings); await loadScope(); say('已应用 画质优先') } },
  ...S.batches.filter(b => !b.archived).map(b => ({
    id: `batch-${b.id}`, t: `切换创作批次 · ${b.name}`, hint: `#${b.id}`,
    run: async () => { await selectBatch(b.id); S.ws = 'work' },
  })),
  { id: 'openout', t: '打开输出目录', run: () => api.openPath(S.settings.outDir) },
])

const list = computed(() => {
  const kw = q.value.trim().toLowerCase()
  if (!kw) return cmds.value
  return cmds.value.filter(c => `${c.t} ${c.hint || ''}`.toLowerCase().includes(kw))
})

async function exec(c?: Cmd) {
  const cmd = c || list.value[cur.value]
  if (!cmd) return
  emit('close')
  try { await cmd.run() } catch (e: any) { say('执行失败：' + e.message) }
}

function key(e: KeyboardEvent) {
  if (e.key === 'Escape') return emit('close')
  if (e.key === 'ArrowDown') { e.preventDefault(); cur.value = Math.min(list.value.length - 1, cur.value + 1) }
  if (e.key === 'ArrowUp') { e.preventDefault(); cur.value = Math.max(0, cur.value - 1) }
  if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.isComposing) { e.preventDefault(); exec() }
}
onMounted(async () => { await nextTick(); input.value?.focus() })
watch(q, () => { cur.value = 0 })
watch([cur, q], () => input.value?.closest('.pal')?.querySelector('.item.on')?.scrollIntoView({ block: 'nearest' }), { flush: 'post' })
</script>

<template>
  <div class="mask" data-command-palette @click.self="emit('close')">
    <div class="pal" role="dialog" aria-modal="true" aria-label="命令面板">
      <header>
        <Icon n="search" :s="15" />
        <input ref="input" v-model="q" placeholder="输入命令…（工作区 / 生成 / 预设 / 批次）" @keydown="key" />
        <span class="mono">Esc</span>
      </header>
      <div class="list scroll">
        <div v-for="(c, i) in list" :key="c.id" class="item" :class="{ on: i === cur }"
             @mouseenter="cur = i" @click="exec(c)">
          <span>{{ c.t }}</span>
          <span class="mono hint">{{ c.hint || '' }}</span>
        </div>
        <div v-if="!list.length" class="none mono">没有匹配的命令</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:95;display:flex;justify-content:center;padding-top:12vh}
.pal{width:min(640px,92vw);max-height:64vh;background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);box-shadow:0 24px 64px #000b,var(--highlight-top);display:flex;flex-direction:column;overflow:hidden}
header{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--border-subtle)}
header input{border:0;background:transparent;flex:1;font-size:var(--fs-13)}
header .mono{color:var(--text-group);font-size:var(--fs-10-5);border:1px solid var(--border-default);border-radius:3px;padding:0 4px}
.list{overflow:auto;padding:6px}
.item{display:flex;justify-content:space-between;align-items:center;padding:7px 10px;border-radius:var(--r-sm);
  font-size:var(--fs-12-5);cursor:pointer}
.item.on{background:var(--bg-selected);box-shadow:0 0 0 1px var(--border-selected) inset}
.hint{color:var(--text-group);font-size:var(--fs-10-5)}
.none{padding:16px;text-align:center;color:var(--text-group)}
</style>
