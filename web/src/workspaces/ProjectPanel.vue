<script setup lang="ts">
import Icon from '../components/Icon.vue'
import { S, refresh, say } from '../stores/useApp'
import { api } from '../api'

async function pick(id: number) {
  S.batch = id
  S.sel.clear()
  await refresh()
}

async function add() {
  const name = prompt('新批次名称', `批次 ${S.batches.length + 1}`)
  if (!name) return
  const r = await api.newBatch(name)
  const b = await api.boot()
  S.batches = b.batches
  S.batch = r.id
  await refresh()
  say('已新建批次：' + name)
}
</script>

<template>
  <aside class="proj scroll">
    <div class="hd">
      <span class="grp" style="border:0;padding:0">批次</span>
      <button class="ghost" title="新建批次" @click="add"><Icon n="plus" :s="14" /></button>
    </div>
    <div class="list">
      <div v-for="b in S.batches" :key="b.id" class="item" :class="{ on: b.id === S.batch }" @click="pick(b.id)">
        <span class="nm">{{ b.name }}</span>
        <span class="mono n">{{ b.n_done }}/{{ b.n_tasks }}</span>
      </div>
      <div v-if="!S.batches.length" class="empty">还没有批次</div>
    </div>
  </aside>
</template>

<style scoped>
.proj{grid-row:2;width:100%;min-width:0;background:var(--bg-surface);border-right:1px solid var(--border-subtle);
  display:flex;flex-direction:column;overflow:hidden}
.hd{display:flex;align-items:center;justify-content:space-between;padding:10px 12px 6px}
.hd button{padding:2px 5px}
.list{flex:1;overflow:auto}
.item{display:flex;align-items:center;gap:8px;padding:7px 12px;cursor:pointer;
  border-left:2px solid transparent;transition:background var(--dur) var(--ease)}
.item:hover{background:var(--bg-hover)}
.item.on{background:var(--bg-selected);border-left-color:var(--accent);box-shadow:0 0 0 1px var(--border-selected) inset}
.nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px}
.n{color:var(--text-group)}
.empty{padding:12px;color:var(--text-group);font-size:12px}
</style>
