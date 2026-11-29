// 统一 API 客户端：所有请求走同源（Python 托管时自带，开发时由 vite proxy 转发）
export type Batch = { id: number; name: string; n_tasks: number; n_done: number }
export type Task = {
  id: number; idx: number; name: string; prompt: string; neg: string; ratio: string
  seed: number | null; status: string; error?: string | null; w?: number | null; h?: number | null
  save_error?: string | null; locked?: string; overrides?: string
}
export type ImageRow = {
  id: number; task_id: number; name: string; path: string; thumb: string
  w: number; h: number; seed: number; loras: string; prompt: string; neg: string
  rating: number; fav: number; meta_ok: number; created_at: number; snapshot?: string
}
export type Settings = Record<string, any>
export type ScopeTask = { id: number; name: string; overrides: Settings; locked: string[]; effective: Settings }
export type ScopeView = { global: Settings; batch: Settings; tasks: ScopeTask[]; mixed: string[]; effective: Settings }
export type Stat = {
  mode: 'idle' | 'running' | 'paused' | 'stopping'; total: number; done: number; fail: number
  pending: number; running: number; elapsed: number; eta: number
  vram: { total?: number; free?: number }; comfy: boolean; current: number
  prompt_id?: string; client_id?: string
}
export type Boot = {
  batches: Batch[]; settings: Settings; notes: Record<string, any>; lib: string[]
  models: { unet: string[]; clip: string[]; vae: string[] }; state: Stat; comfy: boolean
  combos: any[]
}

async function j<T>(p: string, body?: any): Promise<T> {
  const opt: RequestInit = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }
  const r = await fetch(p, opt)
  const d = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error((d as any).error || String(r.status))
  return d as T
}

