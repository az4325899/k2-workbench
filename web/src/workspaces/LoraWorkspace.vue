<script setup lang="ts">
// LoRA 资产库（一级工作区）：卡片库 + 分类筛选 + 收藏 + 使用次数 + 挂载/应用
import { computed, onMounted, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say, loadScope } from '../stores/useApp'

type Item = { name: string; note: any; cat: string; uses: number; size: number; fav: boolean }

const items = ref<Item[]>([])
const cats = ref<string[]>([])
const cat = ref('全部')
const kw = ref('')
const sel = ref<Item | null>(null)
const picked = ref<Set<string>>(new Set())
const onlyFav = ref(false)
const onlyPicked = ref(false)
const compat = ref<Record<string, any>>({})
const compatUnet = ref('')
const onlyCompat = ref(false)

async function loadCompat() {
  try {
    const r = await fetch('/api/lora/compat').then(x => x.json())
    compatUnet.value = r.unet || ''
    const m: Record<string, any> = {}
    for (const it of (r.items || [])) m[it.name] = it
    compat.value = m
  } catch { compat.value = {} }
}
const st = (n: string) => compat.value[n]?.status || ''
const LBL: Record<string, string> = { compatible: '兼容', incompatible: '不兼容', partial: '部分', unverified: '未验证' }
const label = (n: string) => LBL[st(n)] || ''

async function load() {
  const r = await fetch('/api/lora/library').then(x => x.json())
  items.value = r.items || []
  await loadCompat()
  cats.value = ['全部', ...(r.cats || [])]
  if (!sel.value && items.value.length) sel.value = items.value[0]
}

onMounted(load)

const list = computed(() => items.value.filter(i => {
  if (cat.value !== '全部' && i.cat !== cat.value) return false
  if (onlyFav.value && !i.fav) return false
  if (onlyPicked.value && !picked.value.has(i.name)) return false
  if (onlyCompat.value && st(i.name) !== 'compatible') return false
  const hay = (i.name + ' ' + (i.note?.zh || '') + ' ' + (i.note?.effect || '') + ' ' + (i.note?.trigger || '')).toLowerCase()
  return !kw.value || hay.includes(kw.value.toLowerCase())
}))

const imgOf = (_n: string, note: any) => (note?.img ? `/api/lora_sample?f=${encodeURIComponent(note.img)}` : '')
const mb = (b: number) => (b / 1024 / 1024).toFixed(0) + ' MB'

async function toggleFav(it: Item, e: Event) {
  e.stopPropagation()
  const note = { ...(it.note || {}), fav: !it.fav }
  it.note = note
  it.fav = !it.fav
  await fetch('/api/lora_notes/save', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ notes: { [it.name]: note } }),
  })
}

function pick(it: Item) { sel.value = it }
function togglePick(it: Item, e: Event) {
  e.stopPropagation()
  picked.value.has(it.name) ? picked.value.delete(it.name) : picked.value.add(it.name)
}

/** 以「固定 LoRA」挂到当前批次（写批次作用域） */
async function mount() {
  const names = picked.value.size ? [...picked.value] : (sel.value ? [sel.value.name] : [])
  if (!names.length) return say('先选一个 LoRA')
  const loras = names.map(n => ({ name: n, weight: 0.8, clipWeight: 0 }))
  await fetch('/api/batch/overrides', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: S.batch, patch: { loraMode: 'fixed', loraFixed: loras } }),
  })
  await loadScope()
  say(`已挂载 ${names.length} 个 LoRA 到当前批次`)
}

/** 作为随机池 */
async function useAsPool() {
  const names = picked.value.size ? [...picked.value] : list.value.map(x => x.name)
  await fetch('/api/batch/overrides', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: S.batch, patch: { loraMode: 'custom_pool', loraPool: 'custom', loraPicks: names } }),
  })
  await loadScope()
  say(`已设为自选池（${names.length} 个）`)
}
</script>

