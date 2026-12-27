<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import UpscaleStatus from './UpscaleStatus.vue'
import { aiModel, aiName, upscaleModels, type UpscaleMode } from '../upscale'
import LoraPresetMembers from './LoraPresetMembers.vue'
import { S, refresh, say, sayAction, openBatchTasks } from '../stores/useApp'
import { api, loraPresetCover, type LoraPreset } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const open = ref(true)
const panelEl = ref<HTMLElement>()
function closeImport() {
  if (busy.value || presetSaving.value) return
  if (activePreset.value) { editingPresetId.value = undefined; return }
  S.drawer = ''
}
useDialogFocus(open, panelEl, closeImport)

const targetId = S.batch
const target = S.batches.find(b => b.id === targetId)
const targetName = target ? target.name || `批次 #${targetId}` : ''
const targetAvailable = computed(() => !!target && S.batches.some(b => b.id === targetId))
type ImportSettings = {
  prefix: string; suffix: string; replaceFrom: string; replaceTo: string; multiplicity: number
  loraPresetIds: number[]; negAll: string; onDuplicate: 'keep' | 'skip'; cfg?: number; steps?: number
  secondPass: boolean | null; secondPassMode?: 'latent' | UpscaleMode
  nativeEdge: number | null; outputEdge: number | null; ratioMode: string
}
const importSettingsKey = 'ks_lastImportSettings'
function readImportSettings(): Partial<ImportSettings> {
  try { return JSON.parse(localStorage.getItem(importSettingsKey) || '{}') || {} }
  catch { return {} }
}
// 未提交的内容只在当前标签页、当前批次恢复。成功导入或明确清空时移除。
const draftKey = `ks_import_draft_${targetId}`
function readDraft(): Partial<ImportSettings> & { text?: string } {
  try { return JSON.parse(sessionStorage.getItem(draftKey) || '{}') || {} } catch { return {} }
}
const restored = readDraft()
const saved = restored.text ? restored : readImportSettings()
const storedText = (value: unknown, fallback = '') => typeof value === 'string' ? value : fallback
const text = ref(storedText(restored.text))
const draftWarning = ref('')
function persistImport() {
  try {
    if (text.value.trim()) sessionStorage.setItem(draftKey, JSON.stringify(importBody()))
    else sessionStorage.removeItem(draftKey)
    draftWarning.value = ''
  } catch { draftWarning.value = '当前标签页无法暂存，请先复制内容' }
}
const pre = ref(storedText(saved.prefix))
const postSuffix = ref(storedText(saved.suffix))
const rf = ref(storedText(saved.replaceFrom))
const rt = ref(storedText(saved.replaceTo))
const multi = ref(typeof saved.multiplicity === 'number' && Number.isInteger(saved.multiplicity)
  && saved.multiplicity >= 1 && saved.multiplicity <= 8 ? saved.multiplicity : 1)
const multiInvalid = computed(() => !Number.isInteger(multi.value) || multi.value < 1 || multi.value > 8)
const loraPresets = ref<(LoraPreset & { cover: string })[]>([])
const brokenCovers = ref(new Set<string>())
const presetQuery = ref('')
const onlyPicked = ref(false)
const visiblePresets = computed(() => {
  const q = presetQuery.value.trim().toLowerCase()
  return loraPresets.value.filter(p => (!onlyPicked.value || presetIds.value.includes(p.id)) &&
    (!q || [p.name, ...p.items.flatMap(i => [i.name, S.notes[i.name]?.zh])].join(' ').toLowerCase().includes(q)))
})
const presetIds = ref(Array.isArray(saved.loraPresetIds)
  ? [...new Set(saved.loraPresetIds.filter(id => Number.isSafeInteger(id) && id > 0))] : [])
const missingPresets = ref(0)
const presetError = ref('')
const presetLoading = ref(true)
const editingPresetId = ref<number>()
const presetSaving = ref(false)
const presetRevision = ref(0)
const presetEditor = ref<HTMLElement>()
async function editPreset(id: number) {
  editingPresetId.value = id
  await nextTick()
  presetEditor.value?.querySelector('select')?.focus()
}
const activePreset = computed(() => loraPresets.value.find(preset => preset.id === editingPresetId.value))

