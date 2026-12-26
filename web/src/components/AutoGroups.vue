<script setup lang="ts">
import { computed, ref } from 'vue'
import { j, type Batch } from '../api'
import { S, say } from '../stores/useApp'
import { useDialogFocus } from '../stores/useDialog'
const props=defineProps<{batches:Batch[]}>()
const emit=defineEmits<{close:[];done:[]}>()
const mode=ref('series'), keywords=ref(''), error=ref(''), busy=ref(false), panel=ref<HTMLElement>()
function close(){ if(!busy.value)emit('close') }
useDialogFocus(computed(()=>true),panel,close)
const plans=computed(()=>{
  const grouped=new Map<string,Batch[]>()
  const words=keywords.value.split(/[,，、\n]/).map(s=>s.trim()).filter(Boolean)
  for(const b of props.batches) {
    let title=''
    if(mode.value==='series') title=(b.name.split(/\s*[|｜·：:_—/【（(]\s*|\s+-\s+/)[0]||'').replace(/[\s-]*第?\d+(?:批|组|期)?$/,'').trim()
    else if(mode.value==='date' && b.created_at) {
      const d=new Date(b.created_at*1000)
      title=d.getFullYear()+'年'+String(d.getMonth()+1).padStart(2,'0')+'月'
    } else if(mode.value==='topic') title=words.find(w=>b.name.toLowerCase().includes(w.toLowerCase()))||''
    if(!title) continue
    const name=S.projects.find(p=>p.name.toLowerCase()===title.toLowerCase())?.name || title
    if(!grouped.has(name)) grouped.set(name,[])
    grouped.get(name)!.push(b)
  }
  return [...grouped].map(([name,items])=>({name,items,existing:S.projects.some(p=>p.name===name)}))
})
const count=computed(()=>plans.value.reduce((s,g)=>s+g.items.length,0))
async function apply(){
  if(busy.value||!count.value)return
  busy.value=true
  try {
    const plan=plans.value.map(g=>({name:g.name,ids:g.items.map(b=>b.id)}))
    const res=await j<{count:number}>('/api/batch/organize',plan)
    say('已整理 '+res.count+' 个批次')
    emit('done')
  }catch(e:any){error.value=e.message}finally{busy.value=false}
}
</script>
<template>
<Teleport to="body">
  <div class="shade" @click.self="close">
    <section ref="panel" role="dialog" aria-modal="true" aria-label="智能整理批次" tabindex="-1">
      <strong>智能整理批次 · 预览</strong>
      <select v-model="mode" :disabled="busy">
        <option value="series">按系列 · 名称前缀与序号</option><option value="date">按创建月份</option><option value="topic">按主题 · 匹配批次名</option>
      </select>
      <input v-if="mode==='topic'" v-model="keywords" placeholder="例如 EVA，海边，冬景（按第一个匹配词归组）" :disabled="busy">
      <span>移动 {{ count }} / {{ batches.length }} 批，未匹配的保留原位。仅修改分组，不移动文件。</span>
      <div class="list">
        <div v-for="g in plans" :key="g.name"><b>{{g.name}} · {{g.items.length}} 批</b> {{g.existing?'合并到已有组':'新建组'}}
        <p>{{g.items.map(b=>'#'+b.id+' '+b.name).join('、')}}</p></div>
      </div>
      <span v-if="error" role="alert">{{error}}</span>
      <footer><button @click="close" :disabled="busy">取消</button><button class="primary" :disabled="!count||busy" @click="apply">确认整理 {{count}} 批</button></footer>
    </section>
  </div>
</Teleport>
</template>
<style scoped>
.shade{position:fixed;inset:0;background:#0009;z-index:900;display:grid;place-items:center}
section{width:min(94vw,540px);background:var(--bg-surface);border-radius:12px;padding:18px;display:grid;gap:12px;font-size:var(--fs-12)}
.list{max-height:45vh;overflow:auto}.list div{border-top:1px solid var(--border-subtle);padding:10px 0;color:var(--text-secondary);overflow-wrap:anywhere}
b,[role=alert]{color:var(--accent)}p{margin:5px 0}footer{display:flex;justify-content:end;gap:10px}
</style>
