<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import LoraPresetMembers from './LoraPresetMembers.vue'
import { S, refresh, say, sayAction, openBatchTasks } from '../stores/useApp'
import { api, loraPresetCover, type LoraPreset } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const open = ref(true)
const panelEl = ref<HTMLElement>()
useDialogFocus(open, panelEl, () => { S.drawer = '' })

const targetId = S.batch
const target = S.batches.find(b => b.id === targetId)
const targetName = target ? target.name || `批次 #${targetId}` : ''
const targetAvailable = computed(() => !!target && S.batches.some(b => b.id === targetId))
type ImportSettings = {
  prefix: string; suffix: string; replaceFrom: string; replaceTo: string; multiplicity: number
  loraPresetIds: number[]; negAll: string; onDuplicate: 'keep' | 'skip'; cfg?: number
  secondPass: boolean | null; nativeEdge: number | null; outputEdge: number | null; ratioMode: string
}
const importSettingsKey = 'ks_lastImportSettings'
function readImportSettings(): Partial<ImportSettings> {
  try { return JSON.parse(localStorage.getItem(importSettingsKey) || '{}') || {} }
  catch { return {} }
}
const saved = readImportSettings()
const storedText = (value: unknown, fallback = '') => typeof value === 'string' ? value : fallback
const text = ref('')
const pre = ref(storedText(saved.prefix))
const postSuffix = ref(storedText(saved.suffix))
const rf = ref(storedText(saved.replaceFrom))
const rt = ref(storedText(saved.replaceTo))
const multi = ref(typeof saved.multiplicity === 'number' && Number.isInteger(saved.multiplicity)
  && saved.multiplicity >= 1 && saved.multiplicity <= 8 ? saved.multiplicity : 1)
const multiInvalid = computed(() => !Number.isInteger(multi.value) || multi.value < 1 || multi.value > 8)
const loraPresets = ref<(LoraPreset & { cover: string })[]>([])
const brokenCovers = ref(new Set<string>())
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
const variantsPerPrompt = computed(() => Math.max(1, presetIds.value.length) * multi.value)
type ImportPreview = {
  signature: string
  prompts: number
  tasks: number
  duplicate: number
  segments: number
  mismatch: boolean
  preview: { name: string; ratio: string; prompt: string }[]
  duplicates: { name: string; task: number; prompt: string }[]
}
const preview = ref<ImportPreview>()
const previewing = ref(false)
const previewError = ref('')
let previewTimer: number | undefined
const cfg = ref<number | ''>(typeof saved.cfg === 'number' && saved.cfg >= 0 && saved.cfg <= 20 ? saved.cfg : '')
const cfgInvalid = computed(() => cfg.value !== '' && (!Number.isFinite(cfg.value) || cfg.value < 0 || cfg.value > 20))
const secondPass = ref<'inherit' | 'on' | 'off'>(saved.secondPass === true ? 'on' : saved.secondPass === false ? 'off' : 'inherit')
/** 当前批次生效的二段步数：开启二段前先确认它够用，避免导完才在启动时失败 */
const effectiveUpSteps = computed(() => {
  const eff = S.scopeData?.effective || S.settings || {}
  const n = Number(eff.upSteps)
  return Number.isFinite(n) ? n : 0
})
const secondWarn = computed(() =>
  secondPass.value === 'on' && effectiveUpSteps.value > 0 && effectiveUpSteps.value < 4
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
const directPreset = computed(() => outputEdge.value !== '' && secondPass.value === 'off')
const sizeError = computed(() => {
  const edge = nativeEdge.value
  if (edge === '' || directPreset.value) return ''
  if (!Number.isInteger(edge) || edge < 256 || edge > 4096) return '原生长边请输入 256–4096 的整数'
  if (outputEdge.value !== '' && Math.round(edge / 8) * 8 >= outputEdge.value) return '原生长边须小于最终输出长边'
  return ''
})
const negAll = ref(storedText(saved.negAll, S.settings?.universalNeg || ''))
function quickDirect(edge: number) {
  secondPass.value = 'off'
  outputEdge.value = edge
  nativeEdge.value = ''
}
const keepDup = ref(saved.onDuplicate === 'keep')
const busy = ref(false)
const readyToImport = computed(() => targetAvailable.value && !cfgInvalid.value && !multiInvalid.value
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
    secondPass: secondPass.value === 'inherit' ? null : secondPass.value === 'on',
    nativeEdge: nativeEdge.value === '' || directPreset.value ? null : nativeEdge.value,
    outputEdge: outputEdge.value === '' ? null : outputEdge.value,
    ratioMode: ratioMode.value,
  }
}
const previewSignature = computed(() => JSON.stringify([importBody(), presetRevision.value]))
const currentPreview = computed(() => preview.value?.signature === previewSignature.value ? preview.value : undefined)