function onPresetSaved(preset: LoraPreset) {
  loraPresets.value = loraPresets.value.map(item => item.id === preset.id ? { ...preset, cover: loraPresetCover(preset) } : item)
  presetRevision.value++
  editingPresetId.value = undefined
}
const equalGroups = computed(() => {
  const seen = new Map<string, string>()
  const pairs: string[] = []
  for (const id of presetIds.value) {
    const group = loraPresets.value.find(p => p.id === id)
    if (!group) continue
    const key = JSON.stringify(group.items.map(i => [i.name, i.weight, i.clipWeight ?? 0]))
    if (seen.has(key)) pairs.push(`「${group.name}」与「${seen.get(key)}」`)
    else seen.set(key, group.name)
  }
  return pairs
})
const variantsPerPrompt = computed(() => Math.max(1, presetIds.value.length - (keepDup.value ? 0 : equalGroups.value.length)) * multi.value)
type ImportPreview = {
  signature: string
  previewSeed: number
  previewHash: string
  prompts: number
  tasks: number
  duplicate: number
  segments: number
  mismatch: boolean
  preview: { name: string; ratio: string; seed: number; fw: number; fh: number; passes: number; upMode?: string
    loras: { name: string; weight: number; clipWeight: number }[]; negativeModes: string[]
    finalPrompt: string; finalNegative: string; warnings: string[] }[]
  duplicates: { name: string; task: number; prompt: string }[]
}
const preview = ref<ImportPreview>()
const previewing = ref(false)
const previewError = ref('')
let previewTimer: number | undefined
const cfg = ref<number | ''>(typeof saved.cfg === 'number' && saved.cfg >= 0 && saved.cfg <= 20 ? saved.cfg : '')
const cfgInvalid = computed(() => cfg.value !== '' && (!Number.isFinite(cfg.value) || cfg.value < 0 || cfg.value > 20))
const steps = ref<number | ''>(typeof saved.steps === 'number' && Number.isInteger(saved.steps) && saved.steps >= 1 && saved.steps <= 80 ? saved.steps : '')
const stepsInvalid = computed(() => steps.value !== '' && (!Number.isInteger(steps.value) || steps.value < 1 || steps.value > 80))
const stepsSupported = ref<boolean>()
onMounted(async () => {
  try {
    const response = await fetch('/openapi.json', { cache: 'no-store' })
    if (!response.ok) return
    const fields = (await response.json()).components?.schemas?.ImportReq?.properties
    if (fields) stepsSupported.value = !!fields.steps
  } catch { /* 提交时会重新检查接口能力 */ }
})
const effectiveSteps = computed(() => {
  const eff = S.scopeData?.effective || S.settings || {}
  const n = Number(eff.steps)
  return Number.isFinite(n) && n > 0 ? n : '—'
})
const secondPass = ref<'inherit' | UpscaleMode | 'on' | 'off'>(saved.secondPass === true
  ? aiModel(saved.secondPassMode) || 'on'
  : saved.secondPass === false ? 'off' : 'inherit')
const modelStatus = ref<InstanceType<typeof UpscaleStatus>>()
const batchAi = computed(() => aiModel((S.scopeData?.effective || S.settings).upMode))
const inheritDirect = computed(() => {
  const eff = S.scopeData?.effective || S.settings || {}
  return eff.upMode === 'direct' || (!aiModel(eff.upMode) && Number(eff.up) <= 1)
})
const direct = computed(() => secondPass.value === 'off' || (secondPass.value === 'inherit' && inheritDirect.value))
const ai = computed(() => secondPass.value === 'inherit' ? batchAi.value : aiModel(secondPass.value))
/** 当前批次生效的二段步数：开启二段前先确认它够用，避免导完才在启动时失败 */
const effectiveUpSteps = computed(() => {
  const eff = S.scopeData?.effective || S.settings || {}
  const n = Number(eff.upSteps)
  return Number.isFinite(n) ? n : 0
})
const secondWarn = computed(() =>
  !direct.value && !ai.value && effectiveUpSteps.value > 0 && effectiveUpSteps.value < 4
    ? `当前批次的二段步数只有 ${effectiveUpSteps.value}，开启二段会无法启动。请先在右侧「二段」调到 8，或改选「单次直出」。`
    : '')
const nativeEdge = ref<number | ''>(typeof saved.nativeEdge === 'number' && Number.isInteger(saved.nativeEdge)
  && saved.nativeEdge >= 256 && saved.nativeEdge <= 4096 ? saved.nativeEdge : '')
const fastOutputEdge = 1440
const standardOutputEdge = 1920
const savedOutputEdge = saved.outputEdge === 1024 ? standardOutputEdge : saved.outputEdge
const outputEdge = ref<number | ''>(typeof savedOutputEdge === 'number'
  && [fastOutputEdge, standardOutputEdge, 2560, 3072, 3840].includes(savedOutputEdge) ? savedOutputEdge : '')
const ratios = ['1:1', '2:3', '3:2', '3:4', '4:3', '4:5', '16:9', '9:16']
const ratioMode = ref(saved.ratioMode && ['random', ...ratios].includes(saved.ratioMode) ? saved.ratioMode : 'source')
const directPreset = computed(() => outputEdge.value !== '' && direct.value)
const sizeError = computed(() => {
  const edge = nativeEdge.value
  if (edge === '' || directPreset.value) return ''
  if (!Number.isInteger(edge) || edge < 256 || edge > 4096) return '原生长边请输入 256–4096 的整数'
  if (outputEdge.value !== '' && Math.round(edge / 8) * 8 >= outputEdge.value) return '原生长边须小于最终输出长边'
  return ''
})
const negAll = ref(storedText(saved.negAll))
function quickDirect(edge: number) {
  secondPass.value = 'off'
  outputEdge.value = edge
  nativeEdge.value = ''
}
const keepDup = ref(saved.onDuplicate === 'keep')
const busy = ref(false)
const readyToImport = computed(() => targetAvailable.value && !cfgInvalid.value && !stepsInvalid.value && !multiInvalid.value
  && (!ai.value || modelStatus.value?.ready === true)
  && (stepsSupported.value !== false || steps.value === '')
  && !sizeError.value && !activePreset.value && !presetSaving.value
  && (!presetIds.value.length || (!presetLoading.value && !presetError.value)))
const last = ref<{ added: number; duplicate: number; total: number; mismatch: boolean } | null>(null)
const duplicates = ref<any[]>([])

