<script setup lang="ts">
// 左侧创作输入区：只负责提示词与创作工具的输入、编辑和草稿保护。
// 参数与生成按钮在右侧参数区（唯一入口），这里不再重复。
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { S, say } from '../stores/useApp'
import { D, requestFill, canRedo, canUndo, clearDraft, confirmFill, redo, undo } from '../stores/useDraft'
import { api } from '../api'
import { useDialogFocus } from '../stores/useDialog'
import { promptFont } from '../stores/useAppearance'

const emit = defineEmits<{ (e: 'open-tool', kind: 'ai' | 'draw' | 'recipe'): void }>()

const modal = ref(false)
const longPanel = ref<HTMLElement>()
useDialogFocus(modal, longPanel, () => { modal.value = false })

const positiveField = ref<HTMLTextAreaElement>()
const negativeField = ref<HTMLTextAreaElement>()
const longField = ref<HTMLTextAreaElement>()

/** 展开/收起只影响界面：收起不能把「自定义」清成「继承」，否则已写的反向会丢 */
const negOpen = ref(false)
watch(() => D.negMode, mode => { negOpen.value = mode === 'custom' }, { immediate: true })
const charCount = computed(() => D.prompt.length)
const negSummary = computed(() => {
  if (D.negMode === 'off') return '已禁用 · 本次任务不参与负面条件'
  if (D.negMode === 'custom') return D.neg.trim() ? `自定义 · ${D.neg.length} 字` : '自定义（空）→ 将回落到默认负面'
  const inherited = String(S.scopeData?.effective?.universalNeg || S.settings.universalNeg || '').trim()
  return inherited ? `继承批次通用负面 · ${inherited.length} 字` : '继承系统默认负面'
})

const negModeOptions = [
  { v: 'inherit', t: '继承默认' },
  { v: 'custom', t: '自定义' },
  { v: 'off', t: '禁用' },
] as const

function setNegMode(mode: 'inherit' | 'custom' | 'off') {
  D.negMode = mode
  if (mode === 'off') D.neg = ''
  if (mode === 'inherit') D.neg = ''
  if (mode === 'custom') negOpen.value = true
  void nextTick(() => { if (mode === 'custom') negativeField.value?.focus() })
}
function collapseNeg() { negOpen.value = false }

/* ---------------- 标签超市：片段先进暂存栏，再一次性插入 ---------------- */
const tagsOpen = ref(false)
const tagPanel = ref<HTMLElement>()
useDialogFocus(tagsOpen, tagPanel, () => { tagsOpen.value = false })
const tagLoading = ref(false)
const tagError = ref('')
const tagCats = ref<any[]>([])
const tagItems = ref<any[]>([])
const tagTotal = ref(0)
const tagQuery = ref('')
const tagCat = ref(0)
const tagFav = ref(false)
let tagSeq = 0
let tagTimer: number | undefined

async function loadCats() {
  if (tagCats.value.length) return
  try {
    const d = await api.inspirationCategories()
    tagCats.value = d.categories || []
  } catch { /* 分类读取失败不挡搜索 */ }
}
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
    void loadCats()
    void searchTags(true)
  }
}
watch([tagQuery, tagCat, tagFav], queueSearch)
function categoryName(id: number) { return tagCats.value.find(c => c.id === id)?.name || '' }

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

function appendFragments(current: string, frags: string[]) {
  const have = current.toLowerCase()
  const add = frags.filter(f => !have.includes(f.toLowerCase()))
  if (!add.length) return { text: current, added: 0 }
  const tail = current.replace(/[\s,，、]+$/, '')
  return { text: [tail, ...add].filter(Boolean).join(', '), added: add.length }
}

