<script setup lang="ts">
import Icon from './Icon.vue'

defineProps<{ maxMib?: number }>()
</script>

<template>
  <button type="button" class="droparea" aria-label="选择本地图片">
    <Icon n="image" :s="42" />
    <strong>拖入图片，或点击上传</strong>
    <span>也可以按 Ctrl + V 粘贴，或在左侧选择作品</span>
    <small>PNG · JPEG · WebP　最多 {{ maxMib ?? 24 }} MiB</small>
  </button>
</template>

<style scoped>
.droparea{border:1px dashed var(--border-selected);border-radius:var(--r-md);background:var(--bg-app);
  display:flex;align-items:center;justify-content:center;flex-direction:column;gap:var(--sp3);padding:var(--sp4);text-align:center;
  width:min(90%,480px);height:min(85%,284px);line-height:1.55;color:var(--text-secondary);white-space:normal}
.droparea:hover{border-color:var(--accent);background:var(--bg-elevated)}
.droparea strong{font-size:var(--fs-section);font-weight:600;color:var(--text-primary)}
.droparea small{color:var(--text-group);font-size:var(--fs-hint)}
@media(max-width:850px){.droparea{width:100%;padding:8px;gap:6px}}
</style>
