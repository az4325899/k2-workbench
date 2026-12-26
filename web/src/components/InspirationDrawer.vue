<script setup lang="ts">
/**
 * 灵感抽卡抽屉（RC1.6）
 * 标签四态：未选 → 选中 → 锁定 → 排除；锁定标签永不因重抽改变。
 * 结果可编辑、可收藏、可加入当前批次（先冻结预览，再确认入队）。
 */
import { computed, reactive, ref, watch } from 'vue'
import { useDialogFocus } from '../stores/useDialog'
import { S, say, refresh } from '../stores/useApp'
import { D } from '../stores/useDraft'
import Icon from './Icon.vue'

type State = 'sel' | 'lock' | 'exc'
type CatMode = { mode: 'auto' | 'random' | 'off'; min: number; max: number }
type Pick = { category_id: number; category_name: string; tag_id: number; name_cn: string; fragment: string; locked: boolean }
type AiItem = {
  index: number; status: string; title?: string; concept?: string; prompt?: string; negative?: string
  tags?: string[]; locked_tags?: string[]; suggested_lora_categories?: string[]; ratio_suggestion?: string
  error?: string; picked?: boolean; editing?: boolean
}

const open = ref(false)
const tab = ref<'draw' | 'ai' | 'recipe' | 'asset'>('draw')
const busy = ref('')
const cats = ref<any[]>([])
const tags = ref<any[]>([])
const sel = reactive<Record<number, State>>({})
const modes = reactive<Record<number, CatMode>>({})
const seed = ref(0)
const picks = ref<Pick[]>([])
const drawWarn = ref<string[]>([])
const activeCat = ref(0)
const q = ref('')
const manage = ref(false)
const editing = ref<any>(null)
const newCat = ref('')
const srcInfo = ref<any>(null)

const profiles = ref<any[]>([])
const activeProfile = ref(0)
const aiMode = ref('expand')
const aiCount = ref(5)
const freedom = ref(0.6)
const aiLength = ref('normal')
const aiSystem = ref('')
const upgradePrompt = ref('')
const aiItems = ref<AiItem[]>([])
const aiBatch = ref(0)
const aiWarn = ref<string[]>([])
const aiErr = ref('')
const showProfile = ref(false)
const pf = reactive({ id: 0, name: '默认', base_url: 'https://api.deepseek.com', model: 'deepseek-chat', api_key: '', timeout: 90, max_tokens: 2048, temperature: 0.9, concurrency: 2, system_prompt: '' })

const recipes = ref<any[]>([])
const recipeName = ref('')
const prompts = ref<any[]>([])
const promptQ = ref('')
const preview = ref<any>(null)
const queueBusy = ref(false)
watch(() => S.batch, () => { preview.value = null })

function req(path: string, body?: any, method = 'POST') {
  return fetch('/api/inspiration/' + path, body === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }).then(async r => {
    const d = await r.json().catch(() => ({}))
    if (!r.ok || d.ok === false) throw new Error(d.error || d.detail || `请求失败（${r.status}）`)
    return d
  })
}
function aiReq(path: string, body?: any, method = 'POST') {
  return fetch('/api/creative/ai/' + path, body === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }).then(async r => {
    const d = await r.json().catch(() => ({}))
    if (!r.ok || d.ok === false) throw new Error(d.error || d.detail || `请求失败（${r.status}）`)
    return d
  })
}

async function loadCatalog() {
  const d = await req('catalog', undefined, 'GET')
  // 在线标签包（抽取数量为 0）只用于提示词面板浏览，不进抽卡侧栏
  cats.value = (d.categories || []).filter((c: any) => Number(c.draw_max) > 0)
  tags.value = d.tags || []
  for (const c of cats.value) {
    if (!modes[c.id]) modes[c.id] = { mode: 'auto', min: c.draw_min || 1, max: c.draw_max || c.draw_min || 1 }
  }
  if (!activeCat.value && cats.value.length) activeCat.value = cats.value[0].id
}

const byCategory = computed(() => {
  const groups = new Map<number, any[]>()
  for (const t of tags.value) {
    const entries = groups.get(t.category_id)
    if (entries) entries.push(t)
    else groups.set(t.category_id, [t])
  }
  return groups
})
const tagsOf = (cid: number) => byCategory.value.get(cid) || []
const shown = computed(() => {
  const s = q.value.trim().toLowerCase()
  let list = activeCat.value ? tagsOf(activeCat.value) : tags.value
  if (s) list = tags.value.filter(t => (t.name_cn || '').toLowerCase().includes(s) || (t.fragment || '').toLowerCase().includes(s))
  return list.slice(0, 200)
})
const counts = computed(() => {
  const c = { sel: 0, lock: 0, exc: 0 }
  for (const v of Object.values(sel)) c[v]++
  return c
})
const pickedIds = computed(() => new Set(picks.value.map(p => p.tag_id)))

function cycle(id: number) {
  const cur = sel[id]
  if (!cur) sel[id] = 'sel'
  else if (cur === 'sel') sel[id] = 'lock'
  else if (cur === 'lock') sel[id] = 'exc'
  else delete sel[id]
}

/** 管理模式下点标签 = 编辑；普通模式 = 四态循环 */
function onChip(t: any) {
  if (manage.value) {
    editing.value = { id: t.id, name_cn: t.name_cn, name_en: t.name_en || '', fragment: t.fragment || '',
                      guide: t.guide || '', weight: t.weight ?? 1 }
    return
  }
  cycle(t.id)
}
function newTag() {
  editing.value = { id: 0, name_cn: '', name_en: '', fragment: '', guide: '', weight: 1 }
}
async function saveTag() {
  const e = editing.value
  if (!e?.name_cn?.trim()) return say('中文名称不能为空')
  if (!activeCat.value) return say('先在左侧选择一个分类')
  busy.value = 'tag'
  try {
    const body = { ...e, category_id: activeCat.value }
    if (e.id) await req('tags/' + e.id, body, 'PATCH')
    else await req('tags', body)
    editing.value = null
    await loadCatalog()
    say(e.id ? '标签已更新' : '标签已创建')
  } catch (err: any) { say('保存失败：' + err.message) } finally { busy.value = '' }
}
async function delTag(t: any) {
  if (!confirm(`删除标签「${t.name_cn}」？已有作品不受影响。`)) return
  try {
    await req('tags/' + t.id, undefined, 'DELETE')
    if (editing.value?.id === t.id) editing.value = null
    for (const k of Object.keys(sel)) if (+k === t.id) delete sel[+k]
    picks.value = picks.value.filter(x => x.tag_id !== t.id)
    await loadCatalog()
  } catch (e: any) { say(e.message) }
}
async function addCategory() {
  const name = newCat.value.trim()
  if (!name) return
  try {
    await req('categories', { name })
    newCat.value = ''
    await loadCatalog()
    say('分类已创建')
  } catch (e: any) { say(e.message) }
}

