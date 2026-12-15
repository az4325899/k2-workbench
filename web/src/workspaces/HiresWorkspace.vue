<script setup lang="ts">
// 二采放大：对已完成作品做后置二采（放大后重新采样），不重跑首采、不改提示词
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { api, type ImageRow } from '../api'
import { S, say, openBatchTasks, refresh } from '../stores/useApp'
import { P } from '../stores/useProgress'

const rows = ref<ImageRow[]>([])
const loading = ref(false)
const listError = ref('')
const sourceBatch = ref(0)
const source = ref<ImageRow | null>(null)
const busy = ref(false)
const showAdv = ref(false)
const notice = ref<{ kind: 'ok' | 'err'; text: string; task?: number; batch?: number; size?: number[] } | null>(null)

const form = reactive({
  scale: 1.35,
  rounds: 1,
  denoise: 0.42,
  steps: '' as string,
  cfg: '' as string,
  sampler: '',
  scheduler: '',
  seedMode: 'keep' as 'keep' | 'new' | 'fixed',
  seed: '',
  mode: 'latent' as 'latent' | 'pixel',
  large: 'safe' as 'safe' | 'full',
  batch: 0,
})

const batchOptions = computed(() => S.batches.filter(b => !b.archived))
const targetBatches = computed(() => S.batches.filter(b => !b.archived || b.id === form.batch))
const snap = computed<any>(() => {
  try { return JSON.parse(source.value?.snapshot || '{}') || {} } catch { return {} }
})
const srcSteps = computed(() => {
  const v = Number(snap.value?.upSteps ?? snap.value?.steps)
  return Number.isFinite(v) && v > 0 ? v : 0
})
const srcCfg = computed(() => {
  const v = snap.value?.upCfg ?? snap.value?.cfg
  return v === undefined || v === null || v === '' ? '' : String(v)
})
const srcSampler = computed(() => String(snap.value?.upSampler || snap.value?.sampler || ''))
const srcScheduler = computed(() => String(snap.value?.upScheduler || snap.value?.scheduler || ''))
const srcPrompt = computed(() => String(snap.value?.finalPrompt || snap.value?.rawPrompt || source.value?.prompt || ''))
const secondDenoise = computed(() => Math.max(0.2, Math.round(Number(form.denoise) * 0.72 * 1000) / 1000))

/* ---------------- 运行进度：当前任务、提交排队、逐 step 读数 ---------------- */
type TrackTask = {
  id: number; name?: string; status?: string; error?: string | null
  batch_id?: number; snapshot?: string; creation_source?: string
}
const trackedId = ref<number | null>(null)
const tracked = ref<TrackTask | null>(null)
const currentTask = ref<TrackTask | null>(null)
let trackTimer: number | undefined
let trackWasActive = false
function terminalStatus(s: unknown) {
  return ['completed', 'failed', 'interrupted', 'cancelled', 'save_failed', 'recovery_required'].includes(String(s || ''))
}
function isHiresTask(t: TrackTask | null = null) {
  if (!t) return false
  try { if (JSON.parse(t.creation_source || '{}')?.origin === 'hires') return true } catch { /* 不是 JSON 时回退名称 */ }
  return String(t.name || '').startsWith('后置二采')
}
async function fetchTask(id: number): Promise<TrackTask | null> {
  try { return (await api.taskDetail(id)).task as unknown as TrackTask } catch { return null }
}
function stopTrackTimer() {
  if (trackTimer) { clearInterval(trackTimer); trackTimer = undefined }
}
async function pollTracked() {
  const id = trackedId.value
  if (!id) { tracked.value = null; stopTrackTimer(); return }
  const t = await fetchTask(id)
  if (trackedId.value !== id) return
  if (t) tracked.value = t
  if (S.stat.current === id) {
    trackWasActive = true
    const cur = await fetchTask(id)
    if (trackedId.value === id && cur && S.stat.current === id) tracked.value = cur
  }
  const st = String(tracked.value?.status || '')
  if (terminalStatus(st)) {
    stopTrackTimer()
    if (trackWasActive) {
      trackWasActive = false
      void refresh().catch(() => {})
      if (st === 'completed') {
        say(`二采完成 · 任务 #${id}`)
        if (tracked.value?.batch_id === sourceBatch.value) void loadSources()
      } else if (st === 'failed' || st === 'save_failed') {
        say(`二采失败 · 任务 #${id}${tracked.value?.error ? '：' + tracked.value.error : ''}`)
      }
    }
  }
}
function track(id: number) {
  trackedId.value = id
  tracked.value = null
  trackWasActive = false
  stopTrackTimer()
  void pollTracked()
  trackTimer = window.setInterval(() => { void pollTracked() }, 2000)
}
watch(() => S.stat.current, async (id, _, onCleanup) => {
  let alive = true
  onCleanup(() => { alive = false })
  currentTask.value = null
  if (!id) return
  const t = await fetchTask(id)
  if (alive && S.stat.current === id) currentTask.value = t
}, { immediate: true })

