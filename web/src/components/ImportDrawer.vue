<script setup lang="ts">
import { computed, ref } from 'vue'
import Icon from './Icon.vue'
import { S, refresh, say, sayAction, openBatchTasks } from '../stores/useApp'
import { api } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const open = ref(true)
const panelEl = ref<HTMLElement>()
useDialogFocus(open, panelEl, () => { S.drawer = '' })

const targetId = S.batch
const target = S.batches.find(b => b.id === targetId)
const targetName = target ? target.name || `批次 #${targetId}` : ''
const targetAvailable = computed(() => !!target && S.batches.some(b => b.id === targetId))
const text = ref('')
const pre = ref('')
const postSuffix = ref('')
const rf = ref('')
const rt = ref('')
const multi = ref(1)
const cfg = ref<number | ''>('')
const cfgInvalid = computed(() => cfg.value !== '' && (!Number.isFinite(cfg.value) || cfg.value < 0 || cfg.value > 20))
const secondPass = ref<'inherit' | 'on' | 'off'>('inherit')
/** 当前批次生效的二段步数：开启二段前先确认它够用，避免导完才在启动时失败 */
const effectiveUpSteps = computed(() => {
  const eff = S.scopeData?.effective || S.settings || {}
  const n = Number(eff.upSteps)
  return Number.isFinite(n) ? n : 0
})
const secondWarn = computed(() =>
  secondPass.value === 'on' && effectiveUpSteps.value > 0 && effectiveUpSteps.value < 4
    ? `当前批次的二段步数只有 ${effectiveUpSteps.value}，开启二段会无法启动。请先在右侧「二段」调到 8，或改选「单次直出」。`
    : '')
const nativeEdge = ref<number | ''>('')
const outputEdge = ref<number | ''>('')
const ratioMode = ref('source')
const ratios = ['1:1', '2:3', '3:2', '3:4', '4:3', '4:5', '16:9', '9:16']
const directPreset = computed(() => outputEdge.value !== '' && secondPass.value === 'off')
const sizeError = computed(() => {
  const edge = nativeEdge.value
  if (edge === '' || directPreset.value) return ''
  if (!Number.isInteger(edge) || edge < 256 || edge > 4096) return '原生长边请输入 256–4096 的整数'
  if (outputEdge.value !== '' && Math.round(edge / 8) * 8 >= outputEdge.value) return '原生长边须小于最终输出长边'
  return ''
})
const negAll = ref(S.settings?.universalNeg || '')
/** 一键快速出图：1K 长边 + 单次直出，不插放大 */
function quick1k() {
  secondPass.value = 'off'
  outputEdge.value = 1024
  nativeEdge.value = ''
}
const keepDup = ref(false)
const busy = ref(false)
const last = ref<{ added: number; duplicate: number; total: number; mismatch: boolean } | null>(null)
const duplicates = ref<any[]>([])

async function postImport(text: string, extra: Record<string, any>) {
  const r = await fetch('/api/import', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      batch: targetId, text,
      prefix: pre.value, suffix: postSuffix.value, replaceFrom: rf.value, replaceTo: rt.value,
      multiplicity: multi.value, negAll: negAll.value, onDuplicate: keepDup.value ? 'keep' : 'skip',
      ...(cfg.value !== '' ? { cfg: cfg.value } : {}),
      secondPass: secondPass.value === 'inherit' ? null : secondPass.value === 'on',
      nativeEdge: nativeEdge.value === '' || directPreset.value ? null : nativeEdge.value,
      outputEdge: outputEdge.value === '' ? null : outputEdge.value,
      ratioMode: ratioMode.value,
      ...extra,
    }),
  })
  return { status: r.status, body: await r.json().catch(() => ({})) }
}

