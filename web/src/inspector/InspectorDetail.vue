<script setup lang="ts">
import { aiModel, aiName, hiresModel, paintZones, colorSummary } from '../upscale'
// 作品详情：完整提示词 + 实际参数 + 二次创作动作（只读历史，改动生成新任务）
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say, sayReview, refresh, revealWork, openHires, openImg2Img, loadLoraPresets } from '../stores/useApp'
import { api, imageFilename, type ImageFile, type LoraPresetItem, type ReviewFolder, type ReviewMark } from '../api'
import PromptModal from '../components/PromptModal.vue'

const props = defineProps<{ embedded?: boolean; reviewFolder?: ReviewFolder; presetFilter?: number }>()
const emit = defineEmits<{ review: [image: ReviewMark]; locate: [id: number]; renamed: [image: ImageFile] }>()
const reviewing = ref(false)
const savingPreset = ref(false)
const d = ref<any>(null)
const showRaw = ref(false)
const msg = ref('')
const showPrompt = ref(false)
const editLoras = ref(false)
const draftLoras = ref<any[]>([])
const newSeed = ref<number | null>(null)
const filename = computed(() => imageFilename(d.value?.image?.path))
const extension = computed(() => filename.value.match(/\.[^.]+$/)?.[0] || '')
const stem = computed(() => filename.value.slice(0, filename.value.length - extension.value.length))
const editingName = ref(false)
const savingName = ref(false)
const nameInput = ref<HTMLInputElement | null>(null)
const nameDraft = ref('')
const nameError = ref('')

async function editName() {
  nameDraft.value = stem.value
  nameError.value = ''
  editingName.value = true
  await nextTick()
  nameInput.value?.select()
}
function cancelName() {
  if (!savingName.value) editingName.value = false
}
async function saveName() {
  const id = d.value?.image?.id
  if (savingName.value || !editingName.value || !id || id !== S.detailId) return
  if (!nameDraft.value.trim()) { nameError.value = '请输入文件名'; return }
  if (nameDraft.value === stem.value) return cancelName()
  const revision = request
  savingName.value = true
  nameError.value = ''
  try {
    const { image } = await api.renameImage(id, nameDraft.value, filename.value)
    if (revision === request && d.value?.image?.id === image.id) {
      Object.assign(d.value.image, image)
      editingName.value = false
    }
    const cached = S.images.find(im => im.id === image.id)
    if (cached) Object.assign(cached, image)
    emit('renamed', image)
    say('原图已改名：' + imageFilename(image.path))
  } catch (e: any) {
    if (revision === request) nameError.value = e.message || '改名失败'
    else say('原图改名失败：' + e.message)
  } finally {
    if (revision === request) savingName.value = false
  }
}
function nameKey(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  if (e.key === 'Enter') { e.preventDefault(); void saveName() }
  if (e.key === 'Escape') { e.preventDefault(); cancelName() }
}

function openPrompt() { showPrompt.value = true }
function startEditLoras() {
  draftLoras.value = loras.value.map((l: any) => ({ ...l, clipWeight: l.clipWeight ?? 0 }))
  editLoras.value = true
}
async function regenWithLoras() {
  if (draftLoras.value.some(l => !Number.isFinite(l.weight) || l.weight < 0 || l.weight > 3 ||
      !Number.isFinite(l.clipWeight) || l.clipWeight < -1 || l.clipWeight > 3)) return say('模型权重范围 0–3，CLIP 权重范围 −1–3')
  try {
    const r = await api.regenWith(S.detailId, S.batch, draftLoras.value, typeof newSeed.value === 'number' ? newSeed.value : undefined)
    say(`已按调整后的 LoRA 创建任务 #${r.task}`)
    editLoras.value = false
    await refresh()
  } catch (e: any) { say('创建失败：' + e.message) }
}

let request = 0
const reading = ref(false)
async function load() {
  const revision = ++request
  const id = S.detailId
  editingName.value = savingName.value = false
  nameError.value = ''
  d.value = null
  lineage.value = []
  sourceError.value = ''
  tracing.value = false
  msg.value = ''
  showPrompt.value = editLoras.value = showRaw.value = false
  draftLoras.value = []
  newSeed.value = null
  reading.value = !!id
  if (!id) return
  try {
    const result = await api.imageDetail(id)
    if (request === revision && S.detailId === id) d.value = result
  } catch (e: any) {
    if (request === revision) msg.value = '读取失败：' + e.message
  } finally {
    if (request === revision) reading.value = false
  }
}
onMounted(() => {
  void load()
  if (!props.embedded) void loadLoraPresets()
})
watch(() => S.detailId, load)

