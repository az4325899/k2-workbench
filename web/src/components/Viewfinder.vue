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
const stepTxt = computed(() => props.total ? `采样 ${props.step} / ${props.total}` : props.preview ? '实时预览' : '等待采样进度')
</script>

<template>
  <div class="finder" :style="{ aspectRatio: ar }">
    <span class="c tl"></span><span class="c tr"></span><span class="c bl"></span><span class="c br"></span>

    <img v-if="preview" class="pv" :src="preview" alt="" />
    <div v-else class="idle"></div>
    <span v-if="preview" class="pvtag mono">采样预览 · 非最终解码</span>

    <div class="hud" :class="{ onpreview: !!preview }">
      <span class="mono">{{ stepTxt }}</span>
      <span v-if="label" class="mono sub">{{ label }}</span>
    </div>
    <div class="thread"><i :style="{ width: pct + '%' }"></i></div>
  </div>
</template>

<style scoped>
.finder{position:relative;width:100%;background:var(--bg-canvas);overflow:hidden;
  box-shadow:inset 0 0 0 1px var(--border-subtle)}
.idle{position:absolute;inset:0;background:var(--bg-app)}
.finder .c{z-index:1;pointer-events:none}
.finder .hud{padding-inline:var(--sp3);text-align:center}
.finder .hud .mono{font-family:var(--sans);font-size:var(--fs-body);letter-spacing:normal;overflow-wrap:anywhere}
.finder .hud .sub{font-size:var(--fs-card);color:var(--text-secondary)}
.finder .hud.onpreview .sub{color:#fff}
.finder .thread i{background:var(--btn-primary-bg)}
.pv{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;
  animation:fade .28s var(--ease)}
.pvtag{position:absolute;right:6px;top:6px;padding:0 5px;border-radius:3px;
  background:rgba(0,0,0,.55);color:#d9dade;font-size:var(--fs-9-5);letter-spacing:.02em}
@keyframes fade{from{opacity:0}to{opacity:1}}
.c{position:absolute;width:10px;height:10px;border:1px solid var(--border-selected)}
.tl{left:8px;top:8px;border-right:0;border-bottom:0}
.tr{right:8px;top:8px;border-left:0;border-bottom:0}
.bl{left:8px;bottom:8px;border-right:0;border-top:0}
.br{right:8px;bottom:8px;border-left:0;border-top:0}
.hud{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:4px;color:var(--text-primary)}
.hud .mono{font-size:var(--fs-11-5);letter-spacing:.14em;color:var(--text-primary)}
.hud .sub{font-size:var(--fs-10);color:var(--text-group);letter-spacing:.06em}
.hud.onpreview{align-items:flex-start;justify-content:flex-end;padding:0 10px 10px}
.hud.onpreview .mono,.hud.onpreview .sub{color:#ECEDEF;text-shadow:0 1px 3px rgba(0,0,0,.9)}
.thread{position:absolute;left:0;right:0;bottom:0;height:2px;background:var(--border-subtle)}
.thread i{display:block;height:100%;background:var(--accent);transition:width 200ms var(--ease)}
</style>