async function doImport() {
  if (busy.value || !targetAvailable.value || cfgInvalid.value || sizeError.value) return
  if (!text.value.trim()) { say('先粘贴提示词'); return }
  busy.value = true
  try {
    if (cfg.value !== '' || secondPass.value !== 'inherit' || nativeEdge.value !== ''
        || outputEdge.value !== '' || ratioMode.value !== 'source' || negAll.value.trim()) {
      const schema = await fetch('/openapi.json', { cache: 'no-store' })
      if (!schema.ok) throw new Error('无法确认批量导入设置是否受支持')
      const fields = (await schema.json()).components?.schemas?.ImportReq?.properties
      const outputChoices = fields?.outputEdge?.anyOf?.find((item: { enum?: number[] }) => item.enum)?.enum
      if (!fields?.cfg || !fields?.outputEdge || !fields?.negAll
          || (outputEdge.value !== '' && !outputChoices?.includes(outputEdge.value))) {
        say('当前 Studio 后端尚未加载新版导入设置，请重启 Studio 后再导入。')
        return
      }
    }
    let res = await postImport(text.value, {})
    if (res.status === 409 && res.body?.needConfirm) {
      const b = res.body
      const preview = (b.preview || []).slice(0, 5).map((x: any) => '· ' + x.name).join(' , ')
      const msg = `解析出 ${b.total} 条，但分隔符只有 ${b.segments - 1} 个，可能有条目被吞并。`
        + ` 预览：${preview}  —  仍然导入？`
      const okGo = confirm(msg)
      if (!okGo) { busy.value = false; return }
      res = await postImport(text.value, { confirmMismatch: true })
    }
    if (res.status !== 200) {
      say('导入失败，' + (res.body?.error || res.body?.detail || res.status))
      return
    }
    const r = res.body
    last.value = r
    const dup = r.duplicate || 0
    duplicates.value = r.duplicates || []
    const dupHint = dup
      ? `（${dup} 条内容与已有条目完全相同，已跳过；要全部保留请勾选「保留重复」再导入）`
      : ''
    sayAction(`导入 ${r.added} 条，识别 ${r.total} 条` + dupHint,
        '查看这批任务', () => openBatchTasks(targetId, 'pending'))
    const b2 = await api.boot(); S.batches = b2.batches
    await refresh()
    S.drawer = ''
    text.value = ''
  } catch (e: any) {
    say('导入失败：' + e.message)
  } finally {
    busy.value = false
  }
}

async function pickFile(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0]
  if (f) text.value = await f.text()
}
</script>

<template>
  <div class="mask" @click.self="S.drawer = ''">
    <div ref="panelEl" class="drawer" role="dialog" aria-modal="true" aria-labelledby="studio-import-title" tabindex="-1">
      <header>
        <b id="studio-import-title">导入提示词</b>
        <span class="mono" v-if="last">{{ last.added }} 新增 / {{ last.duplicate }} 重复 / {{ last.total }} 识别</span>
        <div class="grow"></div>
        <label class="file">选择文件<input type="file" accept=".txt,.md,.csv,.json" @change="pickFile" /></label>
        <button class="ghost" @click="S.drawer = ''"><Icon n="x" /></button>
      </header>
      <div class="drawer-body">
        <p class="target" aria-live="polite">
          <template v-if="targetName">导入目标 <strong>{{ targetName }}</strong><span v-if="!targetAvailable">（批次已删除）</span></template>
          <template v-else>请先选择用于创作的批次，再打开导入。</template>
        </p>
        <textarea v-model="text" class="mono" rows="14"
                  placeholder="粘贴 GPT 生成的结构化提示词；支持 001 · 名字 / 正向提示词 / 反向提示词 / 建议比例，也支持 markdown 与中英标签"></textarea>
        <div class="opts">
          <div><label class="lbl">统一前缀</label><input v-model="pre" placeholder="masterpiece, very aesthetic" /></div>
          <div><label class="lbl">统一后缀</label><input v-model="postSuffix" placeholder="best quality" /></div>
          <div><label class="lbl">查找替换</label>
            <div class="row"><input v-model="rf" placeholder="原文" /><input v-model="rt" placeholder="替换为" /></div>
          </div>
          <div><label class="lbl">每条张数</label><input v-model.number="multi" type="number" min="1" max="8" /></div>
          <div>
            <label class="lbl" for="import-cfg">CFG（仅本次导入）</label>
            <input id="import-cfg" v-model.number="cfg" type="number" min="0" max="20" step="any"
                   placeholder="留空沿用批次设置" aria-describedby="import-cfg-hint" :aria-invalid="cfgInvalid" />
            <small id="import-cfg-hint" class="hint cfg-hint">{{ cfgInvalid ? '请输入 0–20 之间的数值' : '主采样 CFG 大于 1.01 时才会使用负面提示词' }}</small>
          </div>
          <div>
            <label class="lbl" for="import-second">二次采样</label>
            <select id="import-second" v-model="secondPass">
              <option value="inherit">沿用批次设置</option>
              <option value="on">二次采样 · 放大后重绘（更慢）</option>
              <option value="off">单次直出 · 不放大、不重绘</option>
            </select>
            <small v-if="secondWarn" class="hint cfg-hint warn" role="alert">{{ secondWarn }}</small>
          </div>
          <div>
            <label class="lbl" for="import-native">原生分辨率 · 首采长边</label>
            <input id="import-native" v-model.number="nativeEdge" type="number" min="256" max="4096" step="8"
                   :disabled="directPreset" :placeholder="directPreset ? '首采即最终输出' : '留空自动推导，例如 1280'"
                   :aria-invalid="!!sizeError" />
            <small v-if="sizeError" class="hint cfg-hint" role="alert">{{ sizeError }}</small>
          </div>
          <div>
            <label class="lbl" for="import-ratio">画幅比例</label>
            <select id="import-ratio" v-model="ratioMode">
              <option value="source">沿用导入条目比例</option>
              <option value="random">每张独立随机</option>
              <option v-for="ratio in ratios" :key="ratio" :value="ratio">{{ ratio }}</option>
            </select>
          </div>
          <div>
            <label class="lbl" for="import-output">最终输出</label>
            <select id="import-output" v-model="outputEdge">
              <option value="">沿用现有放大规则</option>
              <option :value="1024">1K · 长边 1024 px</option>
              <option :value="2560">2K · 长边 2560 px</option>
              <option :value="3072">3K · 长边 3072 px</option>
              <option :value="3840">4K · 长边 3840 px</option>
            </select>
            <div class="quick">
              <button type="button" class="ghost tiny" :class="{ on: outputEdge === 1024 && secondPass === 'off' }"
                      @click="quick1k">1K 快速直出</button>
              <span class="hint">长边 1024 · 单次采样 · 最快</span>
            </div>
          </div>
          <div style="grid-column:1/-1"><label class="lbl">通用反向提示词</label>
            <textarea v-model="negAll" rows="2" placeholder="这批里没写反向的条目都用它（留空则用系统默认）"></textarea>
          </div>
          <label class="keepdup"><input v-model="keepDup" type="checkbox" /> 保留重复条目（源文件里有相同内容也全部导入）</label>
        </div>
      </div>
      <footer>
        <span class="mono hint">导入自动去重；条目编号支持到 5 位</span>
        <div class="grow"></div>
        <button class="ghost" @click="S.drawer = ''">取消</button>
        <button class="primary" :disabled="busy || !targetAvailable || cfgInvalid || !!sizeError" @click="doImport">{{ busy ? '导入中…' : '确认导入' }}</button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.dups{margin-top:8px;padding:8px;background:var(--bg-input);border-radius:var(--r-sm);max-height:140px;overflow:auto}
