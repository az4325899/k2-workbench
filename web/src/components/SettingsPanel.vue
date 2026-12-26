<script setup lang="ts">
// 系统设置（底部独立入口）：全局参数与显存策略
import { computed, onMounted, ref } from 'vue'
import { S, say, writeSetting, loadScope, refresh } from '../stores/useApp'
import { api } from '../api'
import Seg from './Seg.vue'
import Maintenance from './Maintenance.vue'
import { setTheme, theme, themes } from '../stores/useTheme'
import { SCALES, DENSITIES, scale, density, promptFs, promptFont, resetAppearance, isDefault } from '../stores/useAppearance'
import { useDialogFocus } from '../stores/useDialog'

const panelEl = ref<HTMLElement>()
useDialogFocus(computed(() => S.settingsOpen), panelEl, () => { S.settingsOpen = false })

const s = computed(() => S.settings)
onMounted(() => { loadCiv(); loadComfy(); void checkUpdate() })
const w = (k: string, v: any) => writeSetting(k, v)

/* ---------------- 版本与更新 ---------------- */
const update = ref<any>(null)
const updateBusy = ref(false)
async function checkUpdate() {
  if (updateBusy.value) return
  updateBusy.value = true
  try { update.value = await api.updateCheck() }
  catch (e: any) { update.value = { ok: false, current: '', error: e.message } }
  finally { updateBusy.value = false }
}
const portable = computed(() =>
  (update.value?.assets || []).find((a: any) => /portable/i.test(a.name)) || null)

/* ---------------- ComfyUI 启动器 ---------------- */
const comfy = ref<any>(null)
const comfyBusy = ref(false)
async function loadComfy() {
  try { comfy.value = await api.comfyLaunchStatus() } catch { /* 忽略 */ }
}
async function startComfy() {
  comfyBusy.value = true
  try {
    const r = await api.comfyStart()
    say(r.message || '已请求启动 ComfyUI')
    for (let i = 0; i < 40; i++) {
      await new Promise(res => setTimeout(res, 2500))
      await loadComfy()
      if (comfy.value?.alive) { S.comfy = true; say('ComfyUI 已就绪'); return }
      if (!comfy.value?.launching) {
        const tail = (comfy.value?.log_tail || []).slice(-3).join(' / ')
        if (tail) say('ComfyUI 未就绪：' + tail.slice(0, 220))
        return
      }
    }
    say('ComfyUI 启动超时，请查看启动日志')
  } catch (e: any) { say('启动失败：' + e.message) } finally { comfyBusy.value = false }
}

async function freeVram() {
  const r = await api.freeVram(true)
  say(r.ok ? '已释放显存' : '未释放：' + r.error)
}
// ---------------- Civitai 模型中心
const civ = ref<any>({ configured: false })
const civForm = ref({ apiKey: '', civitaiProxyMode: 'system', civitaiProxy: '',
  civitaiTimeout: 25, downloadConcurrency: 1, downloadSpeedLimit: 0, loraInstallDir: '', civitaiNsfw: 'None' })
const civSaved = ref({ ...civForm.value })
const effectiveProxy = ref('')
const effectiveDir = ref('')
const civError = ref('')
const civTest = ref<any>(null)
const civBusy = ref(false)

async function loadCiv() {
  civBusy.value = true
  civError.value = ''
  try {
    const r = await api.civSettings()
    civ.value = r.key
    effectiveProxy.value = r.effectiveProxy || ''
    effectiveDir.value = r.installDir || ''
    // GET 返回实际目录（含默认值），全局设置保留用户输入的空串。
    civForm.value = {
      apiKey: '', civitaiProxyMode: r.proxyMode ?? 'system', civitaiProxy: r.proxy ?? '',
      civitaiTimeout: r.timeout ?? 25, downloadConcurrency: r.concurrency ?? 1,
      downloadSpeedLimit: r.speedLimit ?? 0, civitaiNsfw: r.nsfw ?? 'None',
      loraInstallDir: S.settings.loraInstallDir ?? r.installDir ?? '',
    }
    civSaved.value = { ...civForm.value }
  } catch (e: any) { civError.value = e.message || '网络设置读取失败' }
  finally { civBusy.value = false }
}
async function saveCiv(clearKey = false) {
  if (civBusy.value || civError.value) return
  civBusy.value = true
  try {
    const { apiKey, ...values } = civForm.value
    const patch = Object.fromEntries(Object.entries(values).filter(([key, value]) =>
      value !== civSaved.value[key as keyof typeof values]))
    const body = clearKey ? { apiKey: '' } : { ...patch, ...(apiKey.trim() ? { apiKey: apiKey.trim() } : {}) }
    if (!Object.keys(body).length) return say('网络设置未更改')
    const r = await api.civSave(body)
    civ.value = r.key
    effectiveProxy.value = r.effectiveProxy || ''
    if (!clearKey) {
      Object.assign(S.settings, patch)
      civSaved.value = { ...values, apiKey: '' }
      if ('loraInstallDir' in patch) effectiveDir.value = values.loraInstallDir
    }
    civForm.value.apiKey = ''
    civTest.value = null
    say(clearKey ? '已清除 Key' : apiKey.trim() ? '已保存 API Key 和网络设置' : '已保存网络设置')
  } catch (e: any) { say('保存失败：' + e.message) } finally { civBusy.value = false }
}
async function testCiv() {
  civBusy.value = true
  civTest.value = null
  try { civTest.value = await api.civTest() } catch (e: any) { civTest.value = { ok: false, error: e.message } }
  finally { civBusy.value = false }
}

