<script setup lang="ts">
// 单一线性图标体系（1.5px 描边，16/18px），替代 Emoji
const paths: Record<string, string> = {
  play: 'M6 4l12 8-12 8z',
  pause: 'M8 5v14M16 5v14',
  stop: 'M6 6h12v12H6z',
  plus: 'M12 5v14M5 12h14',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4',
  folder: 'M3 7h6l2 2h10v10H3z',
  image: 'M3 5h18v14H3zM3 15l5-5 4 4 3-3 6 6',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  list: 'M4 6h16M4 12h16M4 18h16',
  x: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12l4 4L19 6',
  'chevron-left': 'M15 5l-7 7 7 7',
  'chevron-right': 'M9 5l7 7-7 7',
  star: 'M12 3l3 6 6 .8-4.5 4.2 1.2 6L12 17l-5.7 3 1.2-6L3 9.8 9 9z',
  heart: 'M12 20s-7-4.5-7-9a4 4 0 0 1 7-2.5A4 4 0 0 1 19 11c0 4.5-7 9-7 9z',
  upload: 'M12 17V5M6 11l6-6 6 6M4 20h16',
  layers: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5',
  gear: 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM19 12l2-1-2-4-2 1-2-1-1-2H10l-1 2-2 1-2-1-2 4 2 1v2l-2 1 2 4 2-1 2 1 1 2h4l1-2 2-1 2 1 2-4-2-1z',
  queue: 'M4 6h16M4 12h10M4 18h7',
  matrix: 'M4 4h16v16H4zM4 9.3h16M4 14.6h16M9.3 4v16M14.6 4v16',
  edit: 'M4 20h4l10-10-4-4L4 16zM14 6l4 4',
  tag: 'M4 4h9l7 7-7 7H4zM8 9h.01',
  library: 'M4 4h5v16H4zM11 4h4v16h-4zM17 6l3 12',
  filter: 'M3 5h18l-7 8v6l-4 2v-8z',
  lock: 'M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4M12 15v2',
  unlock: 'M5 11h14v10H5zM8 11V7a4 4 0 0 1 7.5-2M12 15v2',
  brush: 'M4 20c2.4 0 4.2-1.3 4.2-3.4 0-1.6-1.2-2.8-2.8-2.8C3.8 13.8 3 15.5 3 17.4 3 19 3.4 20 4 20zM10.6 13.6L19 5.2l-3.2-3.2-8.4 8.4zM15.8 4.8l3.2 3.2',
  expand: 'M4 9V4h5M4 4l5.5 5.5M20 15v5h-5M20 20l-5.5-5.5M20 9V4h-5M20 4l-5.5 5.5M4 15v5h5M4 20l5.5-5.5',
}
defineProps<{ n: string; s?: number }>()
</script>
<template>
  <svg :width="s || 16" :height="s || 16" viewBox="0 0 24 24" fill="none"
       stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
    <path :d="paths[n] || ''" />
  </svg>
</template>
