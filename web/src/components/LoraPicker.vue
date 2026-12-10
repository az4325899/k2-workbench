<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import { api, ApiError, loraPresetCover, type LoraPreset, type LoraPresetItem } from '../api'
import { S, toggleLoraMount, loadScope, type LoraMount } from '../stores/useApp'

const emit = defineEmits<{ close: [] }>()
const batch = S.batch
const ids = S.scope === 'task' ? [...S.selTasks] : []
const target = ids.length ? `所选 ${ids.length} 个任务` : '当前批次'
const dialog = ref<HTMLDialogElement>()
const search = ref<HTMLInputElement>()
const grid = ref<HTMLElement>()
const kw = ref('')
const cat = ref('全部')
const presetCategory = '预设组'
const inPresets = computed(() => cat.value === presetCategory)
const presets = ref<LoraPreset[]>([])
const presetBusy = ref(false)
const presetsLoading = ref(false)
const presetsError = ref('')
const editingPreset = ref<number>()
const presetName = ref('')
const editingMembers = ref<{ id: number; items: LoraPresetItem[] }>()
const presetShows = computed(() => {
  const query = kw.value.trim().toLowerCase().split(/\s+/)
  return presets.value.filter(preset => {
    const keywords = [preset.name, ...preset.items.flatMap(item => [item.name, S.notes[item.name]?.zh])].join(' ').toLowerCase()
    return query.every(term => keywords.includes(term))
  }).map(preset => ({ ...preset, cover: loraPresetCover(preset) }))
})
const previousWeights = new Map<string, LoraMount>()
const effective = computed(() => {
  const view = S.scopeData
  return ids.length ? view?.effective || S.settings : { ...S.settings, ...view?.global, ...view?.batch }
})
const stack = computed<LoraMount[]>(() => effective.value.loraFixed || [])
const mounted = computed(() => new Set(effective.value.loraMode === 'fixed'
  ? stack.value.filter(item => item.on !== false).map(item => item.name) : []))
const broken = ref(new Set<string>())
const loading = ref(false)
const catalogError = ref('')
const saving = ref(false)
const saveError = ref('')
let disposed = false

function catOf(name: string) {
  const src = String(S.notes[name]?.src || '').toLowerCase()
  const text = src + name.toLowerCase()
  if (/官方|official/.test(src) || /^krea2_(darkbrush|dotmatrix|kidsdrawing|neondrip|rainywindow|retroanime|softwatercolor|sunsetblur|vintagetarot)/i.test(name)) return '官方风格'
  if (/niji|kazutake|kieed|endfi|anime in real|画风|style/.test(text)) return '画师画风'
  if (/auroral|masterpiece|quality/.test(text)) return '光影画质'
  if (/priestess|character|角色/.test(text)) return '角色'
  return '其他'
}
const catalog = computed(() => [...new Set([...S.lib, ...mounted.value])].map(name => {
  const note = S.notes[name] || {}
  const title = String(note.zh || '').trim() || (name.split(/[\\/]/).pop() || name).replace(/\.(safetensors|pt|ckpt)$/i, '') || name
  const img = note.img ? `/api/lora_sample?f=${encodeURIComponent(note.img)}` : ''
  const effect = String(note.effect ?? '').trim()
  const keywords = [title, name, effect, note.trigger, note.tags].filter(Boolean).join(' ').toLowerCase()
  return { name, title, img, effect, keywords, category: catOf(name) }
}))
const cats = computed(() => ['全部', ...new Set(catalog.value.map(item => item.category)), presetCategory])
const list = computed(() => {
  const terms = kw.value.trim().toLowerCase().split(/\s+/)
  return catalog.value.filter(item => (cat.value === '全部' || item.category === cat.value)
    && terms.every(term => item.keywords.includes(term)))
})
watch([kw, cat], () => { if (grid.value) grid.value.scrollTop = 0 })
onMounted(() => {
  dialog.value?.showModal()
  search.value?.focus()
  void refreshCatalog()
  void loadPresets()
})
onUnmounted(() => { disposed = true })

async function refreshCatalog() {
  loading.value = true
  catalogError.value = ''
  try {
    const result = await api.loraCatalog()
    if (disposed) return
    S.lib = result.lib
    S.notes = result.notes
    if (!cats.value.includes(cat.value)) cat.value = '全部'
  } catch (error) {
    catalogError.value = `更新 LoRA 列表失败：${(error as Error).message}`
  } finally { loading.value = false }
}

