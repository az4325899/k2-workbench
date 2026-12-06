<script setup lang="ts">
// 常驻提示词编辑器：直接输入 → 建任务 → 入队（与批量导入共用同一套冻结/调度）
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { S, say, refresh, loadScope } from '../stores/useApp'
import { api } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const open = ref(localStorage.getItem('ks_composerOpen') !== '0')
const negOpen = ref(false)
const minHeight = 144
const defaultHeight = 176
const maxHeight = 460
const height = ref(Math.min(maxHeight, Math.max(minHeight, Number(localStorage.getItem('ks_composerH')) || defaultHeight)))
let drag: { id: number; y: number; height: number } | undefined
const prompt = ref('')
const neg = ref('')
const count = ref(1)
const ratio = computed(() => String(S.scopeData?.effective?.ratio || S.settings.ratio || ''))

/* 常用参数就地可改：写入批次层，下一个任务直接生效，不必再进检查器 */
const LAYER_RATIOS = ['1:1', '4:5', '2:3', '3:4', '16:9', '9:16']
const eff = computed(() => (S.scopeData?.effective || S.settings) as Record<string, any>)
const savingParam = ref('')
const paramError = ref('')
/** 就地改参数是异步写库；提交前要等全部写完，任一失败都不能静默用旧值生成 */
const inflightParams = new Set<Promise<void>>()
async function saveParam(key: string, value: any) {
  if (!S.batch) { say('先选择用于创作的批次'); return }
  if (typeof value === 'number' && !Number.isFinite(value)) return
  const batch = S.batch
  savingParam.value = key
  const job = (async () => {
    try {
      await api.setParam(key, value, { scope: 'batch', batch, ids: [] })
      if (S.batch === batch) paramError.value = ''
      if (S.batch === batch) await loadScope()
    } catch (e: any) {
      paramError.value = `参数「${key}」保存失败：${e.message}`
      say(paramError.value)
    }
  })()
  inflightParams.add(job)
  try { await job } finally {
    inflightParams.delete(job)
    if (savingParam.value === key) savingParam.value = ''
  }
}
/** 提交前等全部参数落库；有失败时返回 false，让用户先处理而不是用旧值出图 */
async function settleParams() {
  while (inflightParams.size) await Promise.allSettled([...inflightParams])
  return !paramError.value
}
const numOn = (key: string, fallback: number) => Number(eff.value[key] ?? fallback)
const busy = ref(false)
const modal = ref(false)
const longPanel = ref<HTMLElement>()
useDialogFocus(modal, longPanel, () => { modal.value = false })
const undoTip = ref(false)
const undoMsg = ref('已替换原草稿')
let undoSnap: { p: string; n: string; s: any } | null = null
const undoBusy = ref(false)
/** 单击结果图后按原参数复刻：记录来源作品和参数还原动作 */
const reuse = ref<{ id: number; restore: () => Promise<void> } | null>(null)
let undoTimer: number | undefined

/* 标签超市：把标签库的片段直接插进当前提示词，不必先抽卡 */
const tagsOpen = ref(false)
const tagLoading = ref(false)
const tagError = ref('')
const tagCats = ref<any[]>([])
const tagItems = ref<any[]>([])
const tagTotal = ref(0)
const tagQuery = ref('')
const tagCat = ref(0)
const tagFav = ref(false)
const negativeField = ref<HTMLTextAreaElement>()
let tagSeq = 0
let tagTimer: number | undefined

