import type { SeedColor, HiresModel, PaintSettings } from './upscale'

// 统一 API 客户端：所有请求走同源（Python 托管时自带，开发时由 vite proxy 转发）
export type Batch = { id: number; name: string; project_id?: number; created_at?: number; n_tasks: number; n_done: number; n_images?: number; archived?: number }
export type BatchGroup = { id: number; name: string; parent_id?: number; label?: string }
export type BatchCatalog = { batches: Batch[]; projects: BatchGroup[] }
export type BatchGroupChange = { action: 'create' | 'move' | 'rename' | 'dissolve'; parent?: number; project?: number; name?: string; ids?: number[] }
export type BatchDeletePreview = {
  items: { id: number; name: string; tasks: number; images: number; active: number; error: string }[]
  totals: { tasks: number; images: number; active: number; blocked: number }
}
export type BatchDeleteResult = {
  deleted: number[]
  blocked: { id: number; error: string }[]
  items: {
    id: number; name: string; deleted: boolean; error: string; trashed: number; keptFiles: number
    failed: { id: number; file: string; error: string }[]
  }[]
}
export type Task = {
  id: number; batch_id: number; idx: number; name: string; prompt?: string; neg?: string; ratio?: string
  seed: number | null; status: string; priority?: number; error?: string | null; w?: number | null; h?: number | null
  save_error?: string | null; recovery_reason?: string | null; prompt_id?: string | null
  snapshot?: string | null; locked?: string; overrides?: string
}
export type ImageSummary = {
  unet?: string; steps?: number; cfg?: number; sampler?: string; scheduler?: string
  upMode?: string; up?: number; loras?: number; scaleMode?: string; operation?: 'hires' | 'inpaint' | 'refine' | 'img2img'
}
export type ImageRow = {
  id: number; task_id: number; name: string; path: string; thumb: string
  w: number; h: number; seed: number; loras: string; prompt?: string; neg?: string
  rating: number; fav: number; meta_ok: number; created_at: number; snapshot?: string
  ratio?: string; batch_id?: number
  /** 生成来源：manual / tags / ai / gallery / refine / regen / img2img */
  origin?: string
  /** compact 轮询时只回摘要，完整快照按需用 imageSnapshot 取 */
  summary?: ImageSummary
}
export type MatrixAxis = { key: string; values: (string | number)[]; lora?: string }
export type MatrixCell = { x: number; y: number; task: number }
export type MatrixInput = {
  batch: number; promptId?: number | null; imageId?: number; prompt?: string; neg?: string
  negDisabled?: boolean; ratio?: string; seed?: number; axisX: MatrixAxis; axisY: MatrixAxis
}
export type MatrixPreview = {
  planHash: string; count: number; seed: number; base: Settings; baseSize: [number, number]
  baseLoras: LoraPresetItem[]; negativeDisabled: boolean
  cells: { x: number; y: number; vx: string | number; vy: string | number; seed: number; w: number; h: number }[]
}
export type Matrix = { id: number; axisX: MatrixAxis; axisY: MatrixAxis; cells: MatrixCell[] }
export type RunResult = {
  ok: boolean; error?: string; switching?: number[]; note?: string; appended?: number
  frozen?: number; refreeze?: number[]; count?: number
}
export type Settings = Record<string, any>
export type ScopeTask = {
  id: number; name: string; batchId?: number; overrides: Settings
  batchOverrides?: Settings; locked: string[]; effective: Settings
}
export type OutputPlan = {
  bw?: number; bh?: number; canvasW?: number; canvasH?: number
  stageW?: number; stageH?: number; fw?: number; fh?: number; error?: string
}
export type OutputSizePatch = { outW: number; outH: number; ratio?: string }
export type LoraPresetItem = { name: string; weight: number; clipWeight: number }
export type Img2ImgLora = {
  lora_mode: 'inherit' | 'none' | 'fixed'
  lora_items?: LoraPresetItem[]
  lora_preset_id?: number
}
export type LoraPreset = { id: number; name: string; items: LoraPresetItem[]; imageId?: number }
export function loraPresetCover(preset: LoraPreset) {
  const id = preset.imageId || Number(/^作品(\d+) LoRA组合$/.exec(preset.name)?.[1] || 0)
  return id > 0 ? `/api/thumb?id=${id}` : ''
}
export type ReviewMark = { id: number; rating: number; fav: number }
export type ImageFile = Pick<ImageRow, 'id' | 'path' | 'thumb'>
export function imageFilename(path?: string) {
  return (path || '').split(/[\\/]/).pop() || ''
}
export type ReviewFolder = 'rating' | 'fav'
export type ReviewArchive = { root: string; copied: number; removed: number; failed: number; errors: string[] }
export type ScopeView = { global: Settings; batch: Settings; tasks: ScopeTask[]; mixed: string[]; effective: Settings; plan?: OutputPlan }
export type Stat = {
  eta_samples?: number; eta_seconds_per_image?: number; eta_remaining?: number
  mode: 'idle' | 'running' | 'paused' | 'stopping' | 'draining'; total: number; done: number; fail: number
  pending: number; running: number; elapsed: number; eta: number
  counts?: Record<string, number>
  vram: { total?: number; free?: number }; comfy: boolean; current: number
  prompt_id?: string; client_id?: string; batch?: number; current_batch?: number
  /** 正在生成的批次与它的计数：跨批次运行时状态栏用它，而不是当前工作台批次 */
  run_batch?: number; run_counts?: Record<string, number>
}
export type Boot = BatchCatalog & {
  settings: Settings; notes: Record<string, any>; lib: string[]
  models: { unet: string[]; clip: string[]; vae: string[] }; state: Stat; comfy: boolean
  combos: any[]
}

