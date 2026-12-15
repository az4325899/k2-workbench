<script setup lang="ts">
// 模型资源中心 · LoRA 组：查看、新建、改名、调整成员与权重（本地预设，不改已挂载任务）
// 样图统一从作品画廊选择：外层入口进入画廊的选样模式（按当前 LoRA 组预筛）
import { computed, onMounted, reactive, ref } from 'vue'
import Icon from './Icon.vue'
import { api, loraPresetCover, type LoraPreset } from '../api'
import { S, say, loadScope } from '../stores/useApp'
import { useDialogFocus } from '../stores/useDialog'

type EditItem = { name: string; weight: number | string; clipWeight: number | string }
type Editor = { isNew: boolean; id: number; name: string; items: EditItem[]; error: string }

const groups = ref<LoraPreset[]>([])
const loading = ref(true)
const error = ref('')
const busy = ref(false)
const saving = ref(false)
const kw = ref('')
const broken = reactive(new Set<number>())
const editing = ref<Editor | null>(null)
const panel = ref<HTMLElement>()
const openEditor = computed({
  get: () => !!editing.value,
  set: (v: boolean) => { if (!v && !saving.value) editing.value = null },
})

function closeEditor() {
  if (!saving.value) editing.value = null
}
useDialogFocus(openEditor, panel, closeEditor)

const MAX_GROUPS = 60

async function load() {
  if (loading.value && groups.value.length) return
  loading.value = true
  error.value = ''
  try {
    groups.value = (await api.loraPresets()).items || []
  } catch (e: any) {
    error.value = e?.message || '读取失败'
  } finally {
    loading.value = false
  }
}
onMounted(() => { void load() })

const libNames = computed(() => {
  const names = new Set<string>(S.lib || [])
  for (const g of groups.value) for (const item of g.items) names.add(item.name)
  if (editing.value) for (const item of editing.value.items) if (item.name) names.add(item.name)
  return [...names]
})
const shortName = (name: string) => {
  const base = name.split(/[\\/]/).pop() || name
  return base.replace(/\.(safetensors|pt|ckpt)$/i, '')
}
const memberLabel = (name: string) => {
  const zh = String(S.notes?.[name]?.zh || '').trim()
  return zh && zh !== name ? `${zh} · ${shortName(name)}` : shortName(name)
}
const memberTitle = (name: string) => {
  const zh = String(S.notes?.[name]?.zh || '').trim()
  return zh && zh !== name ? `${zh}（${name}）` : name
}
const numTxt = (n: any) => {
  const v = Number(n)
  return Number.isFinite(v) ? String(Math.round(v * 100) / 100).slice(0, 12) : String(n ?? '')
}
const weightTxt = (item: any) => {
  const clip = Number(item.clipWeight ?? 0)
  return `模型 ${numTxt(item.weight)}${clip ? ` · CLIP ${numTxt(clip)}` : ''}`
}

const shownGroups = computed(() => {
  const terms = kw.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (!terms.length) return groups.value
  return groups.value.filter(g => {
    const hay = [g.name, ...g.items.flatMap(it => [it.name, S.notes?.[it.name]?.zh || ''])].join(' ').toLowerCase()
    return terms.every(t => hay.includes(t))
  })
})
const coverOf = (g: LoraPreset) => loraPresetCover(g)
const hasSample = (g: LoraPreset) => !!(g.imageId || Number(/^作品(\d+) LoRA组合$/.exec(g.name)?.[1] || 0))

function startNew() {
  if (busy.value || saving.value) return
  if (groups.value.length >= MAX_GROUPS) { say(`最多保留 ${MAX_GROUPS} 个 LoRA 组，请先删掉不用的组`); return }
  editing.value = { isNew: true, id: 0, name: '', items: [{ name: '', weight: 0.6, clipWeight: 0 }], error: '' }
}
function startEdit(g: LoraPreset) {
  if (busy.value || saving.value) return
  editing.value = {
    isNew: false, id: g.id, name: g.name, error: '',
    items: g.items.map(it => ({ name: it.name, weight: it.weight, clipWeight: it.clipWeight ?? 0 })),
  }
}
function addMember() {
  const e = editing.value
  if (!e) return
  const used = new Set(e.items.map(it => it.name))
  const next = libNames.value.find(n => !used.has(n)) || ''
  e.items.push({ name: next, weight: 0.6, clipWeight: 0 })
}