function insertPicked() {
  if (!picked.value.length) return
  const pos = appendFragments(D.prompt, pickedPos.value.map(x => x.frag))
  const negi = appendFragments(D.neg, pickedNeg.value.map(x => x.frag))
  D.prompt = pos.text
  if (negi.added) {
    D.neg = negi.text
    D.negMode = 'custom'
  }
  const total = pos.added + negi.added
  const skipped = picked.value.length - total
  clearPicked()
  if (total) {
    tagsOpen.value = false
    void nextTick(() => {
      const box = pos.added ? positiveField.value : negativeField.value
      box?.focus()
      const len = box?.value.length ?? 0
      box?.setSelectionRange(len, len)
    })
  }
  say(total
    ? `已加入 ${total} 个标签${negi.added ? `（反向 ${negi.added} 个）` : ''}${skipped ? `，${skipped} 个已存在` : ''}`
    : '这些标签已经在提示词里了')
}

/** 中文片段 → 英文标签：按逗号切分，只替换纯中文段 */
let conversionVersion = 0
watch(() => [S.batch, S.scope, D.prompt], () => { conversionVersion++ }, { flush: 'sync' })
onUnmounted(() => { conversionVersion++ })
async function convertChinese() {
  const revision = ++conversionVersion
  const segs = D.prompt.split(/[,，]/).map(x => x.trim()).filter(Boolean)
  const terms = [...new Set(segs.filter(x => /[\u4e00-\u9fa5]/.test(x) && !/[A-Za-z]/.test(x)))]
  if (!terms.length) { say('提示词里没有可转换的中文片段'); return }
  try {
    const { map } = await api.inspirationLookup(terms)
    if (revision !== conversionVersion) return say('草稿或批次已变化，已保留新内容')
    let hits = 0
    const next = segs.map(x => {
      const hit = map[x]
      if (hit?.fragment) { hits++; return hit.fragment }
      return x
    })
    if (!hits) { say('没有匹配到标签，先在标签库里补中文名'); return }
    D.prompt = next.join(', ')
    say(`已转换 ${hits} 个中文标签`)
  } catch (e: any) {
    say('转换失败：' + e.message)
  }
}

async function copyPrompt() {
  try { await navigator.clipboard.writeText(D.prompt); say('已复制提示词') } catch { say('复制失败') }
}

/** 用历史：从右侧当前选中作品载入原始提示词 */
async function useHistory() {
  const imageId = S.detailId
  if (!imageId) return say('先在中央画布选一张作品')
  if (D.loadingFill) return
  const batch = S.batch
  D.loadingFill = true
  try {
    const d = await api.imageDetail(imageId)
    if (S.ws !== 'work' || S.batch !== batch || S.detailId !== imageId) return
    const raw = d.prompts?.raw || d.prompts?.final || ''
    if (!raw.trim()) return say('这张作品没有可用的正向提示词')
    const applied = requestFill(raw, d.prompts?.negative || '', `作品 #${imageId}`, { origin: 'result', imageId })
    say(applied ? '已填入该作品的原始提示词' : '当前草稿非空：请在左侧确认替换或保留')
  } catch (error) {
    say('读取历史提示词失败：' + (error as Error).message)
  } finally {
    D.loadingFill = false
  }
}

async function openLongEditor() {
  modal.value = true
  await nextTick()
  longField.value?.focus()
}
function focusPrompt() {
  void nextTick(() => positiveField.value?.focus())
}
function keydown(event: KeyboardEvent) {
  if (event.isComposing) return
  const meta = event.ctrlKey || event.metaKey
  if (meta && event.altKey && event.key.toLowerCase() === 'z') { event.preventDefault(); undo(); return }
  if (meta && event.altKey && event.key.toLowerCase() === 'y') { event.preventDefault(); redo(); return }
}
onMounted(() => window.addEventListener('keydown', keydown))
onUnmounted(() => {
  window.removeEventListener('keydown', keydown)
  if (tagTimer) clearTimeout(tagTimer)
})
/** 提示词输入区高度随窗口变化保持可用：最小 160px，向下自适应 */
const savedAtText = computed(() => D.savedAt
  ? new Date(D.savedAt).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' })
  : '—')
defineExpose({ focusPrompt })
</script>

