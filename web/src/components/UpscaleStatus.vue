<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, ApiError, type UpscaleInstall } from '../api'
import { upscaleModels, localPaint, type HiresModel } from '../upscale'

const props = defineProps<{ mode: HiresModel }>()
const model = computed(() => props.mode === 'localpaint' ? localPaint : upscaleModels[props.mode])
const status = ref<Awaited<ReturnType<typeof api.upscaleStatus>>>()
const error = ref('')
const checking = ref(true)
const ready = computed(() => !checking.value && status.value?.ready === true)
defineExpose({ ready, checking })

const controller = new AbortController()
const plan = ref<UpscaleInstall>()
const installError = ref('')
const action = ref<'' | 'start' | 'cancel'>('')
const loading = ref(false)
const running = computed(() => plan.value?.state === 'running')
const retry = computed(() => plan.value?.state === 'failed' || plan.value?.state === 'cancelled')
const remaining = computed(() => Math.max(0, (plan.value?.total ?? 0) - (plan.value?.done ?? 0)))
const percent = computed(() => plan.value?.total
  ? Math.min(100, Math.max(0, Math.floor(plan.value.done * 100 / plan.value.total))) : 0)
const offline = computed(() => status.value?.missing?.includes('ComfyUI'))
const nodes = computed(() => (status.value?.missing || []).filter(name =>
  name !== 'ComfyUI' && !/\.(safetensors|gguf|json)$/i.test(name)))
const installed = computed(() => plan.value?.state === 'completed'
  || (plan.value?.state === 'idle' && !plan.value.files.length && !plan.value.canInstall))

function bytes(n: number) {
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + ' GiB'
  if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + ' MiB'
  if (n >= 1024) return Math.ceil(n / 1024) + ' KiB'
  return n + ' B'
}

let timer: number | undefined
let request = 0
onUnmounted(() => {
  window.clearTimeout(timer)
  controller.abort()
})

// 关闭面板只停止本页轮询；安装由后端管理，重新打开时通过 GET 续看进度。
async function install(op: 'status' | 'start' | 'cancel' = 'status') {
  if (controller.signal.aborted || action.value) return
  if (op === 'start' && (!plan.value?.canInstall || ready.value || running.value)) return
  if (op === 'cancel' && !running.value) return
  window.clearTimeout(timer)
  const id = ++request
  if (op !== 'status') action.value = op
  loading.value = true
  try {
    const data = await api.upscaleInstall(props.mode, op, controller.signal)
    // 旧服务的 SPA 兜底可能用 HTTP 200 返回 HTML。
    if (!Array.isArray(data?.files) || typeof data.canInstall !== 'boolean' ||
        !['idle', 'running', 'cancelled', 'failed', 'completed'].includes(data.state)) {
      throw new ApiError(404, '不支持模型安装')
    }
    if (id !== request || controller.signal.aborted) return
    installError.value = ''
    const hadRunning = running.value
    plan.value = data
    // 只在提交或轮询进入完成状态时复检，避免已安装但缺节点时循环请求。
    if (data.state === 'completed' && (op !== 'status' || hadRunning)) await check(false)
  } catch (e) {
    if (id !== request || controller.signal.aborted) return
    if (e instanceof ApiError && [404, 405].includes(e.status)) {
      plan.value = undefined
      installError.value = '当前后端不支持一键安装，请升级并重启工作台。'
    } else {
      installError.value = (op === 'status' ? '读取安装进度失败：' : op === 'cancel' ? '取消失败：' : '安装失败：') + (e as Error).message
    }
  } finally {
    if (id === request && !controller.signal.aborted) {
      action.value = ''
      loading.value = false
      if (running.value) timer = window.setTimeout(() => void install(), 1000)
    }
  }
}

async function check(readPlan = true) {
  if (readPlan) {
    plan.value = undefined
    installError.value = ''
  }
  checking.value = true
  error.value = ''
  status.value = undefined
  try {
    const response = await api.upscaleStatus(props.mode, controller.signal)
    if (typeof response.ready !== 'boolean') throw new Error('未读取到放大模型状态，请重启工作台后端。')
    status.value = response
  } catch (e) {
    if (!controller.signal.aborted) error.value = e instanceof ApiError && [404, 405].includes(e.status)
      ? '请升级并重启工作台后端。' : (e as Error).message
  } finally {
    checking.value = false
  }
  if (readPlan && !controller.signal.aborted && !ready.value) await install()
}
onMounted(() => check())
</script>