const p = computed(() => d.value?.prompts || {})
const pr = computed(() => d.value?.params || {})
const loras = computed(() => (d.value?.loras || []) as LoraPresetItem[])
// 依据作品实际挂载匹配，不能把当前创作批次的预设当作这张图的来源。
const presetLabel = computed(() => {
  const rows = loras.value
  if (!rows.length) return
  const path = (name: string) => String(name || '').trim().replaceAll('\\', '/')
  const members = new Map(rows.map(l => [path(l.name), l]))
  const sameWeight = (a: LoraPresetItem, b: LoraPresetItem) =>
    Number(a.weight ?? 1) === Number(b.weight ?? 1) && Number(a.clipWeight ?? 0) === Number(b.clipWeight ?? 0)
  const candidates = S.loraPresets.filter(g => g.items?.length === rows.length && g.items.every((it, i) =>
    path(it.name) === path(rows[i]!.name) && sameWeight(it, rows[i]!)))
  // 与画廊分组筛选一致：改过权重或顺序仍可识别相同成员，但不冒充精确匹配。
  const exact = candidates.length > 0
  if (!exact && members.size === rows.length) {
    const groups = S.loraPresets.filter(g => g.items?.length === rows.length &&
      new Set(g.items.map(it => path(it.name))).size === rows.length &&
      g.items.every(it => members.has(path(it.name))))
    const weighted = groups.filter(g => g.items.every(it => sameWeight(it, members.get(path(it.name))!)))
    candidates.push(...(weighted.length ? weighted : groups))
  }
  const selected = candidates.find(g => g.id === props.presetFilter)
  const name = selected?.name || candidates.map(g => g.name).join(' / ')
  if (!name) return
  return { name, exact, title: exact ? name : name + ' · 成员相同，权重或顺序以本图为准' }
})
/** 直出或没有放大时，快照里的二段参数并未参与执行 */
const postAi = computed(() => hiresModel(d.value?.hires?.scaleMode))
const paint = computed(() => postAi.value === 'localpaint' ? d.value?.hires?.paint : null)
const paintTexts = computed(() => {
  const graph = d.value?.workflow || {}
  const mapped = new Map<string, string>()
  for (const zone of paint.value?.regions || []) {
    const node = graph[zone.samplerNode]?.inputs?.positive?.[0]
    const text = graph[node]?.inputs?.text
    if (text) mapped.set(paintZones[zone.kind] || '局部', text)
  }
  return [...mapped.entries()]
})
function zoneName(node: string) {
  const kind = paint.value?.regions?.find((r: any) => String(r.samplerNode) === String(node))?.kind
  return paintZones[kind] || '局部'
}
const colors = computed(() => colorSummary(d.value))
const nativeScale = computed(() => d.value?.hires?.nativeScale || pr.value.kandinsky?.nativeScale)
const singlePass = computed(() => {
  const s = pr.value || {}
  return !aiModel(s.upMode) && (String(s.upMode || '') === 'direct' || Number(s.up || 1) <= 1)
})
const neg = computed(() => p.value.finalNegative ?? p.value.negative ?? '')
const lineage = ref<{id: number; label: string}[]>([])
const tracing = ref(false)
const sourceError = ref('')
function locate(id: number) {
  if (props.embedded) emit('locate', id)
  else { S.galleryFocus = id; S.ws = 'gallery' }
}
async function traceSources() {
  if (tracing.value) return
  if (lineage.value.length || sourceError.value) {
    lineage.value = []
    sourceError.value = ''
    return
  }
  const revision = request
  const seen = new Set([S.detailId])
  let id = Number(d.value?.sourceImageId)
  tracing.value = true
  try {
    while (id && revision === request) {
      if (seen.has(id)) { sourceError.value = '历史记录存在循环，已停止追溯'; break }
      if (seen.size > 8) { sourceError.value = '打开上一级作品可以继续追溯'; break }
      seen.add(id)
      const source = await api.imageDetail(id)
      if (revision !== request) return
      const kind = source.hires ? aiName(source.hires.scaleMode) || '二采' : source.inpaint ? '局部重绘' : source.refine ? '精修' : source.img2img ? '图生图' : '作品'
      lineage.value.push({ id, label: `${kind} #${id} · ${source.image.w}×${source.image.h}` })
      id = Number(source.sourceImageId)
    }
  } catch (e: any) {
    if (revision === request) sourceError.value = `源图 #${id} 暂不可用 · ${e.message}`
  } finally { if (revision === request) tracing.value = false }
}
const star = computed(() => d.value?.image?.rating || 0)