async function doDraw(fresh = false) {
  busy.value = 'draw'
  if (fresh) seed.value = 0
  try {
    const draws = cats.value.map(c => {
      const m = modes[c.id] || { mode: 'auto', min: 1, max: 1 }
      const ids = tagsOf(c.id).filter(t => sel[t.id] === 'sel').map(t => t.id)
      const lock = tagsOf(c.id).filter(t => sel[t.id] === 'lock').map(t => t.id)
      const exc = tagsOf(c.id).filter(t => sel[t.id] === 'exc').map(t => t.id)
      return {
        category_id: c.id,
        mode: m.mode === 'off' ? 'off' : (m.mode === 'random' ? 'random' : (ids.length ? 'fixed' : 'off')),
        count_min: m.min, count_max: Math.max(m.min, m.max),
        fixed_tag_ids: ids, locked_tag_ids: lock, excluded_tag_ids: exc,
      }
    })
    const d = await req('draw', { seed: seed.value || 0, draws, exclude_recent: 30 })
    picks.value = d.picks || []
    drawWarn.value = d.warnings || []
    seed.value = d.seed
    say(`抽到 ${picks.value.length} 个标签（seed ${d.seed}）`)
  } catch (e: any) { say('抽卡失败：' + e.message) } finally { busy.value = '' }
}
async function redrawCat(cid: number) {
  try {
    const m = modes[cid] || { mode: 'auto', min: 1, max: 1 }
    const ids = tagsOf(cid).filter(t => sel[t.id] === 'sel').map(t => t.id)
    const lock = tagsOf(cid).filter(t => sel[t.id] === 'lock').map(t => t.id)
    const exc = tagsOf(cid).filter(t => sel[t.id] === 'exc').map(t => t.id)
    const d = await req('draw/category', {
      category_id: cid, seed: 0, mode: m.mode === 'random' ? 'random' : (ids.length ? 'fixed' : 'off'),
      count_min: m.min, count_max: Math.max(m.min, m.max),
      fixed_tag_ids: ids, locked_tag_ids: lock, excluded_tag_ids: exc,
    })
    const keep = picks.value.filter(p => p.category_id !== cid)
    picks.value = [...keep, ...(d.picks || [])]
    drawWarn.value = d.warnings || []
  } catch (e: any) { say('重抽失败：' + e.message) }
}
function lockPicks() {
  for (const p of picks.value) sel[p.tag_id] = 'lock'
  say(`已锁定 ${picks.value.length} 个标签，重抽不会改变它们`)
}
function unlockAll() {
  for (const k of Object.keys(sel)) if (sel[+k] === 'lock') sel[+k] = 'sel'
  say('已解除全部锁定')
}
function clearSel() {
  for (const k of Object.keys(sel)) delete sel[+k]
  picks.value = []
}

/** 不经 AI，直接把抽到的标签拼成可用的英文提示词（离线可用） */
function composeFromPicks() {
  if (!picks.value.length) return say('先抽一次标签')
  const text = picks.value.map(p => p.fragment).filter(Boolean).join(', ')
  emit('fill', text, '', { origin: 'tags', tags: picks.value.map(p => p.name_cn), locked_tags: picks.value.filter(p => p.locked).map(p => p.name_cn), draw_seed: seed.value })
  open.value = false
  say('已填入编辑器（未调用 AI）')
}

// ---------------------------------------------------------------- AI
async function loadProfiles() {
  try {
    const d = await aiReq('profiles', undefined, 'GET')
    profiles.value = d.items || []
    activeProfile.value = d.active_id || (profiles.value[0]?.id || 0)
    const p = profiles.value.find(x => x.id === activeProfile.value)
    if (p) { pf.id = p.id; pf.name = p.name; pf.base_url = p.base_url; pf.model = p.model; pf.timeout = p.timeout; pf.max_tokens = p.max_tokens; pf.temperature = p.temperature; pf.concurrency = p.concurrency; pf.system_prompt = p.system_prompt || '' }
  } catch { /* 未配置服务时保持空 */ }
}
async function saveProfile() {
  busy.value = 'pf'
  try {
    const body: any = { ...pf }
    if (!body.api_key) delete body.api_key
    if (pf.id) await aiReq('profiles/' + pf.id, body, 'PATCH')
    else await aiReq('profiles', body)
    await loadProfiles()
    say('AI 服务配置已保存（Key 加密存储，不回显）')
  } catch (e: any) { say('保存失败：' + e.message) } finally { busy.value = '' }
}
async function testProfile() {
  if (!pf.id) return say('先保存配置再测试')
  busy.value = 'test'
  try {
    const d = await aiReq(`profiles/${pf.id}/test`, {})
    say(d.ok ? `连接正常（${d.latency_ms}ms，${d.models_count ?? 0} 个模型）` : `失败：${d.error || '未知原因'}`)
  } catch (e: any) { say('测试失败：' + e.message) } finally { busy.value = '' }
}
async function activateProfile(id: number) {
  try { await aiReq(`profiles/${id}/activate`, {}); await loadProfiles(); say('已切换 AI 服务') }
  catch (e: any) { say(e.message) }
}
async function aiGenerate() {
  if (aiMode.value === 'upgrade' && !upgradePrompt.value.trim()) return say('请填写待升级的提示词')
  if (!activeProfile.value) { showProfile.value = true; return say('先在右侧配置一个 AI 服务（也可直接用标签拼提示词）') }
  busy.value = 'ai'
  aiErr.value = ''
  try {
    const d = await aiReq('generate', {
      profile_id: activeProfile.value, mode: aiMode.value, count: aiCount.value,
      source_prompt: aiMode.value === 'upgrade' ? upgradePrompt.value.trim() : undefined,
      draws: [{ tags: picks.value.map(p => ({ name_cn: p.name_cn, fragment: p.fragment })), locked: picks.value.filter(p => p.locked).map(p => p.name_cn), excluded: [] }],
      freedom: freedom.value, length: aiLength.value, system_prompt: aiSystem.value || undefined,
      save: true,
    })
    aiBatch.value = d.batch_id
    aiItems.value = (d.items || []).map((x: any) => ({ ...x, picked: x.status === 'ok' }))
    aiWarn.value = d.warnings || []
    say(`AI 生成 ${aiItems.value.filter(x => x.status === 'ok').length}/${aiItems.value.length} 条`)
  } catch (e: any) { aiErr.value = e.message; say('生成失败：' + e.message) } finally { busy.value = '' }
}
async function retryItem(it: AiItem) {
  busy.value = 'retry' + it.index
  try {
    const d = await aiReq(`batches/${aiBatch.value}/items/${it.index}/retry`, {})
    const row = d.item || d
    aiItems.value = aiItems.value.map(x => x.index === it.index ? { ...row, picked: true } : x)
    say('已重生成该条')
  } catch (e: any) { say('重试失败：' + e.message) } finally { busy.value = '' }
}
function dropItem(it: AiItem) { aiItems.value = aiItems.value.filter(x => x.index !== it.index) }
async function favItem(it: AiItem) {
  try {
    await req('prompts', { title: it.title || '未命名', prompt: it.prompt, negative: it.negative || '', concept: it.concept || '', tags: it.tags || [], source: 'ai' })
    say('已收藏到提示词资产')
  } catch (e: any) { say(e.message) }
}
function useItem(it: AiItem) {
  emit('fill', it.prompt || '', it.negative || '', { origin: 'ai', ai_mode: aiMode.value, title: it.title, concept: it.concept, tags: it.tags || [], locked_tags: it.locked_tags || [] })
  open.value = false
}