function validate(e: Editor): { name: string; items: { name: string; weight: number; clipWeight: number }[] } | string {
  const name = e.name.trim()
  if (!name) return '请填写组名'
  if (name.length > 120) return '组名最多 120 个字符'
  if (!e.items.length) return '至少保留一个 LoRA 成员'
  const seen = new Set<string>()
  const items: { name: string; weight: number; clipWeight: number }[] = []
  for (const item of e.items) {
    const n = String(item.name || '').trim()
    if (!n) return '每个成员都需要选择一个 LoRA'
    if (seen.has(n)) return `同一组内不能重复选择「${shortName(n)}」`
    if (typeof item.weight !== 'number' || !Number.isFinite(item.weight) || item.weight < 0 || item.weight > 3) {
      return `「${shortName(n)}」的模型权重需为 0–3`
    }
    if (typeof item.clipWeight !== 'number' || !Number.isFinite(item.clipWeight) || item.clipWeight < -1 || item.clipWeight > 3) {
      return `「${shortName(n)}」的 CLIP 权重需为 -1–3`
    }
    seen.add(n)
    items.push({ name: n, weight: item.weight, clipWeight: item.clipWeight })
  }
  return { name, items }
}

async function saveEditor() {
  const e = editing.value
  if (!e || saving.value) return
  const checked = validate(e)
  if (typeof checked === 'string') { e.error = checked; return }
  saving.value = true
  e.error = ''
  try {
    if (e.isNew) {
      const { preset } = await api.loraPresetSave({ name: checked.name, items: checked.items })
      groups.value = groups.value.concat(preset)
      say(`已新建 LoRA 组「${preset.name}」`)
    } else {
      const { preset } = await api.loraPresetUpdate(e.id, checked.items, checked.name)
      groups.value = groups.value.map(g => g.id === preset.id ? preset : g)
      say(`已保存 LoRA 组「${preset.name}」`)
    }
    editing.value = null
  } catch (cause: any) {
    e.error = (cause?.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function removeGroup(g: LoraPreset) {
  if (busy.value || saving.value) return
  if (!window.confirm(`删除 LoRA 组「${g.name}」？只删组预设，不影响已挂载的任务与模型文件。`)) return
  busy.value = true
  try {
    await api.loraPresetRemove(g.id)
    groups.value = groups.value.filter(x => x.id !== g.id)
    if (editing.value?.id === g.id) editing.value = null
    say(`已删除 LoRA 组「${g.name}」`)
  } catch (e: any) {
    say('删除失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = false
  }
}

async function applyGroup(g: LoraPreset) {
  const batch = Number(S.batch || 0)
  if (!batch) { say('请先在顶栏选择要应用的批次'); return }
  if (busy.value || saving.value) return
  busy.value = true
  try {
    const r = await api.loraPresetApply(g.id, 'batch', batch)
    await loadScope()
    say(`已将「${g.name}」应用到当前批次：固定挂载 ${r.applied} 个 LoRA`)
  } catch (e: any) {
    say('应用失败：' + (e?.message || '未知错误'))
  } finally {
    busy.value = false
  }
}

/** 画廊按当前 LoRA 组预筛（全部批次），普通浏览模式 */
function openGalleryForGroup(g: LoraPreset) {
  if (busy.value || saving.value) return
  S.galleryBatch = 0
  S.galleryLoraGroup = g.id
  S.gallerySamplePick = null
  S.ws = 'gallery'
}
/** 画廊选样模式：按当前 LoRA 组预筛，点任意作品即设为该组样图 */
function pickSample(g: LoraPreset) {
  if (busy.value || saving.value) return
  S.galleryBatch = 0
  S.galleryLoraGroup = g.id
  S.gallerySamplePick = { id: g.id, name: g.name }
  S.ws = 'gallery'
}
</script>

<template>
  <div class="lgm-page">
    <div class="lgm-tools">
      <input v-model="kw" type="search" aria-label="搜索 LoRA 组" placeholder="搜索组名 / LoRA 名称或中文名" />
      <span class="mono dim">{{ shownGroups.length }} / {{ groups.length }} 组</span>
      <div class="grow"></div>
      <button class="ghost" :disabled="loading || busy" @click="load">{{ loading ? '读取中…' : '刷新' }}</button>
      <button class="primary" :disabled="loading || busy || saving || groups.length >= MAX_GROUPS"
              :title="groups.length >= MAX_GROUPS ? `最多保留 ${MAX_GROUPS} 组，请先删掉不用的组` : '新建一组加权 LoRA 预设'"
              @click="startNew">＋ 新建 LoRA 组</button>
    </div>
    <p class="lgm-hint hint">这里管理保存的 LoRA 组预设：可改组名、成员、模型权重与 CLIP 权重；保存只更新预设本身，不改已挂载的任务。给组加样图或看本组作品会进入作品画廊并按本组筛选。</p>

    <div v-if="error" class="lgm-msg err" role="alert">
      <span>读取 LoRA 组失败：{{ error }}</span>
      <button class="ghost tiny" :disabled="busy" @click="load">重试</button>
    </div>
    <div v-else-if="loading && !groups.length" class="lgm-empty" role="status">正在读取 LoRA 组…</div>
    <div v-else-if="!groups.length" class="lgm-empty" role="status">
      <Icon n="layers" :s="24" />
      <span>还没有保存的 LoRA 组</span>
      <button class="ghost tiny" @click="startNew">新建第一组</button>
    </div>
    <div v-else-if="!shownGroups.length" class="lgm-empty" role="status">
      <span>没有匹配「{{ kw }}」的 LoRA 组</span>
      <button class="ghost tiny" @click="kw = ''">清除搜索</button>
    </div>
    <div v-else class="lgm-grid scroll">
      <article v-for="g in shownGroups" :key="g.id" class="lgcard" :aria-label="`LoRA 组 ${g.name}`">
        <div class="lgcover">
          <img v-if="coverOf(g) && !broken.has(g.id)" :src="coverOf(g)" loading="lazy" alt=""
               @error="broken.add(g.id)" />
          <span v-else class="lgnoimg"><Icon n="layers" :s="20" />无样图</span>
        </div>
        <div class="lgmain">
          <header class="lghead">
            <b class="lgname" :title="g.name">{{ g.name }}</b>
            <span class="mono dim">{{ g.items.length }} 个 LoRA</span>
          </header>
          <ul class="lgmembers" :aria-label="`${g.name} 的成员`">
            <li v-for="item in g.items" :key="item.name">
              <span class="mn" :title="memberTitle(item.name)">{{ memberLabel(item.name) }}</span>
              <span class="mw mono">{{ weightTxt(item) }}</span>
            </li>
          </ul>
          <footer class="lgacts">
            <button class="ghost tiny" :disabled="busy || saving" @click="startEdit(g)">编辑</button>
            <button class="ghost tiny" :disabled="busy || saving"
                    :title="hasSample(g) ? '去作品画廊更换这组 LoRA 的样图（按本组筛选）' : '去作品画廊给这组 LoRA 选样图（按本组筛选）'"
                    @click="pickSample(g)">{{ hasSample(g) ? '换样图' : '加样图' }}</button>
            <button class="ghost tiny" :disabled="busy || saving" title="去作品画廊，按本组 LoRA 成员筛选作品"
                    @click="openGalleryForGroup(g)">看作品</button>
            <button class="ghost tiny" :disabled="busy || saving || !S.batch"
                    :title="S.batch ? '设为当前批次的固定挂载' : '先在顶栏选择批次'" @click="applyGroup(g)">应用到当前批次</button>
            <button class="ghost tiny danger" :disabled="busy || saving" @click="removeGroup(g)">删除</button>
          </footer>
        </div>
      </article>
    </div>

    <Teleport to="body">
      <div v-if="editing" class="lgmask" @click.self="closeEditor">
        <form ref="panel" class="lgdialog" role="dialog" aria-modal="true" aria-labelledby="lg-edit-title"
              tabindex="-1" novalidate @submit.prevent="saveEditor">
          <header class="lgdhead">
            <b id="lg-edit-title">{{ editing.isNew ? '新建 LoRA 组' : '编辑 LoRA 组' }}</b>
            <div class="grow"></div>
            <button type="button" class="ghost tiny" :disabled="saving" @click="closeEditor">关闭</button>
          </header>
          <label class="lgfield">组名
            <input v-model="editing.name" type="text" maxlength="120" autofocus placeholder="例如：夜景写实组" />
          </label>
          <div class="lg-me-head">
            <span>成员与权重</span>
            <span class="mono dim">{{ editing.items.length }} 个 · 模型 0–3 · CLIP -1–3</span>
          </div>
          <div class="lg-edit-list">
            <div v-for="(item, i) in editing.items" :key="i" class="lg-row">
              <select v-model="item.name" :aria-label="`成员 ${i + 1} 的 LoRA`">
                <option value="" disabled>选择 LoRA</option>
                <option v-for="n in libNames" :key="n" :value="n"
                        :disabled="editing.items.some((other, j) => j !== i && other.name === n)"
                        :title="n">{{ memberLabel(n) }}</option>
              </select>
              <div class="lg-vals">
                <label>模型 <input v-model.number="item.weight" type="number" min="0" max="3" step="any" required /></label>
                <label>CLIP <input v-model.number="item.clipWeight" type="number" min="-1" max="3" step="any" required /></label>
                <button type="button" class="ghost tiny" :disabled="editing.items.length <= 1"
                        :title="editing.items.length <= 1 ? '至少保留一个成员' : '移除该成员'"
                        @click="editing.items.splice(i, 1)">移除</button>
              </div>
            </div>
          </div>
          <button type="button" class="ghost tiny lg-add" @click="addMember">＋ 添加成员</button>
          <p v-if="editing.error" class="lg-err" role="alert">{{ editing.error }}</p>
          <footer class="lgdfoot">
            <span class="hint">保存到本机预设，不改已挂载任务。</span>
            <div class="grow"></div>
            <button type="button" class="ghost" :disabled="saving" @click="closeEditor">取消</button>
            <button type="submit" class="primary" :disabled="saving">
              {{ saving ? '保存中…' : (editing.isNew ? '新建组' : '保存修改') }}
            </button>
          </footer>
        </form>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.lgm-page{display:flex;flex-direction:column;min-width:0;min-height:0;flex:1;height:100%;background:var(--bg-canvas)}
.lgm-tools{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:8px 12px 4px;flex:none}
.lgm-tools input[type=search]{width:min(360px,42vw);min-width:150px;height:26px;font-size:var(--fs-11-5)}
.lgm-tools .primary,.lgm-tools .ghost{white-space:nowrap}
.lgm-hint{margin:0;padding:0 12px 6px;font-size:var(--fs-hint);color:var(--text-group);line-height:1.5;flex:none}
.lgm-msg{display:flex;align-items:center;gap:8px;margin:0 12px 8px;padding:6px 8px;border:1px solid var(--border-default);
  border-radius:var(--r-sm);font-size:var(--fs-card);color:var(--text-secondary);overflow-wrap:anywhere}
.lgm-msg.err{border-color:var(--danger);color:var(--danger)}
.lgm-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;padding:48px 16px;
  color:var(--text-secondary);font-size:var(--fs-card);text-align:center}
.lgm-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(360px,100%),1fr));gap:10px;
  align-content:start;grid-auto-rows:max-content;padding:4px 12px 14px;overflow:auto;min-height:0;flex:1}
