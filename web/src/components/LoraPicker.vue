<script setup lang="ts">
// 工作台内 LoRA 快选器：侧出面板，不遮挡画布（方案 §1.4-4）
import { computed, ref } from 'vue'
import Icon from './Icon.vue'
import { S, say } from '../stores/useApp'

const emit = defineEmits<{ (e: 'close'): void }>()
const kw = ref('')
const cat = ref('全部')
const picked = ref<Set<string>>(new Set())

function catOf(name: string) {
  const n = S.notes[name] || {}
  const src = String(n.src || '').toLowerCase()
  if (/官方|official/.test(src) || /^krea2_(darkbrush|dotmatrix|kidsdrawing|neondrip|rainywindow|retroanime|softwatercolor|sunsetblur|vintagetarot)/.test(name)) return '官方风格'
  if (/niji|kazutake|kieed|endfi|anime in real|画风|style/.test(src + name)) return '画师画风'
  if (/auroral|masterpiece|quality/.test(src + name)) return '光影画质'
  if (/priestess|character|角色/.test(src + name)) return '角色'
  return '其他'
}
const cats = computed(() => ['全部', ...Array.from(new Set(S.lib.map(catOf)))])
const list = computed(() => S.lib.filter(n => {
  const note = S.notes[n] || {}
  if (cat.value !== '全部' && catOf(n) !== cat.value) return false
  const hay = (n + ' ' + (note.zh || '') + ' ' + (note.effect || '') + ' ' + (note.trigger || '')).toLowerCase()
  return !kw.value || hay.includes(kw.value.toLowerCase())
}))
const imgOf = (n: string) => {
  const note = S.notes[n] || {}
  const f = note.img || ''
  return f ? `/api/lora_sample?f=${encodeURIComponent(f)}` : ''
}

function toggle(n: string) {
  picked.value.has(n) ? picked.value.delete(n) : picked.value.add(n)
}
function apply() {
  const arr = Array.from(picked.value).map(n => ({ name: n, weight: 0.8, clipWeight: 0 }))
  const cur = (S.settings.loraFixed || []) as any[]
  const names = new Set(cur.map(x => x.name))
  const merged = [...cur, ...arr.filter(x => !names.has(x.name))]
  S.settings.loraFixed = merged
  S.settings.loraMode = 'fixed'
  fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ loraFixed: merged, loraMode: 'fixed' }) })
    .then(() => say(`已挂载 ${arr.length} 个 LoRA`))
    .catch(() => say('挂载失败'))
  emit('close')
}
</script>

<template>
  <div class="sheet" @click.self="emit('close')">
    <div class="panel">
      <header>
        <b>LoRA 快选</b>
        <div class="grow"></div>
        <button class="ghost" @click="emit('close')"><Icon n="x" /></button>
      </header>
      <div class="tools">
        <input v-model="kw" placeholder="搜索名称 / 效果 / 触发词" />
      </div>
      <div class="cats">
        <button v-for="c in cats" :key="c" class="ghost" :class="{ on: cat === c }" @click="cat = c">{{ c }}</button>
      </div>
      <div class="grid scroll">
        <div v-for="n in list" :key="n" class="card" :class="{ on: picked.has(n) }" @click="toggle(n)">
          <img v-if="imgOf(n)" :src="imgOf(n)" loading="lazy" alt="" />
          <div v-else class="noimg">无样图</div>
          <div class="t">{{ S.notes[n]?.zh || n.replace('.safetensors', '') }}</div>
          <div class="d">{{ S.notes[n]?.effect || '（待补）' }}</div>
          <div class="m mono">{{ S.notes[n]?.trigger || '—' }}</div>
        </div>
        <div v-if="!list.length" class="none">没有匹配的 LoRA</div>
      </div>
      <footer>
        <span class="mono">已选 {{ picked.size }}</span>
        <div class="grow"></div>
        <button @click="picked.clear()">清空</button>
        <button class="primary" @click="apply">挂载到当前批次</button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.sheet{position:fixed;inset:0;background:rgba(6,6,7,.55);z-index:55;display:flex;justify-content:flex-end}
.panel{width:min(560px,92vw);height:100%;background:var(--bg-surface);border-left:1px solid var(--border-default);
  display:flex;flex-direction:column;box-shadow:-16px 0 40px #000a}
header{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--border-subtle)}
.tools{padding:8px 12px}
.cats{display:flex;flex-wrap:wrap;gap:4px;padding:0 12px 8px}
.cats button{font-size:11.5px;padding:2px 8px}
.cats button.on{background:var(--bg-selected);color:var(--text-primary);box-shadow:0 0 0 1px var(--border-selected) inset}
.grid{flex:1;overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));
  gap:8px;padding:0 12px 12px}
.card{background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm);
  overflow:hidden;cursor:pointer;transition:border-color var(--dur) var(--ease)}
.card:hover{border-color:var(--border-selected)}
.card.on{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset}
.card img{display:block;width:100%;aspect-ratio:1/1;object-fit:cover;background:#000}
.noimg{aspect-ratio:1/1;display:grid;place-items:center;color:var(--text-group);font-size:11px;background:var(--bg-input)}
.t{padding:5px 7px 0;font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.d{padding:1px 7px 0;font-size:10.5px;color:var(--text-group);height:26px;overflow:hidden}
.m{padding:2px 7px 6px;font-size:10px;color:var(--text-mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.none{grid-column:1/-1;text-align:center;color:var(--text-group);padding:24px}
footer{display:flex;align-items:center;gap:8px;padding:10px 12px;border-top:1px solid var(--border-subtle)}
</style>