async function loadCats() {
  if (tagCats.value.length) return
  try {
    const d = await api.inspirationCategories()
    tagCats.value = d.categories || []
  } catch { /* 分类读取失败不挡搜索 */ }
}
/** 服务端筛选 + 相关性排序 + 分页：不再一次拉下 8000 条 */
async function searchTags(reset = true) {
  const seq = ++tagSeq
  if (reset) { tagItems.value = []; tagTotal.value = 0 }
  tagLoading.value = true
  tagError.value = ''
  try {
    const d = await api.inspirationTags({
      q: tagQuery.value.trim(), category: tagCat.value,
      fav: tagFav.value ? 1 : -1, limit: 60, offset: reset ? 0 : tagItems.value.length,
    })
    if (seq !== tagSeq) return
    tagTotal.value = d.total || 0
    tagItems.value = reset ? (d.items || []) : tagItems.value.concat(d.items || [])
  } catch (e: any) {
    if (seq === tagSeq) tagError.value = e.message || '读取标签失败'
  } finally {
    if (seq === tagSeq) tagLoading.value = false
  }
}
function queueSearch() {
  clearTimeout(tagTimer)
  tagTimer = window.setTimeout(() => { void searchTags(true) }, 220)
}
function toggleTags() {
  tagsOpen.value = !tagsOpen.value
  if (tagsOpen.value) {
    open.value = true
    void loadCats()
    void searchTags(true)
  }
}
watch([tagQuery, tagCat, tagFav], queueSearch)
function categoryName(id: number) {
  return tagCats.value.find(c => c.id === id)?.name || ''
}
/* 暂存栏：点标签先收集，最后一次性拼进提示词，避免一条条点 */
type Picked = { id: number; name: string; frag: string; neg: boolean }
const picked = ref<Picked[]>([])
const isPicked = (id: number) => picked.value.some(p => p.id === id)
function toggleTag(t: any) {
  const i = picked.value.findIndex(p => p.id === t.id)
  if (i >= 0) { picked.value.splice(i, 1); return }
  const frag = String(t.fragment || '').trim()
  if (!frag) { say('这条标签没有英文片段'); return }
  picked.value.push({
    id: t.id,
    name: String(t.name_cn || t.name_en || frag),
    frag,
    neg: /反向|排除/.test(categoryName(t.category_id)) || !!t.hard_exclude,
  })
}
const pickedNeg = computed(() => picked.value.filter(p => p.neg))
const pickedPos = computed(() => picked.value.filter(p => !p.neg))
function removePicked(id: number) { const i = picked.value.findIndex(p => p.id === id); if (i >= 0) picked.value.splice(i, 1) }
function clearPicked() { picked.value = [] }

/** 把片段追加到文本光标处；已存在的片段跳过，返回实际加入的条数 */
function appendFragments(current: string, frags: string[]) {
  const have = current.toLowerCase()
  const add = frags.filter(f => !have.includes(f.toLowerCase()))
  if (!add.length) return { text: current, added: 0 }
  const tail = current.replace(/[\s,，、]+$/, '')
  const text = [tail, ...add].filter(Boolean).join(', ')
  return { text, added: add.length }
}
function insertPicked() {
  if (!picked.value.length) return
  const before = { p: prompt.value, n: neg.value }
  const pos = appendFragments(before.p, pickedPos.value.map(x => x.frag))
  const negi = appendFragments(before.n, pickedNeg.value.map(x => x.frag))
  if (negi.added) negOpen.value = true
  prompt.value = pos.text
  neg.value = negi.text
  const total = pos.added + negi.added
  const skipped = picked.value.length - total
  clearPicked()
  void nextTick(() => {
    const box = pos.added ? positiveField.value : negativeField.value
    box?.focus()
    const len = box?.value.length ?? 0
    box?.setSelectionRange(len, len)
  })
  say(total
    ? `已加入 ${total} 个标签${negi.added ? `（反向 ${negi.added} 个）` : ''}${skipped ? `，${skipped} 个已存在` : ''}`
    : '这些标签已经在提示词里了')
}