async function loadPresets() {
  presetLoading.value = true
  presetError.value = ''
  try {
    const { items } = await api.loraPresets()
    loraPresets.value = items.map(preset => ({ ...preset, cover: loraPresetCover(preset) }))
    const available = new Set(items.map(preset => preset.id))
    const valid = presetIds.value.filter(id => available.has(id))
    missingPresets.value += presetIds.value.length - valid.length
    presetIds.value = valid
  } catch { presetError.value = '无法读取 LoRA 组预设' }
  finally { presetLoading.value = false }
}
onMounted(loadPresets)

function importBody(): ImportSettings & { batch: number; text: string } {
  return {
    batch: targetId, text: text.value,
    prefix: pre.value, suffix: postSuffix.value, replaceFrom: rf.value, replaceTo: rt.value,
    multiplicity: multi.value, loraPresetIds: [...presetIds.value],
    negAll: negAll.value, onDuplicate: keepDup.value ? 'keep' : 'skip',
    ...(cfg.value !== '' ? { cfg: cfg.value } : {}),
    ...(steps.value !== '' ? { steps: steps.value } : {}),
    secondPass: secondPass.value === 'inherit' ? null : secondPass.value !== 'off',
    secondPassMode: secondPass.value === 'on' ? 'latent' : aiModel(secondPass.value),
    nativeEdge: nativeEdge.value === '' || directPreset.value ? null : nativeEdge.value,
    outputEdge: outputEdge.value === '' ? null : outputEdge.value,
    ratioMode: ratioMode.value,
  }
}
const previewSignature = computed(() => JSON.stringify([importBody(), presetRevision.value]))
const currentPreview = computed(() => preview.value?.signature === previewSignature.value ? preview.value : undefined)

async function postImport(body: ReturnType<typeof importBody>, extra: Record<string, boolean | string | number> = {}) {
  const r = await fetch('/api/import', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...body, ...extra }),
  })
  return { status: r.status, body: await r.json().catch(() => ({})) }
}

function previewFrom(signature: string, r: any): ImportPreview {
  return {
    previewSeed: r.previewSeed, previewHash: r.previewHash,
    signature, prompts: r.total || 0, tasks: r.wouldAdd || 0,
    duplicate: r.duplicate || 0, segments: r.segments || 0, mismatch: !!r.mismatch,
    preview: r.preview || [], duplicates: r.duplicates || [],
  }
}

/** 自动解析只预检，不建任务：修改文本/参数后 450ms 刷新，避免每次按键都请求 */
async function runPreview() {
  if (busy.value || previewing.value || !text.value.trim() || !readyToImport.value) return
  const body = importBody()
  const signature = previewSignature.value
  previewing.value = true
  previewError.value = ''
  preview.value = undefined
  try {
    const res = await postImport(body, { dryRun: true })
    if (res.status === 200 && !res.body.previewHash) previewError.value = '请重启新版 Studio 后端以启用实际出图预览'
    else if (res.status === 200) preview.value = previewFrom(signature, res.body)
    else previewError.value = res.body?.error || res.body?.detail || `HTTP ${res.status}`
  } catch (e: any) {
    previewError.value = e.message || '解析失败'
  } finally {
    previewing.value = false
    // 请求期间文本/参数又变了：补一次，避免自动预览停在旧签名
    if (text.value.trim() && readyToImport.value
        && signature !== previewSignature.value) {
      if (previewTimer) clearTimeout(previewTimer)
      previewTimer = window.setTimeout(() => { void runPreview() }, 300)
    }
  }
}

watch([previewSignature, readyToImport], () => {
  if (previewTimer) clearTimeout(previewTimer)
  previewError.value = ''
  if (!text.value.trim() || !readyToImport.value) return
  previewTimer = window.setTimeout(() => { void runPreview() }, 350)
}, { immediate: true })
watch(previewSignature, persistImport)
onMounted(() => window.addEventListener('pagehide', persistImport))
onUnmounted(() => {
  window.removeEventListener('pagehide', persistImport)
  if (previewTimer) clearTimeout(previewTimer)
  persistImport()
})