export const api = {
  boot: () => j<Boot>('/api/bootstrap'),
  tasks: (batch: number) => j<{ items: Task[]; total: number }>(`/api/tasks?batch=${batch}`),
  images: (batch: number, f: { rating?: number; fav?: number; lora?: string; ratio?: string; q?: string; scope?: string; sort?: string; limit?: number; offset?: number; unrated?: number; name?: string; unet?: string; source?: string; tag?: string; date_from?: number; date_to?: number } = {}) => {
    const qs = Object.entries(f).filter(([, v]) => v !== '' && v !== undefined && v !== null)
      .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&')
    return j<{ items: ImageRow[]; total: number; limit: number; offset: number; has_more: number }>(
      `/api/images?batch=${batch}` + (qs ? '&' + qs : ''))
  },
  imageDetail: (id: number) => j<any>('/api/image/detail?id=' + id),
  rateMany: (ids: number[], patch: { rating?: number; fav?: boolean }) =>
    j<{ count: number }>('/api/images/rate', { ids, ...patch }),
  saveCombo: (name: string, loras: any[] = [], params: any = {}, kind = 'lora') =>
    j<{ items: any[] }>('/api/combo/save', { name, loras, params, kind }),
  compose: (batch: number, prompt: string, neg: string, count: number, ratio = '', scope = 'batch',
            source: any = null, taskIds: number[] = []) =>
    j<{ ok: boolean; tasks: number[]; count: number; frozen?: number; appended?: number; error?: string; warn?: string }>(
      '/api/compose', { batch, prompt, neg, count, ratio, scope, source: source || {}, taskIds }),
  deleteImages: (ids: number[], mode: 'trash' | 'record' | 'purge' = 'trash') =>
    j<{ deleted: number; trashed: number; purged: number; failed: any[] }>('/api/image/delete', { ids, mode }),
  restoreImages: (ids: number[]) => j<{ restored: number; failed: any[] }>('/api/image/restore', { ids }),
  trashList: () => j<{ items: any[] }>('/api/trash'),
  // ---------------- 模型资源中心（Civitai）
  civSearch: (f: Record<string, any>) => {
    const qs = Object.entries(f).filter(([, v]) => v !== '' && v !== undefined && v !== null)
      .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&')
    return j<{ items: any[]; nextCursor?: string; nextPage?: string; stale: boolean; count: number }>(
      '/api/civitai/search' + (qs ? '?' + qs : ''))
  },
  civModel: (id: number) => j<{ model: any }>('/api/civitai/model/' + id),
  civVersion: (id: number) => j<{ version: any }>('/api/civitai/version/' + id),
  civImages: (q: Record<string, any>) => {
    const qs = Object.entries(q).filter(([, v]) => v !== '' && v !== undefined && v !== 0)
      .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&')
    return j<{ items: any[] }>('/api/civitai/images' + (qs ? '?' + qs : ''))
  },
  civBaseModels: () => j<{ items: string[]; discovered: boolean }>('/api/civitai/base-models'),
  civSettings: () => j<any>('/api/civitai/settings'),
  civSave: (p: Record<string, any>) => j<any>('/api/civitai/settings', p),
  civTest: () => j<any>('/api/civitai/test', {}),
  downloads: () => j<{ items: any[] }>('/api/downloads'),
  downloadAdd: (versionId: number, destDir = '') =>
    j<{ ok: boolean; id: number; dest?: string; existing?: boolean }>('/api/downloads', { versionId, destDir }),
  downloadAct: (id: number, action: 'pause' | 'resume' | 'cancel' | 'retry') =>
    j<{ item: any }>(`/api/downloads/${id}/${action}`, {}),
  assets: () => j<{ items: any[] }>('/api/assets'),
  assetsScan: (deep = true, lookup = true) => j<any>('/api/assets/scan', { deep, lookup }),
  assetGet: (id: number) => j<{ asset: any }>('/api/assets/' + id),
  assetSave: (id: number, patch: Record<string, any>) => j<{ asset: any }>('/api/assets/' + id, patch),
  assetLink: (id: number, body: { modelId?: number; versionId?: number }) =>
    j<{ asset: any }>(`/api/assets/${id}/link`, body),
  assetAddImage: (id: number, body: Record<string, any>) => j<any>(`/api/assets/${id}/images`, body),
  assetCover: (id: number, imageId: number) => j<{ asset: any }>(`/api/assets/${id}/cover`, { imageId }),
  assetDelImage: (id: number, imageId: number) =>
    j<{ asset: any }>(`/api/assets/${id}/images/delete`, { imageId }),
  assetPull: (id: number) => j<{ added: number; asset: any }>(`/api/assets/${id}/samples/pull`, {}),
  assetDelete: (id: number, keepFile = true) => j<any>(`/api/assets/${id}/delete`, { keepFile }),
  bulkAuthorCover: (ids: number[], cover = true) =>
    j<{ updated: number; items: any[] }>('/api/assets/bulk/author_cover', { ids, cover }),
  workSamples: (imageId: number, assetIds: number[], cover = true) =>
    j<any>(`/api/work/${imageId}/samples`, { assetIds, cover }),
  genLog: (limit = 200) => j<{ items: any[]; path: string }>(`/api/log?limit=${limit}`),
  listOutputs: (outdir = '') => j<{ files: string[]; outdir: string; count: number }>(
    '/api/outputs/list', { outdir }),
  workflows: () => j<{ items: any[]; dirs: string[] }>('/api/workflows'),
  workflowParse: (body: { path?: string; json?: any }) => j<any>('/api/workflow/parse', body),
  workflowApply: (body: any) => j<any>('/api/workflow/apply', body),
  loraCompat: (unet = '') => j<{ items: any[]; unet: string }>('/api/lora/compat?unet=' + encodeURIComponent(unet)),
  setParam: (key: string, value: any, opts: { scope?: string; batch?: number; ids?: number[] } = {}) =>
    j<{ layer: string; effective: any }>('/api/param', { key, value, ...opts }),
  configExport: () => j<any>('/api/config/export'),
  configImport: (settings: Settings) => j('/api/config/import', { settings }),
  comfyLaunchStatus: () => j<{
    alive: boolean; launching: boolean; dir: string; python: string; args: string
    has_main: boolean; has_python: boolean; launched_pid: number; log: string; log_tail: string[]
  }>('/api/comfy/launch'),
  comfyStart: () => j<{ ok: boolean; already: boolean; pid: number; message: string; log?: string }>(
    '/api/comfy/start', {}),
  galleryFacets: (batch: number, scope = 'batch') =>    j<{ models: { v: string; n: number }[]; sources: { v: string; n: number }[];
        ratios: { v: string; n: number }[]; tags: { v: string; n: number }[] }>(
      `/api/gallery/facets?batch=${batch}&scope=${scope}`),
  reuse: (id: number, scope: 'batch' | 'global' = 'batch', batch?: number, parts?: string[]) =>
    j<{ applied: Settings; layer: string; batch: number; prompt?: string; seed?: number }>(
      '/api/image/reuse', { id, scope, batch, parts }),
  summary: (batch: number) =>
    j<{ counts: Record<string, number>; total: number; issues: Task[] }>(`/api/stats/summary?batch=${batch}`),
  regenBatch: (ids: number[], batch: number, variants: number, seedMode: 'same' | 'new', loraJitter: boolean) =>
    j<{ tasks: number[]; count: number }>('/api/regen_batch', { ids, batch, variants, seedMode, loraJitter }),
  sheetGen: (ids: number[], batch: number, cols = 5) =>
    j<{ ok: boolean; path: string; count: number }>('/api/sheet', { ids, batch, cols }),
  exportImgs: (ids: number[], dest = '') => j<{ exported: number; dest: string }>('/api/export', { ids, dest }),
  state: (batch: number) => j<Stat>(`/api/state?batch=${batch}`),
  importText: (batch: number, text: string, opt: Record<string, any> = {}) =>
    j<{ added: number; duplicate: number; total: number; segments: number; mismatch: boolean }>(
      '/api/import', { batch, text, ...opt }),
  newBatch: (name: string) => j<{ id: number }>('/api/batches', { name }),
  renameBatch: (id: number, name: string) => j('/api/batch/rename', { id, name }),
  delBatch: (id: number) => j('/api/batch/delete', { id }),
  settings: (patch: Settings) => j('/api/settings', patch),
  run: (batch: number, ids?: number[], mode: 'append' | 'switch' = 'append') =>
    j<{ ok: boolean; error?: string; switching?: number[]; note?: string; appended?: number; frozen?: number }>('/api/run', { batch, ids, mode }),
  pause: () => j('/api/pause', {}),
  resume: () => j('/api/resume', {}),
  stop: (interrupt = false) => j<{ note?: string }>('/api/stop', { interrupt }),
  rate: (id: number, patch: { rating?: number; fav?: boolean }) =>
    j<{ image: { rating: number; fav: number } }>('/api/image/rate', { id, ...patch }),
  retry: (id: number, batch: number) => j('/api/task/retry', { id, batch }),
  resave: (id: number) => j<{ saved: number }>('/api/task/resave', { id }),
  retryBatch: (ids: number[]) => j('/api/retry', { ids }),
  deleteTasks: (ids: number[]) => j('/api/tasks/delete', { ids }),
  refreeze: (ids: number[]) => j<{ frozen: number; ids: number[] }>('/api/tasks/refreeze', { ids }),
  updateTask: (id: number, patch: Record<string, any>) => j('/api/tasks/update', { id, ...patch }),
  openPath: (path: string) => j('/api/open', { path }),
  caps: (force = 0) => j<{ samplers: string[]; schedulers: string[]; samplers_advanced: string[]; schedulers_advanced: string[]; stale: boolean; fetched_at: number }>('/api/capabilities?force=' + force),
  copyBatch: (id: number) => j<{ id: number; tasks: number }>('/api/batch/copy', { id }),
  archiveBatch: (ids: number[], archived = true) => j('/api/batch/archive', { ids, archived }),
  exportBatch: (id: number) => j<any>('/api/batch/export?id=' + id),
  deleteBatch: (id: number, mode: 'keep' | 'files' = 'keep') => j('/api/batch/delete', { id, mode }),
  deleteBatches: (ids: number[], mode: 'keep' | 'files' = 'keep') => j<{ deleted: number[]; blocked: any[] }>('/api/batch/delete_bulk', { ids, mode }),
  loraOrganizePreview: () => j<{ root: string; groups: Record<string, number>; moves: any[]; unknown: string[] }>('/api/lora/organize'),
  loraOrganizeApply: () => j<{ moved: number; skipped: number; note?: string }>('/api/lora/organize/apply', {}),
  loraOrganizeUndo: () => j<{ restored: number; failed: number }>('/api/lora/organize/undo', {}),
  metaFromFile: async (file: File, apply = false, batch = 0, scope = 'batch') => {
    const fd = new FormData()
    fd.append('file', file)
    const qs = `?apply=${apply ? 1 : 0}&batch=${batch}&scope=${scope}`
    const r = await fetch('/api/meta/from-file' + qs, { method: 'POST', body: fd })
    const d = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error((d as any).detail || `解析失败（${r.status}）`)
    return d as { ok: boolean; source: string; patch: Record<string, any>; warn: string[];
                  applied: boolean; prompt: string; negative: string; size: number[]; seed?: number }
  },
  pngApply: (meta: any, batch: number, apply: boolean, scope = 'batch') =>
    j<{ patch: Settings; warn: string[]; applied: boolean }>('/api/png/apply', { meta, batch, apply, scope }),
  regenWith: (id: number, batch: number, loras: any[], seed?: number) =>
    j<{ task: number; seed: number }>('/api/image/regen', { id, batch, seedMode: 'new', loras, seed }),
  resetConfig: (keepOutDir = true) => j<{ restored: number }>('/api/config/reset', { keepOutDir }),
  regen: (id: number, seedMode: 'same' | 'new', batch: number) =>
    j<{ task: number; seed: number }>('/api/image/regen', { id, seedMode, batch }),
  sheet: (batch: number) => j<{ ok: boolean; path: string; count: number }>('/api/sheet', { batch }),
  preset: (name: string) => j<{ settings: Settings }>('/api/preset', { name }),
  loraStats: () => j<{ items: { name: string; uses: number }[] }>('/api/lora/stats'),
  comboApply: (name: string, scope = 'global', batch?: number) =>
    j<{ layer: string; applied: Settings }>('/api/combo/apply', { name, scope, batch }),
  scope: (batch: number, ids: number[]) =>
    j<ScopeView>(`/api/scope?batch=${batch}&ids=${ids.join(',')}`),
  batchOverrides: (id: number, patch: Settings) => j('/api/batch/overrides', { id, patch }),
  taskOverrides: (ids: number[], patch: Settings) => j('/api/task/overrides', { ids, patch }),
  unlock: (ids: number[], keys: string[]) => j('/api/task/unlock', { ids, keys }),
  freeVram: (unloadModels = true) => j<{ ok: boolean; error?: string }>('/api/free', { unloadModels }),
  vram: () => j<{ total: number; free: number; torch_free: number }>('/api/vram'),
}
