<script setup lang="ts">
import { ref } from 'vue'
import Icon from './Icon.vue'
import { S, refresh, say } from '../stores/useApp'
import { api } from '../api'

const text = ref('')
const pre = ref('')
const postSuffix = ref('')
const rf = ref('')
const rt = ref('')
const multi = ref(1)
const busy = ref(false)
const last = ref<{ added: number; duplicate: number; total: number; mismatch: boolean } | null>(null)
const duplicates = ref<any[]>([])

async function postImport(text: string, extra: Record<string, any>) {
  const r = await fetch('/api/import', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      batch: S.batch, text,
      prefix: pre.value, suffix: postSuffix.value, replaceFrom: rf.value, replaceTo: rt.value,
      multiplicity: multi.value, ...extra,
    }),
  })
  return { status: r.status, body: await r.json().catch(() => ({})) }
}

async function doImport() {
  if (!text.value.trim()) { say('先粘贴提示词'); return }
  busy.value = true
  try {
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
      say('导入失败：' + (res.body?.error || res.status))
      return
    }
    const r = res.body
    last.value = r
    const dup = r.duplicate || 0
    duplicates.value = r.duplicates || []
    say(`导入 ${r.added} 条，重复跳过 ${dup}，识别 ${r.total} 条` +
        (dup ? `（重复的前几条：${(r.duplicates || []).slice(0, 3).map((d: any) => d.name).join('、')}）` : ''))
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
    <div class="drawer">
      <header>
        <b>导入提示词</b>
        <span class="mono" v-if="last">{{ last.added }} 新增 / {{ last.duplicate }} 重复 / {{ last.total }} 识别</span>
        <div class="grow"></div>
        <label class="file">选择文件<input type="file" accept=".txt,.md,.csv,.json" @change="pickFile" /></label>
        <button class="ghost" @click="S.drawer = ''"><Icon n="x" /></button>
      </header>
      <textarea v-model="text" class="mono" rows="14"
                placeholder="粘贴 GPT 生成的结构化提示词；支持 001 · 名字 / 正向提示词 / 反向提示词 / 建议比例，也支持 markdown 与中英标签"></textarea>
      <div class="opts">
        <div><label class="lbl">统一前缀</label><input v-model="pre" placeholder="masterpiece, very aesthetic" /></div>
        <div><label class="lbl">统一后缀</label><input v-model="postSuffix" placeholder="best quality" /></div>
        <div><label class="lbl">查找替换</label>
          <div class="row"><input v-model="rf" placeholder="原文" /><input v-model="rt" placeholder="替换为" /></div>
        </div>
        <div><label class="lbl">每条张数</label><input v-model.number="multi" type="number" min="1" max="8" /></div>
      </div>
      <footer>
        <span class="mono hint">导入自动去重；条目编号支持到 5 位</span>
        <div class="grow"></div>
        <button class="ghost" @click="S.drawer = ''">取消</button>
        <button class="primary" :disabled="busy" @click="doImport">{{ busy ? '导入中…' : '导入到当前批次' }}</button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.dups{margin-top:8px;padding:8px;background:var(--bg-input);border-radius:var(--r-sm);max-height:140px;overflow:auto}
.dups .k{font-size:10.5px;color:var(--text-group);margin-bottom:4px}
.dup{font-size:10.5px;color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.72);z-index:50;display:flex;align-items:center;justify-content:center}
.drawer{width:min(960px,92vw);max-height:86vh;background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 64px #000b,var(--highlight-top)}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
header b{font-size:13px}
.file{font-size:11.5px;color:var(--text-secondary);border:1px solid var(--border-default);border-radius:var(--r-sm);
  padding:4px 9px;cursor:pointer;background:var(--bg-elevated)}
.file input{display:none}
textarea{margin:12px 14px;width:auto;resize:vertical;line-height:1.5;font-size:12px}
.opts{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding:0 14px 12px}
footer{display:flex;align-items:center;gap:10px;padding:10px 14px;border-top:1px solid var(--border-subtle)}
.hint{color:var(--text-group);font-size:11px}
</style>
