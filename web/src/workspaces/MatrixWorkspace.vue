<script setup lang="ts">
// X/Y 矩阵实验室：任意两轴变量对照出图（方案 Phase 3 §1）
import { computed, onMounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say, refresh, pullState } from '../stores/useApp'
import Viewer from './Viewer.vue'
import { api, type Task } from '../api'

type Axis = { key: string; values: string; lora: string }
const AXES = [
  { k: 'cfg', t: 'CFG' },
  { k: 'steps', t: '步数' },
  { k: 'upDen', t: '二段 denoise' },
  { k: 'seed', t: 'Seed' },
  { k: 'ratio', t: '画幅比例' },
  { k: 'sampler', t: '采样器' },
  { k: 'loraWeight', t: 'LoRA 权重' },
]

const axisX = ref<Axis>({ key: 'cfg', values: '1,2,3', lora: '' })
const axisY = ref<Axis>({ key: 'loraWeight', values: '0.4,0.6,0.8', lora: '' })
const promptId = ref<number | null>(null)
const custom = ref('')
const running = ref(false)
const cells = ref<{ x: number; y: number; vx: any; vy: any; task: number }[]>([])
const cols = ref(0)
const rows = ref(0)
const taskMap = ref<Record<number, Task>>({})
const imgMap = ref<Record<number, number>>({})   // task_id -> image_id
const cellSize = ref(160)
const imgRows = ref<any[]>([])
const viewing = ref(-1)
let timer: number | undefined

const xVals = computed(() => split(axisX.value.values))
const yVals = computed(() => split(axisY.value.values))
const count = computed(() => xVals.value.length * yVals.value.length)

function split(s: string) {
  return s.split(/[,，\s]+/).map(x => x.trim()).filter(Boolean)
}
const needsLora = computed(() => axisX.value.key === 'loraWeight' || axisY.value.key === 'loraWeight')

async function restore() {
  try {
    const r = await fetch('/api/matrix/latest?batch=' + S.batch).then(x => x.json())
    if (!r.items) { cells.value = []; cols.value = 0; rows.value = 0; return }
    axisX.value = { key: r.items.axisX.key, values: r.items.axisX.values.join(','), lora: r.items.axisX.lora || '' }
    axisY.value = { key: r.items.axisY.key, values: r.items.axisY.values.join(','), lora: r.items.axisY.lora || '' }
    cells.value = r.items.cells
    cols.value = r.items.axisX.values.length
    rows.value = r.items.axisY.values.length
    await loadState()
  } catch { /* no history */ }
}

watch(() => S.batch, restore)

onMounted(async () => {
  await restore()
  if (S.tasks.length) promptId.value = S.tasks[0].id
  // 默认把当前批次第一个 LoRA 填进权重轴
  const first = S.lib.find(n => n.includes('krea2')) || S.lib[0] || ''
  axisY.value.lora = first
})

async function run() {
  if (!count.value) return say('先填轴取值')
  if (needsLora.value && !axisX.value.lora && !axisY.value.lora) return say('LoRA 权重轴需要选择 LoRA')
  running.value = true
  try {
    const r = await fetch('/api/matrix/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        batch: S.batch, promptId: promptId.value, prompt: custom.value || undefined,
        axisX: { key: axisX.value.key, values: xVals.value, lora: axisX.value.lora || axisY.value.lora },
        axisY: { key: axisY.value.key, values: yVals.value, lora: axisY.value.lora || axisX.value.lora },
      }),
    }).then(x => x.json())
    if (!r.cells) return say('创建失败：' + (r.error || ''))
    cells.value = r.cells; cols.value = r.cols; rows.value = r.rows
    say(`已创建 ${r.count} 个矩阵任务（${r.cols}×${r.rows}），点「开始生成」执行`)
    await refresh()
    if (timer) clearInterval(timer)
    timer = window.setInterval(loadState, 4000)
  } finally { running.value = false }
}

async function loadState() {
  if (!cells.value.length) return
  const ids = new Set(cells.value.map(c => c.task))
  const t = await api.tasks(S.batch)
  const im = await api.images(S.batch)
  taskMap.value = Object.fromEntries(t.items.filter(x => ids.has(x.id)).map(x => [x.id, x]))
  imgRows.value = im.items.filter(x => ids.has(x.task_id))
  imgMap.value = Object.fromEntries(im.items.filter(x => ids.has(x.task_id)).map(x => [x.task_id, x.id]))
  if (Object.values(taskMap.value).every(x => ['completed', 'failed'].includes(x.status))) {
    if (timer) { clearInterval(timer); timer = undefined }
  }
}