function close() {
  if (saving.value) return
  dialog.value?.close()
  emit('close')
}
async function toggle(name: string, event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const checked = input.checked
  input.checked = mounted.value.has(name)
  if (saving.value) return
  saving.value = true
  saveError.value = ''
  try {
    if (S.batch !== batch) throw new Error('当前批次已切换，请重新打开快选')
    const existing = stack.value.find(item => item.name === name)
    const weight = Number.parseFloat(String(S.notes[name]?.weight ?? ''))
    const entry = existing || previousWeights.get(name)
      || { name, weight: Number.isFinite(weight) ? weight : 0.8, clipWeight: 0 }
    await toggleLoraMount(batch, ids, { ...entry, on: true }, checked)
    if (!checked && existing) previousWeights.set(name, { ...existing })
  } catch (error) {
    saveError.value = `${checked ? '挂载' : '取消挂载'}失败：${(error as Error).message}`
  } finally { saving.value = false }
}

/* ---------------- LoRA 组预设 ---------------- */
async function loadPresets() {
  presetsLoading.value = true
  presetsError.value = ''
  try { presets.value = (await api.loraPresets()).items || [] }
  catch (error) { presetsError.value = `读取预设组失败：${(error as Error).message}` }
  finally { presetsLoading.value = false }
}

async function applyPreset(preset: LoraPreset) {
  if (saving.value || presetBusy.value) return
  presetBusy.value = true
  saveError.value = ''
  try {
    const items = preset.items.map(x => ({ ...x, on: true }))
    if (!items.length) throw new Error('这组里没有 LoRA')
    if (ids.length) {
      await api.setParam('loraFixed', items, { scope: 'task', batch, ids })
      await api.setParam('loraMode', 'fixed', { scope: 'task', batch, ids })
    } else {
      await api.loraPresetApply(preset.id, S.scope === 'global' ? 'global' : 'batch', batch)
    }
    await loadScope()
  } catch (error) {
    saveError.value = `应用组失败：${(error as Error).message}`
  } finally { presetBusy.value = false }
}

async function savePreset() {
  const items = stack.value.filter(x => x.on !== false)
    .map(x => ({ name: x.name, weight: x.weight, clipWeight: x.clipWeight || 0 }))
  if (!items.length) { saveError.value = '当前没有挂载 LoRA，先勾选几个再存组'; return }
  const stamp = new Date().toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  const name = window.prompt('给这组 LoRA 起个名字', `LoRA 组 ${stamp}`)?.trim()
  if (!name) return
  presetBusy.value = true
  saveError.value = ''
  try {
    await api.loraPresetSave({ name, items })
    await loadPresets()
    kw.value = ''
  } catch (error) {
    saveError.value = `存组失败：${(error as Error).message}`
  } finally { presetBusy.value = false }
}

async function renamePreset(preset: LoraPreset) {
  const name = presetName.value.trim()
  if (presetBusy.value || !name) return
  if (name === preset.name) { editingPreset.value = undefined; return }
  presetBusy.value = true
  saveError.value = ''
  try {
    const { preset: renamed } = await api.loraPresetRename(preset.id, name)
    presets.value = presets.value.map(item => item.id === renamed.id ? renamed : item)
    editingPreset.value = undefined
  } catch (error) {
    const message = error instanceof ApiError && error.status === 404 && error.message === 'Not Found'
      ? '当前 Studio 后端尚未加载改名功能，重启后可用' : (error as Error).message
    saveError.value = `改名失败：${message}`
  } finally { presetBusy.value = false }
}

function editMembers(preset: LoraPreset) {
  editingPreset.value = undefined
  editingMembers.value = { id: preset.id, items: preset.items.map(item => ({ ...item, clipWeight: item.clipWeight ?? 0 })) }
  saveError.value = ''
}

async function saveMembers() {
  const edit = editingMembers.value
  if (!edit || presetBusy.value) return
  const names = new Set(edit.items.map(item => item.name))
  if (!edit.items.length || names.has('') || names.size !== edit.items.length) {
    saveError.value = '请至少选择一个 LoRA，同组内不能重复'
    return
  }
  presetBusy.value = true
  saveError.value = ''
  try {
    const { preset } = await api.loraPresetUpdate(edit.id, edit.items)
    presets.value = presets.value.map(item => item.id === preset.id ? preset : item)
    editingMembers.value = undefined
  } catch (error) {
    const message = error instanceof ApiError && error.status === 404 && error.message === 'Not Found'
      ? '当前 Studio 后端尚未加载预设编辑，重启后可保存' : (error as Error).message
    saveError.value = `保存预设失败：${message}`
  } finally { presetBusy.value = false }
}