async function resetAll() {
  if (!confirm('将清空全局设置与所有批次覆盖（历史任务快照不受影响），继续？')) return
  await api.resetConfig(true)
  const b = await api.boot()
  S.settings = b.settings
  await loadCiv()
  await loadScope()
  await refresh()
  say('已恢复默认配置')
}

async function exportCfg() {
  const data = await api.configExport()
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = 'krea_studio_config.json'
  a.click()
  URL.revokeObjectURL(a.href)
  say('已导出配置')
}
function importCfg() {
  const inp = document.createElement('input')
  inp.type = 'file'
  inp.accept = '.json'
  inp.onchange = async () => {
    const f = inp.files?.[0]
    if (!f) return
    try {
      const js = JSON.parse(await f.text())
      if (!js || typeof js !== 'object' || !js.settings || typeof js.settings !== 'object') {
        say('导入失败：文件里没有 settings 配置对象')
        return
      }
      const r = await api.configImport(js.settings)
      const b = await api.boot()
      S.settings = b.settings
      await loadCiv()
      await loadScope()
      await refresh()
      const ignored = r.ignored?.length || 0
      say(`已导入 ${r.applied ?? Object.keys(js.settings).length} 项配置` +
          (ignored ? `，忽略 ${ignored} 个未识别字段` : ''))
    } catch (e: any) {
      say('导入配置失败：' + (e.message || '文件不是有效 JSON'))
    }
  }
  inp.click()
}

async function caps(force: number) {
  const c = await api.caps(force)
  S.caps = c as any
  say(c.stale ? '已读取缓存（ComfyUI 离线）' : `已刷新：${c.samplers.length} 采样器 / ${c.schedulers.length} 调度器`)
}
const groups = ['界面外观', '输出与显存', 'ComfyUI', '任务与恢复', '模型服务', '配置管理', '版本与更新', '数据库维护']
const page = ref(0)
const settingsBody = ref<HTMLElement>()
function showGroup(index: number) {
  page.value = index
  if (settingsBody.value) settingsBody.value.scrollTop = 0
}
</script>

