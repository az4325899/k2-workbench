<script setup lang="ts">
// 分类型随机 LoRA：每类各自维护成员与抽取数量，组合时严格按类型抽样
import { computed, reactive } from 'vue'
import Icon from '../components/Icon.vue'

const props = defineProps<{ groups: any[]; lib: string[]; notes: Record<string, any>; compat: string[] }>()
const emit = defineEmits<{ (e: 'commit', groups: any[]): void }>()

const CATS = ['画师画风', '角色', '光影画质', '官方风格', '其他']
const q = reactive<Record<number, string>>({})
const showAll = reactive<Record<number, boolean>>({})
const okSet = computed(() => new Set(Array.isArray(props.compat) ? props.compat : []))
const isCompatible = (name: string) => okSet.value.has(name)

const list = computed(() => (Array.isArray(props.groups) ? props.groups : []))

/** 与后端 core.lora_category 同规则：类型决定可加入的候选 */
function catOf(name: string): string {
  const note = props.notes?.[name] || {}
  const src = String(note.src || '').toLowerCase()
  const low = name.toLowerCase()
  if (src.includes('官方') || src.includes('official') ||
      /^krea2_(darkbrush|dotmatrix|kidsdrawing|neondrip|rainywindow|retroanime|softwatercolor|sunsetblur|vintagetarot)/.test(name)) return '官方风格'
  if (/niji|kazutake|kieed|endfi|anime in real|画风|style/.test(src + low)) return '画师画风'
  if (/auroral|masterpiece|quality/.test(src + low)) return '光影画质'
  if (/priestess|character|角色/.test(src + low)) return '角色'
  return '其他'
}
const members = (g: any): string[] => (Array.isArray(g?.members) ? g.members : [])
const availableOf = (cat: string) => props.lib.filter(n => catOf(n) === cat)
const usableOf = (cat: string) => availableOf(cat).filter(isCompatible)
function candidates(i: number) {
  const g = list.value[i] || {}
  const kw = String(q[i] || '').trim().toLowerCase()
  const own = new Set(members(g))
  const pool = showAll[i] ? availableOf(g.category || '其他') : usableOf(g.category || '其他')
  return pool
    .filter(n => !own.has(n) && (!kw || n.toLowerCase().includes(kw)))
    .slice(0, 40)
}

function commit(next: any[]) {
  emit('commit', next.map(g => ({
    category: String(g.category || '其他'),
    members: members(g).slice(),
    min: Math.max(0, Math.min(6, Number(g.min) || 0)),
    max: Math.max(0, Math.min(6, Number(g.max) || 0)),
  })))
}
function setField(i: number, key: string, value: any) {
  const next = list.value.map((g, idx) => idx === i ? { ...g, [key]: value } : g)
  commit(next)
}
function addMember(i: number, name: string) {
  const g = list.value[i]
  if (!g || members(g).includes(name)) return
  setField(i, 'members', [...members(g), name])
  q[i] = ''
}
function removeMember(i: number, name: string) {
  setField(i, 'members', members(list.value[i]).filter(n => n !== name))
}
function addGroup() {
  commit([...list.value, { category: '画师画风', members: [], min: 1, max: 1 }])
}
function removeGroup(i: number) {
  commit(list.value.filter((_, idx) => idx !== i))
}

const summary = computed(() => {
  const parts = list.value.map(g => {
    const lo = Number(g.min) || 0, hi = Math.max(lo, Number(g.max) || 0)
    return `${g.category} ${lo === hi ? lo : `${lo}–${hi}`}`
  })
  return parts.length ? parts.join(' + ') : '未配置'
})
</script>