<template>
  <div class="upscale-status" :class="{ failed: !checking && !ready }" role="status">
    <span v-if="checking">正在检查 {{ model.name }} 节点与模型…</span>
    <span v-else-if="ready" :title="[status?.model, status?.vae].join(' · ')">
      {{ model.name }} 就绪 · {{ model.info }}
    </span>
    <template v-else>
      <span v-if="error">{{ error }}</span>
      <span v-else-if="offline">ComfyUI 未连接。安装模型后仍需启动 ComfyUI，再重新检测。</span>
      <span v-else-if="mode === 'localpaint'">{{ status?.message || '请检查本地分区模型。' }}</span>
      <template v-else-if="nodes.length">
        <span>缺少兼容节点：{{ nodes.join('、') }}。一键安装只补齐模型文件。</span>
        <span v-if="mode === 'kandinsky'">请安装
          <a href="https://github.com/kandinskylab/kandinsky-image-sr/tree/main/comfyui"
             target="_blank" rel="noopener noreferrer">Kandinsky 官方节点</a>，再重启 ComfyUI。
        </span>
        <span v-else>请更新并重启 ComfyUI。</span>
      </template>
      <span v-else-if="installed">模型已在本机，但 ComfyUI 尚未识别。请核对模型目录或重启 ComfyUI。</span>
      <span v-else-if="!plan && !loading">{{ status?.message || model.name + ' 未就绪，请检查 ComfyUI。' }}</span>

      <span v-if="!plan && loading">正在检查本机模型文件…</span>
      <span v-if="installError" class="error" role="alert">{{ installError }}</span>
      <template v-if="plan">
        <span v-if="installed && (offline || nodes.length)">模型文件已安装。</span>
        <span v-if="plan.message && !installed" :class="{ error: plan.state === 'failed' }">{{ plan.message }}</span>
        <template v-if="!installed && plan.files.length">
          <details class="files">
            <summary>官方模型文件 · {{ plan.files.length }} 项 · 剩余 {{ bytes(remaining) }}</summary>
            <div v-for="file in plan.files" :key="file.url">
              <a v-if="file.url.startsWith('https://huggingface.co/')" :href="file.url"
                 target="_blank" rel="noopener noreferrer">{{ file.name }}</a>
              <span v-else>{{ file.name }}</span>
              <small> · {{ bytes(file.size) }}</small>
            </div>
          </details>
        </template>
        <template v-if="running">
          <span class="transfer">{{ plan.current || '准备下载' }} · {{ percent }}%</span>
          <progress aria-label="模型安装进度" :max="100" :value="percent" />
          <span class="mono">{{ bytes(plan.done) }} / {{ bytes(plan.total) }}</span>
        </template>
      </template>
      <div class="buttons">
        <button v-if="running" type="button" class="ghost tiny" :disabled="!!action"
                @click="install('cancel')">{{ action === 'cancel' ? '正在取消…' : '取消下载' }}</button>
        <template v-else>
          <button v-if="plan?.canInstall && !installed" type="button" class="primary tiny"
                  :disabled="loading" @click="install('start')">
            {{ action === 'start' ? '正在启动…' : retry || installError ? '重试安装' : '一键下载并安装' }}
          </button>
          <button type="button" class="ghost tiny" :disabled="loading" @click="check()">重新检测</button>
        </template>
      </div>
    </template>
  </div>
</template>

<style scoped>
.upscale-status{display:flex;flex-direction:column;align-items:flex-start;gap:4px;line-height:1.5;
  font-size:var(--fs-hint);overflow-wrap:anywhere;color:var(--text-secondary)}
.upscale-status.failed{color:var(--warning)}
.upscale-status small{font-size:inherit}
.files,.transfer,progress{width:100%;min-width:0;color:var(--text-secondary)}
.files summary{cursor:pointer;color:var(--text-primary)}
.files div{margin-top:3px}
.upscale-status a{color:var(--text-primary);text-decoration:underline;text-underline-offset:2px}
.upscale-status a:hover{color:var(--accent)}
.upscale-status .error{color:var(--danger)}
progress{height:7px;accent-color:var(--accent)}
.buttons{display:flex;gap:var(--sp1);flex-wrap:wrap}
</style>