const statLive = computed(() => ['running', 'paused', 'draining', 'stopping'].includes(String(S.stat.mode || '')))
const activeTask = computed<TrackTask | null>(() => {
  if (!statLive.value || !S.stat.current) return null
  const cur = currentTask.value && currentTask.value.id === S.stat.current ? currentTask.value : null
  if (trackedId.value === S.stat.current) {
    if (cur) return cur
    if (tracked.value?.id === trackedId.value) return tracked.value
    return { id: trackedId.value, name: '后置二采' }
  }
  // 自己刚提交的任务还在排队时，先展示排队；否则展示其它正在跑的二采任务
  if (trackedId.value && tracked.value && !terminalStatus(tracked.value.status)) return null
  return cur && isHiresTask(cur) ? cur : null
})
const queuedTracked = computed(() => {
  if (!trackedId.value) return null
  if (statLive.value && S.stat.current === trackedId.value) return null
  const t = tracked.value
  if (!t || terminalStatus(t.status)) return null
  return t
})
const activeGraph = computed<Record<string, any>>(() => {
  try { return JSON.parse(activeTask.value?.snapshot || '{}').workflow || {} } catch { return {} }
})
const progressMatch = computed(() => !!(S.stat.prompt_id && P.pid === S.stat.prompt_id))
const stepTotal = computed(() => progressMatch.value && P.total > 0 ? P.total : 0)
const stepValue = computed(() => stepTotal.value ? Math.min(P.step, stepTotal.value) : 0)
const stepPct = computed<number | null>(() => stepTotal.value ? Math.round(stepValue.value / stepTotal.value * 100) : null)
const activeClass = computed(() => String(activeGraph.value[P.node]?.class_type || ''))
const stageText = computed(() => {
  const ct = activeClass.value
  const step = stepTotal.value ? `采样 ${stepValue.value}/${stepTotal.value}` : ''
  if (ct === 'KSampler' || ct.startsWith('KSampler')) return step ? `采样中 ${stepValue.value}/${stepTotal.value}` : '采样准备中'
  if (ct.includes('Encode')) return step ? `潜空间编码（采样已 ${stepValue.value}/${stepTotal.value}）` : '潜空间编码'
  if (ct.includes('Decode')) return 'VAE 解码'
  if (ct.includes('Scale')) return '图像缩放 / 放大'
  if (ct === 'SaveImage') return '保存文件'
  if (ct) return `${ct}${step ? ' · ' + step : ''}`
  return step || '加载模型 / 准备中…'
})