async function doImport(start: boolean) {
  const plan = currentPreview.value
  if (busy.value || !readyToImport.value || !plan || previewing.value) return
  const body = importBody()
  const signature = previewSignature.value
  if (!body.text.trim()) { say('先粘贴提示词'); return }
  busy.value = true
  try {
    if (body.cfg !== undefined || body.steps !== undefined || body.secondPass !== null || body.nativeEdge !== null
        || body.outputEdge !== null || body.ratioMode !== 'source' || body.negAll.trim() || body.loraPresetIds.length) {
      const schema = await fetch('/openapi.json', { cache: 'no-store' })
      if (!schema.ok) throw new Error('无法确认批量导入设置是否受支持')
      const fields = (await schema.json()).components?.schemas?.ImportReq?.properties
      const outputChoices = fields?.outputEdge?.anyOf?.find((item: { enum?: number[] }) => item.enum)?.enum
      if (body.secondPassMode && !fields?.secondPassMode) {
        say('请重启新版 Studio 后端以选择二采放大方式。')
        return
      }
      if (body.loraPresetIds.length && !fields?.loraPresetIds) {
        say('当前 Studio 后端尚未加载 LoRA 多组导入，重启后可用。')
        return
      }
      if (!fields?.cfg || !fields?.outputEdge || !fields?.negAll
          || (body.outputEdge !== null && !outputChoices?.includes(body.outputEdge))) {
        say('当前 Studio 后端尚未加载新版导入设置，请重启 Studio 后再导入。')
        return
      }
      if (body.steps !== undefined && !fields?.steps) {
        say('当前 Studio 后端尚未加载导入步数设置，请重启 Studio 后再导入，或清空步数沿用批次。')
        return
      }
    }
    const confirmed = { start, previewSeed: plan.previewSeed, previewHash: plan.previewHash }
    let res = await postImport(body, confirmed)
    if (res.status === 409 && res.body?.needConfirm) {
      const b = res.body
      const preview = (b.preview || []).slice(0, 5).map((x: any) => '· ' + x.name).join(' , ')
      const msg = `解析出 ${b.total} 条，但分隔符只有 ${b.segments - 1} 个，可能有条目被吞并。`
        + ` 预览：${preview}  —  仍然导入？`
      const okGo = confirm(msg)
      if (!okGo) { busy.value = false; return }
      res = await postImport(body, { ...confirmed, confirmMismatch: true })
    }
    if (res.status !== 200) {
      if (res.status === 409) {
        preview.value = undefined
        previewError.value = res.body?.detail || '导入条件已变化，请重新解析'
      }
      say('导入失败，' + (res.body?.error || res.body?.detail || res.status))
      return
    }
    const r = res.body
    if (r.added > 0) {
      const { batch: _batch, text: _text, ...settings } = body
      try { localStorage.setItem(importSettingsKey, JSON.stringify(settings)) }
      catch { /* 存储不可用时仍然完成导入 */ }
    }
    last.value = r
    const dup = r.duplicate || 0
    duplicates.value = r.duplicates || []
    if (!r.added) {
      preview.value = previewFrom(signature, { ...r, wouldAdd: 0 })
      say(dup ? '没有新增任务。勾选「保留重复」可再次导入' : '没有识别到有效条目，请检查输入')
      return
    }
    const dupHint = dup ? `（${body.onDuplicate === 'keep' ? '保留' : '跳过'}重复 ${dup} 条）` : ''
    const started = start && r.ok && !r.error && r.added > 0
    const startHint = start && !started && r.added > 0
      ? `；任务已导入，但未开始：${r.error || '队列未接受'}`
      : started ? '；已开始生成' : ''
    sayAction(`导入 ${r.added} 条，识别 ${r.total} 条` + dupHint + startHint,
        '查看这批任务', () => openBatchTasks(targetId, 'pending'))
    text.value = ''
    persistImport()
    S.drawer = ''
    void api.boot().then(data => { S.batches = data.batches }).catch(() => say('导入已完成，批次统计刷新失败'))
    void refresh()
  } catch (e: any) {
    say('导入失败：' + e.message)
  } finally {
    busy.value = false
  }
}

async function pickFile(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0]
  if (f) text.value = await f.text()
}
</script>

