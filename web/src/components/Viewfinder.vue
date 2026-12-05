<script setup lang="ts">
// 相机取景器级生成占位（方案 §1.5-2）：目标画幅比例 + 四角准星 + STEP 读数 + 2px 进度丝线 + 预览淡入
import { computed } from 'vue'

const props = withDefaults(defineProps<{
  ratio?: string; step?: number; total?: number; preview?: string; label?: string
}>(), { ratio: '2:3', step: 0, total: 0, preview: '', label: '' })

const ar = computed(() => {
  const [a, b] = String(props.ratio || '2:3').split(':').map(Number)
  return a > 0 && b > 0 ? `${a} / ${b}` : '2 / 3'
})
const pct = computed(() => (props.total ? Math.round((props.step / props.total) * 100) : 0))
const stepTxt = computed(() => (props.total ? `STEP ${String(props.step).padStart(2, '0')} / ${props.total}` : 'QUEUED'))
</script>

<template>
  <div class="finder" :style="{ aspectRatio: ar }">
    <span class="c tl"></span><span class="c tr"></span><span class="c bl"></span><span class="c br"></span>

    <img v-if="preview" class="pv" :src="preview" alt="" />
    <div v-else class="idle"></div>

    <div class="hud">
      <span class="mono">{{ stepTxt }}</span>
      <span v-if="label" class="mono sub">{{ label }}</span>
    </div>
    <div class="thread"><i :style="{ width: pct + '%' }"></i></div>
  </div>
</template>

<style scoped>
.finder{position:relative;width:100%;background:#15161a;overflow:hidden;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.06)}
.idle{position:absolute;inset:0;background:radial-gradient(circle at 50% 45%,#191b1f,#121316)}
.pv{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;
  filter:saturate(.95) contrast(1.04) brightness(1.06);animation:fade .28s var(--ease)}
@keyframes fade{from{opacity:0}to{opacity:1}}
.c{position:absolute;width:10px;height:10px;border:1px solid rgba(255,255,255,.45)}
.tl{left:8px;top:8px;border-right:0;border-bottom:0}
.tr{right:8px;top:8px;border-left:0;border-bottom:0}
.bl{left:8px;bottom:8px;border-right:0;border-top:0}
.br{right:8px;bottom:8px;border-left:0;border-top:0}
.hud{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:4px;color:#E8E8EC;text-shadow:0 1px 4px #000}
.hud .mono{font-size:var(--fs-11-5);letter-spacing:.14em;color:#D8DADF}
.hud .sub{font-size:var(--fs-10);color:#9EA3AC;letter-spacing:.06em}
.thread{position:absolute;left:0;right:0;bottom:0;height:2px;background:rgba(255,255,255,.07)}
.thread i{display:block;height:100%;background:var(--accent);transition:width 200ms var(--ease)}
</style>
