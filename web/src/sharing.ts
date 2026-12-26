import { shallowRef } from 'vue'
import { api, j } from './api'
import { say } from './stores/useApp'

type Sheet = { title: string; ids: number[]; details?: any[]; pairs?: { ids:number[]; distance:number; label?:string }[]
  items?: {id:number; status:string; error?:string}[]; note?:string; folder?:string; busy?:boolean; error?:string }
export const report = shallowRef<Sheet>()
let previous:Sheet|undefined
export function backToPairs() { report.value = previous; previous = undefined }
export function closeReport(){ previous = undefined; report.value = undefined }
async function show(title:string, ids:number[], run:()=>Promise<Partial<Sheet>>) {
  if (report.value?.busy && report.value.title === title) return
  const pending = {title, ids, busy:true}
  report.value = pending
  try {
    const data = await run()
    if (report.value === pending) report.value = {title,ids,...data}
  } catch(e:any) {
    if (report.value === pending) report.value = {title,ids,error:e.message}
  }
}
export async function shareImages(ids:number[]) {
  if (!ids.length) return say('请选择要分享的作品')
  await show('无损分享副本',ids,async()=>{
    const r=await j<any>('/api/share/export',{ids})
    if(!r.private) throw new Error('未确认混淆状态，不可用于分享')
    return {note:'已导出 '+r.exported+' 张，失败 '+r.failed.length+' 张。仅复制 PNG 像素与显示信息，不修改原图。', folder:r.dest,
      items:r.failed.map((f:any)=>({...f,status:'error'}))}
  })
}
export async function inspectImages(ids:number[]) {
  if(!ids.length) return say('请先选择要检查的作品')
  await show('配方检查',ids,async()=>{
    const {items}=await j<any>('/api/share/inspect',{ids})
    const n=items.filter((i:any)=>i.status==='clean').length
    return {items,note:'已检查文件本身：'+n+' 张无额外元数据，'+(items.length-n)+' 张需留意。检查不更改原图。'}
  })
}
export async function copyPrivate(id:number){
  try {
    const png=async()=>{
      const r=await fetch('/api/share/png?id='+id)
      if(!r.ok || !r.headers.get('content-type')?.startsWith('image/png')) throw new Error('仅支持有效 PNG，未复制原图')
      return r.blob()
    }
    await navigator.clipboard.write([new ClipboardItem({'image/png':png()})])
    say('已复制无配方图片')
  } catch(e:any) { say('未复制：'+e.message+'。可改用无损分享副本。') }
}
export async function compareImages(ids:number[]) {
  if (ids.length!==2) return say('请选中两张作品')
  previous = report.value?.pairs ? report.value : undefined
  await show('参数对比',ids,async()=>({details:await Promise.all(ids.map(id=>api.imageDetail(id)))}))
}
export async function samePrompt(id:number) {
  await show('同提示词 · 作品对照',[id],async()=>{
    const data=await j<{items:{id:number;rating:number;fav:number;seed:number}[];more:boolean}>('/api/gallery/same-prompt?id='+id)
    return {note:data.items.length?'优先匹配任务原文，按星级、收藏排序。'+(data.more?'只显示前 80 张。':''):'未找到其他同提示词作品',
      pairs:data.items.map(r=>({ids:[id,r.id],distance:0,label:(r.rating?r.rating+' 星':'未评分')+(r.fav?' · 已收藏':'')}))}
  })
}
export async function findSimilar(ids:number[]) {
  await show(ids.length?'所选作品 · 相似检查':'全库 · 相似检查',ids,async()=>{
    const r=await j<any>('/api/gallery/similar',{ids})
    return {pairs:r.pairs,note:'检查 '+r.examined+' 张，跳过 '+r.skipped+' 张，发现 '+r.pairs.length+' 对候选。'+
      (r.truncated?'已达上限，请缩小范围复查。':'')+'按构图、色调和比例粗筛，不会自动删除。'}
  })
}
export const hasPairs = () => !!previous