async function gen() {
  await api.run(S.batch)
  say('开始生成矩阵')
  await pullState()
  await loadState()
}

async function retryCell(id?: number) {
  if (!id) return
  try {
    await api.retry(id, S.batch)
    say(`已重试单元格任务 #${id}`)
    await loadState()
  } catch (e: any) { say('重试失败：' + e.message) }
}

function openCell(taskId?: number) {
  if (!taskId) return
  const idx = imgRows.value.findIndex(x => x.task_id === taskId)
  if (idx >= 0) viewing.value = idx
  else say('这一格还没出图，先点「开始生成」')
}

/** 单元格键盘：方向键移动焦点，Enter 打开大图，R 重试 */
function onCellKey(x: number, y: number, e: KeyboardEvent) {
  const move = (dx: number, dy: number) => {
    e.preventDefault()
    const nx = Math.max(0, Math.min(cols.value - 1, x + dx))
    const ny = Math.max(0, Math.min(rows.value - 1, y + dy))
    const el = document.querySelector(`.cell[data-x="${nx}"][data-y="${ny}"]`) as HTMLElement | null
    el?.focus()
  }
  if (e.key === 'ArrowRight') move(1, 0)
  else if (e.key === 'ArrowLeft') move(-1, 0)
  else if (e.key === 'ArrowDown') move(0, 1)
  else if (e.key === 'ArrowUp') move(0, -1)
  else if (e.key === 'Enter') { e.preventDefault(); openCell(cellOf(x, y)?.task) }
  else if (e.key.toLowerCase() === 'r') { e.preventDefault(); retryCell(cellOf(x, y)?.task) }
}

const cellOf = (x: number, y: number) => cells.value.find(c => c.x === x && c.y === y)
const st = (id?: number) => (id && taskMap.value[id]?.status) || 'pending'
</script>