function align8(v: number) { return Math.max(8, Math.round(v / 8) * 8) }
const planned = computed(() => {
  const s = source.value
  if (!s?.w || !s?.h) return null
  let w = Number(s.w), h = Number(s.h)
  const targets: { w: number; h: number }[] = []
  for (let i = 0; i < Number(form.rounds); i++) {
    const nw = align8(w * Number(form.scale))
    const nh = align8(nw * h / w)
    targets.push({ w: nw, h: nh })
    w = nw; h = nh
  }
  return { targets, out: targets[targets.length - 1] }
})
const tooLarge = computed(() => !!planned.value && Math.max(planned.value.out.w, planned.value.out.h) > 4096)
const bigOut = computed(() => {
  const o = planned.value?.out
  return !!o && (Math.max(o.w, o.h) > 2880 || o.w * o.h > 4200000)
})
const safeSample = computed(() => {
  const o = planned.value?.out
  if (!o || !o.w || !o.h) return null
  const scale = Math.min(1, 2880 / Math.max(o.w, o.h), Math.sqrt(3800000 / (o.w * o.h)))
  if (scale >= 0.999) return null
  const a8 = (v: number) => Math.max(64, Math.floor(v / 8) * 8)
  return { w: a8(o.w * scale), h: a8(o.h * scale) }
})
const effectiveSafe = computed(() => bigOut.value && form.large === 'safe' && !!safeSample.value)
const bigOutFull = computed(() => bigOut.value && form.large === 'full')
watch(effectiveSafe, safe => { if (safe && form.rounds > 1) form.rounds = 1 })

async function loadSources() {
  const batch = sourceBatch.value
  if (!batch) { rows.value = []; return }
  loading.value = true
  listError.value = ''
  try {
    const res = await api.images(batch, { limit: 50 })
    if (batch !== sourceBatch.value) return
    rows.value = res.items
  } catch (e: any) {
    listError.value = e?.message || '读取作品失败'
    rows.value = []
  } finally {
    if (batch === sourceBatch.value) loading.value = false
  }
}

function thumbOf(id: number) { return `/api/thumb?id=${id}&w=240` }

function pickSource(row: ImageRow) {
  if (source.value?.id === row.id) return
  source.value = row
  notice.value = null
  const s = (() => { try { return JSON.parse(row.snapshot || '{}') } catch { return {} } })()
  form.scale = 1.35
  form.rounds = 1
  const den = Number(s?.upDen)
  form.denoise = Number.isFinite(den) && den >= 0.2 && den <= 0.6 ? Math.round(den * 100) / 100 : 0.42
  form.steps = ''
  form.cfg = ''
  form.sampler = ''
  form.scheduler = ''
  form.seedMode = 'keep'
  form.seed = ''
  form.mode = 'latent'
  form.large = 'safe'
  const ownBatch = row.batch_id && S.batches.some(b => b.id === row.batch_id && !b.archived)
  form.batch = ownBatch ? Number(row.batch_id) : (S.batch || row.batch_id || 0)
}

async function submit() {
  if (!source.value || busy.value) return
  if (tooLarge.value) { notice.value = { kind: 'err', text: '预计输出超过 4096px，请调小倍率或轮次' }; return }
  const payload: any = {
    scale: Number(form.scale), rounds: Number(form.rounds), denoise: Number(form.denoise),
    mode: form.mode, large: form.large, seedMode: form.seedMode, batch: Number(form.batch) || undefined,
  }
  if (String(form.steps).trim() !== '') {
    const v = Number(form.steps)
    if (!Number.isInteger(v) || v < 4 || v > 40) { notice.value = { kind: 'err', text: '步数需为 4–40 的整数，留空沿用原图' }; return }
    payload.steps = v
  }
  if (String(form.cfg).trim() !== '') {
    const v = Number(form.cfg)
    if (!Number.isFinite(v) || v < 0 || v > 30) { notice.value = { kind: 'err', text: 'CFG 需为 0–30，留空沿用原图' }; return }
    payload.cfg = v
  }
  if (form.sampler.trim()) payload.sampler = form.sampler.trim()
  if (form.scheduler.trim()) payload.scheduler = form.scheduler.trim()
  if (form.seedMode === 'fixed') {
    const v = Number(String(form.seed).trim())
    if (String(form.seed).trim() === '' || !Number.isInteger(v) || v < 0) {
      notice.value = { kind: 'err', text: '固定种子需为非负整数' }; return
    }
    payload.seed = v
  }
  busy.value = true
  notice.value = null
  try {
    const r = await api.hires(source.value.id, payload)
    const tid = r.tasks[0] || r.existing[0]
    const existed = !r.tasks.length
    let runMsg = ''
    if (!existed) {
      try {
        const run = await api.run(r.batch, [tid], 'append')
        if (!run.ok) runMsg = `（未能自动开始：${run.error || '队列未就绪'}）`
      } catch (e: any) { runMsg = `（未能自动开始：${e?.message || '队列未就绪'}）` }
    }
    if (tid) track(tid)
    notice.value = {
      kind: 'ok', task: tid, batch: r.batch, size: r.size,
      text: `${existed ? `相同参数的任务 #${tid} 已存在` : `已提交 · 任务 #${tid}`}`
        + ` · ${r.size[0]}×${r.size[1]}${runMsg}`,
    }
    say(existed ? `任务 #${tid} 已存在` : `后置二采已提交 · ${r.size[0]}×${r.size[1]}`)
    void refresh().catch(() => {})
  } catch (e: any) {
    notice.value = { kind: 'err', text: e?.message || '提交失败' }
  } finally {
    busy.value = false
  }
}

