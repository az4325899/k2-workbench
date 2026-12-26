<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { S } from '../stores/useApp'
import type { LoraPresetItem } from '../api'

type Counts = {
  total: number; rated: number; unrated: number; five: number; favorites: number
  average: number | null; fiveRate: number | null; favoriteRate: number | null
  samples: { id: number; rating: number; fav: number }[]
}
type Band = Counts & { from: number; to: number }
type Result = {
  summary: Counts; noLora: number; invalid: number; scene: string; batch: number
  groups: { id: number; name: string; items: LoraPresetItem[]; exact: Counts; members: Counts }[]
  combinations: (Counts & { names: string[] })[]; combinationCount: number
  models: (Counts & { name: string; bands: Band[] })[]
}
type Entry = Counts & { key: string; title: string; names: string[]; items?: LoraPresetItem[]; bands?: Band[] }
const tabs = { groups: '预设表现', models: '模型与权重', combinations: '常见组合' }
const mode = ref<keyof typeof tabs>('groups')
const data = shallowRef<Result>()
const scene = ref('')
const batch = ref(0)
const match = ref<'exact' | 'members'>('exact')
const order = ref<'total' | 'fiveRate' | 'favoriteRate' | 'average'>('total')
const keyword = ref('')
const threshold = ref(0)
const choice = ref('')
const band = shallowRef<Band>()
const loading = ref(false)
const error = ref('')
const failed = ref(new Set<number>())
let controller: AbortController | null = null

