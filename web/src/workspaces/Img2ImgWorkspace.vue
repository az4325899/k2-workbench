<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import Icon from '../components/Icon.vue'
import ImageDropArea from '../components/ImageDropArea.vue'
import Img2ImgLoras from '../components/Img2ImgLoras.vue'
import { api, ApiError, type ImageRow, type Img2ImgLora, type Settings } from '../api'
import { S, openBatchTasks, refresh, say } from '../stores/useApp'

const busy = computed(() => S.img2imgBusy)
const batches = computed(() => S.batches.filter(b => !b.archived))
const batch = ref(batches.value.find(b => b.id === S.batch)?.id || batches.value[0]?.id || 0)
const settings = ref<Settings>()
const globalDisabled = ref<string[]>([])
const loras = ref<Img2ImgLora>({ lora_mode: 'inherit' })
const loraError = ref('')
const scopeError = ref('')
const reload = ref(0)
let disposed = false
watch(() => S.batch, id => {
  if (!busy.value && batches.value.some(b => b.id === id)) batch.value = id
})
watch([batch, reload], async ([id], _, cleanup) => {
  let stale = false
  cleanup(() => { stale = true })
  settings.value = undefined
  scopeError.value = ''
  if (!id) return
  try {
    const result = await api.scope(id, [])
    if (!stale) {
      settings.value = result.effective
      globalDisabled.value = result.global?.loraDisabled ?? S.settings.loraDisabled ?? []
    }
  } catch (e) {
    if (!stale) scopeError.value = '读取批次设置失败：' + (e as Error).message
  }
}, { immediate: true })

const gallery = ref<ImageRow[]>([])
const galleryBatch = ref(0)
const search = ref('')
const listBusy = ref(false)
const listError = ref('')
const hasMore = ref(false)
let listRequest: AbortController | undefined
async function loadGallery(more = false) {
  listRequest?.abort()
  const controller = new AbortController()
  listRequest = controller
  listBusy.value = true
  listError.value = ''
  if (!more) gallery.value = []
  try {
    const result = await api.images(galleryBatch.value, {
      scope: galleryBatch.value ? 'batch' : 'all', compact: 1, q: search.value.trim(),
      offset: gallery.value.length, limit: 48,
    }, controller.signal)
    if (controller.signal.aborted) return
    const seen = new Set(gallery.value.map(row => row.id))
    gallery.value.push(...result.items.filter(row => !seen.has(row.id)))
    hasMore.value = !!result.has_more && !!result.items.length
  } catch (e) {
    if (!controller.signal.aborted) listError.value = (e as Error).message
  } finally {
    if (!controller.signal.aborted) listBusy.value = false
  }
}
watch([galleryBatch, search], (_, previous, cleanup) => {
  listRequest?.abort()
  listBusy.value = true
  const timer = window.setTimeout(() => void loadGallery(), previous[0] !== galleryBatch.value ? 0 : 260)
  cleanup(() => window.clearTimeout(timer))
})