function gotoQueue() {
  if (notice.value?.batch) openBatchTasks(notice.value.batch, 'all')
  else S.ws = 'queue'
}
function gotoGallery() {
  if (notice.value?.batch) S.galleryBatch = notice.value.batch
  S.ws = 'gallery'
}

onUnmounted(() => { stopTrackTimer() })

onMounted(() => {
  if (!sourceBatch.value) sourceBatch.value = S.batch || batchOptions.value[0]?.id || 0
  if (!batchOptions.value.some(b => b.id === sourceBatch.value) && batchOptions.value.length) {
    sourceBatch.value = batchOptions.value[0].id
  }
  void loadSources()
  watch(sourceBatch, (value, old) => {
    if (value === old) return
    if (source.value && source.value.batch_id !== value) source.value = null
    void loadSources()
  })
})
</script>

<template>
  <section class="hs">
    <header class="hsbar">
      <h1 class="ttl">二采放大</h1>
      <span class="hint">对已完成作品做后置二采：放大后重新采样，不重跑首采、不改提示词。</span>
      <div class="grow"></div>
      <label class="mono dim">源图批次</label>
      <select v-model.number="sourceBatch" class="batchsel" aria-label="源图批次">
        <option v-for="b in batchOptions" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <button class="ghost tiny" :disabled="loading || !sourceBatch" @click="loadSources">刷新</button>
    </header>

    <div class="hsbody">
      <aside class="sources" aria-label="选择源图">
        <div class="sh"><b>作品</b><span class="mono dim" title="按最新生成排序，只列出最近 50 张">最近 {{ rows.length }} 张</span></div>
        <div v-if="listError" class="listmsg" role="alert">{{ listError }} <button class="ghost tiny" @click="loadSources">重试</button></div>
        <div v-else-if="loading && !rows.length" class="listmsg">读取中…</div>
        <div v-else-if="!rows.length" class="listmsg">当前批次还没有作品</div>
        <div class="thumbs scroll">
          <button v-for="im in rows" :key="im.id" class="thumb" :class="{ on: source?.id === im.id }" :title="`作品 #${im.id} · ${im.w}×${im.h}`"
                  :style="{ aspectRatio: `${im.w || 16} / ${im.h || 9}` }"
                  :aria-label="`选择作品 ${im.id}`" :aria-pressed="source?.id === im.id" @click="pickSource(im)">
            <img :src="thumbOf(im.id)" loading="lazy" alt="" />
            <span class="mono">{{ im.id }}</span>
          </button>
        </div>
      </aside>

      <main class="center">
        <div class="preview">
          <template v-if="source">
            <img :src="`/api/full?id=${source.id}`" alt="源图预览" draggable="false" />
            <div class="chips">
              <span class="chip mono">#{{ source.id }} · {{ source.w }}×{{ source.h }}</span>
              <span v-if="planned" class="chip mono out">→ {{ planned.out.w }}×{{ planned.out.h }}</span>
              <span class="chip mono">×{{ form.scale }} · {{ form.rounds }} 轮</span>
              <span v-if="effectiveSafe" class="chip out">安全放大</span>
            </div>
          </template>
          <div v-else class="empty">
            <Icon n="expand" :s="30" />
            <b>从左侧选择一张成品开始二采</b>
            <span class="hint">成品图 → 放大 → 重新采样；原图保留，结果是一张新作品。</span>
          </div>
        </div>
        <div v-if="source" class="srcmeta">
          <span class="chip mono">原图 upSteps {{ srcSteps || '—' }}</span>
          <span class="chip mono">upCfg {{ srcCfg || '—' }}</span>
          <span class="chip mono">{{ srcSampler || '—' }} / {{ srcScheduler || '—' }}</span>
          <span class="hint prompt" :title="srcPrompt">提示词沿用：{{ srcPrompt }}</span>
        </div>
      </main>

      <aside class="params" aria-label="二采参数">
        <div class="pbody scroll">
          <div v-if="source" class="srcinfo">
            <b>作品 #{{ source.id }}</b>
            <span class="mono">{{ source.w }} × {{ source.h }}<template v-if="planned"> → {{ planned.out.w }} × {{ planned.out.h }}</template></span>
            <small class="hint">后置二采会在成品图上重新编码一次，建议重绘强度 ≥ 0.3，避免细节被固化。</small>
          </div>
          <div v-else class="srcinfo empty-info">尚未选择源图</div>

          <div class="grid2">
            <label class="field">每轮倍率
              <select v-model.number="form.scale" :disabled="!source">
                <option :value="1.25">×1.25</option>
                <option :value="1.35">×1.35</option>
                <option :value="1.5">×1.5</option>
                <option :value="1.75">×1.75</option>
                <option :value="2">×2.0</option>
              </select>
            </label>
            <label class="field">轮次
              <select v-model.number="form.rounds" :disabled="!source">
                <option :value="1">1 轮（推荐）</option>
                <option :value="2" :disabled="effectiveSafe">2 轮（更慢）</option>
              </select>
            </label>
          </div>

          <label class="field">首轮重绘强度 <span class="mono val">{{ Number(form.denoise).toFixed(2) }}</span>
            <input v-model.number="form.denoise" type="range" min="0.2" max="0.6" step="0.01" aria-label="首轮重绘强度" :disabled="!source" />
            <small class="hint">0.40–0.50 细节最稳；低于 0.30 容易发糊、起噪点。二轮自动用 {{ secondDenoise.toFixed(2) }}。</small>
          </label>

          <div class="estimate" :class="{ warn: tooLarge }">
            <span>预计输出</span>
            <b class="mono">{{ planned ? `${planned.out.w} × ${planned.out.h}` : '—' }}</b>
            <small v-if="tooLarge" class="hint">超过 4096px，请调小倍率或轮次</small>
            <template v-else-if="planned">
              <small class="hint">{{ planned.targets.map(t => `${t.w}×${t.h}`).join(' → ') }}</small>
              <small v-if="bigOutFull" class="hint warnline">原尺寸重采样：8G 显存下整幅采样容易发糊、起噪点；建议用「安全分辨率放大」。</small>
              <small v-else-if="effectiveSafe" class="hint warnline">输出偏大：先按安全分辨率 {{ safeSample?.w }}×{{ safeSample?.h }} 重采样，再 Lanczos 放大到目标；干净无噪点，细节略软（固定 1 轮）。</small>
            </template>
          </div>

          <button class="advtoggle" :aria-expanded="showAdv" @click="showAdv = !showAdv">{{ showAdv ? '收起高级选项' : '高级选项（步数、CFG、采样器、种子、模式）' }}</button>

          <template v-if="showAdv">
            <div class="grid2">
              <label class="field">步数
                <input v-model="form.steps" type="number" min="4" max="40" step="1" :disabled="!source"
                       :placeholder="srcSteps ? `沿用 ${srcSteps}` : '沿用原图'" />
              </label>
              <label class="field">CFG
                <input v-model="form.cfg" type="number" min="0" max="30" step="0.1" :disabled="!source"
                       :placeholder="srcCfg ? `沿用 ${srcCfg}` : '沿用原图'" />
              </label>
            </div>
            <div class="grid2">
              <label class="field">采样器
                <input v-model="form.sampler" type="text" :disabled="!source" :placeholder="srcSampler || '沿用原图'" />
              </label>
              <label class="field">调度器
                <input v-model="form.scheduler" type="text" :disabled="!source" :placeholder="srcScheduler || '沿用原图'" />
              </label>
            </div>
            <label class="field">大图处理
              <select v-model="form.large" :disabled="!source">
                <option value="safe">安全分辨率放大（推荐）</option>
                <option value="full">原尺寸重采样（快，易糊）</option>
              </select>
            </label>
            <div class="grid2">
              <label class="field">放大模式
                <select v-model="form.mode" :disabled="!source">
                  <option value="latent">latent（推荐）</option>
                  <option value="pixel">像素放大</option>
                </select>
              </label>
              <div class="field">种子
                <div class="row">
                  <button class="ghost tiny" :class="{ on: form.seedMode === 'keep' }" :aria-pressed="form.seedMode === 'keep'" @click="form.seedMode = 'keep'">沿用</button>
                  <button class="ghost tiny" :class="{ on: form.seedMode === 'new' }" :aria-pressed="form.seedMode === 'new'" @click="form.seedMode = 'new'">随机</button>
                  <button class="ghost tiny" :class="{ on: form.seedMode === 'fixed' }" :aria-pressed="form.seedMode === 'fixed'" @click="form.seedMode = 'fixed'">固定</button>
                  <input v-model="form.seed" class="seedin" type="number" min="0" step="1" placeholder="种子" :disabled="form.seedMode !== 'fixed'" />
                </div>
              </div>
            </div>
          </template>

          <label class="field">目标批次（二采结果存放处）
            <select v-model.number="form.batch" :disabled="!source">
              <option v-for="b in targetBatches" :key="b.id" :value="b.id">{{ b.name }}</option>
            </select>
          </label>
        </div>

        <div class="pfoot">
          <div v-if="activeTask || queuedTracked" class="liveprog" role="status" aria-live="polite">
            <div class="lp-head">
              <span class="lp-dot" aria-hidden="true"></span>
              <b>{{ queuedTracked ? '排队中' : '正在生成' }}</b>
              <span class="mono lp-id">#{{ (activeTask || queuedTracked)?.id }}</span>
              <span v-if="activeTask && !queuedTracked" class="lp-name">{{ activeTask.name }}</span>
            </div>
            <div class="lp-bar" :class="{ indet: !queuedTracked && stepPct === null }" role="progressbar"
                 :aria-valuenow="stepPct ?? undefined" aria-valuemin="0" aria-valuemax="100">
              <i v-if="queuedTracked || stepPct === null"></i><i v-else :style="{ width: stepPct + '%' }"></i>
            </div>
            <div class="lp-foot mono">
              <template v-if="queuedTracked">
                <span>{{ S.stat.current ? `前方 #${S.stat.current} 正在生成，轮到后自动开始` : '等待调度…' }}</span>
              </template>
              <template v-else>
                <span>{{ stageText }}</span>
                <span class="lp-num">{{ stepPct !== null ? stepPct + '% · ' : '' }}{{ S.stat.elapsed }}s</span>
              </template>
            </div>
          </div>
          <div v-if="notice" class="notice" :class="notice.kind" role="status">
            <span>{{ notice.text }}</span>
            <div class="row">
              <button v-if="notice.kind === 'ok'" class="ghost tiny" @click="gotoQueue">去任务中心</button>
              <button v-if="notice.kind === 'ok'" class="ghost tiny" @click="gotoGallery">去作品画廊</button>
            </div>
          </div>
          <button class="primary submit" :disabled="!source || busy || tooLarge" @click="submit">
            {{ busy ? '提交中…' : '开始二采' }}
          </button>
          <p class="hint foot-hint">后置二采：成品图再编码 → 放大 → 重采样；大尺寸先按安全分辨率出图，再 Lanczos 放大到目标，干净无噪点。模型、LoRA、提示词沿用原图。</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.hs{grid-column:2;grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas);font-size:var(--fs-body)}