const source = ref<any>(null)
function replaceDraft(text: string, negative: string, src: any) {
  const same = prompt.value === text && neg.value === (negative || '')
  if (!same && (prompt.value.trim() || neg.value.trim())) {
    undoSnap = { p: prompt.value, n: neg.value, s: source.value }
    undoMsg.value = '已替换原草稿'
    undoTip.value = true
    if (undoTimer) clearTimeout(undoTimer)
    undoTimer = window.setTimeout(() => { undoTip.value = false }, 9000)
  }
  open.value = true
  prompt.value = text
  neg.value = negative
  source.value = src
  return true
}
function undoReplace() {
  if (!undoSnap) return
  prompt.value = undoSnap.p
  neg.value = undoSnap.n
  source.value = undoSnap.s
  undoSnap = null
  undoTip.value = false
  say('已恢复原草稿')
}
/** 中文片段 → 英文标签：按逗号切分，只替换纯中文段，保留其余原文 */
async function convertChinese() {
  const segs = prompt.value.split(/[,，]/).map(x => x.trim()).filter(Boolean)
  const terms = [...new Set(segs.filter(x => /[\u4e00-\u9fa5]/.test(x) && !/[A-Za-z]/.test(x)))]
  if (!terms.length) { say('提示词里没有可转换的中文片段'); return }
  try {
    const { map } = await api.inspirationLookup(terms)
    let hits = 0
    const next = segs.map(x => {
      const hit = map[x]
      if (hit?.fragment) { hits++; return hit.fragment }
      return x
    })
    if (!hits) { say('没有匹配到标签，先在标签库里补中文名'); return }
    undoSnap = { p: prompt.value, n: neg.value, s: source.value }
    undoMsg.value = `已把 ${hits} 个中文片段换成英文标签`
    undoTip.value = true
    if (undoTimer) clearTimeout(undoTimer)
    undoTimer = window.setTimeout(() => { undoTip.value = false }, 9000)
    prompt.value = next.join(', ')
    say(`已转换 ${hits} 个中文标签`)
  } catch (e: any) {
    say('转换失败：' + e.message)
  }
}

function fill(text: string, negative: string, origin: any) {
  return replaceDraft(text, negative, origin)
}

/** 单击工作台结果图：回填该图的正负提示词，并提供参数还原入口 */
function fillFromResult(text: string, negative: string, imageId: number, restore: () => Promise<void>) {
  const ok = replaceDraft(text, negative, { origin: 'result', label: `作品 #${imageId}` })
  if (ok) {
    reuse.value = { id: imageId, restore }
    negOpen.value = Boolean(negative)
  }
  return ok
}
const upBusy = ref(0)
/** 从这张图继续放大重采样：目标为总采样轮次（3/4 次） */
async function upscaleFrom(target: 3 | 4) {
  const job = reuse.value
  if (!job || upBusy.value) return
  const batch = S.batch
  upBusy.value = target
  try {
    const r = await api.imageUpscale(job.id, target, batch)
    say(`已加入第 ${target} 次采样（任务 #${r.task}），放大中`)
    if (S.batch === batch) await refresh()
  } catch (error) {
    say(`追加采样失败：${(error as Error).message}`)
  } finally { upBusy.value = 0 }
}

async function restoreParams() {
  const job = reuse.value
  if (!job || undoBusy.value) return
  undoBusy.value = true
  try {
    await job.restore()
    reuse.value = null
    say('已还原该批次原来的参数')
  } catch (error) {
    say('还原参数失败：' + (error as Error).message)
  } finally { undoBusy.value = false }
}

const draftKey = () => 'ks_draft_' + S.batch
function loadDraft() {
  try {
    const d = JSON.parse(localStorage.getItem(draftKey()) || 'null')
    prompt.value = d?.prompt || ''; neg.value = d?.neg || ''; count.value = d?.count || 1; source.value = d?.source || null
  } catch { /* ignore */ }
}
onMounted(loadDraft)
watch(() => S.batch, () => {
  submitError.value = ''
  undoSnap = null
  undoTip.value = false
  loadDraft()
})
onUnmounted(() => { if (undoTimer) clearTimeout(undoTimer) })
watch([prompt, neg, count, source], () => {
  localStorage.setItem(draftKey(), JSON.stringify({ prompt: prompt.value, neg: neg.value, count: count.value, source: source.value }))
})
watch(open, v => localStorage.setItem('ks_composerOpen', v ? '1' : '0'))