type Source = { input: File | number; name: string; url: string; w: number; h: number }
const source = shallowRef<Source>()
const picker = ref<HTMLInputElement>()
const dragging = ref(false)
const reading = ref(false)
const sourceError = ref('')
const error = ref('')
const receipt = ref<{ batch: number; text: string; warning?: string }>()
let version = 0
let candidate: HTMLImageElement | undefined
let localUrl: string | undefined
function clearSource() {
  ++version
  if (candidate) {
    candidate.onload = candidate.onerror = null
    candidate.removeAttribute('src')
    candidate = undefined
  }
  if (localUrl) URL.revokeObjectURL(localUrl)
  localUrl = undefined
  source.value = undefined
  reading.value = false
  sourceError.value = error.value = ''
  receipt.value = undefined
}
async function choose(input: File | number) {
  if (busy.value) return
  clearSource()
  const request = version
  reading.value = true
  try {
    if (typeof input !== 'number') {
      if (input.size > 24 * 1024 ** 2) throw new Error('图片超过 24 MiB，请选择较小的文件。')
      const data = new Uint8Array(await input.slice(0, 12).arrayBuffer())
      if (version !== request) return
      const header = String.fromCharCode(...data)
      if (!header.startsWith('\x89PNG\r\n\x1a\n') && !header.startsWith('\xff\xd8\xff') &&
          !(header.startsWith('RIFF') && header.slice(8) === 'WEBP')) throw new Error('请选择 PNG、JPEG 或 WebP 图片。')
      localUrl = URL.createObjectURL(input)
    }
    const url = typeof input === 'number' ? '/api/full?id=' + input : localUrl!
    const image = new Image()
    candidate = image
    image.onload = () => {
      if (version !== request) return
      const w = image.naturalWidth, h = image.naturalHeight
      if (Math.min(w,h) < 64 || Math.max(w,h) > 8192 || w * h > 32000000) {
        clearSource()
        sourceError.value = '图片短边至少 64 px，长边最多 8192 px，总像素不超过 3200 万。'
        return
      }
      source.value = { input, url, w, h, name: typeof input === 'number' ? '画廊作品 #' + input : input.name || '粘贴的图片' }
      candidate = undefined
      reading.value = false
    }
    image.onerror = () => {
      if (version !== request) return
      clearSource()
      sourceError.value = '无法读取图片，请检查原图是否存在或文件是否完整。'
    }
    image.src = url
  } catch (e) {
    if (version !== request) return
    clearSource()
    sourceError.value = (e as Error).message
  }
}
function upload(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void choose(file)
}
function onDrop(event: DragEvent) {
  dragging.value = false
  const file = event.dataTransfer?.files[0]
  if (file && !busy.value) void choose(file)
}
function onPaste(event: ClipboardEvent) {
  if (event.defaultPrevented || busy.value || document.querySelector('dialog[open], [role=dialog], .vw')) return
  const image = Array.from(event.clipboardData?.files || []).find(f => f.type.startsWith('image/'))
  if (!image) return
  event.preventDefault()
  void choose(image)
}
onMounted(() => {
  window.addEventListener('paste', onPaste)
  void loadGallery()
  const id = S.img2imgTarget
  S.img2imgTarget = 0
  if (id) void choose(id)
})
onUnmounted(() => {
  disposed = true
  window.removeEventListener('paste', onPaste)
  listRequest?.abort()
  clearSource()
})

const prompt = ref('')
const negative = ref('')
const strength = ref(0.4)
const count = ref<number | ''>(1)
const seedMode = ref('random')
const seed = ref('')
const edge = ref(0)
const output = computed(() => {
  if (!source.value) return
  const { w, h } = source.value
  const longest = Math.max(w,h)
  const scale = (edge.value || Math.min(longest, 2048)) / longest
  return [Math.round(w * scale / 16) * 16, Math.round(h * scale / 16) * 16] as const
})
const invalid = computed(() => {
  if (!batch.value || !batches.value.some(b => b.id === batch.value)) return '请选择未归档的目标批次'
  if (!settings.value) return scopeError.value || '正在读取批次设置…'
  if (loraError.value) return loraError.value
  if (!source.value) return reading.value ? '读取图片中…' : '请选择一张源图'
  if (output.value && Math.min(...output.value) < 64) return '输出短边小于 64 px，请选择更大长边或更换源图'
  if (!prompt.value.trim()) return '请填写正向提示词'
  if (!count.value || !Number.isInteger(count.value) || count.value < 1 || count.value > 8) return '张数须为 1–8 的整数'
  if (seedMode.value === 'fixed' && (!/^\d+$/.test(seed.value.trim()) || Number(seed.value) > Number.MAX_SAFE_INTEGER - (count.value - 1)))
    return '请输入非负整数种子，最后一张不超过 9007199254740991'
  return ''
})