<template>
  <main class="mx">
    <div class="bar">
      <b>X / Y 矩阵实验室</b>
      <span class="mono">{{ S.batches.find(b => b.id === S.batch)?.name || '—' }}</span>
      <div class="grow"></div>
      <label class="zoom">缩放
        <input v-model.number="cellSize" type="range" min="110" max="320" step="10" />
      </label>
      <span class="mono">共 {{ count }} 格</span>
      <button :disabled="running || !cells.length" @click="gen"><Icon n="play" :s="14" /> 开始生成</button>
      <button class="primary" :disabled="running" @click="run">创建矩阵</button>
    </div>

    <div class="form">
      <div class="col">
        <label class="lbl">X 轴变量</label>
        <select v-model="axisX.key">
          <option v-for="a in AXES" :key="a.k" :value="a.k">{{ a.t }}</option>
        </select>
        <input v-model="axisX.values" placeholder="取值，逗号分隔，如 1,2,3" />
        <select v-if="axisX.key === 'loraWeight'" v-model="axisX.lora">
          <option value="">选择 LoRA…</option>
          <option v-for="n in S.lib" :key="n" :value="n">{{ S.notes[n]?.zh || n }}</option>
        </select>
      </div>
      <div class="col">
        <label class="lbl">Y 轴变量</label>
        <select v-model="axisY.key">
          <option v-for="a in AXES" :key="a.k" :value="a.k">{{ a.t }}</option>
        </select>
        <input v-model="axisY.values" placeholder="取值，逗号分隔" />
        <select v-if="axisY.key === 'loraWeight'" v-model="axisY.lora">
          <option value="">选择 LoRA…</option>
          <option v-for="n in S.lib" :key="n" :value="n">{{ S.notes[n]?.zh || n }}</option>
        </select>
      </div>
      <div class="col wide">
        <label class="lbl">基础提示词</label>
        <select v-model.number="promptId">
          <option :value="null">— 手写 —</option>
          <option v-for="t in S.tasks.slice(0, 200)" :key="t.id" :value="t.id">#{{ t.idx + 1 }} {{ t.name }}</option>
        </select>
        <textarea v-model="custom" rows="3" placeholder="或直接写一条提示词"
                  :disabled="promptId !== null" style="margin-top:6px" />
      </div>
    </div>

    <div class="gridwrap scroll">
      <div v-if="!cells.length" class="empty">
        <b>还没有矩阵</b>
        <span>选两个轴、填取值，点「创建矩阵」。例如 X=CFG 1,2,3 × Y=LoRA 权重 0.4,0.6,0.8</span>
      </div>
      <table v-else class="mx-table">
        <thead>
          <tr>
            <th class="corner">{{ axisY.key }} ↓ / {{ axisX.key }} →</th>
            <th v-for="(vx, xi) in xVals" :key="'x' + xi" class="axis mono">{{ vx }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(vy, yi) in yVals" :key="'y' + yi">
            <th class="axis mono">{{ vy }}</th>
            <td v-for="(_, xi) in xVals" :key="'c' + xi + yi">
              <div class="cell" :class="st(cellOf(xi, yi)?.task)" tabindex="0"
                   :data-x="xi" :data-y="yi"
                   :style="{ width: cellSize + 'px', height: cellSize + 'px' }"
                   @dblclick="openCell(cellOf(xi, yi)?.task)"
                   @keydown="onCellKey(xi, yi, $event)"
                   :title="'双击查看大图 · #' + (cellOf(xi, yi)?.task || '')">
                <img v-if="imgMap[cellOf(xi, yi)?.task || 0]" :src="`/api/thumb?id=${imgMap[cellOf(xi, yi)?.task || 0]}`" alt="" />
                <div v-else class="ph mono">{{ st(cellOf(xi, yi)?.task) === 'completed' ? '—' : st(cellOf(xi, yi)?.task) }}</div>
                <span class="lb mono">#{{ cellOf(xi, yi)?.task }}</span>
                <button v-if="['failed', 'interrupted', 'save_failed'].includes(st(cellOf(xi, yi)?.task))"
                        class="retry mono" @click="retryCell(cellOf(xi, yi)?.task)">重试</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <Viewer v-if="viewing >= 0 && imgRows.length" :images="imgRows" :start="viewing"
            @close="viewing = -1" />
  </main>
</template>

<style scoped>
.mx{grid-row:2;grid-column:2/-1;background:var(--bg-canvas);display:flex;flex-direction:column;min-height:0}
.bar{display:flex;align-items:center;gap:10px;padding:8px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.form{display:grid;grid-template-columns:220px 220px minmax(0,1fr);gap:12px;padding:12px;
  border-bottom:1px solid var(--border-subtle)}
.col{display:flex;flex-direction:column;gap:6px}
.lbl{font-size:11px;color:var(--text-group)}
.gridwrap{flex:1;overflow:auto;padding:16px}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:60px 0;color:var(--text-group)}
.empty b{color:var(--text-secondary);font-size:14px}
.mx-table{border-collapse:separate;border-spacing:6px}
.axis{font-size:12.5px;color:var(--text-primary);font-weight:500;text-align:center;padding:3px 8px;
  background:var(--bg-input);border-radius:3px;box-shadow:var(--highlight-top)}
.corner{color:var(--text-group);font-size:10.5px;font-weight:400;letter-spacing:.04em}
.zoom{display:flex;align-items:center;gap:6px;font-size:11px;color:var(--text-group)}
.zoom input{width:92px}
.cell{position:relative;background:var(--bg-surface);border-radius:4px;cursor:zoom-in;outline:none;
  box-shadow:inset 0 0 0 1px var(--border-subtle);overflow:hidden}
.cell:focus-visible{box-shadow:inset 0 0 0 2px var(--accent)}
.cell img{width:100%;height:100%;object-fit:cover;display:block}
.cell .ph{display:grid;place-items:center;height:100%;color:var(--text-group);font-size:11px}
.cell.running,.cell.saving{box-shadow:inset 0 0 0 1px rgba(210,245,120,.35)}
.cell.failed{box-shadow:inset 0 0 0 1px rgba(215,124,124,.4)}
.retry{position:absolute;right:4px;top:4px;font-size:9.5px;padding:0 4px;background:#000000b0;
  border:1px solid rgba(215,124,124,.5);color:#E9A5A5;border-radius:2px}
.lb{position:absolute;left:4px;bottom:3px;font-size:9.5px;color:#fff;background:#000000a0;padding:0 4px;border-radius:2px}
</style>