<template>
  <main class="lib">
    <div class="bar">
      <b>LoRA 资产库</b>
      <span class="mono">{{ items.length }} 个 · 已选 {{ picked.size }}</span>
      <div class="grow"></div>
      <input v-model="kw" placeholder="搜索名称 / 效果 / 触发词" style="width:220px" />
      <button class="ghost" :class="{ on: onlyFav }" @click="onlyFav = !onlyFav">收藏</button>
      <button class="ghost" :class="{ on: onlyPicked }" @click="onlyPicked = !onlyPicked">已选 {{ picked.size }}</button>
      <button @click="useAsPool">设为随机池</button>
      <button class="primary" @click="mount">挂到当前批次</button>
    </div>

    <div class="body">
      <div class="cats">
        <button v-for="c in cats" :key="c" class="ghost" :class="{ on: cat === c }" @click="cat = c">{{ c }}</button>
        <button class="ghost" :class="{ on: onlyCompat }" :title="'按权重键与 ' + compatUnet + ' 的实际匹配率判定'"
                @click="onlyCompat = !onlyCompat">只看兼容</button>
      </div>

      <div class="grid scroll">
        <figure v-for="it in list" :key="it.name" :class="{ on: picked.has(it.name), cur: sel?.name === it.name }"
                @click="pick(it)">
          <img v-if="imgOf(it.name, it.note)" :src="imgOf(it.name, it.note)" loading="lazy" alt="" />
          <div v-else class="noimg">无样图</div>
          <button class="fav" :class="{ on: it.fav }" @click="toggleFav(it, $event)"><Icon n="star" :s="13" /></button>
          <span v-if="label(it.name)" class="cflag" :class="st(it.name)" :title="compat[it.name]?.evidence">
            {{ label(it.name) }}
          </span>
          <span class="ck" @click="togglePick(it, $event)">{{ picked.has(it.name) ? '✓' : '' }}</span>
          <figcaption>
            <b>{{ it.note?.zh || it.name.replace('.safetensors', '') }}</b>
            <i class="mono">{{ it.cat }} · 用 {{ it.uses }} 次<em v-if="it.note?.weight"> · 推荐 {{ it.note.weight }}</em></i>
            <i v-if="it.note?.trigger" class="trig">{{ it.note.trigger }}</i>
          </figcaption>
        </figure>
      </div>
    </div>

    <aside class="detail">
      <template v-if="sel">
        <img v-if="imgOf(sel.name, sel.note)" class="big" :src="imgOf(sel.name, sel.note)" alt="" />
        <div class="pad">
          <h3>{{ sel.note?.zh || sel.name }}</h3>
          <div class="mono file">{{ sel.name }}</div>
          <p>{{ sel.note?.effect || '（暂无备注）' }}</p>
          <dl>
            <dt>触发词</dt><dd class="mono">{{ sel.note?.trigger || '—' }}</dd>
            <dt>建议权重</dt><dd class="mono">{{ sel.note?.weight || '—' }}</dd>
            <dt>分类</dt><dd>{{ sel.cat }}</dd>
            <dt>体积</dt><dd class="mono">{{ mb(sel.size) }}</dd>
            <dt>使用次数</dt><dd class="mono">{{ sel.uses }}</dd>
            <dt>来源</dt><dd class="src">{{ sel.note?.src || '—' }}</dd>
          </dl>
        </div>
      </template>
      <div v-else class="pad mono">选择左侧任意 LoRA 查看详情</div>
    </aside>
  </main>
</template>

<style scoped>
.cflag{position:absolute;left:6px;bottom:6px;font-size:9.5px;padding:1px 4px;border-radius:2px;
  background:#000000c0;color:#bbb}
.cflag.compatible{color:#A8E05F;border:1px solid rgba(168,224,95,.45)}
.cflag.incompatible{color:#E9A5A5;border:1px solid rgba(233,165,165,.45)}
.cflag.partial,.cflag.unverified{color:#E3C77A;border:1px solid rgba(227,199,122,.4)}
.lib{grid-row:2;grid-column:2/-1;background:var(--bg-canvas);display:grid;
  grid-template-columns:minmax(0,1fr) 300px;grid-template-rows:auto minmax(0,1fr)}
.bar{grid-column:1/-1;display:flex;align-items:center;gap:10px;padding:8px 12px;
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle)}
.bar b{font-size:13px}
.bar .ghost.on{background:var(--bg-selected);color:var(--accent)}
.body{display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--border-subtle)}
.cats{display:flex;gap:4px;flex-wrap:wrap;padding:8px 12px}
.cats button{font-size:11.5px;padding:2px 9px}
.cats button.on{background:var(--bg-selected);color:var(--text-primary);box-shadow:0 0 0 1px var(--border-selected) inset}
.grid{flex:1;overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));
  gap:10px;padding:0 12px 16px;align-content:start}
.grid figure{align-self:start}
figure{margin:0;position:relative;background:var(--bg-surface);cursor:pointer;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.07);transition:box-shadow var(--dur) var(--ease)}
figure:hover{box-shadow:inset 0 0 0 1px var(--border-selected)}
figure.on{box-shadow:inset 0 0 0 2px var(--accent)}
figure.cur{outline:1px solid var(--accent);outline-offset:2px}
figure img{display:block;width:100%;aspect-ratio:4/5;object-fit:cover;background:#000}
.noimg{aspect-ratio:4/5;display:grid;place-items:center;color:var(--text-group);font-size:11px}
figcaption{position:absolute;inset:auto 0 0 0;padding:16px 7px 6px;display:flex;flex-direction:column;gap:1px;
  background:linear-gradient(transparent,rgba(0,0,0,.72))}
figcaption b{font-size:11.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
figcaption i{font-size:10px;color:#B9BCC4;font-style:normal}
figcaption i.trig{color:#8E929B;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
figcaption em{color:var(--accent);font-style:normal}
.fav{position:absolute;right:5px;top:5px;padding:2px 4px;background:#000000a0;border:0;color:#9AA0AA}
.fav.on{color:var(--accent)}
.ck{position:absolute;left:5px;top:5px;width:16px;height:16px;display:grid;place-items:center;font-size:11px;
  background:#000000a0;border-radius:3px;color:var(--accent)}
.detail{overflow:auto;background:var(--bg-surface)}
.big{display:block;width:100%;max-height:260px;object-fit:cover;background:#000}
.pad{padding:12px}
h3{margin:0 0 2px;font-size:13px}
.file{color:var(--text-group);word-break:break-all}
p{font-size:12px;color:var(--text-secondary);line-height:1.5}
dl{display:grid;grid-template-columns:72px 1fr;gap:4px 8px;font-size:11.5px;margin:10px 0 0}
dt{color:var(--text-group)}
dd{margin:0;color:var(--text-primary)}
.src{font-size:11px;color:var(--text-secondary)}
</style>