// ---------------------------------------------------------------- 入队
async function queueSelected() {
  if (queueBusy.value) return
  const chosen = aiItems.value.filter(x => x.picked && x.status === 'ok' && x.prompt)
  if (!chosen.length) return say('先勾选要生成的条目')
  queueBusy.value = true
  preview.value = null
  try {
    const d = await fetch('/api/inspiration/queue/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        batch_id: S.batch,
        items: chosen.map((x, i) => ({ prompt: x.prompt, negative: x.negative || '', ratio: '', name: x.title || `AI ${i + 1}` })),
      }),
    }).then(r => r.json())
    if (!d.ok) throw new Error(d.detail || d.error || '预览失败')
    if (d.batch_id !== S.batch) throw new Error('当前批次已切换，请重新预览')
    preview.value = { ...d, chosen, source: { origin: 'ai', ai_mode: aiMode.value, profile_id: activeProfile.value, tags: chosen.flatMap(x => x.tags || []), locked_tags: chosen.flatMap(x => x.locked_tags || []), ai_prompts: chosen.map(x => x.prompt) } }
    tab.value = 'draw'
  } catch (e: any) { say('预览失败：' + e.message) } finally { queueBusy.value = false }
}
async function confirmQueue(run: boolean) {
  if (!preview.value || queueBusy.value) return
  if (preview.value.batch_id !== S.batch) return say('当前批次已切换，请重新预览')
  queueBusy.value = true
  try {
    const r = await fetch('/api/inspiration/queue/enqueue', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: preview.value.token, batch_id: preview.value.batch_id, run, source: preview.value.source }),
    }).then(x => {
      if ([404, 409].includes(x.status)) preview.value = null
      return x.json()
    })
    if (!r.ok) throw new Error(r.detail || r.error || '入队失败')
    say(r.replayed ? '这份预览已经入队，请在批次中查看' :
      `已加入批次 ${r.added} 条${r.started ? '，开始生成' : r.error || '（未启动，可在批次里开始）'}`)
    preview.value = null
    open.value = false
    await refresh()
  } catch (e: any) { say('入队失败：' + e.message) } finally { queueBusy.value = false }
}