async function load() {
  controller?.abort()
  const current = new AbortController()
  controller = current
  loading.value = true
  error.value = ''
  try {
    const qs = new URLSearchParams({ batch: String(batch.value), scene: scene.value.trim() })
    const response = await fetch('/api/lora/recipe-stats?' + qs, { signal: current.signal })
    if (!response.ok) throw new Error('读取配方统计失败（' + response.status + '）')
    const result: Result = await response.json()
    if (current.signal.aborted) return
    if (!data.value && !result.groups.length) mode.value = 'models'
    data.value = result
    failed.value.clear()
  } catch (e: any) {
    if (!current.signal.aborted) error.value = e.message || '请重试'
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}
onMounted(load)
onUnmounted(() => controller?.abort())
function reset() {
  scene.value = keyword.value = ''
  batch.value = threshold.value = 0
  void load()
}
function label(name: string) {
  const stem = name.split(/[\\/]/).pop()?.replace(/\.(safetensors|pt|ckpt)$/i, '')
  return String(S.notes?.[name]?.zh || stem || name)
}
const pct = (value: number | null) => value == null ? '—' : Number(value.toFixed(1)) + '%'
const rows = computed(() => {
  const d = data.value
  if (!d) return []
  let entries: Entry[]
  if (mode.value === 'groups') {
    entries = d.groups.map(g => ({ ...g[match.value], key: 'g' + g.id, title: g.name,
      items: g.items, names: g.items.map(i => i.name) }))
  } else if (mode.value === 'combinations') {
    entries = d.combinations.map(c => ({ ...c, key: 'c' + JSON.stringify(c.names), title: c.names.map(label).join(' + ') }))
  } else {
    entries = d.models.map(m => ({ ...m, key: 'm' + m.name, title: label(m.name), names: [m.name] }))
  }
  const query = keyword.value.trim().toLowerCase()
  return entries.filter(e => e.rated >= threshold.value &&
    (!query || [e.title, ...e.names, ...e.names.map(label)].join(' ').toLowerCase().includes(query)))
    .sort((a, b) => (b[order.value] ?? -1) - (a[order.value] ?? -1) || b.rated - a.rated || b.total - a.total)
})
const selected = computed(() => rows.value.find(r => r.key === choice.value) || rows.value[0])
const stats = computed(() => band.value || selected.value)
const highest = computed(() => Math.max(1, ...(selected.value?.bands || []).map(b => b.total)))
watch(selected, () => { band.value = undefined })
watch(mode, () => { keyword.value = choice.value = '' })
</script>

<template>
  <section class="recipes" aria-label="LoRA 配方分析">
    <form @submit.prevent="load">
      <select v-model.number="batch" aria-label="分析批次" @change="load">
        <option :value="0">全部批次</option>
        <option v-for="b in S.batches" :key="b.id" :value="b.id">#{{ b.id }} {{ b.name }}</option>
      </select>
      <input v-model="scene" aria-label="场景词" type="search" maxlength="120" placeholder="在任务名和提示词中搜索场景" />
      <button type="submit" :disabled="loading">{{ loading ? '统计中…' : '查询' }}</button>
      <button type="button" class="ghost" @click="reset">重置</button>
      <div v-if="data && !error" class="summary" role="status">
        <span v-if="data.scene" :title="data.scene">“{{ data.scene }}”</span>
        {{ data.summary.total }} 张挂载作品，已评 {{ data.summary.rated }}，未评 {{ data.summary.unrated }}
        <template v-if="data.invalid"> · 跳过 {{ data.invalid }} 条异常记录</template>
      </div>
    </form>
    <div v-if="error" class="notice" role="alert">{{ error }} <button @click="load">重试</button></div>
    <div v-else-if="!data" class="notice" role="status">正在读取本地作品…</div>
    <div v-else-if="!data.summary.total" class="notice">
      该范围内没有挂载 LoRA 的作品。<span v-if="data.noLora">另有 {{ data.noLora }} 张未挂载。</span>
      <button v-if="data.batch || data.scene" @click="reset">查看全部批次</button>
    </div>
    <template v-else>
      <div class="filters">
        <div class="modes">
          <button v-for="(name, key) in tabs" :key="key" :aria-pressed="mode === key" @click="mode = key">{{ name }}</button>
        </div>
        <select v-if="mode === 'groups'" v-model="match" aria-label="预设匹配方式">
          <option value="exact">顺序和双权重一致</option>
          <option value="members">仅成员一致</option>
        </select>
        <input v-model="keyword" aria-label="筛选组名或模型" type="search" placeholder="筛选组名或模型" />
        <select v-model.number="threshold" aria-label="最低已评分数量">
          <option :value="0">不限样本量</option>
          <option v-for="n in [1, 5, 10, 30]" :key="n" :value="n">至少 {{ n }} 张已评</option>
        </select>
        <select v-model="order" aria-label="排序">
          <option value="total">作品最多</option>
          <option value="fiveRate">五星率最高</option>
          <option value="favoriteRate">收藏率最高</option>
          <option value="average">均分最高</option>
        </select>
      </div>
      <p class="note">
        五星率按已评分作品计算，收藏率按全部作品计算。未评分不计入均分。
        <template v-if="mode === 'groups'">按当前预设回看历史挂载；相同配方的不同组会分别计数。</template>
        <template v-if="mode === 'combinations'">忽略顺序与权重，按完整成员组合计数，展示最常用的 {{ data.combinations.length }} / {{ data.combinationCount }} 组。</template>
        <template v-if="mode === 'models'">一张图可计入多个模型。选择模型查看各权重区间。</template>
      </p>
      <div v-if="!selected" class="notice">
        <template v-if="mode === 'groups' && !data.groups.length">还没有预设。先在「LoRA 组」保存配方，或查看模型与权重。</template>
        <template v-else-if="mode === 'combinations' && !data.combinations.length">没有同时挂载多个 LoRA 的作品。</template>
        <template v-else>没有符合条件的配方。请调整模型名或最低评分样本数。</template>
      </div>
      <div v-else class="split">
        <div class="ranking scroll">
          <table>
            <thead><tr><th>{{ mode === 'groups' ? '组名' : mode === 'models' ? '模型' : '组合' }}</th>
              <th>作品</th><th>已评</th><th>未评</th><th>均分</th><th>五星率</th><th>收藏率</th></tr></thead>
            <tbody>
              <tr v-for="entry in rows" :key="entry.key" :class="{ chosen: entry.key === selected.key }" @click="choice = entry.key">
                <td><button :title="entry.names.join(' + ')" :aria-pressed="entry.key === selected.key" @click="choice = entry.key">{{ entry.title }}</button></td>
                <td>{{ entry.total }}</td><td>{{ entry.rated }}</td><td>{{ entry.unrated }}</td>
                <td>{{ entry.average?.toFixed(2) ?? '—' }}</td>
                <td :title="entry.five + ' / ' + entry.rated">{{ pct(entry.fiveRate) }}
                  <i v-if="entry.fiveRate !== null"><b :style="{width: entry.fiveRate + '%'}"></b></i></td>
                <td :title="entry.favorites + ' / ' + entry.total">{{ pct(entry.favoriteRate) }}
                  <i v-if="entry.favoriteRate !== null"><b :style="{width: entry.favoriteRate + '%'}"></b></i></td>
              </tr>
            </tbody>
          </table>
        </div>
        <aside v-if="stats" class="scroll">
          <h3>{{ selected.title }}</h3>
          <div v-for="(name, i) in selected.names" :key="i" class="member" :title="name">
            <span>{{ name }}</span>
            <b v-if="selected.items?.[i]">{{ selected.items[i].weight }} · CLIP {{ selected.items[i].clipWeight }}</b>
          </div>
          <p v-if="!selected.total" class="note">没有完全匹配的记录。可尝试「仅成员一致」查看其他权重的效果。</p>
          <template v-if="selected.bands?.length">
            <h4>模型权重 <small>含下限，不含上限</small></h4>
            <div class="band labels"><span>区间</span><span>作品</span><span>已评</span><span>五星率</span></div>
            <button v-for="b in selected.bands" :key="b.from" class="band" :aria-pressed="band === b" @click="band = band === b ? undefined : b">
              <span>{{ b.from.toFixed(1) }}–{{ b.to.toFixed(1) }}</span>
              <span>{{ b.total }}<i><b :style="{ width: b.total / highest * 100 + '%' }"></b></i></span>
              <span>{{ b.rated }}</span><span>{{ pct(b.fiveRate) }}</span>
            </button>
            <p class="note">点选区间查看样片。多次挂载同一模型且权重不同的作品不计入区间。</p>
          </template>
          <template v-if="stats.total">
            <h4>{{ band ? '该区间' : '全部匹配' }} · {{ stats.total }} 张
              <button v-if="band" class="ghost tiny" @click="band = undefined">取消区间</button></h4>
            <div>五星 {{ stats.five }} / {{ stats.rated }}　收藏 {{ stats.favorites }} / {{ stats.total }}　均分 {{ stats.average?.toFixed(2) ?? '—' }}</div>
            <p v-if="stats.rated < 5" class="note caution">已评不足 5 张，暂不宜按五星率判断优劣。</p>
            <div class="samples">
              <a v-for="s in stats.samples" :key="s.id" :href="'/api/full?id=' + s.id" target="_blank" rel="noopener" :title="'打开作品 #' + s.id">
                <img v-if="!failed.has(s.id)" :src="'/api/thumb?id=' + s.id" :alt="'作品 #' + s.id" loading="lazy" @error="failed.add(s.id)" />
                <span v-else>暂无缩略图</span>
                <small>#{{ s.id }}　{{ s.rating ? s.rating + '★' : '未评' }}{{ s.fav ? ' ♥' : '' }}</small>
              </a>
            </div>
            <p class="note">优先展示高分样片，点击打开原图。</p>
          </template>
        </aside>
      </div>
    </template>
  </section>
</template>

<style scoped>
.recipes{display:flex;flex-direction:column;min-height:0;flex:1;color:var(--text-primary);font-size:var(--fs-card);font-variant-numeric:tabular-nums}
form,.filters,.modes,.notice,.summary{display:flex;gap:var(--sp2);align-items:center;flex-wrap:wrap}
form,.filters{padding:var(--sp3) var(--sp4) 0}
form select,.filters select{width:auto;max-width:18em}
form input{max-width:min(100%,23em)}
.filters input{max-width:14em}
.summary{margin-left:auto;color:var(--text-secondary)}
.summary span{max-width:15em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.notice{min-height:12em;justify-content:center;padding:var(--sp5);color:var(--text-secondary)}
.modes{gap:2px;background:var(--bg-input);border:1px solid var(--border-default);border-radius:var(--r-sm)}
.modes button,.band,td button{border:none;box-shadow:none;background:none}
.modes button[aria-pressed=true],.band[aria-pressed=true]{background:var(--bg-selected)}
.note{margin:0;padding:var(--sp3) var(--sp4);font-size:var(--fs-hint);color:var(--text-secondary);line-height:1.6}
.split{display:grid;grid-template-columns:minmax(0,1fr) minmax(330px,31%);flex:1;min-height:0;border-top:1px solid var(--border-default)}
.ranking,aside{overflow:auto;min-width:0}
table{width:100%;min-width:590px;border-spacing:0;table-layout:fixed}
th,td{text-align:right;padding:var(--sp3);border-bottom:1px solid var(--border-subtle)}
th{position:sticky;top:0;z-index:1;background:var(--bg-surface);font-weight:500;color:var(--text-secondary)}
:is(th,td):first-child{text-align:left}
th:not(:first-child){width:4.8em}
th:nth-last-child(-n+2){width:6.6em}
td button{width:100%;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:0;text-align:left;height:auto;line-height:1.6}
tbody tr{cursor:pointer}
tbody tr:hover,.band:hover,.modes button:hover{background:var(--bg-hover)}
tr.chosen{background:var(--bg-selected);box-shadow:inset 3px 0 var(--accent)}
i,i b{display:block;height:3px;border-radius:2px;background:var(--border-default)}
i{margin-top:4px}
i b{background:var(--success)}
td:nth-last-child(2) i b{background:var(--warning)}
aside{border-left:1px solid var(--border-default);background:var(--bg-surface);padding:var(--sp4)}
aside h3{font-size:var(--fs-section);margin:0 0 var(--sp2);overflow-wrap:anywhere}
aside h4{display:flex;justify-content:space-between;align-items:center;margin:var(--sp4) 0 var(--sp2);font-size:var(--fs-body)}
aside .note{padding:var(--sp2) 0}
.note.caution{color:var(--warning)}
.member{display:flex;gap:var(--sp2);justify-content:space-between;color:var(--text-secondary);padding:var(--sp1) 0;overflow-wrap:anywhere}
.member b{white-space:nowrap;font-weight:500}
small,.labels{font-weight:400;font-size:var(--fs-hint);color:var(--text-secondary)}
.band{display:grid;grid-template-columns:6.5em minmax(3em,1fr) 3em 4.5em;align-items:center;text-align:right;width:100%;padding:var(--sp2);gap:var(--sp1);height:auto}
.band span:first-child{text-align:left}
.samples{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp2);margin-top:var(--sp3)}
.samples a{text-decoration:none;text-align:center;border:1px solid var(--border-subtle);border-radius:var(--r-sm);overflow:hidden;background:var(--bg-canvas)}
.samples a:hover,.samples a:focus-visible{border-color:var(--accent)}
.samples img,.samples span{display:grid;place-items:center;width:100%;aspect-ratio:4/3;object-fit:contain}
.samples small{display:block;padding:var(--sp1)}
@media(max-width:1120px),(max-height:560px){
  .recipes{overflow:auto;display:block}
  .split{display:block}
  .ranking{max-height:52vh}
  .samples{grid-template-columns:repeat(4,minmax(0,1fr))}
}
</style>