function setHeight(value: number) {
  height.value = Math.min(maxHeight, Math.max(minHeight, value))
  localStorage.setItem('ks_composerH', String(height.value))
}
function startResize(event: PointerEvent) {
  if (event.button !== 0 || drag) return
  const handle = event.currentTarget as HTMLElement
  handle.focus()
  handle.setPointerCapture(event.pointerId)
  drag = { id: event.pointerId, y: event.clientY, height: height.value }
}
function resizeEditor(event: PointerEvent) {
  if (drag?.id === event.pointerId) setHeight(drag.height + drag.y - event.clientY)
}
function endResize(event: PointerEvent) {
  if (drag?.id === event.pointerId) drag = undefined
}
function resizeWithKeys(event: KeyboardEvent) {
  const values: Record<string, number> = {
    ArrowUp: height.value + 16, ArrowDown: height.value - 16, Home: minHeight, End: maxHeight,
  }
  if (!Object.hasOwn(values, event.key)) return
  event.preventDefault()
  setHeight(values[event.key]!)
}

const submitError = ref('')
/** front = true：插队到队列最前，当前这张跑完立刻生成它（不打断正在跑的） */
async function generate(front = false) {
  if (busy.value || modal.value || S.drawer || S.settingsOpen || S.picker || document.querySelector('[data-command-palette]')) return
  if (!S.batch) { submitError.value = '请先在作品画廊新建或选择用于创作的批次'; return }
  if (!prompt.value.trim()) { submitError.value = '先写提示词'; return }
  if (!Number.isInteger(count.value) || count.value < 1 || count.value > 32) {
    submitError.value = '张数须为 1 到 32 的整数'
    return
  }
  const batch = S.batch
  busy.value = true
  submitError.value = ''
  try {
    if (!(await settleParams())) {
      submitError.value = paramError.value || '批次参数还没保存成功，请重试后再生成'
      return
    }
    const scope = S.scope === 'global' ? 'global' : 'batch'
    const result = await api.compose(batch, prompt.value, neg.value, count.value, ratio.value, scope, source.value, [], front)
    if (!result.ok) {
      const message = `已创建 ${result.count} 个任务，入队失败：${result.error || '请检查队列状态'}`
      if (S.batch === batch) submitError.value = message
      else say(message)
    } else {
      const message = result.front
        ? `已插队 ${result.count} 张：当前这张跑完就轮到它`
        : result.appended
          ? `已追加 ${result.count} 个任务`
          : `已创建 ${result.count} 个任务并启动队列`
      say(message + (result.warn ? `。${result.warn}` : ''))
    }
  } catch (error) {
    const message = '提交失败：' + (error as Error).message
    if (S.batch === batch) submitError.value = message
    else say(message)
  } finally {
    if (S.batch === batch) await refresh()
    busy.value = false
  }
}
function editorShortcut(event: KeyboardEvent) {
  if (event.isComposing || event.repeat || !(event.ctrlKey || event.metaKey) || event.key !== 'Enter') return
  event.preventDefault()
  void generate(event.shiftKey)
}
async function copyPrompt() {
  try { await navigator.clipboard.writeText(prompt.value); say('已复制提示词') } catch { say('复制失败') }
}
function clearAll() {
  source.value = null
  reuse.value = null
  prompt.value = ''
  neg.value = ''
  say('已清空草稿')
}
function useHistory() {
  if (!S.detailId) return say('先在画布点选一张作品')
  const batch = S.batch
  api.imageDetail(S.detailId).then(d => {
    if (S.batch !== batch) return
    replaceDraft(d.prompts?.raw || d.prompts?.final || '', d.prompts?.negative || '', d.created_from || null)
    say('已填入该作品的原始提示词')
  }).catch(error => say('读取历史提示词失败：' + error.message))
}
const positiveField = ref<HTMLTextAreaElement>()
const longField = ref<HTMLTextAreaElement>()
async function openLongEditor() {
  modal.value = true
  await nextTick()
  longField.value?.focus()
}
async function focusPrompt() {
  open.value = true
  await nextTick()
  positiveField.value?.focus()
}
defineExpose({ fill, focusPrompt, fillFromResult })
</script>

