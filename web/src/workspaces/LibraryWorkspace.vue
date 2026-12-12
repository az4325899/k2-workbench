<script setup lang="ts">
// 标签与提示词库：标签分类/标签、提示词资产、创作配方的资产管理页。
// 创作工作台只负责「快速调用」，这里负责增删改与导入导出。
import { computed, onMounted, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say } from '../stores/useApp'
function sendPrompt(item: { prompt: string; negative?: string; neg?: string; title?: string; id: number }) {
  if (!S.batch || !item.prompt?.trim()) return say('请选择生成批次和有效提示词')
  if (S.handoff) return say('工作台有待处理内容，请先应用或丢弃')
  S.handoff = { source: 'library', prompt: item.prompt, neg: item.negative ?? item.neg ?? '',
    label: item.title || `提示词 #${item.id}`, batch: S.batch }
  S.ws = 'work'
}

type Tab = 'tags' | 'prompts' | 'recipes'
const tab = ref<Tab>('tags')

function req(path: string, body?: any, method = 'POST') {
  return fetch('/api/inspiration/' + path, body === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }).then(async r => {
    const d = await r.json().catch(() => ({}))
    if (!r.ok || d.ok === false) throw new Error(d.error || d.detail || `请求失败（${r.status}）`)
    return d
  })
}

/* ---------------- 标签 ---------------- */
const cats = ref<any[]>([])
const tags = ref<any[]>([])
const activeCat = ref(0)
const kw = ref('')
const favoritesOnly = ref(false)
const categoryCounts = computed(() => {
  const counts = new Map<number, number>()
  for (const t of tags.value) counts.set(t.category_id, (counts.get(t.category_id) || 0) + 1)
  return counts
})
const editing = ref<any>(null)
const newCat = ref('')

async function loadCatalog() {
  try {
    const d = await req('catalog', undefined, 'GET')
    cats.value = d.categories || []
    tags.value = d.tags || []
  } catch (e: any) { say('读取标签库失败：' + e.message) }
}
const shownTags = computed(() => tags.value.filter(t => {
  if (favoritesOnly.value && !t.fav) return false
  if (activeCat.value && t.category_id !== activeCat.value) return false
  const k = kw.value.trim().toLowerCase()
  if (!k) return true
  return [t.name_cn, t.name_en, t.fragment, t.guide].filter(Boolean).join(' ').toLowerCase().includes(k)
}))
function newTag() {
  if (!activeCat.value) return say('先在左侧选择分类')
  editing.value = { id: 0, name_cn: '', name_en: '', fragment: '', guide: '', weight: 1 }
}
async function saveTag() {
  const e = editing.value
  if (!e?.name_cn?.trim()) return say('中文名称不能为空')
  try {
    const body = { ...e, category_id: activeCat.value }
    if (e.id) await req(`tags/${e.id}`, body, 'PATCH')
    else await req('tags', body)
    editing.value = null
    await loadCatalog()
    say(e.id ? '标签已更新' : '标签已创建')
  } catch (err: any) { say('保存失败：' + err.message) }
}
async function delTag(t: any) {
  if (!confirm(`删除标签「${t.name_cn}」？已有作品不受影响。`)) return
  try {
    await req(`tags/${t.id}`, undefined, 'DELETE')
    if (editing.value?.id === t.id) editing.value = null
    await loadCatalog()
  } catch (e: any) { say(e.message) }
}
async function toggleFav(t: any) {
  try { await req(`tags/${t.id}/fav`, { fav: !t.fav }, 'PATCH'); await loadCatalog() }
  catch (e: any) { say(e.message) }
}
async function addCategory() {
  const n = newCat.value.trim()
  if (!n) return
  try { await req('categories', { name: n }); newCat.value = ''; await loadCatalog(); say('分类已创建') }
  catch (e: any) { say(e.message) }
}
async function renameCategory(c: any) {
  const n = prompt('分类新名称', c.name)
  if (!n || n === c.name) return
  try { await req(`categories/${c.id}`, { name: n }, 'PATCH'); await loadCatalog() }
  catch (e: any) { say(e.message) }
}
async function delCategory(c: any) {
  const moveTo = cats.value.find(x => x.id !== c.id)?.id
  if (!moveTo) return say('至少保留一个分类')
  if (!confirm(`删除分类「${c.name}」？其中的标签会移动到「${cats.value.find(x => x.id === moveTo)?.name}」。`)) return
  try {
    await req(`categories/${c.id}?move_to=${moveTo}`, undefined, 'DELETE')
    if (activeCat.value === c.id) activeCat.value = moveTo
    await loadCatalog()
  } catch (e: any) { say(e.message) }
}

