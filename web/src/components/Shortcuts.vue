<script setup lang="ts">
// 快捷键一览：? 或 Ctrl+K →「快捷键一览」打开；Esc 关闭。
import { ref } from 'vue'
import { S } from '../stores/useApp'
import { useDialogFocus } from '../stores/useDialog'

const open = ref(true)
const panel = ref<HTMLElement>()
useDialogFocus(open, panel, close)

function close() {
  open.value = false
  S.shortcutsOpen = false
}

const groups = [
  {
    title: '全局',
    items: [
      ['Ctrl / ⌘ K', '命令面板'],
      ['Ctrl / ⌘ I', '批量导入提示词'],
      ['Ctrl / ⌘ F', '聚焦当前页筛选'],
      ['?', '打开本页'],
      ['Esc', '关闭弹层 / 退出大图'],
    ],
  },
  {
    title: '创作工作台',
    items: [
      ['Ctrl Enter', '提示词框内生成'],
      ['Ctrl Shift Enter', '提示词框内仅加入队列'],
      ['Ctrl Alt Z / Y', '撤销 / 重做提示词'],
      ['← / →', '上一张 / 下一张作品'],
      ['双击画布', '适应窗口 / 100% 切换'],
      ['滚轮', '缩放画布'],
    ],
  },
  {
    title: '画廊与矩阵',
    items: [
      ['方向键 / 空格', '移动高亮 / 打开大图'],
      ['1 – 5', '给当前高亮作品或大图 A 评分'],
      ['0', '清除评分'],
      ['F', '收藏 / 取消收藏当前作品'],
      ['Delete', '核对编号和缩略图后删除（勾选优先）'],
      ['C / D / B', '大图对比 / 参数差异 / 背景亮度'],
      ['Shift + 点击', '连续多选'],
      ['Ctrl / ⌘ A', '全选已加载的筛选结果，不含未加载页'],
      ['Enter', '打开矩阵单元格大图'],
      ['R', '重试矩阵单元格'],
    ],
  },
]
</script>

<template>
  <div class="mask" @click.self="close">
    <section ref="panel" class="box" role="dialog" aria-modal="true" aria-labelledby="shortcuts-title" tabindex="-1">
      <header>
        <b id="shortcuts-title">快捷键</b>
        <span class="hint">按 ? 随时打开，Esc 关闭</span>
        <div class="grow"></div>
        <button class="ghost tiny" @click="close">关闭</button>
      </header>
      <div class="cols">
        <section v-for="g in groups" :key="g.title" class="grp">
          <h4>{{ g.title }}</h4>
          <div v-for="[keys, text] in g.items" :key="keys" class="row">
            <kbd>{{ keys }}</kbd>
            <span>{{ text }}</span>
          </div>
        </section>
      </div>
    </section>
  </div>
</template>

<style scoped>
.mask{position:fixed;inset:0;z-index:90;display:grid;place-items:center;background:rgba(6,6,7,.68)}
.box{width:min(760px,92vw);max-height:86vh;overflow:auto;background:var(--bg-surface);
  border:1px solid var(--border-default);border-radius:var(--r-lg);box-shadow:0 24px 64px #000b,var(--highlight-top)}
header{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid var(--border-subtle)}
header b{font-size:var(--fs-13)}
.hint{font-size:var(--fs-11);color:var(--text-group)}
.grow{flex:1}
.cols{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px;padding:14px 16px 18px}
.grp{min-width:0}
h4{margin:0 0 8px;font-size:var(--fs-11);font-weight:600;color:var(--text-secondary);letter-spacing:.04em}
.row{display:grid;grid-template-columns:minmax(88px,auto) minmax(0,1fr);gap:10px;align-items:center;
  min-height:28px;font-size:var(--fs-11-5);color:var(--text-secondary)}
kbd{display:inline-block;padding:2px 6px;border:1px solid var(--border-default);border-radius:3px;
  background:var(--bg-input);color:var(--text-primary);font-family:var(--font-mono);font-size:var(--fs-10-5);
  white-space:nowrap;text-align:center}
@media (max-width:760px){.cols{grid-template-columns:1fr 1fr}}
@media (max-width:520px){.cols{grid-template-columns:1fr}}
</style>