<template>
  <section class="comp" aria-label="创作输入区">
    <header class="batchrow">
      <b>提示词编辑</b><div class="grow"></div>
      <span class="draft-state mono" role="status" :title="D.storageError || '草稿自动保存在本批次'">{{ D.storageError ? '未能保存' : D.dirty ? '编辑中' : D.savedAt ? `已存 ${savedAtText}` : '新草稿' }}</span>
    </header>

    <div v-if="D.storageError" class="confirm" role="alert">{{ D.storageError }}</div>
    <div v-if="D.pendingFill" class="confirm" role="alert">
      <div class="confirm-msg">
        载入{{ D.pendingFill.label ? `「${D.pendingFill.label}」` : '新内容' }}会替换当前草稿（{{ D.prompt.length }} 字）
      </div>
      <div class="confirm-acts">
        <button class="ghost tiny" @click="D.pendingFill = null">保留当前</button>
        <button class="primary tiny" @click="confirmFill">替换草稿</button>
      </div>
    </div>

    <div class="promptwrap">
      <div class="ph">
        <span class="plabel">正向提示词</span>
        <span class="mono dim">{{ charCount }} 字</span>
        <div class="grow"></div>
        <button class="ghost tiny fontbtn" :aria-pressed="promptFont === 'mono'"
                :title="promptFont === 'mono' ? '当前等宽字体，点击换成正文无衬线' : '当前正文无衬线，点击换成等宽'"
                @click="promptFont = promptFont === 'mono' ? 'sans' : 'mono'">
          {{ promptFont === 'mono' ? '等宽' : '正文' }}
        </button>
        <button class="ghost tiny" :disabled="!canUndo()" title="撤销（Ctrl+Alt+Z）" @click="undo">撤销</button>
        <button class="ghost tiny" :disabled="!canRedo()" title="重做（Ctrl+Alt+Y）" @click="redo">重做</button>
      </div>
      <div class="prompttools">
        <button class="ghost tiny" :aria-expanded="tagsOpen" @click="toggleTags">标签超市</button>
        <button class="ghost tiny" title="把提示词里的中文标签换成英文片段" @click="convertChinese">中→标签</button>
        <button class="ghost tiny" title="从中央画布选中的作品填入原始提示词" @click="useHistory">用选中作品</button>
        <button class="ghost tiny" @click="copyPrompt">复制</button>
        <button class="ghost tiny" @click="clearDraft">清空</button>
        <button class="ghost tiny" title="全屏长文本编辑" @click="openLongEditor">长文本</button>
      </div>
      <textarea ref="positiveField" v-model="D.prompt" :readonly="D.loadingFill" class="ta pos" aria-label="正向提示词" aria-keyshortcuts="Control+Enter Control+Shift+Enter"
                placeholder="输入正向提示词（支持长篇英文自然语言；{红|蓝} 随机、__通配符__、(word:1.2) 权重）"
                title="支持 {红|蓝} 随机、__通配符__（data/wildcards/*.txt）；权重 (word:1.2) 原样传给 ComfyUI"></textarea>

      <div class="neghead">
        <button class="ghost tiny neg-toggle" :aria-expanded="negOpen" @click="negOpen ? collapseNeg() : setNegMode('custom')">
          {{ negOpen ? '收起反向' : '反向提示词' }}
        </button>
        <span class="neg-sum mono" :class="{ off: D.negMode === 'off' }">{{ negSummary }}</span>
        <div class="negmode" role="group" aria-label="反向提示词方式">
          <button v-for="o in negModeOptions" :key="o.v" class="ghost tiny" :aria-pressed="D.negMode === o.v"
                  :class="{ on: D.negMode === o.v }" @click="setNegMode(o.v)">{{ o.t }}</button>
        </div>
      </div>
      <textarea v-if="negOpen" ref="negativeField" v-model="D.neg" class="ta neg" aria-label="反向提示词"
                placeholder="反向提示词：只作用于本批次新任务；留空则继承默认"></textarea>
    </div>

    <Teleport to="body">
    <div v-if="tagsOpen" class="mask" @click.self="tagsOpen = false">
    <div ref="tagPanel" class="tagpanel" role="dialog" aria-modal="true" aria-label="标签超市" tabindex="-1">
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
    </div>
    </Teleport>

    <nav class="createtools" aria-label="创作工具">
      <button class="ghost" @click="emit('open-tool', 'ai')">AI 灵感抽卡</button>
      <button class="ghost" @click="emit('open-tool', 'draw')">标签与配方</button>
      <button class="ghost" :disabled="!S.batch" title="导入 Markdown 批量提示词" @click="S.drawer = 'import'">批量导入</button>
    </nav>

    <div v-if="modal" class="mask" role="dialog" aria-modal="true" aria-label="长文本编辑"
         @keydown.esc="modal = false" @click.self="modal = false">
      <div ref="longPanel" class="box" tabindex="-1">
        <header><b>长文本编辑</b><span class="mono dim">{{ D.prompt.length }} 字</span><div class="grow"></div>
          <button class="ghost" @click="modal = false">完成</button></header>
        <textarea ref="longField" v-model="D.prompt" class="ta big" aria-label="长文本正向提示词" autofocus></textarea>
        <textarea v-model="D.neg" class="ta big neg" aria-label="长文本反向提示词" placeholder="反向提示词（留空继承默认）"></textarea>
      </div>
    </div>
  </section>