.dups .k{font-size:var(--fs-10-5);color:var(--text-group);margin-bottom:4px}
.dup{font-size:var(--fs-10-5);color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.72);z-index:70;display:flex;align-items:center;justify-content:center}
.drawer{width:min(960px,92vw);max-height:86vh;background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 64px #000b,var(--highlight-top)}
.drawer > header,.drawer > footer{flex:none}
.drawer-body{min-height:0;display:flex;flex-direction:column;overflow:auto}
.drawer-body > *{flex:none}
.drawer-body > textarea{height:clamp(96px,22vh,220px)}
@media (max-height:760px){.drawer-body > textarea{height:110px}}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
header b{font-size:var(--fs-13)}
.target{margin:10px 14px 0;font-size:var(--fs-12);color:var(--text-secondary);overflow-wrap:anywhere}
.file{font-size:var(--fs-11-5);color:var(--text-secondary);border:1px solid var(--border-default);border-radius:var(--r-sm);
  padding:4px 9px;cursor:pointer;background:var(--bg-elevated)}
.file input{display:none}
textarea{margin:12px 14px;width:auto;resize:vertical;line-height:1.5;font-size:var(--fs-12)}
.opts{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:0 14px 12px}
footer{display:flex;align-items:center;gap:10px;padding:10px 14px;border-top:1px solid var(--border-subtle)}
.hint{color:var(--text-group);font-size:var(--fs-11)}
.cfg-hint{display:block;margin-top:4px}
.cfg-hint.warn{color:var(--warning)}
.quick{display:flex;align-items:center;gap:8px;margin-top:6px}
.quick button.on{background:var(--bg-selected);color:var(--text-primary)}
.keepdup{grid-column:1/-1;display:flex;align-items:center;gap:6px;font-size:var(--fs-11-5);color:var(--text-secondary)}
.opts textarea{margin:4px 0 0;width:100%;resize:vertical;font-size:var(--fs-12)}
</style>