<template>
  <div class="mask" @click.self="closeImport">
    <div ref="panelEl" class="drawer" role="dialog" aria-modal="true" aria-labelledby="studio-import-title" tabindex="-1">
      <header>
        <b id="studio-import-title">导入提示词</b>
        <span class="mono" v-if="last">{{ last.added }} 新增 / {{ last.duplicate }} 重复 / {{ last.total }} 识别</span>
        <div class="grow"></div>
        <span v-if="draftWarning" role="alert">{{ draftWarning }}</span>
        <span v-else-if="text.trim()" class="hint">已暂存到当前标签页</span>
        <button v-if="text.trim()" class="ghost tiny" :disabled="busy" @click="text = ''">清空内容</button>
        <label class="file">选择文件<input type="file" :disabled="busy" accept=".txt,.md,.csv,.json" @change="pickFile" /></label>
        <button class="ghost" aria-label="关闭导入" :disabled="busy || presetSaving" @click="closeImport"><Icon n="x" /></button>
      </header>
      <div class="import-grid" :inert="busy">
      <div class="drawer-body scroll">
        <p class="target" aria-live="polite">
          <template v-if="targetName">导入目标 <strong>{{ targetName }}</strong><span v-if="!targetAvailable">（批次已删除）</span></template>
          <template v-else>请先选择用于创作的批次，再打开导入。</template>
        </p>
        <textarea v-model="text" class="mono" rows="14" autofocus aria-label="待导入提示词"
                  placeholder="粘贴提示词，或选择文件。支持编号、Markdown 标题和中英文字段。&#10;&#10;## A01｜海岸&#10;Morning light on the coast&#10;&#10;## A02｜山林&#10;A misty mountain forest"></textarea>
        <div class="parsebar" aria-live="polite">
          <span v-if="previewing" class="dim">正在解析…</span>
          <template v-else-if="currentPreview">
            <span>有效 <b>{{ currentPreview.prompts }}</b> 条</span>
            <span v-if="currentPreview.duplicate">{{ keepDup ? '保留' : '跳过' }}重复 <b>{{ currentPreview.duplicate }}</b> 条</span>
            <span>预计 <b>{{ currentPreview.tasks }}</b> 张</span>
            <span v-if="currentPreview.mismatch" class="warn">分隔符数量与条数不一致，导入前会再确认</span>
          </template>
          <span v-else-if="previewError" class="warn">解析失败：{{ previewError }}</span>
          <span v-else class="dim">{{ text.trim() ? '修改后自动解析' : '输入或选择文件后自动解析' }}</span>
        </div>
        <div v-if="currentPreview" class="parse-list">
          <div v-if="currentPreview.tasks" class="hint">出图预览 · {{ currentPreview.preview.length }} / {{ currentPreview.tasks }} 张 · 展开查看实际提示词</div>
          <details v-for="(p, i) in currentPreview.preview" :key="i" class="plan-row">
            <summary :title="p.name">
              <span class="pname">{{ p.name }}</span>
              <span class="mono">{{ p.fw }}×{{ p.fh }} · {{ p.ratio }} {{ p.fw === p.fh ? '方' : p.fw > p.fh ? '横' : '竖' }} · {{ aiModel(p.upMode) ? aiName(p.upMode) + ' 放大' : p.passes === 1 ? '直出' : p.passes + ' 次采样' }}</span>
              <span class="ptext">{{ p.warnings.length ? '⚠ ' : '' }}{{ p.finalPrompt }}</span>
            </summary>
            <div class="plan-text">
              <b>{{ p.name }} · Seed {{ p.seed }}</b>
              <p>{{ p.finalPrompt }}</p>
              <p>反向条件　{{ p.negativeModes.map((mode, j) => `${j + 1} 采${mode === 'text' ? '使用文本' : mode === 'zero' ? '置零' : mode === 'seedvr2' ? '用 SeedVR2 固定条件' : '未知'}`).join(' · ') }}</p>
              <p v-if="p.finalNegative">反向文本　{{ p.finalNegative }}</p>
              <p v-if="!p.loras.length">无 LoRA</p>
              <p v-for="(lora, index) in p.loras" :key="index">{{ index + 1 }}. {{ lora.name }} · 模型 {{ lora.weight }} · CLIP {{ lora.clipWeight }}</p>
              <p v-for="warning in p.warnings" :key="warning" class="warn">{{ warning }}</p>
            </div>
          </details>
          <details v-if="currentPreview.duplicates.length" class="dupbox">
            <summary>重复项 {{ currentPreview.duplicate }} 条（{{ keepDup ? '保留' : '跳过' }}）</summary>
            <div v-for="(d, i) in currentPreview.duplicates.slice(0, 8)" :key="i" class="parse-row">
              <b class="mono">{{ d.task ? '#' + d.task : '本次' }}</b><span class="pname" :title="d.name">{{ d.name }}</span><span class="ptext">{{ d.prompt }}</span>
            </div>
          </details>
        </div>
        <details class="rewrite" :open="!!(saved.prefix || saved.suffix || saved.replaceFrom)">
          <summary>前后缀与查找替换</summary>
          <div class="rewrite-fields">
          <div><label class="lbl">统一前缀</label><input v-model="pre" placeholder="masterpiece, very aesthetic" /></div>
          <div><label class="lbl">统一后缀</label><input v-model="postSuffix" placeholder="best quality" /></div>
          <div><label class="lbl">查找替换</label>
            <div class="row"><input v-model="rf" placeholder="原文" /><input v-model="rt" placeholder="替换为" /></div>
          </div>
          </div>
        </details>
      </div>
      <div class="configuration scroll">
        <div class="opts">
          <div class="qty"><label class="lbl" for="import-multiplicity">{{ presetIds.length ? '每组张数' : '每条张数' }}</label>
            <input id="import-multiplicity" v-model.number="multi" type="number" min="1" max="8" :aria-invalid="multiInvalid" />
          </div>
          <fieldset class="preset-field">
            <legend>LoRA 组预设</legend>
            <div v-if="loraPresets.length" class="preset-tools">
              <input v-model="presetQuery" type="search" aria-label="查找 LoRA 预设" placeholder="组名或 LoRA 名称" />
              <button class="ghost tiny" :aria-pressed="onlyPicked" @click="onlyPicked = !onlyPicked">仅已选</button>
              <button class="ghost tiny" :disabled="presetSaving || !!activePreset || !visiblePresets.length" @click="presetIds = [...new Set([...presetIds, ...visiblePresets.map(p => p.id)])]">{{ presetQuery || onlyPicked ? '全选结果' : '全选预设' }}</button>
              <button class="ghost tiny" :disabled="!presetIds.length || presetSaving || !!activePreset" @click="presetIds = []">清空勾选</button>
              <span class="hint">{{ presetIds.length ? `已选 ${presetIds.length} 组` : '沿用批次设置' }} · 每条提示词 {{ variantsPerPrompt }} 张</span>
            </div>
            <p v-for="pair in equalGroups" :key="pair" class="hint missing-presets">{{ pair }} 配置相同，{{ keepDup ? '已选择保留重复' : '默认只导入一组' }}</p>
            <span v-if="presetLoading" class="hint">正在读取预设…</span>
            <span v-else-if="presetError" class="hint">{{ presetError }} <button type="button" class="ghost tiny" @click="loadPresets">重试</button></span>
            <span v-else-if="!loraPresets.length" class="hint">暂无组预设，沿用批次 LoRA 设置</span>
            <div v-else class="preset-options">
              <div v-if="!visiblePresets.length" class="hint">没有匹配的预设 <button class="ghost tiny" @click="presetQuery = ''; onlyPicked = false">查看全部</button></div>
              <article v-for="preset in visiblePresets" :key="preset.id" class="preset-option" :aria-label="preset.name"
                       :class="{ selected: presetIds.includes(preset.id) }">
              <label class="preset-head">
                <span class="preset-cover" aria-hidden="true">
                  <img v-if="preset.cover && !brokenCovers.has(preset.cover)" :src="preset.cover" alt="" loading="lazy"
                       @error="brokenCovers.add(preset.cover)" />
                  <Icon v-else n="layers" :s="19" />
                </span>
                <span class="preset-copy"><strong :title="preset.name">{{ preset.name }}</strong>
                  <small class="hint">{{ preset.items.length }} 个 LoRA</small></span>
                <input v-model="presetIds" type="checkbox" :value="preset.id" :aria-label="preset.name" :disabled="busy || presetSaving" />
              </label>
              <LoraPresetMembers :preset="preset" :editing="false" />
              <button class="ghost tiny preset-edit" :disabled="busy || !!activePreset" @click="editPreset(preset.id)">编辑 LoRA</button>
              </article>
            </div>
            <div v-if="activePreset" ref="presetEditor" class="preset-editor" :aria-label="`编辑 ${activePreset.name}`" role="group">
              <strong>{{ activePreset.name }}</strong>
              <p class="hint">保存后会更新共享预设，并用于后续导入。</p>
              <LoraPresetMembers :key="activePreset.id" :preset="activePreset" editing
                                 @saved="onPresetSaved" @cancel="editingPresetId = undefined" @saving="presetSaving = $event" />
            </div>
            <small v-if="missingPresets" class="hint missing-presets" role="status">上次选择的 {{ missingPresets }} 组已不在预设列表，请核对本次勾选。</small>
          </fieldset>
          <div>
            <label class="lbl" for="import-cfg">CFG（仅本次导入）</label>
            <input id="import-cfg" v-model.number="cfg" type="number" min="0" max="20" step="any"
                   placeholder="留空沿用批次设置" aria-describedby="import-cfg-hint" :aria-invalid="cfgInvalid" />
            <small id="import-cfg-hint" class="hint cfg-hint">{{ cfgInvalid ? '请输入 0–20 之间的数值' : '主采样 CFG 大于 1.01 时才会使用负面提示词' }}</small>
          </div>
          <div>
            <label class="lbl" for="import-second">二次采样</label>
            <select id="import-second" v-model="secondPass">
              <option value="inherit">沿用批次设置 · {{ inheritDirect ? '直出' : batchAi ? aiName(batchAi) + ' 放大' : '放大后重绘' }}</option>
              <option v-for="(model, key) in upscaleModels" :key="key" :value="key">{{ model.label }}</option>
              <option value="on">二次采样 · 放大后重绘</option>
              <option value="off">单次直出 · 不放大、不重绘</option>
            </select>
            <UpscaleStatus v-if="ai" :key="ai" :mode="ai" ref="modelStatus" />
            <small v-if="secondWarn" class="hint cfg-hint warn" role="alert">{{ secondWarn }}</small>
          </div>
          <div>
            <label class="lbl" for="import-native">原生分辨率 · 首采长边</label>
            <input id="import-native" v-model.number="nativeEdge" type="number" min="256" max="4096" step="8"
                   :disabled="directPreset" :placeholder="directPreset ? '首采即最终输出' : '留空自动推导，例如 1280'"
                   :aria-invalid="!!sizeError" />
            <small v-if="sizeError" class="hint cfg-hint" role="alert">{{ sizeError }}</small>
          </div>
          <div>
            <label class="lbl" for="import-ratio">画幅比例</label>
            <select id="import-ratio" v-model="ratioMode">
              <option value="source">沿用条目比例，未指定则沿用批次</option>
              <option value="random">每张独立随机</option>
              <option v-for="ratio in ratios" :key="ratio" :value="ratio">{{ ratio }}</option>
            </select>
          </div>
          <div>
            <label class="lbl" for="import-output">最终输出</label>
            <select id="import-output" v-model="outputEdge">
              <option value="">沿用现有放大规则</option>
              <option :value="fastOutputEdge">长边 {{ fastOutputEdge }} px</option>
              <option :value="standardOutputEdge">长边 {{ standardOutputEdge }} px</option>
              <option :value="2560">2K · 长边 2560 px</option>
              <option :value="3072">3K · 长边 3072 px</option>
              <option :value="3840">4K · 长边 3840 px</option>
            </select>
            <div class="quick">
              <button type="button" class="ghost tiny" :class="{ on: outputEdge === fastOutputEdge && secondPass === 'off' }"
                      @click="quickDirect(fastOutputEdge)">{{ fastOutputEdge }} 快速直出</button>
              <button type="button" class="ghost tiny" :class="{ on: outputEdge === standardOutputEdge && secondPass === 'off' }"
                      @click="quickDirect(standardOutputEdge)">{{ standardOutputEdge }} 直出</button>
            </div>
          </div>
          <div>
            <label class="lbl" for="import-steps">采样步数（仅本次导入）</label>
            <input id="import-steps" v-model.number="steps" type="number" min="1" max="80" step="1" :disabled="stepsSupported === false"
                   placeholder="留空沿用批次设置" aria-describedby="import-steps-hint" :aria-invalid="stepsInvalid" />
            <small id="import-steps-hint" class="hint cfg-hint" :class="{ warn: stepsInvalid || stepsSupported === false }" role="status">
              <template v-if="stepsSupported === false">
                当前服务仅支持批次步数（{{ effectiveSteps }} 步）。待队列结束后重启 Studio 即可自定义。
                <button v-if="steps !== ''" class="tiny" type="button" @click="steps = ''">沿用批次</button>
              </template>
              <template v-else>{{ stepsInvalid ? '请输入 1–80 的整数' : `主采样步数，当前批次为 ${effectiveSteps} 步${ai ? '，不改变放大模型参数' : '，二段步数不变'}` }}</template>
            </small>
          </div>
          <div style="grid-column:1/-1"><label class="lbl">通用反向提示词（仅本次导入）</label>
            <textarea v-model="negAll" rows="2" placeholder="应用到未写反向词的条目，留空沿用批次设置"></textarea>
          </div>
          <label class="keepdup"><input v-model="keepDup" type="checkbox" /> 保留重复条目及相同配置组</label>
        </div>
      </div>
      </div>
      <footer>
        <button v-if="stepsSupported === false && steps !== ''" type="button" class="ghost tiny" @click="steps = ''">当前版本不支持自定义步数，点击沿用批次</button>
        <span v-else-if="previewing" class="mono dim" role="status">正在解析…</span>
        <span v-else-if="currentPreview" class="mono" role="status">
          {{ currentPreview.prompts }} 条 × 每条 {{ variantsPerPrompt }} 张<template v-if="currentPreview.duplicate"> · {{ keepDup ? '保留' : '跳过' }}重复 {{ currentPreview.duplicate }} 条</template> · 预计新增 {{ currentPreview.tasks }} 张
        </span>
        <div class="grow"></div>
        <button class="ghost" :disabled="busy || presetSaving" @click="closeImport">{{ activePreset ? '退出编辑' : '关闭' }}</button>
        <button class="ghost" :disabled="busy || previewing || !readyToImport || !text.trim()" @click="runPreview">重新解析</button>
        <button class="ghost" :disabled="busy || !readyToImport || !currentPreview?.tasks" @click="doImport(false)">加入队列</button>
        <button class="primary" :disabled="busy || !readyToImport || !currentPreview?.tasks" @click="doImport(true)">{{ busy ? '处理中…' : '加入并开始' }}</button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.dups{margin-top:8px;padding:8px;background:var(--bg-input);border-radius:var(--r-sm);max-height:140px;overflow:auto}