</template>

<style scoped>
.comp{display:flex;flex-direction:column;min-height:0;height:100%;background:var(--bg-surface);
  border-right:1px solid var(--border-subtle);position:relative}
.batchrow{display:flex;align-items:center;gap:var(--sp2);padding:var(--sp2) var(--studio-gutter);flex:0 0 auto;
  border-bottom:1px solid var(--border-subtle)}
.batchsel{flex:1;min-width:0;height:var(--studio-control);font-size:var(--fs-body);
  padding:0 24px 0 8px;text-overflow:ellipsis}
.draft-state{flex:none;color:var(--text-group);font-size:var(--fs-hint)}
.confirm{display:flex;flex-direction:column;gap:var(--sp1);padding:var(--sp2) var(--studio-gutter);
  background:var(--bg-input);border-bottom:1px solid var(--border-subtle);font-size:var(--fs-11-5);color:var(--text-secondary)}
.confirm-acts{display:flex;gap:var(--sp1);justify-content:flex-end}
.promptwrap{flex:1;min-height:0;display:flex;flex-direction:column;gap:var(--sp1);
  padding:var(--sp2) var(--studio-gutter);overflow:auto}
.ph{display:flex;align-items:center;gap:var(--sp2);flex:0 0 auto}
.plabel{font-size:var(--fs-label);color:var(--text-secondary);font-weight:500}
.ta{width:100%;resize:none;font-family:var(--prompt-font,var(--prompt-sans));
  font-size:var(--prompt-fs,15px);line-height:var(--lh-prompt);letter-spacing:.005em}
.pos{flex:1 0 auto;min-height:160px;max-height:72vh}
.pos[style*="height"]{flex-grow:0}
.neg{flex:0 0 auto;min-height:72px;max-height:40vh}
.promptwrap > .ta{resize:vertical}
.prompttools{display:flex;flex-wrap:wrap;gap:var(--sp1);flex:0 0 auto}
.neghead{display:flex;align-items:center;gap:var(--sp2);flex:0 0 auto;flex-wrap:wrap;
  padding-top:var(--sp1);border-top:1px solid var(--border-subtle);margin-top:var(--sp1)}
.neg-sum{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-group);font-size:var(--fs-hint)}
.neg-sum.off{color:var(--warning)}
.negmode{margin-inline-start:auto;display:flex;gap:2px}
.negmode button.on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.createtools{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sp1);flex:0 0 auto;
  padding:var(--sp2) var(--studio-gutter) var(--sp3);border-top:1px solid var(--border-subtle)}
