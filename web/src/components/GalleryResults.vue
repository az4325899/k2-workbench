<script setup lang="ts">
import { aiName, colorSummary } from '../upscale'
import { computed,ref } from 'vue'
import { report, closeReport, compareImages, shareImages, hasPairs, backToPairs } from '../sharing'
import { useDialogFocus } from '../stores/useDialog'
import { api } from '../api'
const panel = ref<HTMLElement>()
useDialogFocus(computed(()=>!!report.value), panel, closeReport)
const onlyDiff = ref(false)
const names:Record<string,string> = {recipe:'含生成信息或说明',extra:'有额外元数据',clean:'无额外元数据',error:'无法处理'}
const attrs:Record<string,string> = {unet:'模型',clip:'CLIP',vae:'VAE',steps:'步数',cfg:'CFG',denoise:'降噪',sampler:'采样器',scheduler:'调度器',upMode:'出图方式',upSteps:'二采步数',upCfg:'二采 CFG',upDen:'二采降噪',upPasses:'总轮次',upSampler:'二采采样器',upScheduler:'二采调度器'}
const rows = computed(()=>{
  const details=report.value?.details
  if(!details) return []
  const list:{key:string;values:string[];diff:boolean}[]=[]
  const add=(key:string,get:(d:any)=>any)=>{
    const values=details.map(d=>String(get(d)??'—'))
    if(values.every(v=>v==='—'))return
    list.push({key,values,diff:values[0]!==values[1]})
  }
  add('Seed',d=>d.image.seed)
  add('尺寸',d=>d.image.w+' × '+d.image.h)
  add('配方混淆',d=>d.stripMetadata?'开启':'关闭')
  add('色彩保持',colorSummary)
  for (const [key,label] of Object.entries(attrs)) add(label,d=>{
    if(key==='upMode' && aiName(d.hires?.scaleMode))return aiName(d.hires.scaleMode)+' 放大 ×'+d.hires.scale
    if(key==='upMode' && aiName(d.params.upMode))return '首采 + '+aiName(d.params.upMode)+' ×'+d.params.up
    return d.params[key]
  })
  const layers=Math.max(...details.map(d=>d.loras.length))
  for(let i=0;i<layers;i++)add('LoRA '+(i+1),d=>{
    const l=d.loras[i]; return l?l.name+' · M '+l.weight+' / C '+(l.clipWeight??0):null
  })
  add('正向提示词',d=>d.prompts.final)
  add('反向提示词',d=>d.prompts.finalNegative)
  return onlyDiff.value?list.filter(r=>r.diff):list
})
</script>
<template>
<Teleport to="body">
  <div v-if="report" class="gallery-overlay" @click.self="closeReport">
    <section ref="panel" role="dialog" aria-modal="true" :aria-label="report.title" tabindex="-1" :class="{wide:report.details}">
      <header>
        <button v-if="hasPairs()" @click="backToPairs">返回候选</button>
        <b>{{ report.title }}</b>
        <label v-if="report.details"><input type="checkbox" v-model="onlyDiff"> 仅看不同</label>
        <button aria-label="关闭" @click="closeReport">×</button>
      </header>
      <p v-if="report.busy" role="status">正在处理，请稍候…</p>
      <p v-if="report.error" class="warn">{{ report.error }}</p>
      <p v-if="report.note">{{ report.note }}</p>
      <div class="scroll">
        <template v-if="report.details">
          <div class="line"><span>作品</span><div v-for="id in report.ids" :key="id"><img class="full" :src="'/api/thumb?id='+id+'&w=640'" />#{{id}}</div></div>
          <div v-for="row in rows" :key="row.key" class="line" :class="{diff:row.diff}">
            <span>{{row.key}}</span><div v-for="(v,i) in row.values" :key="i">{{v}}</div>
          </div>
          <p v-if="!rows.length">所列参数一致</p>
        </template>
        <div v-for="item in report.items" :key="item.id" class="item" :class="{warn:item.status!=='clean'}">#{{item.id}} · {{names[item.status]}} {{item.error}}</div>
        <div v-for="p in report.pairs" :key="p.ids.join('-')" class="pair">
          <div v-for="id in p.ids" :key="id"><img :src="'/api/thumb?id='+id" loading="lazy">#{{id}}</div>
          <div><p v-if="p.label">{{p.label}}</p><button @click="compareImages(p.ids)">对比参数</button></div>
        </div>
      </div>
      <footer v-if="report.folder"><span>{{report.folder}}</span><button class="primary" @click="api.openPath(report.folder)">打开目录</button></footer>
      <footer v-else-if="report.items?.length"><button class="primary" @click="shareImages(report.ids)">导出无配方副本</button></footer>
    </section>
  </div>
</Teleport>
</template>
<style scoped>
.gallery-overlay{position:fixed;inset:0;background:#000a;z-index:9999;display:grid;place-items:center}
section{background:var(--bg-surface);border:1px solid var(--border-default);border-radius:14px;width:min(660px,94vw);max-height:88vh;display:flex;flex-direction:column;gap:12px;padding:18px;color:var(--text-primary);font-size:var(--fs-12)}
.wide{width:min(1120px,95vw)}header,footer,.pair{display:flex;align-items:center;gap:12px}header b{flex:1;font-size:var(--fs-14)}
.scroll{overflow:auto;min-height:0}footer{justify-content:flex-end}button{flex:none}
.line,.item,.pair{padding:9px;border-bottom:1px solid var(--border-subtle);overflow-wrap:anywhere}
.line{display:grid;grid-template-columns:14% 41% 41%;gap:2%;white-space:pre-wrap;line-height:1.55}
p,.line span,footer span{margin:0;line-height:1.6;color:var(--text-secondary);overflow-wrap:anywhere}
.diff{background:color-mix(in srgb,var(--accent) 8%,transparent)}.diff span,.warn{color:var(--accent)}
img{width:100%;height:124px;object-fit:contain;display:block;background:#0004}.full{height:25vh}.pair div{flex:1;min-width:0}
</style>