async function postImport(body: ReturnType<typeof importBody>, extra: Record<string, boolean> = {}) {
  const r = await fetch('/api/import', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...body, ...extra }),
  })
  return { status: r.status, body: await r.json().catch(() => ({})) }
}

function previewFrom(signature: string, r: any): ImportPreview {
  return {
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
  try {
    const res = await postImport(body, { dryRun: true })
    if (res.status === 200) preview.value = previewFrom(signature, res.body)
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
  previewTimer = window.setTimeout(() => { void runPreview() }, 450)
})
onUnmounted(() => { if (previewTimer) clearTimeout(previewTimer) })

async function doImport(dryRun = false, start = false) {
  if (busy.value || !readyToImport.value) return
  const body = importBody()
  const signature = previewSignature.value
  if (!body.text.trim()) { say('先粘贴提示词'); return }
  busy.value = true
  try {
    if (body.cfg !== undefined || body.secondPass !== null || body.nativeEdge !== null
        || body.outputEdge !== null || body.ratioMode !== 'source' || body.negAll.trim() || body.loraPresetIds.length) {
      const schema = await fetch('/openapi.json', { cache: 'no-store' })
      if (!schema.ok) throw new Error('无法确认批量导入设置是否受支持')
      const fields = (await schema.json()).components?.schemas?.ImportReq?.properties
      const outputChoices = fields?.outputEdge?.anyOf?.find((item: { enum?: number[] }) => item.enum)?.enum
      if (body.loraPresetIds.length && !fields?.loraPresetIds) {
        say('当前 Studio 后端尚未加载 LoRA 多组导入，重启后可用。')
        return
      }
      if (!fields?.cfg || !fields?.outputEdge || !fields?.negAll
          || (body.outputEdge !== null && !outputChoices?.includes(body.outputEdge))) {
        say('当前 Studio 后端尚未加载新版导入设置，请重启 Studio 后再导入。')
        return
      }
    }
    let res = await postImport(body, { dryRun, start: dryRun ? false : start })
    if (res.status === 409 && res.body?.needConfirm) {
      const b = res.body
      const preview = (b.preview || []).slice(0, 5).map((x: any) => '· ' + x.name).join(' , ')
      const msg = `解析出 ${b.total} 条，但分隔符只有 ${b.segments - 1} 个，可能有条目被吞并。`
        + ` 预览：${preview}  —  仍然导入？`
      const okGo = confirm(msg)
      if (!okGo) { busy.value = false; return }
      res = await postImport(body, { confirmMismatch: true, start })
    }
    if (res.status !== 200) {
      say('导入失败，' + (res.body?.error || res.body?.detail || res.status))
      return
    }
    const r = res.body
    if (dryRun) {
      preview.value = previewFrom(signature, r)
      return
    }
    if (r.added > 0) {
      const { batch: _batch, text: _text, ...settings } = body
      try { localStorage.setItem(importSettingsKey, JSON.stringify(settings)) }
      catch { /* 存储不可用时仍然完成导入 */ }
    }
    last.value = r
    const dup = r.duplicate || 0
    duplicates.value = r.duplicates || []
    const dupHint = dup
      ? `（${dup} 条内容与已有条目完全相同，已跳过；要全部保留请勾选「保留重复」再导入）`
      : ''
    const started = start && r.ok && !r.error && r.added > 0
    const startHint = start && !started && r.added > 0
      ? `；任务已导入，但未开始：${r.error || '队列未接受'}`
      : started ? '；已开始生成' : ''
    sayAction(`导入 ${r.added} 条，识别 ${r.total} 条` + dupHint + startHint,
        '查看这批任务', () => openBatchTasks(targetId, 'pending'))
    const b2 = await api.boot(); S.batches = b2.batches
    await refresh()
    S.drawer = ''
    text.value = ''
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
  <div class="mask" @click.self="S.drawer = ''">
    <div ref="panelEl" class="drawer" role="dialog" aria-modal="true" aria-labelledby="studio-import-title" tabindex="-1">
      <header>
        <b id="studio-import-title">导入提示词</b>
        <span class="mono" v-if="last">{{ last.added }} 新增 / {{ last.duplicate }} 重复 / {{ last.total }} 识别</span>
        <div class="grow"></div>
        <label class="file">选择文件<input type="file" accept=".txt,.md,.csv,.json" @change="pickFile" /></label>
        <button class="ghost" @click="S.drawer = ''"><Icon n="x" /></button>
      </header>
      <div class="drawer-body">
        <p class="target" aria-live="polite">
          <template v-if="targetName">导入目标 <strong>{{ targetName }}</strong><span v-if="!targetAvailable">（批次已删除）</span></template>
          <template v-else>请先选择用于创作的批次，再打开导入。</template>
        </p>
        <textarea v-model="text" class="mono" rows="14"
                  placeholder="粘贴 GPT 生成的结构化提示词；支持 001 · 名字 / 正向提示词 / 反向提示词 / 建议比例，也支持 markdown 与中英标签"></textarea>
        <div class="parsebar" aria-live="polite">
          <span v-if="previewing" class="dim">正在解析…</span>
          <template v-else-if="currentPreview">
            <span>有效 <b>{{ currentPreview.prompts }}</b> 条</span>
            <span v-if="currentPreview.duplicate">重复 <b>{{ currentPreview.duplicate }}</b> 条已跳过</span>
            <span>预计 <b>{{ currentPreview.tasks }}</b> 张</span>
            <span v-if="currentPreview.mismatch" class="warn">分隔符数量与条数不一致，导入前会再确认</span>
          </template>
          <span v-else-if="previewError" class="warn">解析失败：{{ previewError }}</span>
          <span v-else class="dim">{{ text.trim() ? '修改后自动解析' : '输入或选择文件后自动解析' }}</span>
        </div>
        <div v-if="currentPreview" class="parse-list">
          <div v-for="(p, i) in currentPreview.preview.slice(0, 5)" :key="i" class="parse-row">
            <b class="mono">{{ String(i + 1).padStart(3, '0') }}</b>
            <span class="pname">{{ p.name }}</span>
            <span class="mono dim">{{ p.ratio }}</span>
            <span class="ptext">{{ p.prompt }}</span>
          </div>
          <details v-if="currentPreview.duplicates.length" class="dupbox">
            <summary>重复项 {{ currentPreview.duplicate }} 条（按当前设置会跳过）</summary>
            <div v-for="(d, i) in currentPreview.duplicates.slice(0, 8)" :key="i" class="parse-row">
              <b class="mono">#{{ d.task }}</b><span class="pname">{{ d.name }}</span><span class="ptext">{{ d.prompt }}</span>
            </div>
          </details>
        </div>
        <div class="opts">
          <div><label class="lbl">统一前缀</label><input v-model="pre" placeholder="masterpiece, very aesthetic" /></div>
          <div><label class="lbl">统一后缀</label><input v-model="postSuffix" placeholder="best quality" /></div>
          <div><label class="lbl">查找替换</label>
            <div class="row"><input v-model="rf" placeholder="原文" /><input v-model="rt" placeholder="替换为" /></div>
          </div>
          <div><label class="lbl" for="import-multiplicity">{{ presetIds.length ? '每组张数' : '每条张数' }}</label>
            <input id="import-multiplicity" v-model.number="multi" type="number" min="1" max="8" :aria-invalid="multiInvalid" />
          </div>
          <fieldset class="preset-field">
            <legend>LoRA 组预设</legend>
            <span v-if="presetLoading" class="hint">正在读取预设…</span>
            <span v-else-if="presetError" class="hint">{{ presetError }} <button type="button" class="ghost tiny" @click="loadPresets">重试</button></span>
            <span v-else-if="!loraPresets.length" class="hint">暂无组预设，沿用批次 LoRA 设置</span>
            <div v-else class="preset-options">
              <article v-for="preset in loraPresets" :key="preset.id" class="preset-option" :aria-label="preset.name"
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
            <small v-if="loraPresets.length" class="hint">{{ presetIds.length ? `已选 ${presetIds.length} 组 · 每条提示词 ${variantsPerPrompt} 张` : '可多选，每条提示词套用所选的每一组；未选时沿用批次 LoRA 设置' }}</small>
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
              <option value="inherit">沿用批次设置</option>
              <option value="on">二次采样 · 放大后重绘（更慢）</option>
              <option value="off">单次直出 · 不放大、不重绘</option>
            </select>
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
              <option value="source">沿用导入条目比例</option>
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
          <div style="grid-column:1/-1"><label class="lbl">通用反向提示词</label>
            <textarea v-model="negAll" rows="2" placeholder="这批里没写反向的条目都用它（留空则用系统默认）"></textarea>
          </div>
          <label class="keepdup"><input v-model="keepDup" type="checkbox" /> 保留重复条目（源文件里有相同内容也全部导入）</label>
        </div>
      </div>
      <footer>
        <span v-if="previewing" class="mono dim" role="status">正在解析…</span>
        <span v-else-if="currentPreview" class="mono" role="status">
          {{ currentPreview.prompts }} 条提示词 · 新增 {{ currentPreview.tasks }} 张<template v-if="currentPreview.duplicate"> · 跳过重复 {{ currentPreview.duplicate }} 条</template>
        </span>
        <div class="grow"></div>
        <button class="ghost" @click="S.drawer = ''">取消</button>
        <button class="ghost" :disabled="busy || previewing || !readyToImport || !text.trim()" @click="runPreview">重新解析</button>
        <button class="ghost" :disabled="busy || !readyToImport || !text.trim()" @click="doImport(false, false)">加入队列</button>
        <button class="primary" :disabled="busy || !readyToImport || !text.trim()" @click="doImport(false, true)">{{ busy ? '处理中…' : '加入并开始' }}</button>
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
</style>
