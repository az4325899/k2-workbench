<script setup lang="ts">
import { computed, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, refresh, say } from '../stores/useApp'
import { api } from '../api'
defineEmits<{ (e: 'import'): void }>()
const online = computed(() => !S.stateError && !!(S.stat.comfy ?? S.comfy))
const busy = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(S.stat.mode))
const pct = computed(() => S.stat.total
  ? Math.round(((S.stat.done || 0) + (S.stat.fail || 0)) / S.stat.total * 100) : 0)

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
    <div class="proj">{{ S.batches.find(b => b.id === S.batch)?.name || '未选择批次' }}</div>
    <div class="grow"></div>
    <!-- 全局生成进度 / 队列状态：任何页面都能看到 -->
    <button class="prog" :class="{ live: busy }" title="打开任务中心" @click="S.ws = 'queue'">
      <i></i>
      <span v-if="S.stateError || S.bootError">状态不可用</span>
      <span v-else-if="!S.ready">连接中…</span>
      <span v-else-if="busy">{{ S.stat.mode === 'paused' ? '已暂停' : ['stopping', 'draining'].includes(S.stat.mode) ? '收尾中' : '生成中' }} {{ S.stat.done }}/{{ S.stat.total }}</span>
      <span v-else>空闲</span>
      <span v-if="!S.stateError && S.stat.total" class="bar"><b :style="{ width: pct + '%' }"></b></span>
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
.top{grid-column:1/-1;display:flex;align-items:center;gap:12px;padding:0 12px;height:44px;
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle)}
.brand{font-weight:700;letter-spacing:.12em;font-size:var(--fs-12);color:var(--text-primary)}
.brand span{color:var(--text-group);margin-left:6px;letter-spacing:.18em}
.sep{width:1px;height:16px;background:var(--border-default)}
.railbtn{padding:4px 6px}
.proj{font-size:var(--fs-12);color:var(--text-secondary);max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.status{display:flex;align-items:center;gap:6px;font-size:var(--fs-11-5);color:var(--text-group)}
.status i{width:6px;height:6px;border-radius:50%;background:var(--danger)}
.status.ok i{background:var(--accent)}
.status.start{background:var(--bg-input);border:1px solid rgba(215,124,124,.45);color:var(--text-secondary);
  padding:3px 9px;border-radius:var(--r-sm);font-size:var(--fs-11-5);box-shadow:none;cursor:pointer}
.status.start:hover{border-color:var(--accent);color:var(--text-primary);background:var(--bg-hover)}
.status.start.busy{border-color:rgba(210,245,120,.45);color:var(--accent)}
.status.start.busy i{background:var(--accent)}
.prog{display:flex;align-items:center;gap:6px;font-size:var(--fs-11);padding:3px 9px;background:var(--bg-input);
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);color:var(--text-group);box-shadow:none}
.prog i{width:6px;height:6px;border-radius:50%;background:var(--text-group)}
.prog.live{color:var(--accent);border-color:rgba(210,245,120,.35)}
.prog.live i{background:var(--accent)}
.prog .bar{width:54px;height:3px;background:rgba(255,255,255,.1);border-radius:2px;overflow:hidden}
.prog .bar b{display:block;height:100%;background:rgba(255,255,255,.26);transition:width .3s}
.prog.live .bar b{background:var(--accent)}
</style>
