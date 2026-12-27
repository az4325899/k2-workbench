<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import Icon from './Icon.vue'
import { S, type LoraMount } from '../stores/useApp'
import { api, loraPresetCover, type Img2ImgLora, type LoraPreset, type LoraPresetItem, type Settings } from '../api'

const props = defineProps<{ modelValue: Img2ImgLora; settings?: Settings; globalDisabled: string[] }>()
const emit = defineEmits<{ 'update:modelValue': [selection: Img2ImgLora]; invalid: [message: string] }>()
const dialog = ref<HTMLDialogElement>()
const grouping = ref(true)
const query = ref('')
const loading = ref(false)
const loadError = ref('')
const catalog = shallowRef<Awaited<ReturnType<typeof api.loraCatalog>>>()
const groups = shallowRef<LoraPreset[]>()
const presets = computed(() => groups.value ?? S.loraPresets)
const names = computed(() => new Set(catalog.value?.lib ?? S.lib))
const notes = computed(() => catalog.value?.notes ?? S.notes)
const disabled = computed(() => new Set([...props.globalDisabled, ...(props.settings?.loraDisabled || [])]))
const batchStack = computed(() => {
  const s = props.settings
  if (s?.loraMode !== 'fixed') return []
  const excluded = new Set(s.loraExclude || [])
  return copy((s.loraFixed || []).filter((l: LoraMount) => l.on !== false && !excluded.has(l.name) && !disabled.value.has(l.name)))
})

function copy(items: LoraPresetItem[]) {
  return items.map(l => ({ name: l.name, weight: l.weight ?? 1, clipWeight: l.clipWeight ?? 0 }))
}
function title(name: string) {
  return notes.value[name]?.zh || name.split(/[\\/]/).pop()?.replace(/\.(safetensors|ckpt|pt)$/i, '') || name
}
function problem(name: string) {
  return disabled.value.has(name) ? '已禁用' : !names.value.has(name) ? '缺失' : ''
}
function sameItems(items: LoraPresetItem[], group: LoraPreset) {
  return group.items.length === items.length && group.items.every((l, i) => l.name === items[i]?.name &&
    (l.weight ?? 1) === items[i]?.weight && (l.clipWeight ?? 0) === items[i]?.clipWeight)
}
const batchSummary = computed(() => {
  const s = props.settings
  if (!s) return '读取中…'
  if (s.loraMode === 'none') return '未挂载'
  if (s.loraMode === 'fixed') {
    const matches = presets.value.filter(group => sameItems(batchStack.value, group))
    const group = matches.find(p => p.id === s.importLoraPresetId) ?? matches[0]
    return (group?.name || '固定') + ' · ' + batchStack.value.length + ' 个'
  }
  if (s.loraMode === 'core_aux') return '核心＋辅助'
  if (s.loraPool === 'groups') return '分组随机'
  return '随机 ' + s.loraMin + '–' + s.loraMax + ' 个'
})
function summary(choice: Img2ImgLora) {
  if (choice.lora_mode === 'inherit') return '跟随批次 · ' + batchSummary.value
  if (choice.lora_mode === 'none') return '本次不使用'
  const name = presets.value.find(p => p.id === choice.lora_preset_id)?.name
  return (name ? '预设 · ' + name : '自定义') + ' · ' + (choice.lora_items?.length || 0) + ' 个'
}
const current = computed(() => summary(props.modelValue))
const currentNames = computed(() => {
  const items = props.modelValue.lora_mode === 'inherit' ? batchStack.value : props.modelValue.lora_items
  return items?.map(item => title(item.name)).join(' › ') || ''
})

function validate(choice: Img2ImgLora) {
  if (choice.lora_mode !== 'fixed') return ''
  const items = choice.lora_items || []
  if (!items.length) return '请从左侧选择 LoRA，或选择「本次不使用」'
  if (items.length > 32) return '每次最多挂载 32 个 LoRA'
  if (new Set(items.map(l => l.name)).size !== items.length) return '请移除重复的 LoRA'
  for (const item of items) {
    if (problem(item.name)) return title(item.name) + ' ' + problem(item.name) + '，请替换或移除'
    if (!Number.isFinite(item.weight) || item.weight < 0 || item.weight > 3 ||
        !Number.isFinite(item.clipWeight) || item.clipWeight < -1 || item.clipWeight > 3)
      return '模型权重范围 0–3，CLIP 权重范围 -1–3'
  }
  if (choice.lora_preset_id && !presets.value.some(g => g.id === choice.lora_preset_id && sameItems(items, g)))
    return '预设组已变化，请重新选择或自定义挂载'
  return ''
}
watch(() => validate(props.modelValue), message => emit('invalid', message), { immediate: true })