.hsbar{display:flex;align-items:center;gap:var(--sp3);padding:var(--sp2) var(--sp3);background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:none;min-width:0}
.hsbar .ttl{margin:0;font-size:var(--fs-section);font-weight:600;color:var(--text-primary);white-space:nowrap}
.hsbar .hint{font-size:var(--fs-card);color:var(--text-secondary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsbar .grow{flex:1}
.batchsel{width:170px;flex:none}
.hsbar button{flex:none;white-space:nowrap}
.hsbody{flex:1;min-height:0;display:grid;grid-template-columns:clamp(150px,11vw,200px) minmax(0,1fr) clamp(286px,21vw,330px)}

.sources{display:flex;flex-direction:column;min-height:0;min-width:0;background:var(--bg-surface);border-right:1px solid var(--border-subtle)}
.sh{display:flex;align-items:center;justify-content:space-between;padding:var(--sp2) var(--sp3);font-size:var(--fs-card);
  color:var(--text-secondary);border-bottom:1px solid var(--border-subtle);flex:none}
.listmsg{padding:var(--sp4) var(--sp3);color:var(--text-secondary);font-size:var(--fs-card);display:flex;flex-wrap:wrap;gap:var(--sp2);align-items:center}
.thumbs{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:var(--sp2);align-items:stretch;padding:var(--sp2)}
.thumb{position:relative;display:block;flex:none;width:100%;height:auto;aspect-ratio:16/9;padding:0;border:1px solid var(--border-subtle);
  background:var(--bg-app);border-radius:var(--r-sm);overflow:hidden;cursor:pointer;min-width:0;line-height:0}
.thumb img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
.thumb span{position:absolute;left:4px;bottom:4px;font-size:var(--fs-hint);padding:0 4px;border-radius:2px;background:#000000b0;color:#fff}
.thumb:hover{border-color:var(--border-selected)}
.thumb.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}

.center{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.preview{position:relative;flex:1;min-height:0;display:flex;align-items:center;justify-content:center;padding:14px;overflow:hidden}
.preview img{max-width:100%;max-height:100%;display:block;box-shadow:0 0 0 1px var(--border-subtle);-webkit-user-drag:none}
.preview .chips{position:absolute;left:18px;bottom:18px;display:flex;gap:var(--sp1);flex-wrap:wrap}
.chip{padding:1px 6px;border:1px solid var(--border-subtle);border-radius:3px;color:var(--text-secondary);
  background:color-mix(in srgb, var(--bg-surface) 78%, transparent);white-space:nowrap;font-size:var(--fs-hint)}
.chip.out{color:var(--text-primary);border-color:var(--border-selected)}
.empty{display:flex;flex-direction:column;align-items:center;gap:var(--sp2);color:var(--text-group);text-align:center;padding:var(--sp6)}
.empty b{color:var(--text-secondary);font-size:var(--fs-section);font-weight:600}
.srcmeta{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap;padding:var(--sp2) var(--sp3);flex:none;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);min-width:0}
.srcmeta .prompt{color:var(--text-group);font-size:var(--fs-hint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:42ch}

.params{display:flex;flex-direction:column;min-height:0;overflow:hidden;
  background:var(--bg-surface);border-left:1px solid var(--border-subtle);min-width:0}
.pbody{flex:1;min-height:0;overflow:auto;padding:var(--sp3);display:flex;flex-direction:column;gap:var(--sp3)}
.pfoot{flex:none;padding:var(--sp2) var(--sp3) var(--sp3);border-top:1px solid var(--border-subtle);background:var(--bg-surface);
  display:flex;flex-direction:column;gap:var(--sp2)}
.srcinfo{display:flex;flex-direction:column;gap:2px;padding:var(--sp2);background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm)}
.srcinfo b{font-weight:600;color:var(--text-primary);font-size:var(--fs-card)}
.srcinfo .mono{font-size:var(--fs-hint);color:var(--text-secondary)}
.srcinfo .hint{font-size:var(--fs-hint);color:var(--text-group);overflow-wrap:anywhere;line-height:1.45}
.srcinfo.empty-info{color:var(--text-group)}
.field{display:flex;flex-direction:column;gap:4px;font-size:var(--fs-label);color:var(--text-secondary);min-width:0}
.field input,.field select{width:100%;min-width:0}
.field .hint{font-size:var(--fs-hint);color:var(--text-group);line-height:1.45}
.field .val{color:var(--text-primary);font-size:var(--fs-hint);margin-left:6px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp2)}
.row{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap}
.row .on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.seedin{width:96px;flex:1 1 72px;min-width:0}
.advtoggle{align-self:flex-start;background:transparent;border:0;box-shadow:none;color:var(--text-secondary);
  padding:0;height:auto;font-size:var(--fs-card);text-decoration:underline;text-underline-offset:2px}
.advtoggle:hover{color:var(--text-primary);background:transparent}
.estimate{display:grid;grid-template-columns:auto 1fr;gap:2px var(--sp2);align-items:baseline;padding:var(--sp2);
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);background:var(--bg-app);font-size:var(--fs-card);color:var(--text-secondary)}
.estimate b{color:var(--text-primary);font-weight:600}
.estimate .hint{grid-column:1/-1;font-size:var(--fs-hint);color:var(--text-group)}
.estimate .hint.warnline{color:var(--warning)}
.estimate.warn{border-color:var(--danger)}
.estimate.warn b{color:var(--danger)}
.liveprog{display:flex;flex-direction:column;gap:6px;padding:8px;border:1px solid var(--border-subtle);
  border-radius:var(--r-sm);background:var(--bg-app);min-width:0}