<template>
  <div class="mask" @click.self="S.settingsOpen = false">
    <div ref="panelEl" class="panel" role="dialog" aria-modal="true" aria-labelledby="studio-settings-title" tabindex="-1">
      <header>
        <b id="studio-settings-title">系统设置</b>
        <div class="grow"></div>
        <button class="ghost" @click="S.settingsOpen = false">关闭</button>
      </header>

      <div class="settings-grid">
      <nav class="settings-nav scroll" aria-label="设置分类">
        <button v-for="(label, i) in groups" :key="label" :aria-pressed="page === i" @click="showGroup(i)">{{ label }}</button>
      </nav>
      <div class="body scroll" ref="settingsBody">
        <Maintenance v-if="page === 7" />
        <section v-show="page === 6">
          <div class="grp">版本与更新</div>
          <div class="row">
            <span class="mono">当前 {{ update?.current || '—' }}</span>
            <button class="ghost" :disabled="updateBusy" @click="checkUpdate">{{ updateBusy ? '检查中…' : '检查更新' }}</button>
            <a v-if="update?.newer && update.url" class="link" :href="update.url" target="_blank" rel="noopener">查看 {{ update.latest }} →</a>
          </div>
          <p v-if="update && !update.ok" class="hint warn">检查失败：{{ update.error }}（不影响本地使用）</p>
          <template v-else-if="update?.newer">
            <p class="hint">发现新版本 {{ update.latest }}。便携版请下载文件名含 portable 的压缩包，解压后替换整个目录，data 与 output 可原样保留。</p>
            <a v-if="portable" class="link" :href="portable.url" target="_blank" rel="noopener">下载便携版 {{ update.latest }}</a>
          </template>
          <p v-else-if="update?.ok" class="hint">已是最新版本。</p>
          <details v-if="update?.newer && update.notes" class="noteswrap">
            <summary>更新说明</summary>
            <pre class="logbox">{{ update.notes }}</pre>
          </details>
        </section>
        <section v-show="page === 0">
          <div class="grp">界面外观</div>
          <label class="lbl" for="studio-theme">界面配色</label>
          <select id="studio-theme" :value="theme" @change="setTheme(($event.target as HTMLSelectElement).value)">
            <option v-for="option in themes" :key="option.id" :value="option.id">{{ option.label }}</option>
          </select>

          <label class="lbl" style="margin-top:12px">界面缩放</label>
          <div class="optrow" role="group" aria-label="界面缩放">
            <button v-for="v in SCALES" :key="v" class="ghost small" :aria-pressed="scale === v"
                    @click="scale = v">{{ v }}%</button>
          </div>

          <label class="lbl" style="margin-top:12px">信息密度</label>
          <div class="optrow" role="group" aria-label="信息密度">
            <button v-for="d in DENSITIES" :key="d.id" class="ghost small" :aria-pressed="density === d.id"
                    @click="density = d.id">{{ d.label }}</button>
          </div>

          <label class="lbl" style="margin-top:12px" for="studio-prompt-fs">提示词字号 {{ promptFs }} px</label>
          <input id="studio-prompt-fs" style="width:min(100%,340px)" type="range" min="13" max="20" step="1" :value="promptFs"
                 @input="promptFs = +($event.target as HTMLInputElement).value" />

          <label class="lbl" style="margin-top:12px">提示词字体</label>
          <div class="optrow" role="group" aria-label="提示词字体">
            <button class="ghost small" :aria-pressed="promptFont === 'sans'" @click="promptFont = 'sans'">正文无衬线</button>
            <button class="ghost small" :aria-pressed="promptFont === 'mono'" @click="promptFont = 'mono'">等宽</button>
          </div>

          <div class="type-sample" :style="{ fontFamily: promptFont === 'mono' ? 'var(--prompt-mono)' : 'var(--prompt-sans)', fontSize: `${promptFs}px` }">清晨的海岸 · Morning light, soft mist, distant waves.</div>
          <div class="row" style="margin-top:14px">
            <button :disabled="isDefault" @click="resetAppearance">恢复排版默认值</button>
            <span class="hint">修改后即时生效，保存在此浏览器。</span>
          </div>
        </section>
        <section v-show="page === 1">
          <div class="grp">输出</div>
          <label class="lbl">输出目录</label>
          <input :value="s.outDir" @change="w('outDir', ($event.target as HTMLInputElement).value)" />
          <div class="hint">必须是允许写入的目录；留空不会把当前目录当作授权目录。</div>
        </section>

        <section v-show="page === 1">
          <div class="grp">显存策略</div>
          <Seg :model-value="s.vramPolicy || 'auto'"
               :options="[{ v: 'auto', t: '自动' }, { v: 'performance', t: '性能优先' }, { v: 'lowvram', t: '低显存' }]"
               @update:model-value="(v: string) => w('vramPolicy', v)" />
          <div class="row" style="margin-top:8px">
            <button @click="freeVram">释放显存（卸载模型）</button>
            <span class="hint">队列有任务时会拒绝，避免影响千问台</span>
          </div>
        </section>

        <section v-show="page === 2">
          <div class="grp">ComfyUI 与模型目录</div>
          <label class="lbl">ComfyUI 安装目录（留空自动探测）</label>
          <input :value="s.comfyDir" placeholder="E:/ai/ComfyUI"
                 @change="w('comfyDir', ($event.target as HTMLInputElement).value.trim())" />
          <label class="lbl" style="margin-top:8px">模型（LoRA）目录（留空用 ComfyUI/models/loras）</label>
          <input :value="s.loraDir" placeholder="D:/models/loras"
                 @change="w('loraDir', ($event.target as HTMLInputElement).value.trim())" />
          <div class="hint">这两个目录在启动时读取：改完请关闭窗口重新双击启动，才会生效。</div>
          <label class="lbl">启动参数</label>
          <input :value="s.comfyArgs" placeholder="--lowvram --preview-method auto"
                 @change="w('comfyArgs', ($event.target as HTMLInputElement).value)" />
          <div class="row" style="margin-top:8px">
            <button :disabled="comfyBusy" @click="startComfy">
              {{ comfyBusy ? '启动中…' : (comfy?.alive ? '重新检测' : '启动 ComfyUI') }}
            </button>
            <button class="ghost" @click="loadComfy">刷新状态</button>
            <span class="hint mono">
              {{ comfy?.alive ? '在线' : comfy?.launching ? '启动中' : '离线' }}
            </span>
          </div>
          <div class="hint mono ell">{{ comfy?.dir || '—' }}</div>
          <div v-if="comfy && !comfy.has_main" class="warn">目录下找不到 main.py，请修正安装目录</div>
          <details v-if="comfy?.log_tail?.length" class="logwrap">
            <summary>启动日志（最后 25 行）</summary>
            <pre class="logbox mono">{{ comfy.log_tail.join('\n') }}</pre>
          </details>
        </section>

        <section v-show="page === 3">
          <div class="grp">断点续跑</div>
          <label class="lbl chk">
            <input type="checkbox" :checked="s.skipExisting !== false"
                   @change="w('skipExisting', ($event.target as HTMLInputElement).checked)" />
            跳过输出目录里已出过的图
          </label>
          <div class="hint">同名同序号的成图已存在时不再重复生成，适合中断后继续。</div>
        </section>

        <section v-show="page === 3">
          <div class="grp">重试与并发</div>
          <label class="lbl">单任务最大尝试次数</label>
          <input type="number" min="1" max="5" :value="s.maxRetry" @change="w('maxRetry', +($event.target as HTMLInputElement).value)" />
          <div class="hint">达到上限后任务不再自动派发，避免死循环。</div>
        </section>

        <section v-show="page === 4">
          <div class="grp">Civitai 模型中心</div>
          <div v-if="civError" role="alert">{{ civError }} <button @click="loadCiv">重新读取</button></div>
          <fieldset :disabled="civBusy || !!civError" style="border:0;margin:0;padding:0;min-width:0">
          <label class="lbl">API Key（留空则保持不变）</label>
          <input v-model="civForm.apiKey" type="password" :placeholder="civ.configured ? '已配置 ' + (civ.hint || '') + '（重新填写可替换）' : '粘贴 API Key'" />
          <div class="row" style="margin-top:6px">
            <button :disabled="civBusy" @click="saveCiv()">保存</button>
            <button class="ghost" :disabled="civBusy" @click="testCiv">测试连接</button>
            <button v-if="civ.configured" class="ghost" @click="saveCiv(true)">清除 Key</button>
          </div>
          <div class="hint" v-if="civ.configured">状态：已配置（{{ civ.mode }}）{{ civ.hint }}</div>
          <div class="hint" v-else>状态：未配置（匿名）</div>

          <label class="lbl" style="margin-top:8px">代理</label>
          <Seg :model-value="civForm.civitaiProxyMode || 'system'"
               :options="[{ v: 'system', t: '跟随系统' }, { v: 'custom', t: '自定义' }, { v: 'none', t: '直连' }]"
               @update:model-value="(v: string) => civForm.civitaiProxyMode = v" />
          <input v-if="civForm.civitaiProxyMode === 'custom'" v-model="civForm.civitaiProxy"
                 placeholder="http://127.0.0.1:7897" style="margin-top:4px" />
          <div class="hint">当前生效：{{ effectiveProxy || '（直连）' }}，修改后请先保存再测试。</div>

          <div class="two" style="margin-top:8px">
            <div>
              <label class="lbl">超时（秒）</label>
              <input type="number" min="5" max="120" v-model.number="civForm.civitaiTimeout" />
            </div>
            <div>
              <label class="lbl">下载并发</label>
              <input type="number" min="1" max="3" v-model.number="civForm.downloadConcurrency" />
            </div>
          </div>
          <div class="two" style="margin-top:6px">
            <div>
              <label class="lbl">下载限速（MB/s，0 不限）</label>
              <input type="number" min="0" max="200" step="1" v-model.number="civForm.downloadSpeedLimit" />
            </div>
            <div>
              <label class="lbl">内容分级</label>
              <select v-model="civForm.civitaiNsfw">
                <option value="None">仅安全</option>
                <option value="Soft">含轻度</option>
                <option value="Mature">含成人</option>
              </select>
            </div>
          </div>
          <label class="lbl" style="margin-top:6px">模型安装目录（留空＝ComfyUI models/loras）</label>
          <input v-model="civForm.loraInstallDir" :placeholder="effectiveDir || 'ComfyUI models/loras'" />
          <div class="hint" v-if="civTest">
            {{ civTest.ok ? '连接正常 · ' + civTest.ms + 'ms · 代理 ' + civTest.proxy : '失败：' + (civTest.kind || '') + ' ' + (civTest.error || '') }}
          </div>
          </fieldset>
        </section>

        <section v-show="page === 2">
          <div class="grp">ComfyUI 能力</div>
          <div class="hint">
            上次获取：{{ S.caps.fetched_at ? new Date(S.caps.fetched_at * 1000).toLocaleString('zh-CN') : '—' }}
            <span v-if="S.caps.stale" style="color:var(--warning)"> · 缓存</span>
          </div>
          <div class="row" style="margin-top:6px">
            <button @click="caps(1)">刷新能力列表</button>
            <span class="mono">{{ (S.caps.samplers || []).length }} 采样器 / {{ (S.caps.schedulers || []).length }} 调度器</span>
          </div>
        </section>

        <section v-show="page === 5">
          <div class="grp">个人配置</div>
          <div class="row">
            <button @click="exportCfg">导出配置</button>
            <button @click="importCfg">导入配置</button>
            <button @click="resetAll">恢复全部默认</button>
            <button @click="refresh(); loadScope(); say('已刷新')">刷新全部数据</button>
          </div>
          <div class="hint">导出包含输出目录、显存策略、默认参数与 LoRA 组合；导入会覆盖当前全局设置。</div>
        </section>
      </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.lbl.chk{display:inline-flex;align-items:center;gap:6px;width:auto;cursor:pointer;margin:2px 0 4px}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:90;display:flex;align-items:center;justify-content:center}