// 所有编辑只改弹窗副本，不调用会写入批次的挂载接口。
const draft = ref<Img2ImgLora>({ lora_mode: 'inherit' })
const draftError = computed(() => validate(draft.value))
const stack = computed(() => draft.value.lora_items ?? [])
const selected = computed(() => new Set(stack.value.map(item => item.name)))
const terms = computed(() => query.value.trim().toLowerCase().split(/\s+/))
function matches(text: string) {
  const key = text.toLowerCase()
  return terms.value.every(term => key.includes(term))
}
const library = computed(() => [...names.value].filter(name => matches(title(name) + ' ' + name)).map(name => {
  const img = notes.value[name]?.img
  return { name, label: title(name), cover: img ? '/api/lora_sample?f=' + encodeURIComponent(img) : '' }
}))
const listedGroups = computed(() => presets.value.map(group => ({
  group, cover: loraPresetCover(group), members: group.items.map(l => title(l.name)).join('、'),
})).filter(({ group, members }) => matches([group.name, members, ...group.items.map(l => l.name)].join(' '))))

async function refresh() {
  if (loading.value) return
  loading.value = true
  loadError.value = ''
  const [lib, saved] = await Promise.allSettled([api.loraCatalog(), api.loraPresets()])
  if (lib.status === 'fulfilled') catalog.value = lib.value
  if (saved.status === 'fulfilled') groups.value = saved.value.items
  if (lib.status === 'rejected' || saved.status === 'rejected') loadError.value = '刷新失败，正在使用缓存'
  loading.value = false
}
function open() {
  const value = props.modelValue
  draft.value = { ...value, lora_items: copy(value.lora_items || []) }
  grouping.value = value.lora_mode !== 'fixed' || !!value.lora_preset_id
  query.value = ''
  dialog.value?.showModal()
  void refresh()
}
function load(items: LoraPresetItem[], presetId?: number) {
  draft.value = { lora_mode: 'fixed', lora_items: copy(items), lora_preset_id: presetId }
}
function toggle(name: string) {
  if (selected.value.has(name)) {
    load(stack.value.filter(l => l.name !== name))
  } else if (!problem(name) && stack.value.length < 32) {
    const weight = Number.parseFloat(notes.value[name]?.weight)
    load([...stack.value, { name, weight: weight >= 0 && weight <= 3 ? weight : 0.8, clipWeight: 0 }])
  }
}
function move(index: number, direction: number) {
  const items = stack.value.slice()
  items.splice(index + direction, 0, ...items.splice(index, 1))
  load(items)
}
function apply() {
  if (draftError.value || (loading.value && draft.value.lora_mode === 'fixed')) return
  const { lora_mode, lora_preset_id } = draft.value
  emit('update:modelValue', lora_mode === 'fixed' ? { lora_mode, lora_preset_id, lora_items: copy(stack.value) } : { lora_mode })
  dialog.value?.close()
}
</script>