// ---------------------------------------------------------------- 配方 / 资产
const recipeSnap = () => ({
  selection: Object.fromEntries(Object.entries(sel)),
  modes: JSON.parse(JSON.stringify(modes)),
  ai: { mode: aiMode.value, count: aiCount.value, freedom: freedom.value, length: aiLength.value, system: aiSystem.value },
})
async function saveRecipe() {
  if (!recipeName.value.trim()) return say('给配方起个名字')
  try {
    await req('recipes', { name: recipeName.value.trim(), payload: recipeSnap(), fav: 1 })
    recipeName.value = ''
    await loadRecipes()
    say('配方已保存')
  } catch (e: any) { say(e.message) }
}
async function loadRecipes() { const d = await req('recipes', undefined, 'GET'); recipes.value = d.recipes || d.items || [] }
function applyRecipe(r: any) {
  const p = r.payload || r.data || {}
  for (const k of Object.keys(sel)) delete sel[+k]
  Object.assign(sel, p.selection || {})
  for (const k of Object.keys(modes)) delete modes[+k]
  Object.assign(modes, p.modes || {})
  if (p.ai) { aiMode.value = p.ai.mode || 'expand'; aiCount.value = p.ai.count || 5; freedom.value = p.ai.freedom ?? 0.6; aiLength.value = p.ai.length || 'normal'; aiSystem.value = p.ai.system || '' }
  tab.value = 'draw'
  say(`已载入配方「${r.name}」，点抽卡即可`)
}
async function delRecipe(r: any) {
  if (!confirm(`删除配方「${r.name}」？`)) return
  await req('recipes/' + r.id, undefined, 'DELETE'); await loadRecipes()
}
async function loadPrompts() {
  const qs = new URLSearchParams()
  if (promptQ.value.trim()) qs.set('q', promptQ.value.trim())
  const d = await req('prompts?' + qs.toString(), undefined, 'GET'); prompts.value = d.items || d.prompts || []
}
async function usePrompt(p: any) {
  emit('fill', p.prompt || '', p.negative || '', { origin: 'asset', title: p.title, tags: p.tags || [], prompt_id: p.id })
  open.value = false
}
async function favPrompt(p: any) {
  await req('prompts/' + p.id, { fav: p.fav ? 0 : 1 }, 'PATCH'); await loadPrompts()
}
async function delPrompt(p: any) {
  if (!confirm('删除这条提示词资产？')) return
  await req('prompts/' + p.id, undefined, 'DELETE'); await loadPrompts()
}
function exportPrompts(fmt: string) {
  const rows = prompts.value.map(p => [p.title || '', (p.prompt || '').replace(/\n/g, ' '), p.negative || ''])
  let text = ''
  if (fmt === 'json') text = JSON.stringify(prompts.value, null, 1)
  else if (fmt === 'csv') text = ['title,prompt,negative', ...rows.map(r => r.map((x: string) => `"${(x || '').replace(/"/g, '""')}"`).join(','))].join('\n')
  else text = rows.map(r => `${r[0]} | ${r[1]}\nNegative: ${r[2]}`).join('\n\n')
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
  const a = document.createElement('a'); a.href = url; a.download = `prompts.${fmt}`; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function importPrompts(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0]
  if (!f) return
  const text = await f.text()
  const fmt = f.name.endsWith('.json') ? 'json' : f.name.endsWith('.csv') ? 'csv' : 'txt'
  try {
    const d = await req('prompts/import', { format: fmt, text })
    await loadPrompts()
    say(`导入 ${d.added ?? d.count ?? 0} 条提示词`)
  } catch (err: any) { say('导入失败：' + err.message) }
  ;(e.target as HTMLInputElement).value = ''
}
async function backupAll() {
  try {
    const d = await req('backup', undefined, 'GET')
    const url = URL.createObjectURL(new Blob([JSON.stringify(d, null, 1)], { type: 'application/json' }))
    const a = document.createElement('a')
    a.href = url; a.download = `krea-inspiration-${new Date().toISOString().slice(0, 10)}.json`; a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    say('已导出标签/配方/提示词备份（不含任何密钥）')
  } catch (e: any) { say('备份失败：' + e.message) }
}
async function restoreAll(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0]
  if (!f) return
  try {
    const data = JSON.parse(await f.text())
    if (!confirm('恢复会合并备份内容。继续？')) return
    const d = await req('restore', { data, mode: 'merge' })
    await loadCatalog(); await loadRecipes(); await loadPrompts()
    say(`恢复完成：${d.restored ?? d.count ?? '已合并'}`)
  } catch (err: any) { say('恢复失败：' + err.message) }
  ;(e.target as HTMLInputElement).value = ''
}

// ---------------------------------------------------------------- 外部入口
const emit = defineEmits<{ fill: [prompt: string, negative: string, origin: any]; close: [] }>()
async function show(t = 'draw', _text = '', source: any = null) {
  open.value = true
  if (t === 'create') t = 'draw'
  srcInfo.value = source || null
  if (t === 'ai' || t === 'recipe' || t === 'asset' || t === 'draw') tab.value = t as any
  if (!cats.value.length) { try { await loadCatalog() } catch (e: any) { say('标签库加载失败：' + e.message) } }
  if (source?.tags?.length) {
    // 从历史作品恢复：把原标签映射回标签库（按中文名）
    for (const k of Object.keys(sel)) delete sel[+k]
    let firstCat = 0
    let hit = 0
    for (const name of source.tags) {
      const t2 = tags.value.find(x => x.name_cn === name)
      if (!t2) continue
      sel[t2.id] = (source.locked_tags || []).includes(name) ? 'lock' : 'sel'
      if (!firstCat) firstCat = t2.category_id
      hit += 1
    }
    // 跳到第一个命中标签的分类，否则用户会以为没恢复
    if (firstCat) activeCat.value = firstCat
    srcInfo.value = { ...source, restored: hit }
  }
  try { await loadProfiles() } catch { /* 允许离线 */ }
  if (tab.value === 'recipe' && !recipes.value.length) loadRecipes().catch(() => {})
  if (tab.value === 'asset' && !prompts.value.length) loadPrompts().catch(() => {})
}
defineExpose({ show })
const dialogPanel = ref<HTMLElement>()
useDialogFocus(open, dialogPanel, () => { open.value = false })
watch(tab, v => {
  if (v === 'recipe' && !recipes.value.length) loadRecipes().catch(() => {})
  if (v === 'asset' && !prompts.value.length) loadPrompts().catch(() => {})
})
</script>