.dups .k{font-size:var(--fs-10-5);color:var(--text-group);margin-bottom:4px}
.dup{font-size:var(--fs-10-5);color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.72);z-index:70;display:flex;align-items:center;justify-content:center}
.drawer{width:min(960px,92vw);max-height:86vh;background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 64px #000b,var(--highlight-top)}
.drawer > header,.drawer > footer{flex:none}
.drawer-body{min-height:0;display:flex;flex-direction:column;overflow:auto}
.drawer-body > *{flex:none}
.drawer-body > textarea{height:clamp(96px,22vh,220px)}
@media (max-height:760px){.drawer-body > textarea{height:110px}}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
header b{font-size:var(--fs-13)}
.target{margin:10px 14px 0;font-size:var(--fs-12);color:var(--text-secondary);overflow-wrap:anywhere}
.file{font-size:var(--fs-11-5);color:var(--text-secondary);border:1px solid var(--border-default);border-radius:var(--r-sm);
  padding:4px 9px;cursor:pointer;background:var(--bg-elevated)}
.file input{display:none}
textarea{margin:12px 14px;width:auto;resize:vertical;line-height:1.5;font-size:var(--fs-12)}
.opts{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:0 14px 12px}
.preset-field{grid-column:1/-1;min-width:0;margin:0;padding:7px 10px 9px;border:1px solid var(--border-default);border-radius:var(--r-sm)}
.preset-field legend{padding:0 4px;color:var(--text-secondary);font-size:var(--fs-12)}
.preset-options{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,246px),1fr));gap:6px;
  max-height:320px;overflow:auto;margin-bottom:6px;padding:1px;align-items:start}