/* ---------------- 提示词资产 ---------------- */
const prompts = ref<any[]>([])
const pq = ref('')
const pTotal = ref(0)
const pNew = ref('')
async function loadPrompts() {
  try {
    const qs = new URLSearchParams({ q: pq.value, limit: '100' })
    const d = await req('prompts?' + qs.toString(), undefined, 'GET')
    prompts.value = d.items || []
    pTotal.value = d.total || 0
  } catch (e: any) { say('读取提示词失败：' + e.message) }
}
async function addPrompt() {
  const text = pNew.value.trim()
  if (!text) return
  try {
    await req('prompts', { prompt: text, title: text.slice(0, 24), source: 'manual' })
    pNew.value = ''
    await loadPrompts()
    say('提示词已入库')
  } catch (e: any) { say(e.message) }
}
async function starPrompt(p: any, n: number) {
  try { await req(`prompts/${p.id}`, { rating: n }, 'PATCH'); await loadPrompts() }
  catch (e: any) { say(e.message) }
}
async function favPrompt(p: any) {
  try { await req(`prompts/${p.id}`, { fav: p.fav ? 0 : 1 }, 'PATCH'); await loadPrompts() }
  catch (e: any) { say(e.message) }
}
async function delPrompt(p: any) {
  if (!confirm('删除这条提示词资产？')) return
  try { await req(`prompts/${p.id}`, undefined, 'DELETE'); await loadPrompts() }
  catch (e: any) { say(e.message) }
}
function copyPrompt(p: any) {
  navigator.clipboard.writeText(p.prompt || '').then(() => say('已复制提示词')).catch(() => say('复制失败'))
}
async function exportPrompts(fmt: 'json' | 'csv' | 'txt') {
  try {
    const r = await fetch('/api/inspiration/prompts/export?format=' + fmt)
    const blob = await r.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url; a.download = `krea-prompts.${fmt}`; a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (e: any) { say('导出失败：' + e.message) }
}
async function importPrompts(e: Event) {
  const el = e.target as HTMLInputElement
  const file = el.files?.[0]
  if (!file) return
  const format = file.name.endsWith('.json') ? 'json' : file.name.endsWith('.csv') ? 'csv' : 'txt'
  try {
    const text = await file.text()
    const d = await req('prompts/import', { format, text })
    await loadPrompts()
    say(`导入 ${d.added ?? d.count ?? 0} 条`)
  } catch (err: any) { say('导入失败：' + err.message) }
  el.value = ''
}

/* ---------------- 配方 ---------------- */
const recipes = ref<any[]>([])
async function loadRecipes() {
  try {
    const d = await req('recipes', undefined, 'GET')
    recipes.value = d.recipes || d.items || []
  } catch (e: any) { say('读取配方失败：' + e.message) }
}
async function renameRecipe(r: any) {
  const n = prompt('配方新名称', r.name)
  if (!n || n === r.name) return
  try { await req(`recipes/${r.id}`, { name: n }, 'PATCH'); await loadRecipes() }
  catch (e: any) { say(e.message) }
}
async function dupRecipe(r: any) {
  try { await req(`recipes/${r.id}/duplicate`, {}); await loadRecipes(); say('已复制配方') }
  catch (e: any) { say(e.message) }
}
async function delRecipe(r: any) {
  if (!confirm(`删除配方「${r.name}」？`)) return
  try { await req(`recipes/${r.id}`, undefined, 'DELETE'); await loadRecipes() }
  catch (e: any) { say(e.message) }
}
function recipeTags(r: any) {
  const p = r.data || r.payload || {}
  const picks = p.picks || p.selection || {}
  return Object.keys(picks).length
}

onMounted(async () => {
  await loadCatalog()
  activeCat.value = cats.value[0]?.id || 0
  await Promise.all([loadPrompts(), loadRecipes()])
})
</script>

<template>
  <main class="lib">
    <header class="lh">
      <b class="ttl">标签与提示词库</b>
      <div class="segv">
        <button :class="{ on: tab === 'tags' }" @click="tab = 'tags'">标签库</button>
        <button :class="{ on: tab === 'prompts' }" @click="tab = 'prompts'">提示词资产</button>
        <button :class="{ on: tab === 'recipes' }" @click="tab = 'recipes'">创作配方</button>
      </div>
      <div class="grow"></div>
      <span class="mono dim">{{ cats.length }} 分类 · {{ tags.length }} 标签 · {{ prompts.length }} 提示词 · {{ recipes.length }} 配方</span>
    </header>

    <!-- 标签库 -->
    <div v-if="tab === 'tags'" class="lbody" :class="{ noedit: !editing }">
      <aside class="cats">
        <div class="ch">分类</div>
        <button class="cat" :class="{ on: !activeCat }" @click="activeCat = 0">
          全部标签 <span class="mono">{{ tags.length }}</span>
        </button>
        <button v-for="c in cats" :key="c.id" class="cat" :class="{ on: activeCat === c.id }"
                @click="activeCat = c.id; editing = null">
          <span class="ell">{{ c.name }}</span>
          <span class="mono dim">{{ categoryCounts.get(c.id) || 0 }}</span>
          <span class="catops">
            <i title="重命名" @click.stop="renameCategory(c)"><Icon n="edit" :s="12" /></i>
            <i title="删除分类" @click.stop="delCategory(c)"><Icon n="x" :s="12" /></i>
          </span>
        </button>
        <div class="addcat">
          <input v-model="newCat" placeholder="新分类" @keyup.enter="addCategory" />
          <button class="ghost tiny" title="新建分类" @click="addCategory">＋</button>
        </div>
      </aside>

      <section class="tags">
        <div class="tgbar">
          <input v-model="kw" type="search" class="srch" aria-label="搜索标签" placeholder="中文名、英文名或提示词片段" />
          <button class="ghost" :aria-pressed="favoritesOnly" @click="favoritesOnly = !favoritesOnly"><Icon n="heart" :s="14"/>仅收藏</button>
          <button :disabled="!activeCat" title="在当前分类新建标签" @click="newTag">
            <Icon n="plus" :s="13" /> 新建标签
          </button>
          <div class="grow"></div>
          <span class="mono dim">{{ shownTags.length }} 条</span>
        </div>
        <div class="chips scroll">
          <button v-for="t in shownTags" :key="t.id" class="chip" :class="{ edit: editing?.id === t.id }"
                  :title="`${t.name_cn}\n${t.fragment || ''}\n${t.guide || ''}`" @click="editing = { ...t }">
            <i v-if="t.fav" class="fav">♥</i>{{ t.name_cn }}
            <span v-if="!activeCat" class="catn mono">{{ cats.find(c => c.id === t.category_id)?.name || '' }}</span>
          </button>
          <div v-if="!shownTags.length" class="empty" role="status">
            {{ favoritesOnly ? '当前范围没有收藏的标签' : '没有匹配的标签' }}
            <button v-if="kw || favoritesOnly" class="ghost tiny" @click="kw = ''; favoritesOnly = false">清除筛选</button>
          </div>
        </div>
      </section>

      <aside v-if="editing" class="editp">
        <template v-if="editing">
          <div class="eh row">编辑标签<div class="grow"></div><button class="ghost tiny" aria-label="关闭标签编辑" @click="editing = null"><Icon n="x" /></button></div>
          <label class="fl">中文名称<input v-model="editing.name_cn" /></label>
          <label class="fl">英文名<input v-model="editing.name_en" placeholder="可空" /></label>
          <label class="fl">英文片段<input v-model="editing.fragment" /></label>
          <label class="fl">AI 创作指导<textarea v-model="editing.guide" rows="3"></textarea></label>
          <div class="two">
            <label class="fl">权重<input v-model.number="editing.weight" type="number" step="0.1" min="0.1" max="5" /></label>
            <label class="fl">收藏
              <button class="ghost tiny" :class="{ on: editing.fav }" @click="editing.fav = editing.fav ? 0 : 1">
                {{ editing.fav ? '已收藏' : '未收藏' }}
              </button>
            </label>
          </div>
          <div class="acts">
            <button v-if="editing.id" class="ghost tiny" @click="toggleFav(editing)">切换收藏</button>
            <div class="grow"></div>
            <button v-if="editing.id" class="ghost tiny danger" @click="delTag(editing)">删除</button>
            <button class="primary tiny" @click="saveTag">保存</button>
          </div>
        </template>
        <div v-else class="empty">选择左侧分类，再点任意标签进行编辑</div>
      </aside>
    </div>

    <!-- 提示词资产 -->
    <div v-else-if="tab === 'prompts'" class="pbody">
      <div class="pbar">
        <input v-model="pq" class="srch" placeholder="搜索提示词" @keyup.enter="loadPrompts" />
        <button @click="loadPrompts"><Icon n="search" :s="13" /> 搜索</button>
        <div class="vf"></div>
        <button class="ghost" @click="exportPrompts('json')">导出 JSON</button>
        <button class="ghost" @click="exportPrompts('csv')">CSV</button>
        <button class="ghost" @click="exportPrompts('txt')">TXT</button>
        <label class="file">导入<input type="file" accept=".json,.csv,.txt" @change="importPrompts" /></label>
        <div class="grow"></div>
        <span class="mono dim">{{ pTotal }} 条</span>
      </div>
      <div class="padd">
        <textarea v-model="pNew" rows="2" placeholder="粘贴一条提示词，保存到资产库"></textarea>
        <button class="primary" :disabled="!pNew.trim()" @click="addPrompt">入库</button>
      </div>
      <div class="plist scroll">
        <article v-for="p in prompts" :key="p.id" class="prow">
          <div class="ph">
            <b class="ell">{{ p.title || ('#' + p.id) }}</b>
            <span class="mono dim">{{ p.use_count || 0 }} 次</span>
            <div class="grow"></div>
            <button v-for="n in 5" :key="n" class="ghost st" :class="{ on: n <= (p.rating || 0) }"
                    @click="starPrompt(p, n)">★</button>
            <button class="ghost st" :class="{ on: p.fav }" @click="favPrompt(p)">♥</button>
            <button class="tiny" :disabled="!S.batch" @click="sendPrompt(p)">送到工作台</button>
            <button class="ghost tiny" @click="copyPrompt(p)">复制</button>
            <button class="ghost tiny danger" @click="delPrompt(p)">删除</button>
          </div>
          <p class="ptxt mono">{{ p.prompt }}</p>
        </article>
        <div v-if="!prompts.length" class="empty">还没有提示词资产</div>
      </div>
    </div>

    <!-- 配方 -->
    <div v-else class="rbody">
      <div class="plist">
        <article v-for="r in recipes" :key="r.id" class="prow">
          <div class="ph">
            <b>{{ r.name }}</b>
            <span class="mono dim">{{ recipeTags(r) }} 个标签选择</span>
            <div class="grow"></div>
            <button class="ghost tiny" @click="renameRecipe(r)">重命名</button>
            <button class="ghost tiny" @click="dupRecipe(r)">复制</button>
            <button class="ghost tiny danger" @click="delRecipe(r)">删除</button>
          </div>
        </article>
        <div v-if="!recipes.length" class="empty">还没有配方。在创作工作台的「创作配方」里保存当前组合。</div>
      </div>
    </div>
  </main>
</template>

<style scoped>
.lib{grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.lh{display:flex;align-items:center;gap:10px;padding:6px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:0 0 auto;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.lh > *{flex-shrink:0}
.ttl{font-size:var(--fs-page);font-weight:600;letter-spacing:-.015em;color:var(--text-primary)}
.segv{display:flex;gap:2px;background:var(--bg-input);padding:2px;border-radius:var(--r-sm);
  border:1px solid var(--border-default)}
.segv button{border:0;background:transparent;padding:3px 9px;box-shadow:none;color:var(--text-group);font-size:var(--fs-11-5)}
.segv button.on{background:var(--bg-selected);color:var(--text-primary)}
.grow{flex:1}
.dim{color:var(--text-group)}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.lbody{flex:1;display:grid;grid-template-columns:210px minmax(0,1fr) 300px;min-height:0}
.lbody.noedit{grid-template-columns:210px minmax(0,1fr)}
.cats{border-right:1px solid var(--border-subtle);background:var(--bg-app);display:flex;flex-direction:column;
  padding:8px 6px;gap:2px;min-height:0;overflow-y:auto}
.ch{font-size:var(--fs-10-5);color:var(--text-group);letter-spacing:.06em;padding:2px 6px 6px}
.cat{display:flex;align-items:center;gap:6px;justify-content:flex-start;height:28px;padding:0 7px;
  background:transparent;border:0;box-shadow:none;color:var(--text-secondary);font-size:var(--fs-11-5);border-radius:var(--r-sm)}
.cat:hover{background:var(--bg-hover)}
.cat.on{background:var(--bg-selected);color:var(--text-primary)}
.cat .catops{margin-left:auto;display:none;gap:2px}
.cat:hover .catops{display:flex}
.cat .catops i{display:grid;place-items:center;width:18px;height:18px;border-radius:2px;cursor:pointer;
  color:var(--text-group)}
.cat .catops i:hover{background:var(--bg-elevated);color:var(--text-primary)}
.addcat{display:flex;gap:3px;margin-top:6px;padding:0 2px}
.addcat input{height:22px;font-size:var(--fs-11);padding:1px 5px}
.addcat button{height:22px;padding:0 6px}
.tags{display:flex;flex-direction:column;min-height:0}
.tgbar{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--border-subtle);flex:0 0 auto}
.srch{height:26px;font-size:var(--fs-11-5);flex:1;max-width:360px}
.tgbar button{font-size:var(--fs-11-5);padding:3px 9px}
.chips{flex:1;display:flex;flex-wrap:wrap;gap:6px;align-content:flex-start;padding:12px}
.chip{display:flex;align-items:center;gap:5px;padding:3px 8px;font-size:var(--fs-11-5);border-radius:var(--r-sm);
  background:var(--bg-input);border:1px solid var(--border-subtle);color:var(--text-secondary);box-shadow:none}
.chip:hover{border-color:var(--border-selected);color:var(--text-primary)}
.chip.edit{border-color:var(--accent);color:var(--text-primary)}
.chip .catn{font-size:var(--fs-9-5);color:var(--text-group)}
.chip .fav{color:var(--accent);font-style:normal}
.editp{border-left:1px solid var(--border-subtle);background:var(--bg-surface);padding:10px 12px;
  display:flex;flex-direction:column;gap:7px;min-height:0;overflow-y:auto}
.eh{font-size:var(--fs-11);color:var(--text-group);letter-spacing:.06em;text-transform:uppercase}
.fl{display:flex;flex-direction:column;gap:3px;font-size:var(--fs-10-5);color:var(--text-group)}
.fl input,.fl textarea{font-size:var(--fs-11-5)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.acts{display:flex;align-items:center;gap:6px;margin-top:4px}
.tiny{padding:1px 8px;font-size:var(--fs-10-5);line-height:18px}
.danger{color:var(--danger)}
.empty{padding:26px 10px;color:var(--text-group);font-size:var(--fs-11-5);text-align:center}

.pbody{flex:1;display:flex;flex-direction:column;min-height:0}
.pbar{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--border-subtle);
  flex:0 0 auto;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.pbar > *{flex-shrink:0}
.pbar button,.pbar .file{font-size:var(--fs-11-5);padding:3px 9px}
.vf{width:1px;height:14px;background:var(--border-default)}
.file{font-size:var(--fs-11);color:var(--text-secondary);border:1px solid var(--border-default);border-radius:var(--r-sm);
  padding:3px 8px;cursor:pointer;background:var(--bg-elevated)}
.file input{display:none}
.padd{display:flex;gap:8px;padding:8px 12px;border-bottom:1px solid var(--border-subtle);flex:0 0 auto}
.padd textarea{flex:1;font-size:var(--fs-11-5);resize:vertical}
.padd button{padding:0 14px}
.plist{flex:1;min-height:0;overflow-y:auto;padding:8px 12px 20px;display:flex;flex-direction:column;gap:8px}
.rbody{flex:1;min-height:0;display:flex;flex-direction:column}
.prow{border:1px solid var(--border-subtle);border-radius:var(--r-sm);padding:7px 9px;background:var(--bg-surface);
  display:flex;flex-direction:column;gap:5px}
.ph{display:flex;align-items:center;gap:8px;font-size:var(--fs-11-5);flex-wrap:nowrap}
.ph b{font-weight:600;max-width:340px}
.ph button{font-size:var(--fs-11);padding:0 5px}
.st{font-size:var(--fs-12);padding:0 2px;color:var(--text-group);background:transparent;border:0;box-shadow:none}
.st.on{color:var(--accent)}
.ptxt{margin:0;font-size:var(--fs-11);color:var(--text-secondary);line-height:1.55;max-height:60px;overflow:hidden}
.lib .lh{min-height:var(--page-bar);padding:0 var(--sp4)}
.lib .lh .segv{background:transparent;border:0;padding:0}
.lib .lh .segv button{height:var(--page-bar);padding-inline:var(--sp3);border-radius:0;font-size:var(--fs-btn);color:var(--text-secondary)}
.lib .lh .segv button.on{box-shadow:inset 0 -2px var(--text-primary);color:var(--text-primary);background:none;font-weight:600}
.lib .cat{flex:none;min-height:var(--ctl-h);font-size:var(--fs-card)}
.lib .cats .addcat{flex:none;background:var(--bg-app);padding:var(--sp2) 0}
.lib .chips:has(.empty){display:flex;align-content:center;justify-content:center}
.lib .chips .empty{display:grid;justify-items:center;gap:var(--sp3);font-size:var(--fs-body)}
.lib .chips{display:grid;grid-template-columns:repeat(auto-fill,minmax(184px,1fr));gap:1px;padding:var(--sp3);grid-auto-rows:var(--studio-action)}
.lib .chip{overflow:hidden;white-space:nowrap;text-overflow:ellipsis;justify-content:flex-start;height:100%;border-radius:0;border:0;background:var(--bg-surface);font-size:var(--fs-card)}
.chip .catn{margin-left:auto;overflow:hidden;text-overflow:ellipsis}
.lib .chip:hover,.lib .chip.edit,.lib button[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary)}
.lib .editp{padding:var(--sp4);gap:var(--sp2)}
.editp .eh{font-size:var(--fs-13);color:var(--text-primary);font-weight:600}
.lib .editp .acts{position:sticky;bottom:0;flex-wrap:wrap;background:var(--bg-surface)}
.lib .prow{border:0;border-bottom:1px solid var(--border-subtle);border-radius:0;margin:0;padding:var(--sp3) var(--sp4)}
.lib .prow .ptxt{font:var(--fs-body)/1.65 var(--sans);color:var(--text-secondary)}
</style>