.lgcard{display:flex;gap:10px;min-width:0;padding:8px;background:var(--bg-surface);border:1px solid var(--border-subtle);
  border-radius:var(--r-sm)}
.lgcard:hover{border-color:var(--border-default)}
.lgcover{width:clamp(76px,7vw,96px);aspect-ratio:3/4;flex:none;overflow:hidden;background:var(--bg-input);border-radius:3px}
.lgcover img{display:block;width:100%;height:100%;object-fit:cover}
.lgnoimg{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;height:100%;
  color:var(--text-group);font-size:var(--fs-10)}
.lgmain{display:flex;flex-direction:column;gap:5px;min-width:0;flex:1}
.lghead{display:flex;align-items:baseline;gap:8px;min-width:0}
.lgname{min-width:0;flex:1;font-size:var(--fs-card);font-weight:600;color:var(--text-primary);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lgmembers{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:2px;min-width:0;
  max-height:118px;overflow:auto}
.lgmembers li{display:flex;align-items:baseline;gap:8px;min-width:0;font-size:var(--fs-hint)}
.lgmembers .mn{min-width:0;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary)}
.lgmembers .mw{flex:none;white-space:nowrap;color:var(--text-group)}
.lgacts{display:flex;align-items:center;gap:4px;flex-wrap:wrap;margin-top:auto;padding-top:2px}
.lgacts .tiny{min-height:calc(24px * var(--ui-scale));padding:0 6px}
.danger{color:var(--danger)}
.dim{color:var(--text-group)}
.grow{flex:1}
.hint{color:var(--text-group);font-size:var(--fs-hint)}
/* 编辑弹窗 */
.lgmask{position:fixed;inset:0;z-index:96;display:flex;align-items:center;justify-content:center;padding:16px;
  background:rgba(6,6,7,.66)}