.preset-option{display:grid;gap:6px;min-width:0;padding:6px;
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);background:var(--bg-surface)}
.preset-option:hover,.preset-option:focus-within{border-color:var(--border-selected)}
.preset-option.selected{border-color:var(--border-selected);background:var(--bg-selected)}
.preset-cover{position:relative;display:grid;place-items:center;flex:0 0 72px;height:54px;overflow:hidden;
  background:var(--bg-canvas);color:var(--text-secondary);border-radius:3px}
.preset-cover img{position:absolute;inset:0;display:block;width:100%;height:100%;object-fit:contain}
.preset-copy{display:grid;gap:3px;min-width:0;flex:1}
.preset-copy strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:var(--fs-12);font-weight:600}
.preset-head{display:flex;align-items:center;gap:8px;min-width:0;cursor:pointer}
.preset-head input{flex:none;margin:0}
.preset-tools{display:flex;align-items:center;flex-wrap:wrap;gap:4px;margin-bottom:6px}
.preset-tools input{min-width:115px;flex:1 1 148px}
.preset-tools button[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary)}
.preset-tools .hint{white-space:nowrap}
.preset-tools .hint{margin-left:auto;color:var(--text-secondary)}
.preset-edit{justify-self:start}
.preset-editor{display:grid;gap:var(--sp2);padding:var(--sp2);margin-block:var(--sp2);border-top:1px solid var(--border-default)}
.preset-editor p{margin:0}
.missing-presets{display:block;margin-top:4px;color:var(--warning)}
.parsebar{display:flex;align-items:center;flex-wrap:wrap;gap:4px 12px;padding:0 14px 2px;font-size:var(--fs-11-5);color:var(--text-secondary)}
.parsebar b{color:var(--text-primary);font-weight:600;font-variant-numeric:tabular-nums}
.parsebar .warn{color:var(--warning)}
.parsebar .dim,.parse-list .dim{color:var(--text-group)}
.parse-list{margin:0 14px 8px;padding:6px 8px;max-height:126px;overflow:auto;background:var(--bg-input);border-radius:var(--r-sm)}
.parse-row{display:grid;grid-template-columns:38px minmax(80px,150px) 46px minmax(0,1fr);gap:8px;align-items:center;
  padding:2px 0;border-bottom:1px solid var(--border-subtle);font-size:var(--fs-11);min-width:0}