<template>
  <div class="i2i-choice">
    <div :title="[current, currentNames].filter(Boolean).join('\n')">
      <b>{{ current }}</b>
      <small>{{ currentNames || '仅用于本次图生图' }}</small>
    </div>
    <button class="choose-lora" :disabled="!settings" @click="open"><Icon n="layers" />选择 LoRA</button>
    <dialog ref="dialog" class="i2i-loras" aria-labelledby="i2i-lora-title" @keydown.stop
            @dragover.prevent.stop @drop.prevent.stop @click.self="dialog?.close()">
      <section class="layout">
        <header>
          <b id="i2i-lora-title">选择 LoRA</b>
          <small>只影响本次图生图，不修改批次或已保存的组。</small>
          <button class="ghost" aria-label="关闭" @click="dialog?.close()"><Icon n="x" /></button>
        </header>
        <div class="columns">
          <div class="catalog">
            <div class="tabs">
              <button :aria-pressed="grouping" @click="grouping = true; query = ''">预设组</button>
              <button :aria-pressed="!grouping" @click="grouping = false; query = ''">自定义</button>
            </div>
            <input v-model="query" type="search" autofocus aria-label="搜索 LoRA"
                   :placeholder="grouping ? '搜索组名 / 中文名 / 文件名' : '搜索中文名 / 文件名'" />
            <div v-if="loadError" class="warning">{{ loadError }} <button class="tiny" @click="refresh">重试</button></div>
            <div class="list scroll" :key="String(grouping) + query" :aria-busy="loading">
              <template v-if="grouping">
                <button v-for="{ group, members, cover } in listedGroups" :key="group.id" class="row preset-row"
                        :title="group.name + ' · ' + members" :aria-pressed="draft.lora_preset_id === group.id"
                        @click="load(group.items, group.id)">
                  <img v-if="cover" :src="cover" alt="" loading="lazy" />
                  <Icon v-else n="layers" />
                  <span><b>{{ group.name }}</b><small>{{ members }}</small></span>
                  <small>{{ group.items.length }} 个</small>
                </button>
                <p v-if="!loading && !listedGroups.length">{{ presets.length ? '没有匹配的组' : '暂无预设组，请切换到自定义。' }}</p>
              </template>
              <template v-else>
                <button v-for="item in library" :key="item.name" class="row library-row"
                        :title="item.name" :aria-pressed="selected.has(item.name)"
                        :disabled="!selected.has(item.name) && (disabled.has(item.name) || stack.length >= 32)"
                        @click="toggle(item.name)">
                  <img v-if="item.cover" :src="item.cover" alt="" loading="lazy" />
                  <Icon v-else n="layers" />
                  <span><b>{{ item.label }}</b><small>{{ item.name }}</small></span>
                  <small v-if="disabled.has(item.name)">已禁用</small>
                  <Icon v-else :n="selected.has(item.name) ? 'check' : 'plus'" />
                </button>
                <p v-if="!loading && !library.length">{{ names.size ? '没有匹配的 LoRA' : '暂无可用 LoRA' }}</p>
              </template>
              <small v-if="loading" role="status">正在刷新…</small>
            </div>
          </div>
          <div class="selection">
            <div class="tabs">
              <button :aria-pressed="draft.lora_mode === 'inherit'" @click="draft = { lora_mode: 'inherit' }">跟随批次</button>
              <button :aria-pressed="draft.lora_mode === 'none'" @click="draft = { lora_mode: 'none' }">本次不使用</button>
            </div>
            <div class="stack-head">
              <b :title="summary(draft)">{{ summary(draft) }}</b>
              <button v-if="stack.length" class="tiny ghost" @click="load([])">清空</button>
            </div>
            <div class="list scroll">
              <template v-if="draft.lora_mode === 'inherit' && batchStack.length">
                <div v-for="(l, i) in batchStack" :key="i" class="inherited" :title="l.name">
                  <b>{{ i + 1 }}. {{ title(l.name) }}</b><small>模型 {{ l.weight }} · CLIP {{ l.clipWeight }}</small>
                </div>
                <button class="tiny" @click="load(batchStack)">复制批次挂载并微调</button>
              </template>
              <p v-else-if="!stack.length">选择一个预设组，或在「自定义」中逐个添加 LoRA。</p>
              <template v-else>
                <small>按下方顺序挂载，最多 32 个。微调后将转为自定义。</small>
                <div v-for="(l, i) in stack" :key="l.name + ':' + i" class="mount">
                  <div :title="l.name">
                    <b>{{ i + 1 }}. {{ title(l.name) }}</b>
                    <small v-if="problem(l.name)" class="warning">{{ problem(l.name) }}</small>
                    <button class="tiny ghost" :disabled="i === 0" :aria-label="'上移 ' + (i + 1)" @click="move(i, -1)">↑</button>
                    <button class="tiny ghost" :disabled="i === stack.length - 1" :aria-label="'下移 ' + (i + 1)" @click="move(i, 1)">↓</button>
                    <button class="tiny ghost" :aria-label="'移除 ' + (i + 1)" @click="load(stack.filter((_, j) => j !== i))"><Icon n="x" :s="14" /></button>
                  </div>
                  <div>
                    <label>模型 <input v-model.number="l.weight" type="number" min="0" max="3" step="0.01"
                           :aria-label="'模型权重 ' + (i + 1)" @input="draft.lora_preset_id = undefined" /></label>
                    <label>CLIP <input v-model.number="l.clipWeight" type="number" min="-1" max="3" step="0.01"
                           :aria-label="'CLIP 权重 ' + (i + 1)" @input="draft.lora_preset_id = undefined" /></label>
                  </div>
                </div>
              </template>
            </div>
          </div>
        </div>
        <footer>
          <span v-if="draftError" class="warning" role="alert">{{ draftError }}</span>
          <button class="cancel" @click="dialog?.close()">取消</button>
          <button class="primary" :disabled="!!draftError || (loading && draft.lora_mode === 'fixed')" @click="apply">应用到本次</button>
        </footer>
      </section>
    </dialog>
  </div>