<template>
  <div class="lg">
    <div v-for="(g, i) in list" :key="i" class="lgcard">
      <div class="lgh">
        <select class="cat" :value="g.category" @change="setField(i, 'category', ($event.target as HTMLSelectElement).value)">
          <option v-for="c in CATS" :key="c" :value="c">{{ c }}</option>
        </select>
        <span class="mono dim">每图取</span>
        <input class="n mono" type="number" min="0" max="6" :value="Number(g.min) || 0"
               @change="setField(i, 'min', +($event.target as HTMLInputElement).value)" />
        <span class="mono dim">–</span>
        <input class="n mono" type="number" min="0" max="6" :value="Number(g.max) || 0"
               @change="setField(i, 'max', +($event.target as HTMLInputElement).value)" />
        <span class="mono dim">个</span>
        <div class="grow"></div>
        <span class="mono dim" :class="{ warn: usableOf(g.category).length === 0 }">
          {{ usableOf(g.category).length }} 可用 / {{ availableOf(g.category).length }} 个{{ g.category }}
        </span>
        <button class="ghost tiny" title="移除这个类型分组" @click="removeGroup(i)"><Icon n="x" :s="12" /></button>
      </div>

      <div v-if="usableOf(g.category).length === 0" class="lgwarn" role="alert">
        当前底模下这类没有兼容的 LoRA，这一组抽不到任何成员。
      </div>
      <div class="lgm">
        <span v-if="!members(g).length" class="dim">还没有成员，从下面挑</span>
        <button v-for="n in members(g)" :key="n" type="button" class="chip" :class="{ bad: !isCompatible(n) }"
                :title="isCompatible(n) ? n : n + '（当前底模不兼容，抽不到）'" @click="removeMember(i, n)">
          <span>{{ n.replace('.safetensors', '') }}</span><i>×</i>
        </button>
      </div>

      <div class="lgadd">
        <div class="lgrow">
          <input v-model="q[i]" class="srch" type="search" placeholder="搜索该类型的 LoRA，点一下加入" />
          <label class="showall" title="显示与当前底模不兼容的 LoRA（添加了也不会挂载）">
            <input v-model="showAll[i]" type="checkbox" /> 全部
          </label>
        </div>
        <div class="lglist">
          <button v-for="n in candidates(i)" :key="n" type="button" class="pickrow" :class="{ bad: !isCompatible(n) }"
                  :title="n + (isCompatible(n) ? '' : '（不兼容当前底模）')" @click="addMember(i, n)">
            + {{ n.replace('.safetensors', '') }}<em v-if="!isCompatible(n)">不兼容</em>
          </button>
          <span v-if="!candidates(i).length" class="dim">没有可加入的候选（换类型或改关键词）</span>
        </div>
      </div>
    </div>

    <button class="ghost tiny addgrp" @click="addGroup">＋ 添加类型分组</button>
    <p class="hint">
      组合示例：{{ summary }}。每个分组只从自己的成员里随机抽取，互不串池；权重仍走下面的随机区间与合计上限。
    </p>
  </div>
</template>

<style scoped>
.lg{display:flex;flex-direction:column;gap:8px}
.lgcard{border:1px solid var(--border-subtle);border-radius:var(--r-sm);padding:6px 8px;background:var(--bg-input)}
.lgh{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.lgh .cat{width:104px;height:22px;padding:0 4px;font-size:var(--fs-11)}
.lgh .n{width:40px;height:22px;padding:0 4px;font-size:var(--fs-11);text-align:right}
.grow{flex:1}
.lgm{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.chip{display:inline-flex;align-items:center;gap:4px;height:20px;padding:0 3px 0 7px;font-size:var(--fs-10-5);
  background:var(--bg-surface);border:1px solid var(--border-subtle);border-radius:10px;box-shadow:none;color:var(--text-secondary)}
.chip:hover{border-color:var(--border-default);color:var(--text-primary)}
.chip.bad{border-color:rgba(215,124,124,.5);color:#D99}
.chip.bad::after{content:'!';font-size:var(--fs-9);margin-left:2px}
.lgwarn{margin-top:6px;padding:3px 6px;font-size:var(--fs-10-5);color:#D99;background:rgba(215,124,124,.08);
  border:1px solid rgba(215,124,124,.25);border-radius:3px}
.lgrow{display:flex;align-items:center;gap:6px}
.lgrow .srch{flex:1}
.showall{display:flex;align-items:center;gap:3px;font-size:var(--fs-10);color:var(--text-group);white-space:nowrap}
.warn{color:var(--warning)}
.pickrow.bad{color:#B98}
.pickrow em{font-style:normal;font-size:var(--fs-9);margin-left:6px;opacity:.75}
.chip i{font-style:normal;opacity:.6;padding:0 3px}
.lgadd{margin-top:6px}
.lgadd .srch{width:100%;height:22px;font-size:var(--fs-11)}
.lglist{max-height:96px;overflow:auto;margin-top:4px;display:flex;flex-direction:column;gap:1px}
.pickrow{text-align:left;padding:2px 6px;font-size:var(--fs-10-5);background:transparent;border:1px solid transparent;
  border-radius:2px;box-shadow:none;color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pickrow:hover{background:var(--bg-hover);border-color:var(--border-subtle);color:var(--text-primary)}
.addgrp{width:100%}
.hint{color:var(--text-group);font-size:var(--fs-10-5);line-height:1.5;margin:0}
.dim{color:var(--text-group);font-size:var(--fs-10)}
</style>