async function submit(start: boolean) {
  if (busy.value || invalid.value || !source.value || !count.value) return
  const target = batch.value, amount = count.value
  S.img2imgBusy = true
  error.value = ''
  receipt.value = undefined
  try {
    const result = await api.img2img(source.value.input, {
      batch: target, prompt: prompt.value.trim(),
      negative: settings.value?.disableNeg || Number(settings.value?.cfg) <= 1.01 ? undefined : negative.value.trim() || undefined,
      strength: strength.value, edge: edge.value, count: amount, ...loras.value,
      seed: seedMode.value === 'fixed' ? Number(seed.value) : undefined,
    })
    // 空编号列表不能交给 /run，否则会误派发批次中其他任务。
    if (!result.ok || result.batch !== target || !Array.isArray(result.tasks) || result.tasks.length !== amount ||
        new Set(result.tasks).size !== amount || result.tasks.some(id => !Number.isSafeInteger(id) || id < 1)) {
      throw new Error('未收到完整的新任务编号。未派发，请先在任务中心核对。')
    }
    let warning = ''
    if (start) {
      try {
        const run = await api.run(target, result.tasks, 'append')
        if (!run.ok) warning = run.error || '队列暂未启动'
      } catch (e) { warning = (e as Error).message }
    }
    const text = (start && !warning ? '已派发' : '已加入队列') + ' · ' + result.size.join(' × ') +
      ' · #' + result.tasks.join('、#')
    receipt.value = { batch: target, text, warning: warning && '没有自动开始，请到任务中心运行，不要重复提交。' + warning }
    if (disposed) say('图生图 · ' + text)
    void refresh()
  } catch (e) {
    error.value = e instanceof ApiError && [404, 405].includes(e.status)
      ? '当前后端未找到图生图接口或源作品，请检查工作台版本与原图。' : (e as Error).message
    if (disposed) say('图生图 · ' + error.value)
  } finally { S.img2imgBusy = false }
}
</script>