<template>
  <div class="comp" :style="{ '--composer-height': open ? height + 'px' : 'var(--studio-toolbar)' }">
    <div v-if="open" class="grip" role="separator" tabindex="0" aria-orientation="horizontal"
         aria-label="调整提示词编辑器高度" aria-controls="workbench-prompt-body"
         :aria-valuemin="minHeight" :aria-valuemax="maxHeight" :aria-valuenow="height"
         title="拖动调整高度，双击恢复默认"
         @pointerdown="startResize" @pointermove="resizeEditor" @lostpointercapture="endResize"
         @keydown="resizeWithKeys" @dblclick="setHeight(defaultHeight)"></div>
    <div class="hd scroll">
      <button class="ghost prompt-toggle" :aria-expanded="open" aria-controls="workbench-prompt-body"
              :title="open ? '收起编辑器' : '展开编辑器'" @click="open = !open">
        <span class="prompt-chevron" aria-hidden="true"></span>提示词草稿
      </button>
      <div class="prompt-tools" role="group" aria-label="提示词工具">
        <button class="ghost tiny" :aria-expanded="tagsOpen && open" title="从标签超市插入标签片段" @click="toggleTags">标签</button>
        <button class="ghost tiny" title="把提示词里的中文标签换成英文片段" @click="convertChinese">中→标签</button>
        <button class="ghost tiny" title="从选中作品填入原始提示词" @click="useHistory">用历史</button>
        <button class="ghost tiny" @click="copyPrompt">复制</button>
        <button class="ghost tiny" @click="clearAll">清空</button>
        <button class="ghost tiny" @click="openLongEditor">长文本</button>
      </div>
    </div>

    <!-- 标签超市：分类浏览 + 搜索，点一下插入到光标处 -->
    <div v-if="tagsOpen && open" class="tagpanel" role="dialog" aria-label="标签超市" @keydown.esc.stop="tagsOpen = false">
      <div class="tphead">
        <input v-model="tagQuery" class="tpsrch" type="search" placeholder="搜索标签 / 英文片段" aria-label="搜索标签" />
        <button class="ghost tiny" :class="{ on: tagFav }" title="只看收藏标签" @click="tagFav = !tagFav">收藏</button>
        <div class="grow"></div>
        <span class="mono dim">{{ tagItems.length }} / {{ tagTotal }}</span>
        <button class="ghost tiny" @click="tagsOpen = false">关闭</button>
      </div>
      <div class="tpcats">
        <button class="ghost tiny" :class="{ on: tagCat === 0 }" @click="tagCat = 0">全部 {{ tagTotal }}</button>
        <button v-for="c in tagCats" :key="c.id" class="ghost tiny" :class="{ on: tagCat === c.id }"
                @click="tagCat = c.id">{{ c.name }} {{ c.count || 0 }}</button>
      </div>
      <div v-if="tagLoading" class="tpmsg">正在读取标签…</div>
      <div v-else-if="tagError" class="tpmsg err" role="alert">
        读取标签失败：{{ tagError }}
        <button class="ghost tiny" @click="searchTags(true)">重试</button>
      </div>
      <div v-else-if="!tagItems.length" class="tpmsg">没有匹配的标签</div>
      <div v-else class="tplist">
        <button v-for="t in tagItems" :key="t.id" type="button" class="tagbtn"
                :class="{ on: isPicked(t.id) }" :title="t.meaning || t.fragment" @click="toggleTag(t)">
          <b>{{ t.name_cn }}</b>
          <span>{{ t.fragment }}</span>
          <i class="tick">{{ isPicked(t.id) ? '已选' : '' }}</i>
        </button>
        <button v-if="tagItems.length < tagTotal" class="ghost tiny tpmore" :disabled="tagLoading"
                @click="searchTags(false)">{{ tagLoading ? '加载中…' : `加载更多（还有 ${tagTotal - tagItems.length} 条）` }}</button>
      </div>
      <div class="tpbar">
        <div class="tpchips">
          <span v-if="!picked.length" class="dim">点标签先加到这里，可多选，最后一次性插入</span>
          <button v-for="p in picked" :key="p.id" type="button" class="chip" :class="{ neg: p.neg }"
                  :title="p.frag" @click="removePicked(p.id)">
            <span>{{ p.name }}</span><i>×</i>
          </button>
        </div>
        <div class="tpacts">
          <span class="mono dim">{{ picked.length }} 个</span>
          <button class="ghost tiny" :disabled="!picked.length" @click="clearPicked">清空</button>
          <button class="primary tiny" :disabled="!picked.length" @click="insertPicked">加入提示词</button>
        </div>
      </div>
    </div>

    <div v-show="open" id="workbench-prompt-body" class="body">
      <div class="fields scroll">
        <div v-if="reuse" class="reuseBar">
          <span>作品 #{{ reuse.id }}：已回填提示词与参数，种子随机</span>
          <button class="ghost tiny" :disabled="undoBusy" @click="restoreParams">{{ undoBusy ? '还原中…' : '还原原参数' }}</button>
          <div class="grow"></div>
          <span class="mono dim">继续放大</span>
          <button class="ghost tiny" :disabled="!!upBusy" title="在原图基础上追加 1 轮放大重采样"
                  @click="upscaleFrom(3)">{{ upBusy === 3 ? '入队中…' : '采样到 3 次' }}</button>
          <button class="ghost tiny" :disabled="!!upBusy" title="在原图基础上追加 2 轮放大重采样，更大也更慢"
                  @click="upscaleFrom(4)">{{ upBusy === 4 ? '入队中…' : '采样到 4 次' }}</button>
        </div>
        <div v-if="undoTip" class="undoTip">
          <span>{{ undoMsg }}</span>
          <button class="ghost tiny" @click="undoReplace">撤销</button>
          <button class="ghost tiny" @click="undoTip = false">知道了</button>
        </div>
        <textarea ref="positiveField" v-model="prompt" class="ta mono" aria-label="正向提示词"
                  placeholder="输入正向提示词，Ctrl+Enter 生成" title="支持 {红|蓝} 随机、__通配符__（data/wildcards/*.txt）；权重 (word:1.2) 原样传给 ComfyUI" @keydown="editorShortcut"></textarea>
        <div v-if="negOpen" class="negrow">
          <textarea ref="negativeField" v-model="neg" class="ta neg mono" aria-label="反向提示词" placeholder="反向提示词（可留空，使用默认）"
                    rows="2" @keydown="editorShortcut"></textarea>
        </div>
      </div>
      <div v-if="submitError || paramError" class="submit-error" role="alert">{{ submitError || paramError }}</div>
      <div class="row">
        <button class="ghost tiny" :aria-expanded="negOpen" @click="negOpen = !negOpen">{{ negOpen ? '收起反向' : '反向提示词' }}</button>
        <div class="batch-controls" role="group" aria-label="批次参数">
          <label class="num" title="采样步数。写入当前批次，下一个任务直接生效">步数
            <input class="mono pin" type="number" min="1" max="60" :value="numOn('steps', 8)"
                   :disabled="savingParam === 'steps'"
                   @change="saveParam('steps', +($event.target as HTMLInputElement).value)" />
          </label>
          <label class="num" title="CFG。写入当前批次，下一个任务直接生效">CFG
            <input class="mono pin" type="number" min="1" max="30" step="0.5" :value="numOn('cfg', 1)"
                   :disabled="savingParam === 'cfg'"
                   @change="saveParam('cfg', +($event.target as HTMLInputElement).value)" />
          </label>
          <label class="num" title="画幅比例。写入当前批次，下一个任务直接生效">比例
            <select class="mono psel" :value="String(eff.ratio || '2:3')" :disabled="savingParam === 'ratio'"
                    @change="saveParam('ratio', ($event.target as HTMLSelectElement).value)">
              <option v-for="r in LAYER_RATIOS" :key="r" :value="r">{{ r }}</option>
            </select>
          </label>
        </div>
        <div class="grow"></div>
        <label class="num">张数
          <input v-model.number="count" type="number" min="1" max="32" class="mono pin" />
        </label>
        <button class="primary" :disabled="busy"
                :title="`按当前提示词新建 ${count} 个任务；队列空闲时自动开始，正在运行则追加。按住 Shift 点击 = 插队（当前这张跑完就生成它），也可 Shift+Ctrl+Enter`"
                @click="generate($event.shiftKey)">
          {{ busy ? '提交中…' : `${['running', 'draining'].includes(String(S.stat.mode)) ? '追加' : '生成'} ${count} 张` }}
        </button>
      </div>
    </div>

    <div v-if="modal" class="mask" role="dialog" aria-modal="true" aria-label="长文本编辑" @keydown.esc="modal = false" @click.self="modal = false">
      <div ref="longPanel" class="box" tabindex="-1">
        <header><b>长文本编辑</b><div class="grow"></div>
          <button class="ghost" @click="modal = false">完成</button></header>
        <textarea ref="longField" v-model="prompt" class="ta mono big" aria-label="长文本正向提示词" autofocus></textarea>
        <textarea v-model="neg" class="ta mono big neg" placeholder="反向提示词"></textarea>
      </div>
    </div>
  </div>
