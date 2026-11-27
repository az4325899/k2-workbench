<script setup lang="ts">
// 系统设置（底部独立入口）：全局参数与显存策略
import { computed } from 'vue'
import { S, say, writeSetting, loadScope, refresh } from '../stores/useApp'
import { api } from '../api'
import Seg from './Seg.vue'

const s = computed(() => S.settings)
const w = (k: string, v: any) => writeSetting(k, v)

async function freeVram() {
  const r = await api.freeVram(true)
  say(r.ok ? '已释放显存' : '未释放：' + r.error)
}
async function resetAll() {
  if (!confirm('将清空全局设置与所有批次覆盖（历史任务快照不受影响），继续？')) return
  await api.resetConfig(true)
  const b = await api.boot()
  S.settings = b.settings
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
    const js = JSON.parse(await f.text())
    await api.configImport(js.settings || {})
    const b = await api.boot()
    S.settings = b.settings
    await loadScope()
    say('已导入配置')
  }
  inp.click()
}

async function caps(force: number) {
  const c = await api.caps(force)
  S.caps = c as any
  say(c.stale ? '已读取缓存（ComfyUI 离线）' : `已刷新：${c.samplers.length} 采样器 / ${c.schedulers.length} 调度器`)
}
</script>

<template>
  <div class="mask" @click.self="S.settingsOpen = false">
    <div class="panel">
      <header>
        <b>系统设置</b>
        <div class="grow"></div>
        <button class="ghost" @click="S.settingsOpen = false">关闭</button>
      </header>

      <div class="body scroll">
        <section>
          <div class="grp">输出</div>
          <label class="lbl">输出目录</label>
          <input :value="s.outDir" @change="w('outDir', ($event.target as HTMLInputElement).value)" />
          <div class="hint">必须是允许写入的目录；留空不会把当前目录当作授权目录。</div>
        </section>

        <section>
          <div class="grp">显存策略</div>
          <Seg :model-value="s.vramPolicy || 'auto'"
               :options="[{ v: 'auto', t: '自动' }, { v: 'performance', t: '性能优先' }, { v: 'lowvram', t: '低显存' }]"
               @update:model-value="(v: string) => w('vramPolicy', v)" />
          <div class="row" style="margin-top:8px">
            <button @click="freeVram">释放显存（卸载模型）</button>
            <span class="hint">队列有任务时会拒绝，避免影响千问台</span>
          </div>
        </section>

        <section>
          <div class="grp">断点续跑</div>
          <label class="lbl">
            <input type="checkbox" :checked="s.skipExisting !== false"
                   @change="w('skipExisting', ($event.target as HTMLInputElement).checked)" />
            跳过输出目录里已出过的图
          </label>
          <div class="hint">同名同序号的成图已存在时不再重复生成，适合中断后继续。</div>
        </section>

        <section>
          <div class="grp">重试与并发</div>
          <label class="lbl">单任务最大尝试次数</label>
          <input type="number" min="1" max="5" :value="s.maxRetry" @change="w('maxRetry', +($event.target as HTMLInputElement).value)" />
          <div class="hint">达到上限后任务不再自动派发，避免死循环。</div>
        </section>

        <section>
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

        <section>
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
</template>

<style scoped>
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:90;display:flex;align-items:center;justify-content:center}
.panel{width:min(560px,92vw);max-height:80vh;background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 60px #000b}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
.body{overflow:auto;padding:0 14px 14px}
section{padding:12px 0;border-bottom:1px solid var(--border-subtle)}
.grp{padding:0 0 8px}
.lbl{display:block;font-size:12px;color:var(--text-secondary);margin-bottom:4px}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
</style>