.parse-row:last-child{border-bottom:0}
.parse-row b{color:var(--text-group);font-weight:500}
.pname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-primary)}
.ptext{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary)}
.dupbox{margin-top:5px;color:var(--text-secondary)}
.dupbox summary{cursor:pointer;font-size:var(--fs-11);color:var(--warning)}
footer{display:flex;align-items:center;gap:10px;padding:10px 14px;border-top:1px solid var(--border-subtle)}
.hint{color:var(--text-group);font-size:var(--fs-11)}
.cfg-hint{display:block;margin-top:4px}
.cfg-hint.warn{color:var(--warning)}
.quick{display:flex;align-items:center;gap:8px;margin-top:6px}
.quick button.on{background:var(--bg-selected);color:var(--text-primary)}
.keepdup{grid-column:1/-1;display:flex;align-items:center;gap:6px;font-size:var(--fs-11-5);color:var(--text-secondary)}
.opts textarea{margin:4px 0 0;width:100%;resize:vertical;font-size:var(--fs-12)}
.drawer{width:min(1400px,95vw);height:min(900px,91vh);max-height:94vh}
.drawer header b{font-size:var(--fs-section)}
.import-grid{flex:1;min-height:0;display:grid;grid-template-columns:minmax(0,1fr) minmax(570px,52%)}
.drawer-body,.configuration{min-height:0;min-width:0;overscroll-behavior:contain;scrollbar-gutter:stable}
.drawer-body{background:var(--bg-app);border-right:1px solid var(--border-subtle);padding-block:var(--sp2)}
.drawer .drawer-body>textarea{flex:1 0 152px;resize:none;font-size:var(--fs-13);line-height:1.65;padding:var(--sp3);margin:var(--sp3) var(--studio-gutter)}
.drawer .parse-list{max-height:26vh;margin-top:var(--sp2);padding:var(--sp2);border:0;background:transparent}
.parse-list .parse-row{grid-template-columns:40px minmax(70px,30%) 48px minmax(0,1fr);min-height:30px}
.plan-row{font-size:var(--fs-11-5);border-bottom:1px solid var(--border-subtle)}
.plan-row summary{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:3px 6px;align-items:center;cursor:pointer;padding:6px 0}
.plan-row summary::before{content:"▸";color:var(--text-group)}
.plan-row[open] summary::before{content:"▾"}
.plan-row .ptext{grid-column:2/-1}
.plan-row[open] .ptext{display:none}
.plan-text{overflow-wrap:anywhere;line-height:1.5;padding:var(--sp2);background:var(--bg-input)}
.plan-text p{margin:4px 0}.plan-text .warn{color:var(--warning)}
.rewrite{padding:var(--sp2) var(--studio-gutter);color:var(--text-secondary);font-size:var(--fs-card)}
.rewrite summary{cursor:pointer;padding-block:var(--sp1)}
.rewrite-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp2)}
.rewrite-fields>div:last-child{grid-column:1/-1}
.configuration .opts{grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp3);padding:var(--sp4)}
.configuration .opts>div{min-width:0}
.configuration .qty{display:flex;align-items:center;gap:var(--sp3)}
.qty label{margin:0;white-space:nowrap}.qty input{max-width:90px}
.configuration .keepdup{grid-column:2;grid-row:1;font-size:var(--fs-hint);color:var(--text-secondary)}
.opts .preset-field{order:1;padding:var(--sp2) 0 0;border:0;border-top:1px solid var(--border-default);border-radius:0}
.preset-field legend{padding:0 var(--sp3) 0 0;font-weight:600;color:var(--text-primary)}
.opts .preset-options{max-height:none;overflow:visible;grid-template-columns:repeat(2,minmax(0,1fr))}
.preset-options .preset-option{background:var(--bg-app);padding:var(--sp2)}
.preset-options .preset-option.selected{background:var(--bg-elevated);border-color:var(--border-selected)}
.drawer footer{background:var(--bg-elevated);flex-wrap:wrap;gap:var(--sp2)}
.drawer footer .mono{font:500 var(--fs-card) var(--sans);color:var(--text-primary)}
.drawer footer button{flex:none}
@media(max-width:1100px){.import-grid{grid-template-columns:minmax(0,1fr) 55%}.opts .preset-options{grid-template-columns:1fr}.quick{flex-wrap:wrap}}
@media(max-width:840px){.import-grid{display:block;overflow:auto}.drawer-body,.configuration{overflow:visible}.drawer-body{min-height:320px}}
</style>