async function copy(text: string, label: string) {
  try { await navigator.clipboard.writeText(text || ''); say(`已复制${label}`) } catch { say('复制失败（浏览器限制）') }
}
function allParams() {
  const x = { ...pr.value, loras: loras.value, seed: d.value?.image?.seed,
              size: [d.value?.image?.w, d.value?.image?.h], samplingStages: d.value?.samplingStages,
              sourceImageId: d.value?.sourceImageId, hires: d.value?.hires,
              inpaint: d.value?.inpaint, refine: d.value?.refine, img2img: d.value?.img2img }
  copy(JSON.stringify(x, null, 2), '全部参数')
}
/** 完整冻结快照（含实际提交给 ComfyUI 的工作流），按需单张取，不随列表下发 */
async function fullSnapshot() {
  const id = d.value?.image?.id
  if (!id || id !== S.detailId) return
  try {
    const { snapshot } = await api.imageSnapshot(id)
    const pretty = JSON.stringify(JSON.parse(snapshot), null, 2)
    await copy(pretty, `完整生成快照（${Object.keys(JSON.parse(snapshot).workflow || {}).length} 个节点）`)
  } catch (e: any) { say('读取完整快照失败：' + e.message) }
}
async function regen(same: boolean) {
  try {
    const r = await api.regen(S.detailId, same ? 'same' : 'new', S.batch)
    say(same ? `已创建同参同 Seed 任务 #${r.task}` : `已创建换 Seed 任务 #${r.task}（seed ${r.seed}）`)
    await refresh()
  } catch (e: any) { say('创建失败：' + e.message) }
}
async function review(patch: { rating?: number; fav?: boolean }, message: string) {
  if (reviewing.value || d.value?.image?.id !== S.detailId) return
  reviewing.value = true
  try {
    const { image, archive } = await api.rate(S.detailId, patch)
    if (!image) throw new Error('作品不存在')
    if (d.value?.image?.id === image.id) Object.assign(d.value.image, image)
    emit('review', image)
    sayReview(message, archive)
    await refresh()
  } catch (e: any) { say('更新作品标记失败：' + e.message) }
  finally { reviewing.value = false }
}
function rate(n: number) {
  return review({ rating: n }, n ? `已评为 ${n} 星` : '已清除评分')
}
function toggleFav() {
  const next = !d.value?.image?.fav
  return review({ fav: next }, next ? '已收藏作品' : '已取消收藏')
}
async function openFile(original = false) {
  if (!d.value?.image) return
  try { await revealWork(d.value.image, original ? undefined : props.reviewFolder) }
  catch (e: any) { say('打开失败：' + e.message) }
}
function exportWf() {
  const blob = new Blob([JSON.stringify(d.value?.workflow || {}, null, 2)], { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob); a.download = `workflow_${S.detailId}.json`; a.click()
  URL.revokeObjectURL(a.href)
}
async function savePreset(kind: 'lora' | 'full') {
  const imageId = d.value?.image?.id
  if (savingPreset.value || !imageId || imageId !== S.detailId) return
  const items = loras.value.map(l => ({ name: l.name, weight: l.weight, clipWeight: l.clipWeight ?? 0 }))
  if (!items.length && kind === 'lora') return say('该作品没有 LoRA 组合')
  savingPreset.value = true
  try {
    if (kind === 'lora') {
      const name = `作品${imageId} LoRA组合`
      const { items: presets } = await api.loraPresets()
      const same = presets.find(preset => (preset.imageId === imageId || preset.name === name)
        && preset.items?.length === items.length
        && items.every((item, i) => preset.items[i]!.name === item.name
          && preset.items[i]!.weight === (item.weight ?? 1) && preset.items[i]!.clipWeight === item.clipWeight))
      if (!same) await api.loraPresetSave({ name, items, imageId })
      void loadLoraPresets()
      say(`「${same?.name || name}」可在「LoRA 挂载管理 → 预设组」中应用`)
    } else {
      await api.saveCombo(`作品${imageId} 完整配置`, items, { ...pr.value }, 'full')
      say('已保存完整生成配置为预设')
    }
  } catch (error) { say('保存失败：' + (error as Error).message) }
  finally { savingPreset.value = false }
}
function editPromptWith(t0: string) {
  const t = prompt('编辑提示词后生成新任务', t0)
  if (!t) return
  createFromPrompt(t).catch(e => say('创建失败：' + e.message))
}
async function createFromPrompt(t: string) {
  const r = await api.importText(S.batch, `001 · 二次创作_${S.detailId}\n建议比例：${pr.value.ratio || '2:3'}
POSITIVE PROMPT
${t}
NEGATIVE PROMPT
${neg.value}`)
  say(`已在当前批次按现有参数创建 ${r.added} 个任务`)
  await refresh()
}
</script>

<template>
  <div class="dt scroll">
    <div class="hd">
      <b class="mono">作品 #{{ S.detailId }}</b>
      <span class="mono dim">{{ d?.image?.w }}×{{ d?.image?.h }}<template v-if="d?.image?.seed != null"> · S:{{ d.image.seed }}</template></span>
      <div class="grow"></div>
      <button class="ghost tiny" :class="{ on: d?.image?.fav }" :title="d?.image?.fav ? '取消收藏' : '收藏'"
              :aria-pressed="!!d?.image?.fav" :disabled="reviewing || !d" @click="toggleFav">
        <Icon n="heart" :s="13" />
      </button>
    </div>

    <div v-if="msg" class="warn mono">{{ msg }}</div>

    <template v-if="d">
      <div v-if="filename" class="file-row">
        <template v-if="editingName">
          <div class="file-edit">
            <input ref="nameInput" v-model="nameDraft" aria-label="原图文件名" autocomplete="off"
                   :maxlength="255 - extension.length" :disabled="savingName" @input="nameError = ''" @keydown.stop="nameKey" />
            <span class="mono dim">{{ extension }}</span>
            <button class="primary tiny" :disabled="savingName" @click="saveName">{{ savingName ? '保存中' : '保存' }}</button>
            <button class="ghost tiny" :disabled="savingName" @click="cancelName">取消</button>
          </div>
          <div v-if="nameError" role="alert" class="file-error">{{ nameError }}</div>
          <div v-else class="dim">保存会重命名文件夹里的原图，扩展名不变。</div>
        </template>
        <button v-else class="ghost file-name" :title="filename + ' · 点击修改原图文件名'"
                aria-label="重命名原图文件" @click="editName">
          <span>{{ filename }}</span><Icon n="edit" :s="14" />
        </button>
        <div v-if="d.stripMetadata === true" class="privacy-note"
             title="工作台输出的 PNG 不含工作流、LoRA 和提示词。详情来自本机画廊，不要分享 ComfyUI 缓存。">
          配方已混淆 · 本机画廊可复用
        </div>
      </div>
      <!-- 星级 -->
      <div class="stars">
        <button v-for="n in 5" :key="n" class="ghost star" :class="{ on: n <= star }" :aria-label="`${n} 星`"
                :disabled="reviewing" @click="rate(n)">★</button>
        <button class="ghost tiny" :disabled="reviewing" @click="rate(0)">清除</button>
        <span class="mono dim">数字键 1–5 评分，0 清除</span>
      </div>

      <!-- 最终提示词（默认展开）；原始/前后缀/触发词可展开 -->
      <section>
        <div class="grp">
          {{ paint ? '源图提示词（分区参考）' : postAi ? '源图提示词（放大时不使用）' : '最终生效提示词' }}
          <span v-if="d.disableNeg && !postAi" class="tagwarn" title="该任务主动禁用了反向条件，未使用通用/系统默认负面">反向已禁用</span>
          <div class="grow"></div>
          <button class="ghost tiny" @click="openPrompt">大窗口</button>
          <button class="ghost tiny" @click="copy(p.final, '最终提示词')">复制</button>
        </div>
        <div class="prompt mono">{{ p.final || '未记录' }}</div>

        <details v-if="paintTexts.length" class="negative">
          <summary>实际精绘提示词 · {{ paintTexts.length }} 类</summary>
          <div v-for="[label,text] in paintTexts" :key="label">
            <b>{{ label }}</b> <button class="ghost tiny" @click="copy(text, label + '提示词')">复制</button>
            <div class="prompt mono">{{ text }}</div>
          </div>
        </details>
        <details v-if="!postAi" class="negative">
          <summary>反向提示词 · {{ d.samplingStages?.some((s: any) => s.negativeMode === 'text') ? '接入文本' :
            d.samplingStages?.length && d.samplingStages.every((s: any) => ['zero', 'seedvr2'].includes(s.negativeMode)) ? '零条件' : '未确认' }}</summary>
          <div class="prompt mono">{{ neg || '无' }}</div>
          <button class="ghost tiny" @click="copy(neg, '反向提示词')">复制反向</button>
        </details>
        <button v-if="!postAi" class="ghost tiny more" @click="showRaw = !showRaw">{{ showRaw ? '收起组成' : '查看原始提示词与组成' }}</button>
        <div v-if="showRaw" class="compose">
          <div class="row"><span class="k">原始提示词</span>
            <div class="v mono">{{ p.raw || '未记录' }}<button class="ghost tiny" @click="copy(p.raw, '原始提示词')">复制</button></div></div>
          <div class="row"><span class="k">统一前缀</span><div class="v mono">{{ p.prefix || '—' }}</div></div>
          <div class="row"><span class="k">统一后缀</span><div class="v mono">{{ p.suffix || '—' }}</div></div>
          <div class="row"><span class="k">LoRA 触发词</span><div class="v mono">{{ p.trigger || '—' }}</div></div>
          <div class="row"><span class="k">原始反向</span>
            <div class="v mono">{{ p.negative || '—' }}<button class="ghost tiny" @click="copy(p.negative, '反向提示词')">复制</button></div></div>
        </div>
      </section>

      <!-- LoRA 实际组合 -->
      <section>
        <div class="grp lora-heading">
          <span>实际 LoRA（按挂载顺序）</span>
          <span v-if="presetLabel" class="preset-name" :title="presetLabel.title"
                :aria-label="'LoRA 预设组：' + presetLabel.name">{{ presetLabel.exact ? '' : '≈ ' }}{{ presetLabel.name }}</span>
          <span v-else-if="loras.length" class="preset-name dim">未匹配预设</span>
        </div>
        <div v-if="loras.length" class="loras">
          <div v-for="(l, i) in loras" :key="l.name + i" class="lrow2">
            <span class="mono idx">{{ i + 1 }}</span>
            <span class="nm">{{ S.notes[l.name]?.zh || l.name }}</span>
            <span class="mono w">M {{ l.weight }}</span>
            <span class="mono w dim">C {{ l.clipWeight ?? 0 }}</span>
          </div>
        </div>
        <div v-else class="dim mono">未使用 LoRA</div>

        <button v-if="loras.length" class="ghost tiny more" @click="startEditLoras">调整 LoRA 权重后生成</button>
        <div v-if="editLoras" class="ledit">
          <div v-for="(l, i) in draftLoras" :key="l.name + i" class="lweights">
            <span class="nm">{{ l.name.replace('.safetensors', '') }}</span>
            <label v-for="axis in ['weight','clipWeight']" :key="axis" class="lerow">
              {{ axis === 'weight' ? '模型' : 'CLIP' }}
              <input type="range" :min="axis === 'weight' ? 0 : -1" max="3" step="0.01" v-model.number="l[axis]" />
              <input class="mono w" type="number" :min="axis === 'weight' ? 0 : -1" max="3" step="0.01" v-model.number="l[axis]" />
            </label>
          </div>
          <div class="lerow">
            <span class="nm">Seed（留空=新随机）</span>
            <input class="mono w" type="number" v-model.number="newSeed" />
          </div>
          <div class="acts">
            <button class="primary" @click="regenWithLoras">按此生成</button>
            <button class="ghost" @click="editLoras = false">取消</button>
          </div>
        </div>
      </section>

      <!-- 核心参数 -->
      <section>
        <div class="grp">生成参数
          <span v-if="postAi">{{ aiName(postAi) }} 放大</span><span v-else-if="d.hires">后置二采</span><span v-else-if="d.img2img">图生图</span><span v-else-if="d.inpaint">局部重绘</span><span v-else-if="d.refine">精修</span>
        </div>
        <div v-if="d.sourceImageId" class="source">
          <div class="acts">
            <button @click="locate(d.sourceImageId)">源图 #{{ d.sourceImageId }}</button>
            <button class="ghost" :disabled="tracing" @click="traceSources">{{ tracing ? '正在读取…' : lineage.length || sourceError ? '收起来源' : '追溯来源' }}</button>
          </div>
          <button v-for="(item, i) in lineage" :key="item.id" class="ghost tiny" @click="locate(item.id)">{{ i+1 }} · {{ item.label }}</button>
          <div v-if="sourceError" class="warn small">{{ sourceError }}</div>
          <div v-if="d.hires?.sourceParams?.steps" class="dim">源图 {{ d.hires.sourceParams.sampler }} / {{ d.hires.sourceParams.scheduler }} · {{ d.hires.sourceParams.steps }} 步 · CFG {{ d.hires.sourceParams.cfg }}</div>
        </div>
        <div class="grid">
          <span>模型</span><b class="mono">{{ pr.unet || '未记录' }}</b>
          <template v-if="postAi !== 'kandinsky'">
            <span>Seed</span><b class="mono">{{ d.image.seed ?? '未记录' }}</b>
            <span>采样</span><b class="mono">{{ pr.sampler || '—' }} / {{ pr.scheduler || '—' }}</b>
            <span>Steps / CFG</span><b class="mono">{{ pr.steps ?? '—' }} / {{ pr.cfg ?? '—' }}</b>
            <template v-if="paint">
              <span>本地精绘</span><b>{{ paint.strength }}% · {{ paint.regions?.length }} 区 · {{ paint.faces }} 张脸</b>
              <span>小波校色</span><b>{{ paint.color }}% · {{ paint.protect ? '保护背景' : '含场景' }}</b>
              <template v-if="paint.microSchema">
                <span>虹膜微距</span><b>{{ paint.micro }}% · {{ paint.microApplied ? paint.microApplied + ' 只眼睛' : '未检测到清晰虹膜' }}</b>
              </template>
            </template>
            <template v-else><span>denoise</span><b class="mono">{{ pr.denoise ?? '—' }}</b></template>
          </template>
          <span>基础尺寸</span><b class="mono">{{ pr.bw ?? '—' }}×{{ pr.bh ?? '—' }} · {{ pr.ratio || '—' }}</b>
          <template v-if="d.hires">
            <span>放大路径</span>
            <b v-if="postAi">{{ aiName(postAi) }} ×{{ d.hires.scale }}{{ postAi === 'seedvr2' ? ' · 1 步' : '' }}</b>
            <b v-else>{{ d.hires.scaleMode === 'pixel' ? '像素' : '潜空间' }} · {{ d.hires.rounds }} 轮{{ d.hires.safe ? ' · 安全模式' : '' }}</b>
            <template v-if="postAi !== 'kandinsky' && !paint">
              <span>采样尺寸</span><b>{{ d.hires.sample?.join('×') || '未记录' }}</b>
            </template>
            <span v-if="d.hires.safe">最终缩放</span><b v-if="d.hires.safe">Lanczos → {{ d.hires.w }}×{{ d.hires.h }}</b>
          </template>
          <template v-else-if="d.img2img">
            <span>参考图</span><b>{{ d.img2img.sourceImageId ? '#' + d.img2img.sourceImageId : '本地上传' }} · {{ d.img2img.fromW }}×{{ d.img2img.fromH }}</b>
            <span>重绘强度</span><b class="mono">{{ Math.round(d.img2img.strength * 100) }}%</b>
          </template>
          <template v-else-if="!d.inpaint && !d.refine">
          <span>放大</span>
          <b v-if="singlePass" class="mono">直出 · 单次采样</b>
          <b v-else-if="aiName(pr.upMode)" class="mono">{{ aiName(pr.upMode) }} ×{{ pr.up }}{{ pr.upMode === 'seedvr2' ? ' · 1 步' : '' }}</b>
          <b v-else class="mono">×{{ pr.up }} · 二段 {{ pr.upSteps ?? '—' }} 步 / den {{ pr.upDen ?? '—' }} / cfg {{ pr.upCfg ?? '—' }}</b>
          </template>
          <template v-if="colors">
            <span>色彩保持</span><b class="mono">{{ colors }}</b>
          </template>
          <template v-if="nativeScale">
            <span>原生放大</span><b class="mono">ImageSR Flash ×{{ nativeScale }} · 细节强度 4</b>
          </template>
          <span>输出</span><b class="mono">{{ d.image.w }}×{{ d.image.h }}</b>
          <span>耗时</span><b class="mono">{{ d.image.seconds ?? '—' }} s</b>
          <span>任务</span><b class="ell" :title="d.task?.name">#{{ d.image.task_id }} · {{ d.task?.name || '未记录' }}</b>
          <span>文件</span><b class="mono ell" :title="d.image.path">{{ d.image.path || '未记录' }}</b>
        </div>
        <div v-for="(stage,i) in d.samplingStages" :key="stage.node" class="stage-info">
          <strong v-if="paint">{{ zoneName(stage.node) }}精绘 · 第 {{ Number(i)+1 }} 区</strong>
          <strong v-else-if="stage.negativeMode === 'seedvr2'">SeedVR2 放大 · 固定条件</strong>
          <strong v-else>{{ d.hires ? '二采 ' + (Number(i)+1) : i === 0 ? '主采' : '二采 ' + i }} · 反向{{ stage.negativeMode === 'text' ? '文本' : stage.negativeMode === 'zero' ? '零条件' : '未确认' }}</strong>
          <div class="mono">{{ stage.sampler }} / {{ stage.scheduler }} · {{ stage.steps }} 步 · CFG {{ stage.cfg }} · 强度 {{ stage.denoise ?? '—' }} · Seed {{ stage.seed ?? '—' }}</div>
        </div>
        <div v-if="d.missing?.length" class="warn mono small">未记录字段：{{ d.missing.join('、') }}</div>
      </section>

      <!-- 二次创作 -->
      <section>
        <div class="grp">二次创作</div>
        <div class="acts">
          <button @click="copy(p.final, '最终提示词')">复制提示词</button>
          <button @click="allParams">复制全部参数</button>
          <button @click="fullSnapshot" title="包含冻结快照与实际提交给 ComfyUI 的工作流">复制完整快照</button>
          <template v-if="postAi !== 'kandinsky'">
            <button @click="regen(true)">同参同 Seed</button>
            <button class="primary" @click="regen(false)">同参换 Seed</button>
          </template>
        </div>
        <div class="acts" style="margin-top:6px">
          <button @click="openImg2Img(S.detailId)">送去图生图</button>
          <button @click="openHires([S.detailId])">图片放大</button>
          <button @click="editPromptWith(p.final || '')" title="在当前批次新建文生图任务">编辑提示词生成</button>
          <button v-if="!postAi" :disabled="savingPreset" @click="savePreset('lora')">存为 LoRA 组预设</button>
          <button v-if="!postAi" :disabled="savingPreset" @click="savePreset('full')">存为完整配置</button>
          <button @click="exportWf">导出工作流</button>
          <button @click="openFile()">打开文件位置</button>
          <button v-if="reviewFolder" @click="openFile(true)">打开原图位置</button>
        </div>
      </section>
    </template>

    <div v-else-if="reading" class="empty" role="status">正在读取作品信息…</div>
    <button v-else-if="msg" class="ghost" @click="load">重新读取</button>
    <div v-else class="empty">点击任意作品查看完整生成信息</div>

    <PromptModal v-if="showPrompt" :text="p.final || ''" :negative="neg"
                 title="完整提示词" @close="showPrompt = false"
                 @send="(t: string) => { showPrompt = false; editPromptWith(t) }" />
  </div>
</template>

<style scoped>
.dt{display:flex;flex-direction:column;min-height:0}
.hd{display:flex;align-items:center;gap:8px;padding:9px 12px;border-bottom:1px solid var(--border-subtle)}
.grow{flex:1}
.dim{color:var(--text-group)}
.tiny{padding:0 6px;font-size:var(--fs-10);line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.file-row{padding:5px 12px;border-bottom:1px solid var(--border-subtle);font-size:var(--fs-11);min-width:0}
.file-name,.file-edit{display:flex;align-items:center;gap:6px;width:100%;min-width:0}
.file-name{justify-content:space-between;text-align:left;background:transparent;border:0;box-shadow:none;
  padding:3px 0;min-height:22px;height:auto;line-height:1.45;font-size:var(--fs-12);color:var(--text-primary)}
.file-name span{min-width:0;white-space:normal;overflow-wrap:anywhere;user-select:text}
.file-name svg{flex:none;color:var(--text-group)}
.file-name:hover svg,.file-name:focus-visible svg{color:var(--accent)}
.file-edit{margin-bottom:4px}
.file-edit input{flex:1;min-width:0;height:26px;padding:0 6px;font-size:var(--fs-12)}
.file-edit button{white-space:nowrap;flex:none;height:24px}
.file-edit .primary{color:var(--accent);border-color:var(--accent)}
.file-error{color:var(--warning);overflow-wrap:anywhere}
.privacy-note{color:var(--success);line-height:1.6}
.stars{display:flex;align-items:center;gap:var(--sp1);padding:var(--sp2) var(--studio-gutter);
  border-bottom:1px solid var(--border-subtle);min-width:0}
.stars .tiny{flex:none;white-space:nowrap}
.stars .dim{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
  text-align:right;font-size:var(--fs-hint)}
.star{font-size:var(--fs-section);padding:0 3px;height:calc(28px * var(--ui-scale));min-width:calc(24px * var(--ui-scale));
  color:var(--text-group);background:transparent;border:0;flex:none}
.star.on{color:var(--accent)}
section{border-bottom:1px solid var(--border-subtle);padding:10px 12px}
.grp{display:flex;align-items:center;gap:6px;font-size:var(--fs-11);color:var(--text-group);
  letter-spacing:.06em;text-transform:uppercase;margin-bottom:6px}
.prompt{font-size:var(--fs-12);line-height:1.55;color:var(--text-primary);max-height:180px;overflow:auto;
  white-space:pre-wrap;word-break:break-word;background:var(--bg-input);border:1px solid var(--border-subtle);
  border-radius:var(--r-sm);padding:8px}
.more{margin-top:6px}
.compose{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.row{display:grid;grid-template-columns:84px 1fr;gap:6px;font-size:var(--fs-11)}
.k{color:var(--text-group)}
.v{color:var(--text-secondary);word-break:break-word}
.lora-heading{justify-content:space-between;white-space:nowrap}
.preset-name{min-width:0;overflow:hidden;text-overflow:ellipsis;letter-spacing:normal;text-transform:none;
  font-size:var(--fs-11-5);user-select:text}
.preset-name:not(.dim){font-weight:600;color:var(--accent)}
.loras{display:flex;flex-direction:column;gap:4px}
.lrow2{display:grid;grid-template-columns:16px 1fr auto auto;gap:8px;align-items:center;font-size:var(--fs-11-5)}
.idx{color:var(--text-group)}
.w{color:var(--text-primary)}
.grid{display:grid;grid-template-columns:76px 1fr;gap:4px 8px;font-size:var(--fs-11-5)}
.grid span{color:var(--text-group)}
.grid b{font-weight:500;color:var(--text-primary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.acts{display:flex;gap:6px;flex-wrap:wrap}
.acts button{font-size:var(--fs-11-5);padding:4px 8px}
.warn{color:var(--warning);padding:6px 12px}
.tagwarn{font-size:var(--fs-10-5);line-height:16px;padding:0 5px;border:1px solid rgba(214,180,119,.5);
  border-radius:3px;color:var(--warning);font-weight:500}
.small{font-size:var(--fs-10-5)}
.ledit{display:flex;flex-direction:column;gap:5px;margin-top:8px;padding:8px;background:var(--bg-input);border-radius:var(--r-sm)}
.lrow2 .nm,.lweights .nm{min-width:0;overflow-wrap:anywhere}
.lweights,.negative,.source,.stage-info{font-size:var(--fs-12);line-height:1.6;overflow-wrap:anywhere}
.negative,.stage-info{margin-top:8px}
.negative summary{cursor:pointer;color:var(--text-secondary)}
.source{display:grid;gap:5px;margin-bottom:8px}
.stage-info{padding:6px 8px;background:var(--bg-input);color:var(--text-secondary);border-radius:var(--r-sm)}
.stage-info strong{color:var(--text-primary);font-weight:500}
.lweights .lerow{grid-template-columns:40px minmax(0,1fr) 60px}
.lerow input{width:100%;min-width:0}
.lerow{display:grid;grid-template-columns:1fr minmax(84px,45%);gap:6px;align-items:center;font-size:var(--fs-11)}
.lerow .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary)}
.lerow .w{height:22px;font-size:var(--fs-11);padding:0 4px}
.empty{padding:30px 12px;text-align:center;color:var(--text-group);font-size:var(--fs-12)}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
</style>