<template>
  <section class="img2img" aria-label="图生图工作区" :class="{ dragging }"
           @drop.prevent.stop="onDrop" @dragover.prevent.stop="dragging = !busy && !!$event.dataTransfer?.types.includes('Files')"
           @dragleave.self="dragging = false">
    <header>
      <h1>图生图</h1>
      <span class="dim">用整张图作为起点，按提示词重新创作。原图不变。</span>
      <input ref="picker" type="file" hidden aria-label="上传源图" accept="image/png,image/jpeg,image/webp" @change="upload" />
      <button class="upload" :disabled="busy" @click="picker?.click()">
        <Icon n="upload" />{{ source ? '更换图片' : '上传图片' }}
      </button>
    </header>
    <aside class="gallery" aria-label="画廊选图">
      <b>从画廊选择</b>
      <select v-model.number="galleryBatch" aria-label="源图批次">
        <option :value="0">全部批次</option>
        <option v-for="b in S.batches" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <input v-model="search" type="search" placeholder="搜索作品编号、文件名" aria-label="搜索源图" />
      <div class="thumbs scroll">
        <button v-for="im in gallery" :key="im.id" class="thumb" :aria-label="'选择作品 ' + im.id"
                :aria-pressed="source?.input === im.id" :disabled="busy" @click="choose(im.id)"
                :title="'#' + im.id + ' · ' + im.w + '×' + im.h">
          <img :src="'/api/thumb?id=' + im.id + '&w=240'" loading="lazy" alt="" draggable="false" />
          <span class="mono">#{{ im.id }}</span>
        </button>
        <div v-if="listError" class="warn" role="alert">{{ listError }} <button class="tiny ghost" @click="loadGallery()">重试</button></div>
        <span v-else-if="listBusy" class="dim">读取中…</span>
        <span v-else-if="!gallery.length" class="dim">未找到作品</span>
        <button v-else-if="hasMore" class="tiny ghost" @click="loadGallery(true)">加载更多</button>
      </div>
    </aside>

    <main class="canvas">
      <div class="preview">
        <img v-if="source" :src="source.url" alt="图生图源图预览" draggable="false" />
        <div v-else-if="reading" role="status">正在读取源图…</div>
        <ImageDropArea v-else :disabled="busy" @click="picker?.click()" />
      </div>
      <div v-if="sourceError" class="issue warn" role="alert">{{ sourceError }}</div>
      <div v-if="source" class="source">
        <b :title="source.name">{{ source.name }}</b>
        <span class="mono">{{ source.w }} × {{ source.h }}</span>
        <button class="ghost tiny" :disabled="busy" @click="clearSource">移除</button>
      </div>
      <div v-if="dragging" class="drag-cover">松开以使用这张图片</div>
    </main>

    <aside class="controls" aria-label="图生图参数">
      <div class="fields scroll" :inert="busy">
        <label>目标批次
          <select v-model.number="batch" aria-label="目标批次">
            <option v-if="!batches.length" :value="0">暂无可用批次</option>
            <option v-for="b in batches" :key="b.id" :value="b.id">{{ b.name }}</option>
          </select>
        </label>
        <div v-if="settings" class="summary">
          <b :title="settings.unet">{{ settings.unet || '未设置模型' }}</b>
          <span>{{ settings.steps }} 步 · CFG {{ settings.cfg }} · {{ settings.sampler }} / {{ settings.scheduler }}</span>
          <span>{{ settings.stripMetadata ? '配方混淆已开启' : '保留生成参数' }}</span>
          <span v-if="settings.pre || settings.post" :title="[settings.pre, settings.post].filter(Boolean).join(' … ')">
            批次前后缀：{{ settings.pre || '' }} … {{ settings.post || '' }}
          </span>
        </div>
        <button v-else-if="scopeError" class="ghost tiny" @click="reload++">重新读取批次设置</button>
        <Img2ImgLoras v-model="loras" :settings="settings" :global-disabled="globalDisabled"
                      @invalid="loraError = $event" @update:model-value="error = ''" />
        <label>正向提示词
          <textarea v-model="prompt" rows="4" aria-label="正向提示词" placeholder="描述希望生成的画面、风格和需要保留的细节" />
        </label>
        <span v-if="settings?.disableNeg" class="dim">批次已关闭反向提示词。</span>
        <span v-else-if="settings && Number(settings.cfg) <= 1.01" class="dim">当前 CFG 采用零条件，不使用反向提示词。</span>
        <label v-else>反向提示词
          <textarea v-model="negative" rows="2" aria-label="反向提示词" placeholder="可选，留空沿用批次设置" />
        </label>
        <label>
          <span>重绘强度 <output class="mono">{{ strength.toFixed(2) }}</output></span>
          <input v-model.number="strength" type="range" min="0.05" max="1" step="0.01" aria-label="重绘强度" />
          <span class="ends dim"><span>保留原图</span><span>自由重绘</span></span>
        </label>
        <div class="two">
          <label>输出长边
            <select v-model.number="edge" aria-label="输出长边">
              <option :value="0">按原尺寸</option>
              <option v-for="n in [768,1024,1280,1536,1920,2048]" :key="n" :value="n">{{ n }} px</option>
            </select>
          </label>
          <label>生成张数
            <input v-model.number="count" type="number" min="1" max="8" step="1" aria-label="生成张数" />
          </label>
        </div>
        <span class="dim">等比直出，长边最多 2048 px，宽高按 16 对齐。</span>
        <div class="two">
          <label>种子模式
            <select v-model="seedMode" aria-label="种子模式">
              <option value="random">随机</option>
              <option value="fixed">固定</option>
            </select>
          </label>
          <label v-if="seedMode === 'fixed'">起始种子
            <input v-model="seed" type="text" inputmode="numeric" aria-label="固定种子" placeholder="可填 0" />
          </label>
        </div>
        <span v-if="seedMode === 'fixed' && Number(count) > 1" class="dim">首张使用输入值，后续每张递增 1。</span>
      </div>
      <footer class="scroll">
        <div class="estimate">预计输出 <b class="mono">{{ output?.join(' × ') || '—' }}</b></div>
        <div v-if="receipt" class="result" role="status">
          <span>{{ receipt.text }}</span>
          <span v-if="receipt.warning" class="warn">{{ receipt.warning }}</span>
          <button class="tiny" @click="openBatchTasks(receipt.batch)">查看任务</button>
        </div>
        <span v-if="error" role="alert" class="warn">{{ error }}</span>
        <span v-else-if="invalid" class="dim">{{ invalid }}</span>
        <span v-else class="dim">仅本次直出，不改写批次和 LoRA 组。</span>
        <div class="submit">
          <button :disabled="busy || !!invalid" @click="$event.detail < 2 && submit(false)">仅加入队列</button>
          <button class="primary" :disabled="busy || !!invalid" @click="$event.detail < 2 && submit(true)">
            {{ busy ? '正在提交…' : '生成 ' + (count || 1) + ' 张' }}
          </button>
        </div>
      </footer>
    </aside>
  </section>
</template>

<style scoped>
.img2img{grid-area:2/2;display:grid;min-width:0;min-height:0;
  grid-template-columns:clamp(170px,15vw,250px) minmax(0,1fr) clamp(308px,24vw,380px);
  grid-template-rows:auto minmax(0,1fr);background:var(--bg-surface);color:var(--text-secondary);font-size:var(--fs-label)}