</template>

<style scoped>
.comp{position:relative;border-top:1px solid var(--border-subtle);background:var(--bg-surface);
  height:var(--composer-height);display:flex;flex-direction:column;flex:0 0 auto}
.grip{position:absolute;top:-5px;left:0;right:0;height:10px;cursor:ns-resize;z-index:2;touch-action:none;
  display:grid;place-items:center}
.grip::after{content:'';width:40px;height:3px;border-radius:2px;background:var(--text-group)}
.grip:hover::after,.grip:focus-visible::after{background:var(--text-primary)}
.hd{display:flex;align-items:center;gap:var(--sp2);padding:0 var(--studio-gutter);height:calc(var(--studio-toolbar) - 1px);
  flex:0 0 auto;overflow-x:auto;overflow-y:hidden;white-space:nowrap}
.hd button{height:var(--studio-control);flex:none}
.prompt-toggle{display:flex;align-items:center;gap:var(--sp2);padding:0 var(--sp2) 0 var(--sp1);color:var(--text-primary);
  font-size:var(--fs-13);font-weight:600}
.prompt-chevron{width:6px;height:6px;border-right:1px solid currentColor;border-bottom:1px solid currentColor;transform:rotate(-45deg)}
.prompt-toggle[aria-expanded=true] .prompt-chevron{transform:rotate(45deg) translateY(-2px)}
.prompt-tools{margin-inline-start:auto;display:flex;gap:var(--sp1)}
.prompt-tools button,.body .row > .ghost{padding:0 var(--sp2);font-size:var(--fs-12);border-color:transparent}
.prompt-tools [aria-expanded=true],.body .row > [aria-expanded=true]{background:var(--bg-selected);color:var(--text-primary)}
.submit-error{color:var(--danger);font-size:var(--fs-11);line-height:1.4;max-height:3em;overflow:auto;flex:0 0 auto}
.dim{color:var(--text-group);font-size:var(--fs-10-5)}
.grow{flex:1}
.tiny{padding:0 6px;font-size:var(--fs-10-5);line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.body{flex:1;min-height:0;display:flex;flex-direction:column;gap:var(--sp2);padding:0 var(--studio-gutter) var(--sp2)}
.fields{flex:1;min-height:0;display:flex;flex-direction:column;gap:var(--sp2)}
.fields > .ta{min-height:56px}
.fields > :not(.ta){flex-shrink:0}
.reuseBar{display:flex;align-items:center;gap:6px;padding:2px 8px;font-size:var(--fs-11);color:var(--text-secondary);
  background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:3px;flex-wrap:wrap}
.reuseBar button{flex:none}
.undoTip{display:flex;align-items:center;gap:var(--sp2);padding:2px var(--sp2);font-size:var(--fs-12);color:var(--text-secondary);
  background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm)}
