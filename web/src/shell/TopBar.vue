<script setup lang="ts">
import { computed, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, refresh, say, queueSummary, selectBatch } from '../stores/useApp'
import { api } from '../api'
defineEmits<{ (e: 'import'): void; (e: 'commands'): void }>()
const online = computed(() => !S.stateError && !!(S.stat.comfy ?? S.comfy))
const busy = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(S.stat.mode))
const pct = computed(() => queueSummary.value.percent)

/* 一键启动本机 ComfyUI：已在运行则直接返回；启动后轮询到就绪 */
const launching = ref(false)
async function startComfy() {
  if (launching.value) return
  launching.value = true
  try {
    const r = await api.comfyStart()
    say(r.message || '已请求启动 ComfyUI')
    if (r.already && online.value) return
    const t0 = Date.now()
    while (Date.now() - t0 < 180000) {
      await new Promise(res => setTimeout(res, 2500))
      const st = await api.comfyLaunchStatus()
      if (st.alive) {
        S.comfy = true
        try {
          const b = await api.boot()
          S.models = b.models; S.lib = b.lib; S.comfy = b.comfy
          S.caps = await api.caps(1) as any
        } catch { /* 模型列表稍后刷新 */ }
        say('ComfyUI 已就绪')
        await refresh()
        return
      }
      if (!st.launching) {
        const tail = (st.log_tail || []).slice(-3).join(' / ')
        say('ComfyUI 未就绪' + (tail ? '：' + tail.slice(0, 220) : '，请查看启动日志'))
        return
      }
    }
    say('ComfyUI 启动超时，可稍后在设置里查看日志')
  } catch (e: any) {
    say('启动 ComfyUI 失败：' + e.message)
  } finally { launching.value = false }
}
</script>
<template>
  <header class="top">
    <div class="brand">KREA<span>STUDIO</span></div>
    <div class="sep"></div>
    <span class="batch-label">生成批次</span>
    <select class="proj" :disabled="!S.ready" :value="S.batch" aria-label="生成目标批次" title="切换生成目标，不更改已提交任务"
            @change="selectBatch(Number(($event.target as HTMLSelectElement).value))">
      <option v-if="!S.batch" disabled value="0">未选择批次</option>
      <option v-for="b in S.batches.filter(b => !b.archived || b.id === S.batch)" :key="b.id" :value="b.id">{{ b.name }}</option>
    </select>
    <div class="grow"></div>
    <button class="command" aria-label="搜索命令或批次" :disabled="!S.ready" @click="$emit('commands')"><Icon n="search" :s="15"/>命令与批次 <kbd>Ctrl K</kbd></button>
    <!-- 全局生成进度 / 队列状态：任何页面都能看到 -->
    <button class="prog" :class="{ live: busy }" title="打开任务中心" @click="S.ws = 'queue'">
      <i></i>
      <span v-if="S.stateError || S.bootError">状态不可用</span>
      <span v-else-if="!S.ready">连接中…</span>
      <span v-else-if="busy">{{ S.stat.mode === 'paused' ? '已暂停' : ['stopping', 'draining'].includes(S.stat.mode) ? '收尾中' : '生成中' }} {{ queueSummary.done }}/{{ queueSummary.total }}</span>
      <span v-else>空闲</span>
      <span v-if="!S.stateError && queueSummary.total" class="bar"><b :style="{ width: pct + '%' }"></b></span>
    </button>
    <button v-if="!online" class="status start" :class="{ busy: launching }" :disabled="launching || !S.ready || !!S.stateError"
            title="在本机后台启动 ComfyUI（不会重启已有实例）" @click="startComfy">
      <i></i>{{ launching ? 'ComfyUI 启动中…' : '启动 ComfyUI' }}
    </button>
    <div v-else class="status ok"><i></i>ComfyUI 在线</div>
    <div class="status mono" v-if="S.stat.vram?.total">
      显存 {{ S.stat.vram.free }} / {{ S.stat.vram.total }} MB
    </div>
    <button class="ghost" title="刷新" :disabled="!S.ready || S.resultsLoading"
            @click="refresh().then(() => say(S.resultsError || S.stateError || '已刷新'))"><Icon n="layers" /></button>
    <button :disabled="!S.ready || !S.batch" @click="$emit('import')"><Icon n="upload" /> 导入</button>
  </header>
</template>
<style scoped>
.top{grid-column:1/-1;display:flex;align-items:center;gap:var(--sp3);padding:0 var(--sp3);
  height:var(--top-h,46px);
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle)}
.brand{font-weight:700;letter-spacing:.1em;font-size:var(--fs-card);color:var(--text-primary)}
.brand span{color:var(--text-group);margin-left:6px;letter-spacing:.18em}
.sep{width:1px;height:16px;background:var(--border-default)}
.railbtn{padding:4px 6px}
.proj{font-size:var(--fs-body);color:var(--text-secondary);max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.status{display:flex;align-items:center;gap:6px;font-size:var(--fs-card);color:var(--text-secondary)}
.status i{width:6px;height:6px;border-radius:50%;background:var(--danger)}
.status.ok i{background:var(--accent)}
.status.start{background:var(--bg-input);border:1px solid rgba(215,124,124,.45);color:var(--text-secondary);
  padding:3px 9px;border-radius:var(--r-sm);font-size:var(--fs-11-5);box-shadow:none;cursor:pointer}
.status.start:hover{border-color:var(--accent);color:var(--text-primary);background:var(--bg-hover)}
.status.start.busy{border-color:rgba(210,245,120,.45);color:var(--accent)}
.status.start.busy i{background:var(--accent)}
.prog{display:flex;align-items:center;gap:7px;font-size:var(--fs-card);padding:0 10px;
  background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:var(--r-sm);
  color:var(--text-secondary);box-shadow:none;height:calc(28px * var(--ui-scale))}
.prog i{width:6px;height:6px;border-radius:50%;background:var(--text-group)}
.prog.live{color:var(--accent);border-color:color-mix(in srgb, var(--accent) 45%, transparent)}
.prog.live i{background:var(--accent)}
.prog .bar{width:60px;height:4px;background:color-mix(in srgb, var(--text-primary) 14%, transparent);border-radius:2px;overflow:hidden}
.prog .bar b{display:block;height:100%;background:color-mix(in srgb, var(--text-primary) 40%, transparent);transition:width .3s}
.prog.live .bar b{background:var(--accent)}
.top{min-width:0;gap:var(--sp2);white-space:nowrap;background:var(--bg-app);box-shadow:var(--highlight-top)}
.brand{padding-inline:6px 12px;letter-spacing:.08em}
.batch-label{font-size:var(--fs-hint);color:var(--text-group)}
.top .proj{width:clamp(124px,15vw,300px);min-width:80px;background-color:var(--bg-surface);font-size:var(--fs-card);color:var(--text-primary)}
.command{color:var(--text-secondary);font-size:var(--fs-card);gap:var(--sp2);background:var(--bg-surface);height:var(--ctl-h-sm);margin-right:var(--sp2)}
kbd{font:var(--fs-hint) var(--mono);color:var(--text-group)}
.prog:not(.live) .bar{display:none}
.status.ok i,.prog.live i,.prog.live .bar b{background:var(--btn-primary-bg)}
.status.start{border-color:var(--border-default)}
.status.start:not(.busy) i{background:var(--warning)}
@media(max-width:1450px){.batch-label,.command kbd,.status.mono,.prog .bar{display:none}.brand{padding:0}}
@media(max-width:1030px){.command,.sep,.top .status.ok{display:none}}
</style>
