<script setup lang="ts">
// 长提示词大窗口：完整显示、可选、可复制、可一键送进提示词编辑器
import { ref } from 'vue'
import { say } from '../stores/useApp'
import { useDialogFocus } from '../stores/useDialog'

const props = defineProps<{ title?: string; text: string; negative?: string }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'send', text: string): void }>()

const open = ref(true)
const panelEl = ref<HTMLElement>()
useDialogFocus(open, panelEl, () => emit('close'))

async function copy(t: string) {
  try { await navigator.clipboard.writeText(t); say('已复制') } catch { say('复制失败') }
}
</script>

<template>
  <div class="mask" @click.self="emit('close')">
    <div ref="panelEl" class="box" role="dialog" aria-modal="true" :aria-label="title || '完整提示词'" tabindex="-1">
      <header>
        <b>{{ title || '完整提示词' }}</b>
        <div class="grow"></div>
        <button class="ghost" @click="copy(text)">复制</button>
        <button class="ghost" @click="emit('send', text)">送去生成</button>
        <button class="ghost" @click="emit('close')">关闭</button>
      </header>
      <div class="body">
        <div class="sec">
          <div class="k">正向提示词</div>
          <textarea readonly :value="text" class="mono" @focus="($event.target as HTMLTextAreaElement).select()"></textarea>
        </div>
        <div v-if="negative" class="sec">
          <div class="k">反向提示词</div>
          <textarea readonly :value="negative" class="mono neg"></textarea>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mask{position:fixed;inset:0;background:rgba(6,6,7,.66);z-index:96;display:flex;align-items:center;justify-content:center}
.box{width:min(860px,94vw);height:min(680px,86vh);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 30px 70px #000c}
header{display:flex;align-items:center;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
.grow{flex:1}
.body{padding:12px 14px;display:flex;flex-direction:column;gap:10px;min-height:0;flex:1}
.sec{display:flex;flex-direction:column;gap:4px;min-height:0;flex:1}
.k{font-size:var(--fs-11);color:var(--text-group);letter-spacing:.04em}
textarea{flex:1;min-height:120px;resize:none;font-size:var(--fs-12-5);line-height:1.6;white-space:pre-wrap;word-break:break-word}
.neg{opacity:.85}
</style>