.createtools button{height:var(--studio-action);padding:0 var(--sp1);font-size:var(--fs-12);white-space:nowrap}
.tagpanel{width:min(680px,calc(100vw - 32px));height:min(560px,calc(100dvh - 32px));
  overflow:auto;display:flex;flex-direction:column;gap:var(--sp2);padding:var(--sp3);
  background:var(--bg-surface);border:1px solid var(--border-default);border-radius:var(--r-md);box-shadow:0 18px 48px #000a}
.tphead{display:flex;align-items:center;gap:6px;flex:0 0 auto}
.tpsrch{flex:1;min-width:0;height:24px;font-size:var(--fs-11-5)}
.tpcats{display:flex;gap:4px;flex-wrap:wrap;flex:0 0 auto;max-height:74px;overflow:auto}
.tplist{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:2px}
.tagbtn{display:grid;grid-template-columns:minmax(88px,120px) 1fr;gap:8px;align-items:baseline;text-align:left;
  padding:4px 6px;border:1px solid transparent;border-radius:3px;background:transparent;box-shadow:none}
.tagbtn:hover{background:var(--bg-hover);border-color:var(--border-subtle)}
.tagbtn.on{background:var(--bg-selected);border-color:var(--border-selected)}
.tagbtn b{font-size:var(--fs-11-5);color:var(--text-primary);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tagbtn span{font-size:var(--fs-10-5);color:var(--text-group);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tagbtn .tick{font-style:normal;font-size:var(--fs-9-5);color:var(--accent);text-align:right}
.tpbar{flex:0 0 auto;display:flex;flex-direction:column;gap:4px;padding-top:6px;border-top:1px solid var(--border-subtle)}
.tpchips{display:flex;flex-wrap:wrap;gap:4px;max-height:66px;overflow:auto}
.chip{display:inline-flex;align-items:center;gap:4px;height:20px;padding:0 2px 0 6px;font-size:var(--fs-10-5);
  background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:10px;box-shadow:none;color:var(--text-secondary)}
.chip.neg{border-color:rgba(215,124,124,.45);color:#D99}
.chip i{font-style:normal;opacity:.6;padding:0 3px}
.tpacts{display:flex;align-items:center;gap:6px;justify-content:flex-end}
.tpmsg{padding:10px;font-size:var(--fs-11-5);color:var(--text-group)}
.tpmsg.err{color:var(--danger)}
.tpmore{margin:4px 0 0;padding:4px 6px;font-size:var(--fs-10-5);color:var(--text-group)}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.66);z-index:96;display:flex;align-items:center;justify-content:center}
.box{width:min(900px,94vw);height:min(700px,88vh);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;gap:8px;padding:12px}
.box header{display:flex;align-items:center;gap:8px}
.big{min-height:180px}
.grow{flex:1}
.dim{color:var(--text-group);font-size:var(--fs-10-5)}
.tiny{padding:0 6px;font-size:var(--fs-10-5);line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{background:var(--bg-selected);color:var(--text-primary)}
.batchrow{min-height:calc(43px * var(--ui-scale));background:var(--bg-surface);box-shadow:var(--highlight-top)}
.batchrow b{font-size:var(--fs-13);font-weight:600}
.comp .promptwrap{gap:var(--sp2);padding-block:var(--sp3)}
.ph{gap:var(--sp1)}
.prompttools{order:1;justify-content:space-between;gap:2px}
.prompttools button{padding-inline:4px;font-size:var(--fs-hint)}
.neghead,.ta.neg{order:2}
.comp textarea.ta{border-color:var(--border-subtle);background:var(--bg-input);padding:var(--sp3);line-height:1.7}
.comp textarea.ta:focus{border-color:var(--border-selected);box-shadow:none}
.createtools button{border:1px solid var(--border-default);font-size:var(--fs-card)}
.comp .promptwrap .pos{flex-basis:180px;max-height:none}
.comp .promptwrap .pos[style*="height"]{flex-basis:auto}
</style>