export type UpscaleInstall = {
  state: 'idle' | 'running' | 'cancelled' | 'failed' | 'completed'
  files: { name: string; size: number; have: number; url: string }[]
  total: number; done: number; current: string; message: string; canInstall: boolean
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function j<T>(p: string, body?: any, signal?: AbortSignal): Promise<T> {
  const opt: RequestInit = body === undefined ? { signal } :
    body instanceof FormData ? { method: 'POST', body, signal } : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
  }
  const r = await fetch(p, opt)
  const d = await r.json().catch(() => ({}))
  if (!r.ok) {
    const error = d?.error || d?.detail
    const message = Array.isArray(error)
      ? error.map(item => `${(item.loc || []).filter((part: string) => part !== 'body').join('.')}: ${item.msg}`).join('；')
      : typeof error === 'string' ? error : error?.message
    throw new ApiError(r.status, message || `HTTP ${r.status}`)
  }
  return d as T
}

// 工作台可能只刷新了网页，旧服务会忽略 project 并返回全库，不能拿全库当作整组操作。
let batchGroupsReady = false
const batchGroupHint = '请重启 Krea Studio 并刷新页面，再使用批次分组'
async function readBatchCatalog(allowLegacy = false) {
  try {
    const catalog = await j<BatchCatalog>('/api/batches')
    batchGroupsReady = true
    return catalog
  } catch (e) {
    if (!(e instanceof ApiError) || ![404, 405].includes(e.status)) throw e
    if (allowLegacy) return j<BatchCatalog>('/api/bootstrap')
    throw new Error(batchGroupHint)
  }
}

const outputSizeWrites = new Set<Promise<unknown>>()
async function afterOutputSize<T>(submit: () => Promise<T>): Promise<T> {
  await Promise.all(outputSizeWrites)
  return submit()
}