<template>
  <Teleport to="body">
  <div v-if="open" class="mask" @click.self="open = false">
    <div ref="dialogPanel" class="panel" :class="{ browsing: tab === 'asset' || tab === 'recipe' }" role="dialog" aria-modal="true" aria-label="灵感抽卡">
      <header>
        <b>灵感抽卡</b>
        <nav class="tabs">
          <button :class="{ on: tab === 'draw' }" @click="tab = 'draw'">标签抽卡</button>
          <button :class="{ on: tab === 'ai' }" @click="tab = 'ai'">AI 创作</button>
          <button :class="{ on: tab === 'recipe' }" @click="tab = 'recipe'">配方</button>
          <button :class="{ on: tab === 'asset' }" @click="tab = 'asset'">提示词资产</button>
        </nav>
        <div class="grow"></div>
        <span v-if="srcInfo" class="mono src">来源：{{ srcInfo.origin === 'ai' ? 'AI 抽卡' : srcInfo.origin === 'tags' ? '标签' : srcInfo.origin }}<template v-if="srcInfo.restored"> · 已恢复 {{ srcInfo.restored }} 个标签</template></span>
        <button class="ghost" aria-label="关闭灵感抽卡" @click="open = false"><Icon n="x" /></button>
      </header>

      <!-- 左侧分类 -->
      <aside class="cats scroll">
        <div class="cat" :class="{ on: !activeCat }" @click="activeCat = 0">全部标签 <span class="mono">{{ tags.length }}</span></div>
        <div v-for="c in cats" :key="c.id" class="cat" :class="{ on: activeCat === c.id }" @click="activeCat = c.id">
          <div class="row"><span class="nm">{{ c.name }}</span><span class="mono">{{ tagsOf(c.id).length }}</span></div>
          <div v-if="activeCat === c.id || modes[c.id]?.mode !== 'auto'" class="mini" @click.stop>
            <button v-for="o in [{ v: 'auto', t: '仅选' }, { v: 'random', t: '随机' }, { v: 'off', t: '关闭' }]"
                    :key="o.v" class="m" :class="{ on: modes[c.id].mode === o.v }"
                    :title="o.v === 'auto' ? '只用手动选中的标签' : o.v === 'random' ? '在本分类随机抽取' : '本分类不参与'"
                    @click="modes[c.id].mode = o.v as any">{{ o.t }}</button>
            <template v-if="modes[c.id].mode === 'random'">
              <input v-model.number="modes[c.id].min" type="number" min="0" max="9" class="n" />
              <span class="dash">–</span>
              <input v-model.number="modes[c.id].max" type="number" min="0" max="9" class="n" />
            </template>
          </div>
        </div>
        <div class="addcat">
          <input v-model="newCat" placeholder="新分类" @keyup.enter="addCategory" />
          <button class="ghost tiny" title="新建分类" @click="addCategory">＋</button>
        </div>
      </aside>

      <!-- 主区 -->
      <section class="main scroll">
        <template v-if="tab === 'draw'">
          <div class="bar">
            <input v-model="q" class="srch" placeholder="搜索标签（中文或英文片段）" />
            <span class="legend"><i class="d sel"></i>选中 <i class="d lock"></i>锁定 <i class="d exc"></i>排除</span>
            <div class="grow"></div>
            <button class="ghost tiny" v-if="manage" @click="manage = false">完成管理</button>
            <button class="ghost tiny" v-else @click="manage = true">管理标签</button>
          </div>
          <div v-if="manage" class="manabar">
            <button @click="newTag">＋ 新建标签</button>
            <button class="primary" :disabled="!editing || busy === 'tag'" @click="saveTag">保存</button>
            <button v-if="editing?.id" class="danger ghost" @click="delTag(editing)">删除</button>
            <span class="hint">{{ editing ? (editing.id ? '正在编辑：' + editing.name_cn : '新标签（未保存）') : '点下方标签可编辑' }}</span>
          </div>
          <div v-if="manage && editing" class="editbox">
            <div class="erow">
              <div class="field"><label class="lbl">中文名称</label><input v-model="editing.name_cn" placeholder="例如 巨大尺度对比" /></div>
              <div class="field"><label class="lbl">英文名（可空）</label><input v-model="editing.name_en" placeholder="extreme scale contrast" /></div>
              <div class="field wide2"><label class="lbl">英文提示词片段</label><input v-model="editing.fragment" placeholder="colossal cosmic entity towering over a city" /></div>
            </div>
            <div class="erow">
              <div class="field grow2"><label class="lbl">AI 创作指导（让模型理解含义，而不是机械翻译）</label>
                <input v-model="editing.guide" placeholder="用建筑/星球/人物做参照建立尺寸差，避免只靠广角虚构巨大感" /></div>
              <div class="field nw"><label class="lbl">权重</label><input v-model.number="editing.weight" type="number" step="0.1" min="0.1" max="5" /></div>
            </div>
          </div>
          <div class="chips">
            <button v-for="t in shown" :key="t.id" class="chip" :class="[sel[t.id] || '', { picked: pickedIds.has(t.id), edit: manage && editing?.id === t.id }]"
                    :title="`${t.name_cn}\n${t.fragment}\n${t.guide || ''}`" @click="onChip(t)">
              <span>{{ t.name_cn }}</span>
              <i v-if="sel[t.id] === 'lock'" class="lk">锁</i>
              <i v-else-if="sel[t.id] === 'exc'" class="ex">排</i>
            </button>
            <div v-if="!shown.length" class="empty">这个分类还没有标签{{ manage ? '，下面可新建' : '' }}</div>
          </div>

          <div v-if="picks.length" class="picks">
            <div class="ph">本轮抽到 <span class="mono">{{ picks.length }}</span> 个
              <span class="mono dim">seed {{ seed }}</span>
              <div class="grow"></div>
              <button class="ghost tiny" @click="lockPicks">全部锁定</button>
              <button class="ghost tiny" @click="unlockAll">解除锁定</button>
              <button class="ghost tiny" @click="clearSel">清空</button>
            </div>
            <div class="plist">
              <div v-for="p in picks" :key="p.tag_id" class="prow">
                <span class="cn">{{ p.name_cn }}<i v-if="p.locked" class="badge">锁</i></span>
                <span class="fr mono">{{ p.fragment }}</span>
                <span class="catn mono">{{ p.category_name }}</span>
                <button class="ghost tiny redo" title="只重抽这个分类" @click="redrawCat(p.category_id)">↻</button>
              </div>
            </div>
            <div v-if="drawWarn.length" class="warn">{{ drawWarn.join('；') }}</div>
          </div>
        </template>

        <template v-else-if="tab === 'ai'">
          <div class="aibar">
            <div class="field"><label class="lbl">AI 服务</label>
              <div class="row">
                <select :value="activeProfile" @change="activateProfile(+($event.target as HTMLSelectElement).value)">
                  <option v-if="!profiles.length" :value="0">未配置</option>
                  <option v-for="p in profiles" :key="p.id" :value="p.id">{{ p.name }} · {{ p.model }}</option>
                </select>
                <button class="ghost tiny" @click="showProfile = !showProfile">配置</button>
              </div>
            </div>
            <div class="field"><label class="lbl">模式</label>
              <select v-model="aiMode">
                <option value="expand">标签扩写</option>
                <option value="split">创意裂变</option>
                <option value="random">全随机灵感</option>
                <option value="style">定向风格探索</option>
                <option value="compose">定向构图探索</option>
                <option value="upgrade">提示词升级</option>
              </select>
            </div>
            <div class="field"><label class="lbl">数量</label>
              <select v-model.number="aiCount">
                <option v-for="n in [1, 5, 10, 20, 50, 100]" :key="n" :value="n">{{ n }} 条</option>
              </select>
            </div>
            <div class="field"><label class="lbl">自由度 {{ freedom.toFixed(2) }}</label>
              <input v-model.number="freedom" type="range" min="0" max="1" step="0.05" />
            </div>
            <div class="field"><label class="lbl">长度</label>
              <select v-model="aiLength"><option value="short">短</option><option value="normal">中</option><option value="long">长</option></select>
            </div>
          </div>

          <div v-if="aiMode === 'upgrade'" class="field">
            <div class="row">
              <label class="lbl" for="upgrade-source">待升级的提示词</label>
              <button class="ghost tiny" :disabled="!D.prompt.trim()" @click="upgradePrompt = D.prompt">带入当前草稿</button>
            </div>
            <textarea id="upgrade-source" v-model="upgradePrompt" rows="4" placeholder="粘贴原文，或从工作台带入正向提示词"></textarea>
          </div>
          <div v-if="showProfile" class="pform">
            <div class="field"><label class="lbl">名称</label><input v-model="pf.name" /></div>
            <div class="field"><label class="lbl">服务地址（OpenAI 兼容）</label><input v-model="pf.base_url" placeholder="https://api.deepseek.com" /></div>
            <div class="field"><label class="lbl">模型</label><input v-model="pf.model" placeholder="deepseek-chat" /></div>
            <div class="field"><label class="lbl">API Key（加密保存，不回显）</label><input v-model="pf.api_key" type="password" placeholder="仅首次或更换时填写" /></div>
            <div class="field"><label class="lbl">温度</label><input v-model.number="pf.temperature" type="number" step="0.1" min="0" max="2" /></div>
            <div class="field"><label class="lbl">最大输出</label><input v-model.number="pf.max_tokens" type="number" min="256" /></div>
            <div class="field"><label class="lbl">超时（秒）</label><input v-model.number="pf.timeout" type="number" min="10" /></div>
            <div class="field"><label class="lbl">并发</label><input v-model.number="pf.concurrency" type="number" min="1" max="8" /></div>
            <div class="field wide"><label class="lbl">自定义系统提示词（可空）</label><textarea v-model="pf.system_prompt" rows="3"></textarea></div>
            <div class="row wide">
              <button class="ghost" :disabled="busy === 'test'" @click="testProfile">测试连接</button>
              <div class="grow"></div>
              <button class="primary" :disabled="busy === 'pf'" @click="saveProfile">保存</button>
            </div>
          </div>

          <div class="aiops">
            <span class="hint">使用当前抽到的 {{ picks.length }} 个标签（锁定会强制保留）</span>
            <div class="grow"></div>
            <button class="ghost tiny" @click="composeFromPicks">不用 AI，直接拼提示词</button>
            <button :disabled="!aiItems.length || queueBusy" @click="queueSelected">预览入队</button>
            <button class="primary" :disabled="busy === 'ai' || (aiMode === 'upgrade' && !upgradePrompt.trim())" @click="aiGenerate">{{ busy === 'ai' ? '生成中…' : 'AI 生成' }}</button>
          </div>
          <div v-if="aiErr" class="warn">{{ aiErr }}</div>
          <div v-if="aiWarn.length" class="warn">{{ aiWarn.join('；') }}</div>

          <div class="items">
            <div v-for="it in aiItems" :key="it.index" class="item" :class="{ bad: it.status !== 'ok' }">
              <div class="ih">
                <label class="pick" v-if="it.status === 'ok'"><input type="checkbox" v-model="it.picked" /></label>
                <b>{{ it.title || `条目 ${it.index + 1}` }}</b>
                <span v-if="it.ratio_suggestion" class="mono">建议 {{ it.ratio_suggestion }}</span>
                <div class="grow"></div>
                <button class="ghost tiny" @click="it.editing = !it.editing">{{ it.editing ? '完成' : '编辑' }}</button>
                <button class="ghost tiny" :disabled="busy === 'retry' + it.index" @click="retryItem(it)">重生成</button>
                <button class="ghost tiny" @click="favItem(it)">收藏</button>
                <button class="ghost tiny" @click="useItem(it)">用此条</button>
                <button class="ghost tiny" @click="dropItem(it)">删除</button>
              </div>
              <div v-if="it.concept" class="concept">{{ it.concept }}</div>
              <textarea v-if="it.editing" v-model="it.prompt" rows="4" class="mono"></textarea>
              <div v-else class="prompt mono">{{ it.prompt }}</div>
              <div v-if="it.tags?.length" class="tagline">标签：{{ it.tags.join(' / ') }}</div>
              <div v-if="it.status !== 'ok'" class="warn">{{ it.error || '生成失败，可单条重试' }}</div>
            </div>
            <div v-if="!aiItems.length" class="empty">生成结果会显示在这里；可先在上方选择标签与模式。</div>
          </div>
        </template>

        <template v-else-if="tab === 'recipe'">
          <div class="bar">
            <input v-model="recipeName" placeholder="把当前标签与 AI 设置存成配方，例如「超色彩极繁」" />
            <button class="primary" @click="saveRecipe">保存当前为配方</button>
          </div>
          <div class="items">
            <div v-for="r in recipes" :key="r.id" class="item">
              <div class="ih"><b>{{ r.name }}</b><span class="mono">{{ Object.keys((r.payload || r.data)?.selection || {}).length }} 个标签</span>
                <div class="grow"></div>
                <button class="ghost tiny" @click="applyRecipe(r)">载入</button>
                <button class="ghost tiny" @click="delRecipe(r)">删除</button>
              </div>
            </div>
            <div v-if="!recipes.length" class="empty">还没有配方。选好标签后在上方命名保存。</div>
          </div>
        </template>

        <template v-else>
          <div class="bar">
            <input v-model="promptQ" placeholder="搜索提示词" @keyup.enter="loadPrompts" />
            <button @click="loadPrompts">搜索</button>
            <div class="grow"></div>
            <button class="ghost tiny" @click="exportPrompts('json')">导出 JSON</button>
            <button class="ghost tiny" @click="exportPrompts('csv')">CSV</button>
            <button class="ghost tiny" @click="exportPrompts('txt')">TXT</button>
            <label class="file">导入<input type="file" accept=".json,.csv,.txt" @change="importPrompts" /></label>
            <button class="ghost tiny" @click="backupAll">备份</button>
            <label class="file">恢复<input type="file" accept=".json" @change="restoreAll" /></label>
          </div>
          <div class="items">
            <div v-for="p in prompts" :key="p.id" class="item">
              <div class="ih">
                <b>{{ p.title || '未命名' }}</b>
                <span class="mono">{{ p.use_count || 0 }} 次</span>
                <div class="grow"></div>
                <button class="ghost tiny" @click="favPrompt(p)">{{ p.fav ? '★' : '☆' }}</button>
                <button class="ghost tiny" @click="usePrompt(p)">使用</button>
                <button class="ghost tiny" @click="delPrompt(p)">删除</button>
              </div>
              <div class="prompt mono">{{ p.prompt }}</div>
            </div>
            <div v-if="!prompts.length" class="empty">还没有收藏的提示词。</div>
          </div>
        </template>
      </section>

      <!-- 右侧：抽卡/队列操作 -->
      <aside class="side">
        <div class="side-block">
          <div class="sh">抽卡</div>
          <div class="row"><span class="hint">已选 {{ counts.sel }} · 锁定 {{ counts.lock }} · 排除 {{ counts.exc }}</span></div>
          <div class="row"><label class="hint">种子</label><input v-model.number="seed" type="number" class="mono" placeholder="0=随机" /></div>
          <div class="row">
            <button class="primary grow-btn" :disabled="busy === 'draw'" @click="doDraw()">抽卡</button>
            <button class="ghost" title="换一个新种子重抽（锁定标签不变）" @click="doDraw(true)">全部重抽</button>
          </div>
          <button class="wide-btn" @click="composeFromPicks">把抽到的标签填入编辑器</button>
        </div>

        <div class="side-block" v-if="preview">
          <div class="sh">入队预览 <span class="mono">{{ preview.count }} 条</span></div>
          <div class="hint">批次 #{{ preview.batch_id }} · 配方混淆{{ preview.stripMetadata ? '已开启' : '已关闭' }}</div>
          <div class="pv" v-for="(it, i) in preview.items" :key="i">
            <b>{{ it.name }}</b>
            <div class="mono">seed {{ it.seed }} · {{ it.bw }}×{{ it.bh }} → {{ it.fw }}×{{ it.fh }}</div>
            <div class="mono dim">{{ it.loras?.length ? it.loras.map((l: any) => `${l.name}@${l.weight}`).join(' , ') : '无 LoRA' }}</div>
          </div>
          <div v-if="preview.errors?.length" class="warn">{{ preview.errors.map((e: any) => e.error).join('；') }}</div>
          <div v-if="preview.warnings?.length" class="warn">{{ preview.warnings.join('；') }}</div>
          <div class="row">
            <button class="ghost" :disabled="queueBusy" @click="preview = null">取消</button>
            <div class="grow"></div>
            <button :disabled="queueBusy" @click="confirmQueue(false)">加入批次</button>
            <button class="primary" :disabled="queueBusy" @click="confirmQueue(true)">加入并开始</button>
          </div>
        </div>

        <div class="side-block">
          <div class="sh">说明</div>
          <p class="hint">点标签循环切换：选中 → 锁定 → 排除 → 未选。锁定标签在任何重抽中都不会变。加入批次前会真实冻结工作流，预览里的 LoRA、Seed、尺寸就是提交给 ComfyUI 的内容。</p>
        </div>
      </aside>
    </div>
  </div>
  </Teleport>
