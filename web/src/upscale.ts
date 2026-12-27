// 仅用于图片放大，不作为首采模型或原模型重绘参数。
export const upscaleModels = {
  seedvr2: { name: 'SeedVR2', label: 'SeedVR2 · 3B INT8', info: '3B INT8 · 单步 · VAE 分块' },
  kandinsky: { name: 'Kandinsky', label: 'Kandinsky ImageSR 2.0 Flash', info: 'Flash 2B Q8 · 细节强度 4' },
} as const
export type UpscaleMode = keyof typeof upscaleModels
// 仅供「图片放大」选择。首采后处理的可选项仍只有两种纯超分。
export const localPaint = { name: '原画级精绘', label: '原画级精绘 · 纯本地', info: 'Krea 2 · 本地分区' }
export type HiresModel = UpscaleMode | 'localpaint'
export type PaintSettings = {
  strength: number; color: number; micro: number; face: boolean; eyes: boolean; hair: boolean; fabric: boolean
  protect: boolean; loraMode: 'source' | 'none' | 'batch'; hint: string
}
export const paintZones: Record<string, string> = {
  face: '面部', eyes: '双眼', hair: '发丝', fabric: '衣料', scene: '场景',
}

export const colorModes = { wavelet: '小波校色', lab: 'LAB 校色', adain: '轻量校色', none: '模型原色' } as const
export type SeedColor = keyof typeof colorModes
export type SeedColors = { seedvrColor: SeedColor; seedvrStrength: number }

export function seedColors(data?: Record<string, unknown>, fallback: SeedColor = 'wavelet'): SeedColors {
  const key = data?.seedvrColor
  const strength = data?.seedvrStrength
  return {
    seedvrColor: typeof key === 'string' && Object.hasOwn(colorModes, key) ? key as SeedColor : fallback,
    seedvrStrength: typeof strength === 'number' && Number.isInteger(strength) && strength >= 0 && strength <= 100
      ? strength : 100,
  }
}

// 未记录校色设置的旧作品使用模型原色，不能按当前默认值展示。
export function colorSummary(detail: { params?: Record<string, any>; hires?: Record<string, any> } | null) {
  const source = detail?.hires?.scaleMode === 'seedvr2' ? detail.hires
    : !detail?.hires && detail?.params?.upMode === 'seedvr2' ? detail.params : undefined
  if (!source) return undefined
  const { seedvrColor, seedvrStrength } = seedColors({ ...source.seedvr2, ...source }, 'none')
  return seedvrColor === 'none' ? colorModes.none :
    colorModes[seedvrColor] + ' · ' + seedvrStrength + '%' + (seedvrStrength ? '' : '（不校色）')
}

export function aiModel(value: unknown): UpscaleMode | undefined {
  return value === 'seedvr2' || value === 'kandinsky' ? value : undefined
}
export function hiresModel(value: unknown): HiresModel | undefined {
  return value === 'localpaint' ? value : aiModel(value)
}
export function aiName(value: unknown) {
  if (value === 'localpaint') return localPaint.name
  const mode = aiModel(value)
  return mode ? upscaleModels[mode].name : ''
}