export const api = {
  boot: () => j<Boot>('/api/bootstrap'),
  tasks: (batch?: number, compact = false, brief = false, signal?: AbortSignal) => {
    const params = new URLSearchParams()
    if (batch !== undefined) params.set('batch', String(batch))
    if (compact) params.set('compact', '1')
    if (brief) params.set('brief', '1')
    return j<{ items: Task[]; total: number }>(`/api/tasks?${params}`, undefined, signal)
  },
  taskDetail: (id: number) => j<{ task: Task }>(`/api/task/detail?id=${id}`),
  images: async (batch: number, f: { project?: number; rating?: number; exact_rating?: number; fav?: number; lora?: string; lora_group?: number; ratio?: string; q?: string; scope?: string; sort?: string; limit?: number; offset?: number; unrated?: number; name?: string; unet?: string; source?: string; tag?: string; date_from?: number; date_to?: number; compact?: number; after_id?: number; anchor_id?: number; w?: number; h?: number } = {}, signal?: AbortSignal) => {
    if (f.project && !batchGroupsReady) await readBatchCatalog()
    const { exact_rating: exact, ...filters } = f
    const get = (params: typeof f) => {
      const qs = Object.entries(params).filter(([, v]) => v !== '' && v !== undefined && v !== null)
        .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&')
      return j<{ items: ImageRow[]; total: number; limit: number; offset: number; has_more: number; exact_rating?: number; anchor_offset?: number }>(
        `/api/images?batch=${batch}` + (qs ? '&' + qs : ''), undefined, signal)
    }
    const result = await get(exact ? { ...filters, rating: exact, exact_rating: exact } : filters)
    if (!exact || exact === 5 || result.exact_rating === exact) return result

    // 正在出图的旧后端可继续服务，直到下次重启加载精确筛选。
    const { total: higher } = await get({ ...filters, rating: exact + 1, offset: 0, limit: 1 })
    const total = Math.max(0, result.total - higher)
    const { offset, limit } = result
    const slice = (items: ImageRow[]) => ({ ...result, items, total, has_more: Number(offset + items.length < total) })
    if (offset >= total) return slice([])
    if (!filters.sort || filters.sort === 'rating') {
      const page = await get({ ...filters, sort: 'rating', rating: exact, offset: higher + offset, limit })
      return slice(page.items.filter(item => item.rating === exact))
    }
    // 旧后端的收藏优先、时间正序不按星级分段，沿用原排序逐页取匹配项。
    const matches: ImageRow[] = []
    for (let cursor = 0; cursor < result.total && matches.length < offset + limit;) {
      const page = await get({ ...filters, rating: exact, offset: cursor, limit: 200 })
      matches.push(...page.items.filter(item => item.rating === exact))
      if (!page.has_more || !page.items.length) break
      cursor += page.items.length
    }
    return slice(matches.slice(offset, offset + limit))
  },
  imageDetail: (id: number) => j<any>('/api/image/detail?id=' + id),
  renameImage: (id: number, name: string, expectedName: string) =>
    j<{ image: ImageFile }>('/api/image/rename', { id, name, expectedName }),
  imageSnapshot: (id: number) => j<{ snapshot: string }>('/api/image/snapshot?id=' + id),
  imageUpscale: (id: number, target: 3 | 4, batch: number) =>
    j<{ ok: boolean; task: number; batch: number; target: number; error?: string }>(
      '/api/image/upscale', { id, target, batch }),
  rateMany: (ids: number[], patch: { rating?: number; fav?: boolean }) =>
    j<{ count: number; archive?: ReviewArchive | null }>('/api/images/rate', { ids, ...patch }),
  reviewFolders: () => j<{ count: number; archive: ReviewArchive }>('/api/images/review-folders', {}),
  revealReviewFile: (id: number, group: ReviewFolder) => j('/api/images/review-location', { id, group }),
  saveCombo: (name: string, loras: any[] = [], params: any = {}, kind = 'lora') =>
    j<{ items: any[] }>('/api/combo/save', { name, loras, params, kind }),
  compose: (batch: number, prompt: string, neg: string, count: number, ratio = '', scope = 'batch',
            source: any = null, taskIds: number[] = [], front = false,
            opts: { start?: boolean; seed?: number | null; negDisabled?: boolean; stripMetadata?: boolean } = {}) =>
    afterOutputSize(() => j<{ ok: boolean; tasks: number[]; count: number; frozen?: number; appended?: number; front?: boolean; error?: string; warn?: string }>(
      '/api/compose', {
        batch, prompt, neg, count, ratio, scope, source: source || {}, taskIds, front,
        start: opts.start !== false,
        stripMetadata: opts.stripMetadata,
        ...(opts.seed != null ? { seed: opts.seed } : {}),
        ...(opts.negDisabled ? { negDisabled: true } : {}),
      })),
  deleteImages: (ids: number[], mode: 'trash' | 'record' | 'purge' = 'trash', batch = 0) =>
    j<{ deleted: number; trashed: number; purged: number; failed: { id: number; error: string }[]; trashIds: number[] }>('/api/image/delete', { ids, mode, batch }),
  restoreImages: (ids: number[]) => j<{
    restored: number; restoredIds: number[]; renamed: number; failed: { trash: number; error: string }[]
  }>('/api/image/restore', { ids }),
  trashList: () => j<{ items: { id: number; group_ids?: number[]; image_id: number; deleted_at: number }[] }>('/api/trash'),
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
  assetDelete: (id: number, keepFile = true) =>
    j<{ deleted: number; file_kept: boolean }>(`/api/assets/${id}/delete`, { keepFile }),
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
  loraPresets: () => j<{ items: LoraPreset[] }>('/api/lora/presets'),
  loraPresetSave: (body: { name?: string; items?: LoraPresetItem[]; imageId?: number; taskId?: number }) =>
    j<{ ok: boolean; preset: LoraPreset }>('/api/lora/presets', body),
  loraPresetUpdate: (id: number, items: LoraPresetItem[], name?: string) =>
    j<{ ok: boolean; preset: LoraPreset }>('/api/lora/presets/update', { id, items, ...(name === undefined ? {} : { name }) }),
  loraPresetRename: (id: number, name: string) => j<{ ok: boolean; preset: LoraPreset }>('/api/lora/presets/rename', { id, name }),
  loraPresetRemove: (id: number) => j<{ ok: boolean; removed: number }>('/api/lora/presets/remove', { id }),
  loraPresetSample: (id: number, imageId: number) =>
    j<{ ok: boolean; preset: LoraPreset }>('/api/lora/presets/sample', { id, imageId }),
  loraPresetApply: (id: number, scope = 'batch', batch = 0) =>
    j<{ ok: boolean; applied: number }>('/api/lora/presets/apply', { id, scope, batch }),
  setParam: (key: string, value: any, opts: { scope?: string; batch?: number; ids?: number[] } = {}) =>
    j<{ layer: string; effective: any }>('/api/param', { key, value, ...opts }),
  setOutputSize: (patch: OutputSizePatch, opts: { scope: string; batch: number; ids: number[] }) => {
    // 连续点击不锁输入框；按操作顺序写入，提交任务也要等已排队的尺寸全部落库。
    const write = Promise.allSettled([...outputSizeWrites])
      .then(() => j<{ layer: string; effective: OutputSizePatch }>('/api/param', { patch, ...opts }))
      .finally(() => outputSizeWrites.delete(write))
    outputSizeWrites.add(write)
    return write
  },
  configExport: () => j<any>('/api/config/export'),
  updateCheck: () => j<{
    ok: boolean; current: string; latest?: string; newer?: boolean
    url?: string; notes?: string; error?: string
    assets?: { name: string; url: string; size: number }[]
  }>('/api/update/check'),
  configImport: (settings: Settings) => j<{ ok: boolean; applied: number; ignored: string[] }>('/api/config/import', { settings }),
  comfyLaunchStatus: () => j<{
    alive: boolean; launching: boolean; dir: string; python: string; args: string
    has_main: boolean; has_python: boolean; launched_pid: number; log: string; log_tail: string[]
  }>('/api/comfy/launch'),
  comfyStart: () => j<{ ok: boolean; already: boolean; pid: number; message: string; log?: string }>(
    '/api/comfy/start', {}),
  galleryFacets: (batch: number, scope = 'batch', project = 0) => j<{ models: { v: string; n: number }[]; sources: { v: string; n: number }[];
        ratios: { v: string; n: number }[]; tags: { v: string; n: number }[] }>(
      `/api/gallery/facets?batch=${batch}&scope=${scope}&project=${project}`),
  reuse: (id: number, scope: 'batch' | 'global' = 'batch', batch?: number, parts?: string[]) =>
    j<{ applied: Settings; layer: string; batch: number; prompt?: string; negative?: string; seed?: number }>(
      '/api/image/reuse', { id, scope, batch, parts }),
  summary: (batch: number) =>
    j<{ counts: Record<string, number>; total: number; issues: Task[] }>(`/api/stats/summary?batch=${batch}`),
  upscaleStatus: (mode: HiresModel, signal: AbortSignal) => j<{
    ready: boolean; missing: string[]; message: string; model: string; vae: string
  }>(`/api/${mode}/status`, undefined, signal),
  upscaleInstall: (mode: HiresModel, action: 'status' | 'start' | 'cancel', signal: AbortSignal) =>
    j<UpscaleInstall>(`/api/upscale/${mode}/install${action === 'cancel' ? '/cancel' : ''}`,
      action === 'status' ? undefined : {}, signal),
  hiresPlan: (payload: {
    width: number; height: number; scale: number; longEdge?: number; rounds: number; mode: string; large: string; upMax?: number
  }, signal?: AbortSignal) => j<{
    size: [number, number]; sample: [number, number]; safe: boolean; targets: { w: number; h: number }[]
    tiles?: number; scale?: number
  }>('/api/images/hires-plan', payload, signal),
  hires: (source: number | File, payload: {
    scale?: number; longEdge?: number; rounds?: number; denoise?: number; denoise2?: number | null
    steps?: number | null; cfg?: number | null; sampler?: string | null; scheduler?: string | null
    seedMode?: 'keep' | 'new' | 'fixed'; seed?: number | null
    mode?: 'latent' | 'pixel' | HiresModel; batch?: number; paint?: PaintSettings
    seedvrColor?: SeedColor; seedvrStrength?: number
    large?: 'safe' | 'full'
  }) => {
    type Result = { ok: boolean; tasks: number[]; existing: number[]; batch: number; seed: number | null
                    paint?: { faces: number; regions: number; loras: number }
                    size: number[]; rounds: number; scale: number; safe: boolean; sample: number[] }
    if (typeof source === 'number') return j<Result>(`/api/images/${source}/hires`, payload)
    const body = new FormData()
    body.append('file', source)
    body.append('params', JSON.stringify(payload))
    return j<Result>('/api/images/hires-upload', body)
  },
  img2img: (source: File | number, input: {
    batch: number; prompt: string; negative?: string; strength: number; edge: number; count: number; seed?: number
  } & Partial<Img2ImgLora>) => {
    const body = new FormData()
    if (typeof source === 'number') body.append('image_id', String(source))
    else body.append('file', source)
    for (const [key, value] of Object.entries(input)) {
      if (value !== undefined) body.append(key, key === 'lora_items' ? JSON.stringify(value) : String(value))
    }
    return j<{ ok: boolean; tasks: number[]; batch: number; seeds: number[]; size: [number, number] }>('/api/img2img', body)
  },
  inpaint: (imageId: number, payload: {
    mask: string; prompt?: string; negative?: string | null; denoise?: number; steps?: number | null
    cfg?: number | null; seed?: number | null; feather?: number; mode?: 'auto' | 'full'; edge?: number; batch?: number
  }) => j<{ ok: boolean; tasks: number[]; existing: number[]; batch: number; seed: number; box: number[]; sample: number[] }>(
    `/api/images/${imageId}/inpaint`, payload),
  refineFavorites: (ids: number[], batch: number, edge: number, steps?: number, denoise?: number,
                    mode: 'refine' | 'regen' = 'refine') =>
    j<{ tasks: number[]; existing: number[]; skipped: { id: number; reason: string }[]; batch: number; stripMetadata: boolean }>(
      '/api/images/refine-favorites',
      { ids, batch, edge, mode, ...(steps ? { steps } : {}), ...(denoise ? { denoise } : {}) }),
  regenBatch: (ids: number[], batch: number, variants: number, seedMode: 'same' | 'new', loraJitter: boolean) =>
    j<{ tasks: number[]; count: number; skipped?: { id: number; name?: string; reason: string }[] }>(
      '/api/regen_batch', { ids, batch, variants, seedMode, loraJitter }),
  sheetGen: (ids: number[], batch: number, cols = 5) =>
    j<{ ok: boolean; path: string; count: number }>('/api/sheet', { ids, batch, cols }),
  exportImgs: (ids: number[], dest = '') => j<{ exported: number; dest: string; failed?: {id:number;error:string}[] }>('/api/export', { ids, dest }),
  state: (batch: number) => j<Stat>(`/api/state?batch=${batch}`),
  importText: (batch: number, text: string, opt: Record<string, any> = {}) =>
    j<{ added: number; duplicate: number; total: number; segments: number; mismatch: boolean }>(
      '/api/import', { batch, text, ...opt }),
  newBatch: (name: string) => j<{ id: number }>('/api/batches', { name }),
  batchCatalog: () => readBatchCatalog(true),
  changeBatchGroup: async (change: BatchGroupChange) => {
    if (!batchGroupsReady) await readBatchCatalog()
    return j<{ project: number; count: number }>('/api/batch/group', change)
  },
  renameBatch: (id: number, name: string) => j('/api/batch/rename', { id, name }),
  delBatch: (id: number) => j('/api/batch/delete', { id }),
  settings: (patch: Settings) => j('/api/settings', patch),
  run: (batch: number, ids?: number[], mode: 'append' | 'switch' = 'append') =>
    afterOutputSize(() => j<RunResult>('/api/run', { batch, ids, mode })),
  matrixPreview: (body: MatrixInput) =>
    afterOutputSize(() => j<MatrixPreview>('/api/matrix/run', { ...body, dryRun: true })),
  matrixCreate: (body: MatrixInput & { expectedPlan?: string }) =>
    afterOutputSize(() => j<{ ok: boolean; id: number; cells: MatrixCell[]; count: number; error?: string }>('/api/matrix/run', body)),
  matrixLatest: (batch: number) => j<{ items: Matrix | null }>(`/api/matrix/latest?batch=${batch}`),
  matrixState: (batch: number, id: number) =>
    j<{ tasks: Pick<Task, 'id' | 'status'>[]; images: ImageRow[] }>(`/api/matrix/state?batch=${batch}&id=${id}`),
  matrixExecute: (batch: number, id: number) => j<RunResult>('/api/matrix/execute', { batch, id }),
  pause: () => j('/api/pause', {}),
  resume: () => j('/api/resume', {}),
  stop: (interrupt = false, mode?: 'dispatch' | 'current' | 'pending') =>
    j<{ ok?: boolean; note?: string; error?: string }>('/api/stop', { interrupt, ...(mode ? { mode } : {}) }),
  rate: (id: number, patch: { rating?: number; fav?: boolean }) =>
    j<{ image: ReviewMark | null; archive?: ReviewArchive | null }>('/api/image/rate', { id, ...patch }),
  retry: (id: number, batch: number) => j<RunResult>('/api/task/retry', { id, batch }),
  resave: (id: number, batch?: number) => j<{ ok: boolean; saved: number; error?: string }>('/api/task/resave', { id, batch }),
  resaveBatch: (batch: number) => j<{ ok: boolean; saved: number; total: number }>('/api/resave_batch', { batch }),
  retryBatch: (ids: number[], batch?: number, start = false) => j<RunResult>('/api/retry', { ids, batch, start }),
  confirmRecovery: (id: number, batch: number) => j<{ ok: boolean }>('/api/task/confirm_recovery', { id, batch, confirmed: true }),
  taskPriority: (ids: number[], prioritize: boolean) =>
    j<{ updated: number; skipped: number; inScope: number }>('/api/tasks/priority', { ids, prioritize }),
  cancelTasks: (ids: number[], batch?: number) =>
    j<{ ok: boolean; cancelled: number[]; failed: { id: number; error: string }[]; stoppedDispatch?: boolean; error?: string }>(
      '/api/tasks/cancel', { ids, batch }),
  deleteTasks: (ids: number[], batch?: number) => j<{ ok: boolean; deleted?: number }>('/api/tasks/delete', { ids, batch }),
  refreeze: (ids: number[], batch?: number) =>
    afterOutputSize(() => j<{ ok: boolean; frozen: number; ids: number[] }>('/api/tasks/refreeze', { ids, batch })),
  updateTask: (id: number, patch: Record<string, any>) => j('/api/tasks/update', { id, ...patch }),
  openPath: (path: string) => j('/api/open', { path }),
  revealFile: async (path: string) => {
    const separator = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'))
    if (separator < 0 || separator === path.length - 1) throw new Error('作品缺少可定位的文件路径')
    return j('/api/open', { path: path.slice(0, separator + 1), selectFile: path })
  },
  caps: (force = 0) => j<{ samplers: string[]; schedulers: string[]; samplers_advanced: string[]; schedulers_advanced: string[]; stale: boolean; fetched_at: number }>('/api/capabilities?force=' + force),
  copyBatch: (id: number) => j<{ id: number; tasks: number }>('/api/batch/copy', { id }),
  archiveBatch: (ids: number[], archived = true) => j('/api/batch/archive', { ids, archived }),
  exportBatch: (id: number) => j<any>('/api/batch/export?id=' + id),
  deleteBatch: (id: number, mode: 'keep' | 'files' = 'keep') => j('/api/batch/delete', { id, mode }),
  previewDeleteBatches: (ids: number[]) => j<BatchDeletePreview>('/api/batch/delete_preview', { ids }),
  deleteBatches: (ids: number[], mode: 'keep' | 'files' = 'keep') =>
    j<BatchDeleteResult>('/api/batch/delete_bulk', { ids, mode }),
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
  inspirationCatalog: () => j<{ categories: any[]; tags: any[]; counts: any }>('/api/inspiration/catalog'),
  inspirationCategories: () => j<{ categories: any[] }>('/api/inspiration/categories'),
  inspirationLookup: (terms: string[]) =>
    j<{ map: Record<string, { name_cn?: string; name_en?: string; fragment?: string }> }>('/api/inspiration/lookup', { terms }),
  inspirationTags: (p: { q?: string; category?: number; fav?: number; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams()
    if (p.q) qs.set('q', p.q)
    if (p.category) qs.set('category', String(p.category))
    if (p.fav !== undefined) qs.set('fav', String(p.fav))
    qs.set('limit', String(p.limit ?? 60))
    qs.set('offset', String(p.offset ?? 0))
    return j<{ total: number; items: any[] }>('/api/inspiration/tags?' + qs.toString())
  },
  comboApply: (name: string, scope = 'global', batch?: number) =>
    j<{ layer: string; applied: Settings }>('/api/combo/apply', { name, scope, batch }),
  scope: (batch: number, ids: number[]) =>
    j<ScopeView>(`/api/scope?batch=${batch}&ids=${ids.join(',')}`),
  async loraCatalog(): Promise<Pick<Boot, 'lib' | 'notes'>> {
    try {
      return await j<Pick<Boot, 'lib' | 'notes'>>('/api/lora/catalog')
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 404) throw error
      // 已运行的 Studio 可能仍在使用旧路由表，但启动接口已提供目录与备注。
      const { lib, notes } = await j<Boot>('/api/bootstrap')
      return { lib, notes }
    }
  },
  batchOverrides: (id: number, patch: Settings) => j<{ overrides: Settings }>('/api/batch/overrides', { id, patch }),
  taskOverrides: (ids: number[], patch: Settings) => j<{ count: number }>('/api/task/overrides', { ids, patch }),
  unlock: (ids: number[], keys: string[]) => j('/api/task/unlock', { ids, keys }),
  freeVram: (unloadModels = true) => j<{ ok: boolean; error?: string }>('/api/free', { unloadModels }),
  vram: () => j<{ total: number; free: number; torch_free: number }>('/api/vram'),
}
