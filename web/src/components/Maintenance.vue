<script setup lang="ts">
import { onMounted, ref } from 'vue'

const reasons = { missing: '原图缺失或为空', broken: '原图无法解码', blocked: '目录外或不可访问', missingThumbs: '缺少缩略图' }
type Backup = { path: string; size: number; modified: number; kind: string }
type Scan = {
  token: string; verify: boolean; total: number; missing: number; broken: number; blocked: number; missingThumbs: number
  issues: { id: number; name: string; reason: keyof typeof reasons }[]
}
type Report = { restored: number; skipped: number; failed: number; errors: {id: number; error: string}[] }
const state = ref<{ items: Backup[]; database: string; directory: string }>()
const selected = ref('')
const verified = ref('')
const busy = ref('')
const error = ref('')
const verify = ref(false)
const result = ref<Scan>()
const report = ref<Report>()
async function request(path: string, body?: object) {
  const response = await fetch('/api/maintenance/' + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok || !data.ok) throw new Error(data.detail || '维护操作未完成，请重试')
  return data
}
async function run(label: string, action: () => Promise<void>) {
  if (busy.value) return
  error.value = ''
  busy.value = label
  try { await action() } catch (e: any) { error.value = e.message || '维护操作未完成，请重试' }
  finally { busy.value = '' }
}
async function list() {
  const data = await request('backups')
  state.value = data
  if (!data.items.some((b: Backup) => b.path === selected.value)) selected.value = data.items[0]?.path || ''
}
function refresh() { void run('正在读取备份…', list) }
onMounted(refresh)
function backup() {
  void run('正在创建一致备份并校验…', async () => {
    verified.value = ''
    const data = await request('backup', {})
    selected.value = verified.value = data.item.path
    await list()
  })
}
function scan() {
  void run('正在检查作品…', async () => {
    result.value = report.value = undefined
    result.value = await request('scan?verify=' + verify.value, {})
  })
}
function repair() {
  const scan = result.value
  if (!scan?.token || !confirm('依据本次扫描补建 ' + scan.missingThumbs + ' 张缩略图？仅新增缩略图并更新对应记录，不删除或修改原图。')) return
  void run('正在从原图补建缩略图…', async () => {
    result.value = undefined
    report.value = await request('recover-thumbs', { token: scan.token, confirm: true })
  })
}
</script>

<template>
  <section class="maintenance" aria-label="数据库维护">
    <div class="grp">数据库维护</div>
    <p v-if="error" class="problem" role="alert">{{ error }}</p>
    <p v-if="busy" role="status">{{ busy }}</p>
    <h3>在线备份</h3>
    <p>备份当前数据库并快速校验，包含任务、作品记录与参数，不含图片文件、模型或单独保存的密钥。</p>
    <div class="actions">
      <button class="primary" :disabled="!!busy" @click="backup">创建备份并校验</button>
      <button class="ghost" :disabled="!!busy" @click="refresh">刷新列表</button>
    </div>
    <p v-if="verified" class="good" role="status">快速校验通过：{{ verified }}</p>
    <template v-if="state">
      <p>当前库：{{ state.database }}<br />备份位置：{{ state.directory }}</p>
      <select v-if="state.items.length" v-model="selected" aria-label="选择数据库备份" :disabled="!!busy">
        <option v-for="b in state.items" :key="b.path" :value="b.path">
          {{ b.kind }} · {{ new Date(b.modified * 1000).toLocaleString() }} · {{ (b.size / 1048576).toFixed(2) }} MB
        </option>
      </select>
      <p v-else>尚无可用备份。</p>
      <details>
        <summary>如何离线回滚</summary>
        <p>先备份当前库并关闭工作台后端。使用与启动工作台相同的 Python 和数据库环境，在工作台目录执行。回滚会替换当前数据库，不会还原图片文件。</p>
        <code>python tools/rollback_db.py --list</code>
        <code v-if="selected">python tools/rollback_db.py --from "{{ selected }}"</code>
      </details>
    </template>
    <h3>作品文件检查</h3>
    <p>扫描输出目录内的作品记录，查找缺失、空文件与缺少缩略图的作品。不自动删除任何记录或原图。</p>
    <div class="actions">
      <button :disabled="!!busy" @click="scan">扫描作品</button>
      <label><input v-model="verify" :disabled="!!busy" type="checkbox" />逐张解码原图（较慢）</label>
    </div>
    <template v-if="result">
      <p role="status">{{ result.verify ? '完整检查' : '快速检查' }} {{ result.total }} 张，原图缺失或为空 {{ result.missing }} 张，
        <template v-if="result.verify">无法解码 {{ result.broken }} 张，</template>
        目录外或不可访问 {{ result.blocked }} 张，缺少缩略图 {{ result.missingThumbs }} 张。</p>
      <button v-if="result.token" :disabled="!!busy" @click="repair">补建 {{ result.missingThumbs }} 张缩略图</button>
      <details v-if="result.issues.length">
        <summary>查看异常（最多 80 条）</summary>
        <ul><li v-for="issue in result.issues" :key="issue.id">#{{ issue.id }} · {{ reasons[issue.reason] }} · {{ issue.name }}</li></ul>
      </details>
    </template>
    <template v-if="report">
      <p role="status">已补建 {{ report.restored }} 张，跳过已变化的记录 {{ report.skipped }} 条，失败 {{ report.failed }} 条。</p>
      <ul v-if="report.errors.length" class="problem"><li v-for="item in report.errors" :key="item.id">#{{ item.id }} · {{ item.error }}</li></ul>
    </template>
  </section>
</template>

<style scoped>
.maintenance{overflow-wrap:anywhere;line-height:var(--lh-body)}
h3{font-size:var(--fs-body);margin:0}
h3:not(:first-of-type){margin-top:var(--sp4);padding-top:var(--sp4);border-top:1px solid var(--border-default)}
p,ul,details,label{font-size:var(--fs-card);color:var(--text-secondary);margin:var(--sp2) 0}
.actions{display:flex;gap:var(--sp3);flex-wrap:wrap;align-items:center}
summary{cursor:pointer;color:var(--text-primary)}
code{display:block;font:var(--fs-card)/1.55 var(--mono);padding:var(--sp2);margin-bottom:var(--sp1);background:var(--bg-input);user-select:text}
.problem{color:var(--danger)}
.good{color:var(--success)}
ul{padding-left:1.3em}
</style>