</template>

<style scoped>
.i2i-choice,header,footer,.tabs,.row,.stack-head,.mount>div,label,.inherited{display:flex;align-items:center;gap:var(--sp2)}
.i2i-choice{justify-content:space-between;padding:var(--sp2);border:1px solid var(--border-selected);
  border-radius:var(--r-sm);background:var(--bg-elevated)}
.i2i-choice>div,.row>span,.mount b,.inherited b,.stack-head b{min-width:0;flex:1}
.i2i-choice>div>*,.row>span>*,.mount b,.inherited b,.stack-head b{display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
b{font-weight:600;color:var(--text-primary)}
small{font-size:var(--fs-hint);line-height:1.6;color:var(--text-secondary)}
.choose-lora{flex:none;color:var(--accent);border-color:var(--accent)}
.i2i-loras{position:fixed;inset:0;margin:auto;width:min(960px,96vw);height:min(710px,92dvh);
  max-width:none;max-height:none;overflow:hidden;padding:0;background:var(--bg-surface);color:var(--text-secondary);
  border:1px solid var(--border-default);border-radius:var(--r-md);box-shadow:0 20px 52px #0008;font-size:var(--fs-label)}
.i2i-loras::backdrop{background:#06060796}
.layout{height:100%;display:grid;grid-template-rows:auto minmax(0,1fr) auto}
header,footer{padding:var(--sp3)}
header{border-bottom:1px solid var(--border-subtle)}
header b{font-size:var(--fs-section);white-space:nowrap}
header button,.cancel{margin-left:auto}
footer{border-top:1px solid var(--border-subtle)}
footer button{flex:none}
.columns{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);min-height:0}
.catalog,.selection,.list{display:flex;flex-direction:column;gap:var(--sp2);min-width:0;min-height:0;padding:var(--sp3)}
.catalog{border-right:1px solid var(--border-subtle)}
.catalog>input{flex:none}
.tabs>button{flex:1}
[aria-pressed=true]{background:var(--bg-selected);border-color:var(--accent);color:var(--accent)}
.list{flex:1;overflow:auto;padding:2px var(--sp1) 2px 2px}
.list>*{flex:none}
.row{width:100%;height:auto;min-height:56px;text-align:left;padding:var(--sp2)}
.row img{width:42px;height:46px;border-radius:var(--r-sm);object-fit:cover}
.stack-head{min-height:var(--ctl-h)}
.mount,.inherited{padding:var(--sp2);background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm)}
.mount>div+div{margin-top:var(--sp1)}
label{flex:1;min-width:0;font-size:var(--fs-hint)}
label input{min-width:0;flex:1}
.warning{color:var(--warning);font-size:var(--fs-hint);overflow-wrap:anywhere}
@media(max-width:700px){
  .columns{grid-template-columns:1fr;grid-template-rows:minmax(0,1fr) minmax(0,1fr)}
  .catalog,.selection{padding:var(--sp2);gap:var(--sp1)}
  .catalog{border:none;border-bottom:1px solid var(--border-subtle)}
  footer,header{padding:var(--sp2)}
}
</style>