.lgdialog{width:min(780px,96vw);max-height:min(88vh,880px);overflow:auto;display:flex;flex-direction:column;gap:10px;
  padding:14px;background:var(--bg-surface);border:1px solid var(--border-default);border-radius:var(--r-lg);
  color:var(--text-primary);box-shadow:0 18px 48px #0009}
.lgdhead{display:flex;align-items:center;gap:8px}
.lgdhead b{font-size:var(--fs-section);font-weight:600}
.lgfield{display:flex;flex-direction:column;gap:3px;font-size:var(--fs-label);color:var(--text-secondary)}
.lgfield input{font-size:var(--fs-card)}
.lg-me-head{display:flex;align-items:baseline;justify-content:space-between;gap:8px;font-size:var(--fs-card);
  color:var(--text-secondary);border-top:1px solid var(--border-subtle);padding-top:8px}
.lg-edit-list{display:flex;flex-direction:column;gap:8px}
.lg-row{display:flex;flex-direction:column;gap:4px;padding:7px 8px;background:var(--bg-app);
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);min-width:0}
.lg-row select{width:100%;min-width:0;font-size:var(--fs-card);height:28px}
.lg-vals{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.lg-vals label{display:flex;align-items:center;gap:4px;font-size:var(--fs-hint);color:var(--text-secondary)}
.lg-vals input{width:76px;font-size:var(--fs-card);font-variant-numeric:tabular-nums;text-align:right}
.lg-add{align-self:flex-start}
.lg-err{margin:0;color:var(--danger);font-size:var(--fs-card);overflow-wrap:anywhere}
.lgdfoot{display:flex;align-items:center;gap:6px;flex-wrap:wrap;border-top:1px solid var(--border-subtle);padding-top:10px}
.lgdfoot .hint{font-size:var(--fs-hint)}
</style>