.undoTip button{flex:none}
.tagpanel{position:absolute;bottom:calc(100% + 6px);left:0;z-index:30;width:min(620px,96%);
  max-height:min(62vh,560px,max(120px,100dvh - var(--composer-height) - 100px));overflow:auto;
  display:flex;flex-direction:column;gap:6px;padding:8px;background:var(--bg-surface);
  border:1px solid var(--border-default);border-radius:var(--r-md);box-shadow:0 18px 48px #000a}
.tphead{display:flex;align-items:center;gap:6px;flex:0 0 auto}
.tpsrch{flex:1;min-width:0;height:24px;font-size:var(--fs-11-5)}
.tpcats{display:flex;gap:4px;flex-wrap:wrap;flex:0 0 auto;max-height:74px;overflow:auto}
.tplist{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:2px}
.tagbtn{display:grid;grid-template-columns:minmax(88px,120px) 1fr;gap:8px;align-items:baseline;text-align:left;
  padding:4px 6px;border:1px solid transparent;border-radius:3px;background:transparent;box-shadow:none}
.tagbtn:hover{background:var(--bg-hover);border-color:var(--border-subtle)}
.tagbtn.on{background:var(--bg-selected);border-color:var(--border-selected)}
.tagbtn .tick{font-style:normal;font-size:var(--fs-9-5);color:var(--accent);text-align:right}
.tpbar{flex:0 0 auto;display:flex;flex-direction:column;gap:4px;padding-top:6px;border-top:1px solid var(--border-subtle)}
.tpchips{display:flex;flex-wrap:wrap;gap:4px;max-height:66px;overflow:auto}
.chip{display:inline-flex;align-items:center;gap:4px;height:20px;padding:0 2px 0 6px;font-size:var(--fs-10-5);
  background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:10px;box-shadow:none;color:var(--text-secondary)}
.chip:hover{border-color:var(--border-default);color:var(--text-primary)}
.chip.neg{border-color:rgba(215,124,124,.45);color:#D99}
.chip i{font-style:normal;opacity:.6;padding:0 3px}
.tpacts{display:flex;align-items:center;gap:6px;justify-content:flex-end}
.tagbtn b{font-size:var(--fs-11-5);color:var(--text-primary);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tagbtn span{font-size:var(--fs-10-5);color:var(--text-group);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tpmsg{padding:10px;font-size:var(--fs-11-5);color:var(--text-group)}
.tpmsg.err{color:var(--danger)}
.tpmore{margin:4px 0 0;padding:4px 6px;font-size:var(--fs-10-5);color:var(--text-group)}
.ta{flex:1;min-height:48px;resize:none;font-size:var(--fs-12-5);line-height:1.55}
.negrow{flex:0 0 auto}
.neg{opacity:.9}
.body .row,.batch-controls{display:flex;align-items:center;gap:var(--sp1) var(--sp2);flex-wrap:wrap}
.body .row{flex:0 0 auto}
.body .row > .ghost{height:var(--studio-control)}
.body .row > .primary{height:var(--studio-action);padding:0 var(--sp3);white-space:nowrap}
.batch-controls{padding-inline-start:var(--sp2);border-inline-start:1px solid var(--border-subtle)}
.num{display:flex;align-items:center;gap:var(--sp1);font-size:var(--fs-12);color:var(--text-secondary);white-space:nowrap}
.num .pin,.num .psel{height:var(--studio-control);font-size:var(--fs-12)}
.num .pin{width:52px;padding:0 var(--sp1);text-align:right}
.num .psel{width:64px;padding:0 24px 0 var(--sp1);background-position:calc(100% - 12px) center,calc(100% - 7px) center}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.66);z-index:96;display:flex;align-items:center;justify-content:center}
.box{width:min(900px,94vw);height:min(700px,88vh);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;gap:8px;padding:12px}
.box header{display:flex;align-items:center;gap:8px}
.big{min-height:180px}
</style>