</template>

<style scoped>
.mask{position:fixed;inset:0;background:rgba(6,6,7,.74);z-index:96;display:flex;align-items:center;justify-content:center}
.panel{width:min(1280px,95vw);height:min(860px,90vh);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:grid;grid-template-columns:200px 1fr 300px;grid-template-rows:44px 1fr;overflow:hidden;
  box-shadow:0 24px 64px #000b,var(--highlight-top)}
header{grid-column:1/-1;display:flex;align-items:center;gap:12px;padding:0 14px;border-bottom:1px solid var(--border-subtle)}
header b{font-size:var(--fs-13);letter-spacing:.02em}
.src{font-size:var(--fs-10-5);color:var(--accent)}
.tabs{display:flex;gap:2px;margin-left:8px}
.tabs button{background:transparent;border:0;box-shadow:none;color:var(--text-group);padding:4px 10px;font-size:var(--fs-12)}
.tabs button.on{color:var(--text-primary);background:var(--bg-elevated);border-radius:var(--r-sm)}
.cats{border-right:1px solid var(--border-subtle);padding:8px 6px;display:flex;flex-direction:column;gap:2px;overflow:auto}
.cat{padding:6px 8px;border-radius:var(--r-sm);cursor:pointer;font-size:var(--fs-12);color:var(--text-secondary)}
.cat:hover{background:var(--bg-hover)}
.cat.on{background:var(--bg-selected);color:var(--text-primary)}
.cat .row{justify-content:space-between}
.cat .nm{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cat .mini{margin-top:5px;gap:3px;display:flex;align-items:center;flex-wrap:nowrap;overflow:hidden}
.cat .m{flex:0 0 auto;padding:1px 4px;font-size:var(--fs-10);line-height:15px;background:transparent;
  border:1px solid var(--border-default);border-radius:3px;color:var(--text-group);box-shadow:none;
  white-space:nowrap}
.cat .m.on{background:var(--accent);border-color:var(--accent);color:var(--accent-fg);font-weight:600}
.cat .n{flex:0 0 22px;width:22px;padding:0 1px;font-size:var(--fs-10);text-align:center;height:17px}
.dash{flex:0 0 auto;color:var(--text-group);font-size:var(--fs-9)}
.main{overflow:auto;padding:12px 14px;display:flex;flex-direction:column;gap:10px}
.bar{display:flex;align-items:center;gap:8px}
.srch{max-width:280px}
.legend{display:flex;align-items:center;gap:6px;font-size:var(--fs-10-5);color:var(--text-group)}
.d{width:8px;height:8px;border-radius:2px;display:inline-block;margin-left:6px}
.d.sel{background:var(--accent)}
.d.lock{background:transparent;box-shadow:inset 0 0 0 2px var(--accent)}
.d.exc{background:repeating-linear-gradient(45deg,var(--text-group),var(--text-group) 1px,transparent 1px,transparent 3px)}
.manabar{display:flex;align-items:center;gap:6px}
.editbox{border:1px solid var(--border-subtle);background:var(--bg-input);border-radius:var(--r-md);
  padding:8px 10px;display:flex;flex-direction:column;gap:6px}
.erow{display:flex;gap:8px;align-items:flex-end}
.erow .wide2{flex:1.4}
.erow .grow2{flex:1}
.erow .nw{flex:0 0 64px}
.erow .nw2{flex:0 0 auto;gap:6px}
.chip.edit{box-shadow:0 0 0 2px var(--accent)}
.addcat{display:flex;gap:3px;margin-top:6px;padding:0 2px}
.addcat input{height:22px;font-size:var(--fs-11);padding:1px 5px}
.addcat button{padding:0 6px;height:22px}
.file{font-size:var(--fs-11);color:var(--text-secondary);border:1px solid var(--border-default);border-radius:var(--r-sm);
  padding:3px 8px;cursor:pointer;background:var(--bg-elevated);white-space:nowrap}
.file input{display:none}
.chips{display:flex;flex-wrap:wrap;gap:6px;align-content:flex-start;min-height:120px}
.chip{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;font-size:var(--fs-12);border-radius:12px;
  background:var(--bg-elevated);border:1px solid var(--border-default);color:var(--text-secondary)}
.chip:hover{border-color:var(--border-selected);color:var(--text-primary)}
.chip.sel{background:var(--accent);border-color:var(--accent);color:var(--accent-fg);font-weight:600}
.chip.lock{background:transparent;border:1.5px solid var(--accent);color:var(--accent);font-weight:600}
.chip.exc{color:var(--text-group);text-decoration:line-through;opacity:.65}
.chip.picked{box-shadow:0 0 0 2px rgba(210,245,120,.25)}
.chip .lk,.chip .ex{font-size:var(--fs-9-5);font-style:normal;opacity:.85}
.picks{border-top:1px solid var(--border-subtle);padding-top:8px}
.ph{display:flex;align-items:center;gap:8px;font-size:var(--fs-12);color:var(--text-secondary);margin-bottom:6px}
.dim{color:var(--text-group)}
.plist{display:flex;flex-direction:column;gap:3px;max-height:240px;overflow:auto}
.prow{display:grid;grid-template-columns:132px minmax(0,1fr) 92px 22px;gap:8px;align-items:center;font-size:var(--fs-11-5);
  padding:4px 8px;border-radius:var(--r-sm);background:var(--bg-input)}
.prow .redo{width:20px;height:18px;padding:0;line-height:1;color:var(--text-group)}
.prow .redo:hover{color:var(--accent)}
.prow .cn{color:var(--text-primary)}
.prow .fr{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.prow .catn{color:var(--text-group);font-size:var(--fs-10-5)}
.badge{font-size:var(--fs-9);font-style:normal;color:var(--accent);border:1px solid var(--accent);border-radius:7px;
  padding:0 4px;margin-left:5px;vertical-align:1px}
.warn{margin-top:6px;font-size:var(--fs-11);color:var(--warning);background:rgba(214,180,119,.08);border-left:2px solid var(--warning);padding:5px 8px}
.aibar{display:grid;grid-template-columns:1.4fr 1fr .8fr 1fr .7fr;gap:10px}
.pform{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;padding:10px;background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:var(--r-md)}
.pform .wide{grid-column:1/-1}
.aiops{display:flex;align-items:center;gap:8px}
.items{display:flex;flex-direction:column;gap:8px}
.item{border:1px solid var(--border-subtle);border-radius:var(--r-md);padding:8px 10px;background:var(--bg-input)}
.item.bad{border-color:rgba(215,124,124,.4)}
.ih{display:flex;align-items:center;gap:8px;font-size:var(--fs-12)}
.ih b{font-size:var(--fs-12-5)}
.ih .mono{font-size:var(--fs-10-5);color:var(--text-group)}
.concept{font-size:var(--fs-11-5);color:var(--text-secondary);margin:4px 0}
.prompt{font-size:var(--fs-11-5);line-height:1.55;color:var(--text-secondary);white-space:pre-wrap;margin-top:4px}
.tagline{font-size:var(--fs-10-5);color:var(--text-group);margin-top:4px}
.empty{color:var(--text-group);font-size:var(--fs-12);padding:18px 4px;text-align:center}
.side{border-left:1px solid var(--border-subtle);padding:10px;display:flex;flex-direction:column;gap:12px;overflow:auto}
.side-block{display:flex;flex-direction:column;gap:6px}
.sh{font-size:var(--fs-10-5);font-weight:700;letter-spacing:.08em;color:var(--text-group);text-transform:uppercase}
.grow-btn{flex:1}
.wide-btn{width:100%;font-size:var(--fs-12)}
.pv{border-left:2px solid var(--accent);padding-left:8px;font-size:var(--fs-11);display:flex;flex-direction:column;gap:2px;max-height:260px;overflow:auto}
.pv b{font-size:var(--fs-11-5)}
.panel{grid-template-columns:212px minmax(0,1fr) 296px;grid-template-rows:var(--page-bar) minmax(0,1fr)}
.panel.browsing{grid-template-columns:minmax(0,1fr) 296px}
.panel.browsing .cats{display:none}
.panel .cats,.panel .side{background:var(--bg-app)}
.panel .tabs button{height:var(--page-bar);border-radius:0}
.panel .tabs button.on{box-shadow:inset 0 -2px var(--text-primary);background:none}
.panel .main,.panel .side{overscroll-behavior:contain}
.panel .cat .mini{flex-wrap:wrap;gap:var(--sp1)}
.panel .cat input.n[type=number]{width:48px;flex:0 0 48px;padding:0 3px;min-height:26px}
.panel .cat .m{height:var(--ctl-h-sm);padding:0 6px}
.panel .cat .m.on{color:var(--text-primary);background:var(--bg-selected);border-color:var(--border-selected)}
.panel .aibar{grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--sp3)}
.aibar .field:first-child{grid-column:1/-1}
.aibar .field select{min-width:0}
.panel .row label,.panel button{white-space:nowrap;flex-shrink:0}
.panel .side .row{flex-wrap:wrap}
.panel .side .row input{min-width:0;flex:1}
.panel .chip{border-radius:var(--r-sm)}
.panel .chip.picked{box-shadow:inset 0 0 0 1px var(--border-selected)}
.panel .aiops{flex-wrap:wrap}
</style>