.lp-head{display:flex;align-items:center;gap:6px;min-width:0;font-size:var(--fs-card);color:var(--text-primary)}
.lp-head b{font-weight:600;flex:none}
.lp-dot{width:6px;height:6px;border-radius:50%;background:var(--accent);flex:none;animation:lpd 1.6s ease-in-out infinite}
.lp-id{flex:none;font-size:var(--fs-hint);color:var(--text-secondary)}
.lp-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-group);font-size:var(--fs-hint)}
.lp-bar{position:relative;height:4px;border-radius:2px;background:var(--bg-input);overflow:hidden}
.lp-bar i{display:block;height:100%;background:var(--accent);transition:width .25s var(--ease)}
.lp-bar.indet i{position:absolute;top:0;left:0;width:35%;animation:lpindet 1.25s ease-in-out infinite}
.lp-foot{display:flex;justify-content:space-between;gap:8px;min-width:0;font-size:var(--fs-hint);color:var(--text-secondary)}
.lp-foot>span:first-child{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lp-num{flex:none;color:var(--text-primary)}
@keyframes lpindet{0%{left:-35%}100%{left:100%}}
@keyframes lpd{0%,100%{opacity:1}50%{opacity:.35}}
.notice{display:flex;flex-direction:column;gap:var(--sp1);padding:var(--sp2);border-radius:var(--r-sm);font-size:var(--fs-card);
  border:1px solid var(--border-default);background:var(--bg-app);color:var(--text-secondary);overflow-wrap:anywhere}
.notice.ok{border-left:2px solid var(--accent);color:var(--text-primary)}
.notice.err{border-left:2px solid var(--danger);color:var(--danger)}
.submit{width:100%;height:calc(36px * var(--ui-scale));font-size:var(--fs-body);font-weight:600;flex:none}
.foot-hint{font-size:var(--fs-hint);color:var(--text-group);line-height:1.5;margin:0}
@media(max-height:700px){.hsbar .hint{display:none}}
</style>