header,.source,.estimate,.submit,.ends{display:flex;align-items:center;gap:var(--sp2)}
header{grid-column:1/-1;padding:var(--sp2) var(--sp3);border-bottom:1px solid var(--border-subtle)}
h1,b{font-weight:600;color:var(--text-primary)}
h1{margin:0;font-size:var(--fs-section);white-space:nowrap}
.upload{margin-left:auto;flex:none}
.dim,.summary,.result,.warn{font-size:var(--fs-hint);line-height:1.5;overflow-wrap:anywhere}
.dim{color:var(--text-group)}
.warn{color:var(--warning)}
.gallery,.controls,.canvas,.fields,footer,label,.summary,.result{display:flex;flex-direction:column;min-width:0;min-height:0}
.gallery{padding:var(--sp3) var(--sp2);gap:var(--sp2);border-right:1px solid var(--border-subtle)}
.gallery>b{padding:0 var(--sp1)}
.thumbs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));align-content:start;
  gap:var(--sp1);min-height:0;overflow:auto;padding-right:2px}
.thumbs>:not(.thumb){grid-column:1/-1;text-align:center}
.thumb{position:relative;aspect-ratio:1/1;height:auto;padding:0;overflow:hidden;background:var(--bg-canvas)}
.thumb img{width:100%;height:100%;object-fit:cover}
.thumb span{position:absolute;left:3px;bottom:3px;border-radius:3px;background:#000b;color:white;padding:2px 4px;font-size:var(--fs-hint)}
.thumb[aria-pressed=true]{border-color:var(--accent);outline:1px solid var(--accent);outline-offset:-2px}
.canvas{position:relative;background:var(--bg-canvas)}
.preview{display:flex;align-items:center;justify-content:center;min-width:0;min-height:0;flex:1;padding:var(--sp3)}
.preview img{max-width:100%;max-height:100%;object-fit:contain}
.drag-cover{border:1px dashed var(--border-selected);border-radius:var(--r-md);background:var(--bg-app);
  display:flex;align-items:center;justify-content:center;flex-direction:column;gap:var(--sp3);padding:var(--sp4);text-align:center}
.drag-cover{position:absolute;inset:var(--sp3);background:color-mix(in srgb,var(--bg-app) 91%,transparent);
  border-color:var(--accent);pointer-events:none;color:var(--text-primary)}
.issue{margin:var(--sp2) auto}
.source{border-top:1px solid var(--border-subtle);padding:var(--sp2) var(--sp3);background:var(--bg-surface)}
.source b,.summary>*{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.source span{margin-left:auto;white-space:nowrap}
.controls{border-left:1px solid var(--border-subtle)}
.fields,footer{padding:var(--sp3);overflow:auto;gap:var(--sp3)}
.fields{flex:1}
.fields>*{flex-shrink:0}
label,.summary,.result{gap:var(--sp1)}
label select,label input,textarea{min-width:0;width:100%}
textarea{padding:var(--sp2);resize:vertical;font-family:var(--sans)}
.summary,.result{border:1px solid var(--border-subtle);border-radius:var(--r-sm);background:var(--bg-elevated);padding:var(--sp2)}
.summary b{font-size:var(--fs-card)}
input[type=range]{accent-color:var(--accent);margin:0;cursor:pointer}
output{float:right;color:var(--text-primary)}
.ends,.estimate{justify-content:space-between}
.two{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp2)}
footer{border-top:1px solid var(--border-subtle);max-height:46%;gap:var(--sp2);flex:none}
footer>*{flex:none}
.result{border-left:2px solid var(--accent)}
.result button{align-self:flex-start}
.submit button{height:calc(36px * var(--ui-scale))}
.submit .primary{flex:1}
@media(max-width:1050px){.img2img{grid-template-columns:150px minmax(0,1fr) 294px}.thumbs{grid-template-columns:1fr}}
@media(max-width:850px){.img2img{grid-template-columns:minmax(0,1fr) minmax(256px,47%);grid-template-rows:auto minmax(0,1fr) auto}
  .controls{grid-area:2/2/4/3}.gallery{grid-area:3/1;display:grid;grid-template-columns:1fr 1fr;gap:4px;padding:6px}
  .gallery b,header .dim{display:none}.thumbs{grid-column:1/-1;display:flex;overflow:auto}
  .thumb{flex:none;width:72px;height:72px}.source{flex-wrap:wrap}}
</style>