async function removePreset(preset: LoraPreset) {
  if (presetBusy.value || !window.confirm(`删除 LoRA 组「${preset.name}」？只删预设，不影响已挂载的任务。`)) return
  presetBusy.value = true
  try {
    await api.loraPresetRemove(preset.id)
    presets.value = presets.value.filter(x => x.id !== preset.id)
    if (editingPreset.value === preset.id) editingPreset.value = undefined
  } catch (error) {
    saveError.value = `删除失败：${(error as Error).message}`
  } finally { presetBusy.value = false }
}
</script>

<template>
  <dialog ref="dialog" class="panel" aria-labelledby="lora-picker-title" @cancel.prevent="close"
          @click.self="close" @keydown.stop>
    <section class="picker-content">
      <header>
        <b id="lora-picker-title">LoRA 挂载管理</b>
        <span class="count">{{ target }} · {{ inPresets ? `${presetShows.length} 组` : `${list.length} 个结果` }}</span>
        <div class="grow"></div>
        <button class="ghost close" aria-label="关闭快选" :disabled="saving" @click="close"><Icon n="x" /></button>
      </header>
      <div class="tools">
        <input ref="search" v-model="kw" type="search" :aria-label="inPresets ? '搜索预设组' : '搜索 LoRA'"
               :placeholder="inPresets ? '搜索组名 / LoRA 名称' : '搜索名称 / 效果 / 触发词'" />
      </div>
      <div class="cats" aria-label="LoRA 分类">
        <button v-for="c in cats" :key="c" class="ghost" :class="{ on: cat === c }" :aria-pressed="cat === c"
                @click="cat = c">{{ c }}</button>
      </div>
      <div v-if="inPresets ? presetsError : catalogError" class="notice" role="status">
        <span>{{ inPresets ? presetsError : catalogError }}</span>
        <button class="ghost" @click="inPresets ? loadPresets() : refreshCatalog()">重试</button>
      </div>
      <div v-if="inPresets" ref="grid" class="grid scroll" :aria-busy="presetsLoading || presetBusy">
        <article v-for="preset in presetShows" :key="preset.id" class="card preset-card" :aria-label="preset.name">
          <span class="preview">
            <img v-if="preset.cover && !broken.has(preset.cover)" :src="preset.cover"
                 alt="来源作品样图" loading="lazy" @error="broken.add(preset.cover)" />
            <span v-else class="placeholder"><Icon n="layers" :s="24" />{{ preset.cover ? '样图不可用' : '无作品样图' }}</span>
          </span>
          <div class="card-copy">
            <form v-if="editingPreset === preset.id" class="rename" @submit.prevent="renamePreset(preset)">
              <input v-model="presetName" aria-label="组名" maxlength="120" required />
              <button type="submit" class="ghost" :disabled="presetBusy || !presetName.trim()">保存</button>
              <button type="button" class="ghost" :disabled="presetBusy" @click="editingPreset = undefined">取消</button>
            </form>
            <strong v-else class="t" :title="preset.name">{{ preset.name }}</strong>
            <span class="effect">{{ preset.items.length }} 个 LoRA</span>
            <form v-if="editingMembers?.id === preset.id" class="member-form" @submit.prevent="saveMembers">
              <fieldset :disabled="presetBusy">
                <div v-for="(item, index) in editingMembers.items" :key="index" class="member-edit-row">
                  <select v-model="item.name" :aria-label="`LoRA ${index + 1}`" required>
                    <option value="" disabled>选择 LoRA</option>
                    <option v-if="item.name && !S.lib.includes(item.name)" :value="item.name">{{ item.name }}</option>
                    <option v-for="name in S.lib" :key="name" :value="name"
                            :disabled="editingMembers.items.some((other, i) => i !== index && other.name === name)">
                      {{ S.notes[name]?.zh || name }}
                    </option>
                  </select>
                  <div class="member-edit-values">
                    <label>模型 <input v-model.number="item.weight" type="number" min="0" max="3" step="any" required /></label>
                    <label>CLIP <input v-model.number="item.clipWeight" type="number" min="-1" max="3" step="any" required /></label>
                    <button type="button" class="ghost" :aria-label="`移除 LoRA ${index + 1}`"
                            @click="editingMembers.items.splice(index, 1)">移除</button>
                  </div>
                </div>
                <div class="preset-actions">
                  <button type="button" class="ghost" @click="editingMembers.items.push({ name: '', weight: 0.6, clipWeight: 0 })">添加 LoRA</button>
                  <button type="submit" :disabled="!editingMembers.items.length">保存预设</button>
                  <button type="button" class="ghost" @click="editingMembers = undefined; saveError = ''">取消</button>
                </div>
              </fieldset>
            </form>
            <ul v-else class="preset-members" aria-label="LoRA 与权重">
              <li v-for="(item, index) in preset.items" :key="index">
                <b>{{ S.notes[item.name]?.zh || item.name }}</b>
                <span v-if="S.notes[item.name]?.zh" class="member-file" :title="item.name">{{ item.name }}</span>
                <span class="member-weights mono">模型 {{ item.weight }} · CLIP {{ item.clipWeight ?? 0 }}</span>
              </li>
            </ul>
            <div v-if="editingMembers?.id !== preset.id" class="preset-actions">
              <button class="ghost" :disabled="presetBusy || !!editingMembers" @click="editMembers(preset)">编辑 LoRA</button>
              <button class="ghost" :disabled="saving || presetBusy || !preset.items.length" @click="applyPreset(preset)">应用组</button>
              <button class="ghost" :disabled="presetBusy" @click="editingPreset = preset.id; presetName = preset.name">改名</button>
              <button class="ghost" :disabled="presetBusy" @click="removePreset(preset)">删除</button>
            </div>
          </div>
        </article>
        <div v-if="!presetShows.length && !presetsError" class="none" role="status">
          {{ presetsLoading ? '正在读取预设组…' : presets.length ? '没有匹配的预设组' : '暂无预设组' }}
        </div>
      </div>
      <div v-else ref="grid" class="grid scroll" :aria-busy="saving">
        <label v-for="item in list" :key="item.name" class="card" :class="{ on: mounted.has(item.name) }"
               :title="[`${item.title} · ${item.name}`, item.effect].filter(Boolean).join('\n')">
          <input class="mount-check" type="checkbox" :checked="mounted.has(item.name)" :aria-label="item.title"
                 :aria-disabled="saving || undefined" @change="toggle(item.name, $event)" />
          <span class="preview">
            <img v-if="item.img && !broken.has(item.img)" :src="item.img" loading="lazy" alt="" @error="broken.add(item.img)" />
            <span v-else class="placeholder"><Icon n="image" :s="24" />{{ item.img ? '样图不可用' : '无样图' }}</span>
          </span>
          <span class="card-copy">
            <span class="t">{{ item.title }}</span>
            <span class="effect" :class="{ missing: !item.effect }">{{ item.effect || '暂无效果说明' }}</span>
          </span>
        </label>
        <div v-if="!list.length" class="none" role="status">
          {{ loading ? '正在读取 LoRA…' : catalogError ? '暂时无法读取 LoRA' : catalog.length ? '没有匹配的 LoRA' : '模型库暂无 LoRA' }}
          <button v-if="catalog.length && !loading && !catalogError" class="ghost" @click="kw = ''; cat = '全部'">清除筛选</button>
        </div>
      </div>
      <div v-if="saveError" class="notice" role="alert">{{ saveError }}</div>
      <footer>
        <span class="count" aria-live="polite">{{ saving ? '保存中…' : `已挂载 ${mounted.size} 个` }}</span>
        <span v-if="!inPresets" class="hint">{{ effective.loraMode === 'fixed' ? '勾选或取消后立即保存' : '勾选后切换为固定挂载' }}</span>
        <div class="grow"></div>
        <button v-if="inPresets" class="ghost" :disabled="presetBusy || saving" @click="savePreset">将当前挂载存为组</button>
        <button :disabled="saving" @click="close">完成</button>
      </footer>
    </section>
  </dialog>