.panel{width:min(560px,92vw);max-height:80vh;background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 60px #000b}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
.body{overflow:auto;padding:0 14px 14px}
section{padding:12px 0;border-bottom:1px solid var(--border-subtle)}
.warn{color:var(--warning);font-size:var(--fs-11);margin-top:6px}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.logwrap{margin-top:8px;font-size:var(--fs-11)}
.logwrap summary{cursor:pointer;color:var(--text-secondary)}
.logbox{margin:6px 0 0;padding:8px;background:var(--bg-input);border:1px solid var(--border-subtle);
  border-radius:var(--r-sm);max-height:180px;overflow:auto;white-space:pre-wrap;font-size:var(--fs-10-5);
  line-height:1.5;color:var(--text-secondary)}
.grp{padding:0 0 var(--sp2);font-size:var(--fs-section);font-weight:600;color:var(--text-primary);
  letter-spacing:-.01em;border-top:0}
.optrow{display:flex;flex-wrap:wrap;gap:var(--sp2)}
.optrow .small{height:calc(30px * var(--ui-scale));padding:0 10px;font-size:var(--fs-card);
  background:var(--bg-input);color:var(--text-secondary)}
.optrow .small[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);
  border-color:var(--border-selected);font-weight:600}
.lbl{display:block;font-size:var(--fs-12);color:var(--text-secondary);margin-bottom:4px}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.link{color:var(--text-primary);font-size:var(--fs-12);text-decoration:none;border-bottom:1px solid var(--border-selected)}
.link:hover{color:var(--accent)}
.noteswrap{margin-top:8px;font-size:var(--fs-11)}
.noteswrap summary{cursor:pointer;color:var(--text-secondary)}
.panel{width:min(840px,94vw);height:min(680px,88vh);max-height:92vh}
.settings-grid{display:grid;grid-template-columns:calc(166px * var(--ui-scale)) minmax(0,1fr);min-height:0;flex:1}
.settings-nav{background:var(--bg-app);border-right:1px solid var(--border-subtle);padding:var(--sp3) var(--sp2)}
.settings-nav button{display:flex;justify-content:flex-start;width:100%;height:var(--studio-action);margin-bottom:var(--sp1);color:var(--text-secondary);border:0;background:none}
.settings-nav button:hover{background:var(--bg-hover)}
.settings-nav button[aria-pressed=true]{color:var(--text-primary);background:var(--bg-selected);font-weight:600}
.settings-grid .body{padding:0 var(--sp5) var(--sp4);overflow-wrap:anywhere;overscroll-behavior:contain}
.settings-grid section{padding-block:var(--sp4);border:0}
.settings-grid .grp{padding-bottom:var(--sp4)}
.type-sample{margin-top:var(--sp3);padding:var(--sp3);background:var(--bg-input);border-left:2px solid var(--border-selected);line-height:var(--lh-prompt)}
.body .hint{margin-block:var(--sp2);color:var(--text-secondary)}
</style>