</template>

<style scoped>
.panel{inset:0;margin:auto;width:min(1440px,calc(100vw - 48px));height:min(1000px,calc(100dvh - 40px));
  max-width:none;max-height:none;padding:0;overflow:hidden;color:var(--text-primary);background:var(--bg-surface);
  border:1px solid var(--border-default);border-radius:var(--r-sm);box-shadow:0 18px 48px #0009}
.panel::backdrop{background:#06060780}
.picker-content{height:100%;display:flex;flex-direction:column;min-height:0}
.hint{font-size:var(--fs-11);color:var(--text-group)}
header,footer{display:flex;align-items:center;gap:8px;padding:10px 12px;flex:none}
header{border-bottom:1px solid var(--border-subtle)}
footer{border-top:1px solid var(--border-subtle)}
.close{display:grid;place-items:center}
.count{color:var(--text-secondary);font-size:var(--fs-12)}
.tools{padding:8px 12px}
.tools input{width:100%}
.preset-card{display:grid;min-width:0;grid-template-rows:auto 1fr;background:var(--bg-elevated);
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);overflow:hidden}
.preset-members{list-style:none;margin:0;padding:0;display:grid;gap:var(--sp1)}
.preset-members li{display:grid;gap:2px;padding-block:var(--sp1);border-top:1px solid var(--border-subtle);overflow-wrap:anywhere}
.preset-members b{font-size:var(--fs-body);font-weight:500}
.member-file{font-size:var(--fs-hint);color:var(--text-secondary)}
.member-weights{font-size:var(--fs-card);color:var(--text-primary);font-variant-numeric:tabular-nums}
.member-form fieldset{min-width:0;border:0;margin:0;padding:0;display:grid;gap:var(--sp2)}
.member-edit-row{display:grid;gap:var(--sp1);min-width:0}
.member-edit-row select{width:100%;min-width:0}
.member-edit-values{display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.member-edit-values label{display:flex;align-items:center;gap:4px;font-size:var(--fs-hint)}
.member-edit-values input{width:68px;font-variant-numeric:tabular-nums}
.preset-actions,.rename{display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.preset-actions button,.rename button{padding:4px 7px;font-size:var(--fs-11-5)}
.rename input{flex:1 1 110px;min-width:0;font-size:var(--fs-12)}
.cats{display:flex;flex-wrap:wrap;gap:4px;padding:0 12px 8px}
.cats button{font-size:var(--fs-11-5);padding:3px 8px}
.cats button.on{background:var(--bg-selected);color:var(--text-primary);box-shadow:0 0 0 1px var(--border-selected) inset}
.grid{flex:1;min-height:0;overflow:auto;display:grid;align-content:start;grid-auto-rows:max-content;grid-template-columns:repeat(auto-fill,minmax(min(280px,100%),1fr));
  gap:12px;padding:4px 16px 16px}
.card:has(> .mount-check){position:relative;display:grid;align-items:stretch;gap:0;grid-template-rows:auto 1fr;min-width:0;text-align:left;cursor:pointer;
  background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm);overflow:hidden}
.card:hover,.card.on{border-color:var(--text-secondary)}
.card.on{background:var(--bg-selected)}
.card:has(.mount-check:focus-visible){outline:2px solid var(--text-primary);outline-offset:1px}
input.mount-check[type=checkbox]{appearance:auto;position:absolute;z-index:1;top:8px;right:8px;margin:0;padding:0;
  width:20px;height:20px;accent-color:var(--accent);color-scheme:dark;cursor:pointer;box-shadow:0 0 0 3px var(--bg-surface);border-radius:2px}
.mount-check[aria-disabled='true']{cursor:wait}
.preview{position:relative;display:block;height:clamp(198px,18vw,255px);min-width:0;background:var(--bg-input);overflow:hidden}
.preview img{display:block;width:100%;height:100%;position:absolute;inset:0;object-fit:contain}
.placeholder{position:absolute;inset:0;display:grid;align-content:center;justify-items:center;gap:6px;color:var(--text-secondary);font-size:var(--fs-11)}
.card-copy{display:grid;align-content:start;gap:4px;padding:10px 12px 12px;border-top:1px solid var(--border-subtle)}
.t,.effect{overflow-wrap:anywhere;overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}
.t{color:var(--text-primary);font-size:var(--fs-14);font-weight:600;line-height:1.4}
.effect{color:var(--text-secondary);font-size:var(--fs-12);line-height:1.5;-webkit-line-clamp:3}
.effect.missing{color:var(--text-group)}
@media(max-width:640px){
  .panel{width:calc(100vw - 16px);height:calc(100dvh - 16px)}
  .grid{grid-template-columns:repeat(auto-fill,minmax(min(180px,100%),1fr));gap:8px;padding-inline:10px}
}
.none{grid-column:1/-1;display:grid;justify-items:center;gap:10px;color:var(--text-secondary);padding:24px}
.notice{display:flex;align-items:center;gap:8px;padding:6px 12px;color:var(--warning);font-size:var(--fs-12);overflow-wrap:anywhere}
</style>
